"""On-disk archive: per-commission JSONL index, gzipped text shards, SQLite full-text index."""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import sqlite3
import threading
from pathlib import Path
from urllib.parse import urlsplit

PENDING, DONE, FAILED, OLD, NOT_DOC, DUPLICATE = "pending", "done", "failed", "skipped_old", "not_a_document", "duplicate"
MAX_ATTEMPTS = 4


def doc_id(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:16]


# A download route that names the file and then appends listing positions, e.g. CSERC's
# news_list_download/./upload_news/31-08-2026_1788162794.pdf/1/443/13/24 (file no., news id, row, page): the
# positions shift whenever a news item is added, so each slice found every file again under a new url.
_DOC_TAIL = re.compile(r"(\.(?:pdf|docx?|xlsx?|zip|rar))(?:/\d+)+/?$", re.I)


def _alias_rank(rec: dict, records: dict) -> int:
    """DONE 0; a duplicate whose file is archived (duplicate_of is DONE) 1; anything else 2."""
    st = rec.get("status")
    if st == DONE:
        return 0
    if st == DUPLICATE and records.get(rec.get("duplicate_of") or "", {}).get("status") == DONE:
        return 1
    return 2


def alias_key(url: str) -> tuple[str, str, str]:
    """The same file under www./bare host and http/https (30-Dec: TNERC links every file from both
    tnerc.tn.gov.in and www.tnerc.tn.gov.in, so half its 2,123-file queue was the other half again), and under
    a download route whose trailing listing positions change (1-Jan: CSERC, ~360 re-found files a slice)."""
    s = urlsplit(url)
    return s.netloc.lower().removeprefix("www."), _DOC_TAIL.sub(r"\1", s.path), s.query


class Archive:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.index_dir = self.root / "index"
        self.text_dir = self.root / "text"
        self.state_dir = self.root / "state"
        for d in (self.index_dir, self.text_dir, self.state_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.records: dict[str, dict] = {}
        for p in sorted(self.index_dir.glob("*.jsonl")):
            for line in p.read_text().splitlines():
                if line.strip():
                    r = json.loads(line)
                    self.records[r["id"]] = r
        self.by_sha = {r["sha256"]: r["id"] for r in self.records.values()
                       if r.get("sha256") and r.get("status") == DONE}
        self.by_alias: dict[tuple, str] = {}
        # an archived record answers for its variants first, then a duplicate (its file is held under another
        # url), then any other: a variant of a held file isn't queued and fetched again (1-Jan: CSERC)
        for r in sorted(self.records.values(), key=lambda r: _alias_rank(r, self.records)):
            self.by_alias.setdefault(alias_key(r["url"]), r["id"])

    # -- records -----------------------------------------------------------
    def get(self, url: str) -> dict | None:
        return self.records.get(doc_id(url))

    def get_alias(self, url: str) -> dict | None:
        """Another record of the same file under a www./http(s) or listing-position variant of this url."""
        rid = self.by_alias.get(alias_key(url))
        return self.records.get(rid) if rid and rid != doc_id(url) else None

    def upsert(self, rec: dict) -> None:
        with self._lock:
            self.records[rec["id"]] = rec
            key = alias_key(rec["url"])
            cur = self.records.get(self.by_alias.get(key, ""))
            if cur is None or _alias_rank(rec, self.records) < _alias_rank(cur, self.records):
                self.by_alias[key] = rec["id"]
            if rec.get("status") == DONE and rec.get("sha256"):
                self.by_sha.setdefault(rec["sha256"], rec["id"])

    def pending(self) -> list[dict]:
        return [r for r in self.records.values()
                if r["status"] == PENDING or (r["status"] == FAILED and r.get("attempts", 0) < MAX_ATTEMPTS
                                              and r.get("retryable", True))]

    def save(self) -> None:
        with self._lock:
            groups: dict[str, list[dict]] = {}
            for r in self.records.values():
                groups.setdefault(r["commission"], []).append(r)
            for code, recs in groups.items():
                recs.sort(key=lambda r: (r.get("order_date") or "", r["url"]), reverse=True)
                tmp = self.index_dir / f"{code}.jsonl.tmp"
                tmp.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in recs))
                tmp.replace(self.index_dir / f"{code}.jsonl")

    # -- text --------------------------------------------------------------
    def text_path(self, rec: dict) -> Path:
        year = (rec.get("order_date") or "")[:4] or "undated"
        return self.text_dir / rec["commission"] / year / f"{rec['sha256'][:20]}.txt.gz"

    def write_text(self, rec: dict, text: str) -> str:
        p = self.text_path(rec)
        p.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(p, "wt", encoding="utf-8", compresslevel=9) as f:
            f.write(text)
        return str(p.relative_to(self.root))

    def read_text(self, rec: dict) -> str:
        if not rec.get("text_path"):
            return ""
        p = self.root / rec["text_path"]
        return gzip.open(p, "rt", encoding="utf-8").read() if p.exists() else ""

    # -- crawl state -------------------------------------------------------
    # One file per commission (data/state/crawl/<code>.json), so parallel shards and the India runner,
    # each crawling different commissions, never edit the same file. The old single crawl.json is read
    # once for migration.
    def state(self) -> dict:
        out: dict = {}
        legacy = self.state_dir / "crawl.json"
        if legacy.exists():
            out.update(json.loads(legacy.read_text()))
        d = self.state_dir / "crawl"
        if d.is_dir():
            for p in sorted(d.glob("*.json")):
                out[p.stem] = json.loads(p.read_text())
        return out

    def save_state(self, s: dict) -> None:
        d = self.state_dir / "crawl"
        d.mkdir(parents=True, exist_ok=True)
        for code, v in s.items():
            text = json.dumps(v, indent=1, sort_keys=True)
            p = d / f"{code}.json"
            if not p.exists() or p.read_text() != text:
                p.write_text(text)
        (self.state_dir / "crawl.json").unlink(missing_ok=True)

    # -- full-text index ----------------------------------------------------
    def build_sqlite(self, out: str | Path) -> int:
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.exists():
            out.unlink()
        db = sqlite3.connect(out)
        db.executescript("""
            CREATE TABLE docs(id TEXT PRIMARY KEY, commission TEXT, kind TEXT, order_date TEXT,
                petitions TEXT, petition_type TEXT, title TEXT, url TEXT, found_on TEXT, pdf_url TEXT,
                pages INT, ocr INT, source TEXT, context TEXT);
            CREATE VIRTUAL TABLE fts USING fts5(title, context, petitions, body,
                tokenize='porter unicode61');
            CREATE INDEX docs_date ON docs(order_date);
            CREATE INDEX docs_comm ON docs(commission, order_date);
        """)
        n = 0
        for r in self.records.values():
            if r["status"] != DONE:
                continue
            n += 1
            cur = db.execute("INSERT INTO docs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                r["id"], r["commission"], r.get("kind"), r.get("order_date"),
                "; ".join(r.get("petitions", [])), r.get("petition_type"), r.get("title"), r["url"],
                r.get("found_on"), r.get("pdf_url"), r.get("pages"), int(bool(r.get("ocr"))),
                r.get("source"), r.get("context")))
            db.execute("INSERT INTO fts(rowid, title, context, petitions, body) VALUES (?,?,?,?,?)",
                       (cur.lastrowid, r.get("title", ""), r.get("context", ""), " ".join(r.get("petitions", [])),
                        self.read_text(r)))
        db.commit()
        db.execute("INSERT INTO fts(fts) VALUES('optimize')")
        db.commit()
        # no VACUUM: the file is freshly written and VACUUM needs a second full copy of it on disk, which a
        # nearly-full runner disk doesn't have (20-Dec: "database or disk is full")
        db.close()
        return n


def search(db_path: str | Path, query: str, commission: str | None = None, kind: str | None = None,
           since: str | None = None, until: str | None = None, limit: int = 20) -> list[dict]:
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    where, args = ["fts MATCH ?"], [query]
    if commission:
        where.append("d.commission = ?")
        args.append(commission.lower())
    if kind:
        where.append("d.kind = ?")
        args.append(kind)
    if since:
        where.append("d.order_date >= ?")
        args.append(since)
    if until:
        where.append("d.order_date <= ?")
        args.append(until)
    args.append(limit)
    sql = f"""SELECT d.*, snippet(fts, 3, '[', ']', ' … ', 24) AS snip, bm25(fts) AS score
              FROM fts JOIN docs d ON d.rowid = fts.rowid
              WHERE {' AND '.join(where)} ORDER BY score LIMIT ?"""
    return [dict(r) for r in db.execute(sql, args)]
