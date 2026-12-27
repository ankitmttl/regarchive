"""Regulatory event store kept in the repo, plus its GitHub surfaces.

data/events/<commission>.jsonl   one record per event thread (a petition's hearings, a consultation, a cycle milestone)
                                 status: scheduled | rescheduled | past ; history keeps every date ever seen
config/watchlist.yaml            what deserves a GitHub issue (and so a push notification)
GitHub issues                    one pinned "Regulatory calendar" issue (next 30 days, rewritten each run)
                                 + one issue per watched upcoming event; reschedules become comments
calendar/                        UPCOMING.md, by-commission/<code>.md, regulatory.ics
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import subprocess
from dataclasses import asdict
from pathlib import Path

import yaml

from .regcal import Event

log = logging.getLogger(__name__)
ISSUE_HORIZON_DAYS = 45
MAX_NEW_ISSUES = 25
CLOSE_AFTER_DAYS = 2
CAL_ISSUE_TITLE = "📅 Regulatory calendar – next 30 days"


def eid(ident: str) -> str:
    return hashlib.sha1(ident.encode()).hexdigest()[:16]


# ------------------------------------------------------------------ store

class EventStore:
    def __init__(self, root: str | Path):
        self.dir = Path(root) / "events"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.recs: dict[str, dict] = {}
        for p in self.dir.glob("*.jsonl"):
            for line in p.read_text().splitlines():
                if line.strip():
                    r = json.loads(line)
                    self.recs[r["id"]] = r

    def merge(self, snapshot: list[Event], today: dt.date | None = None) -> dict:
        """Fold the events derivable right now into the store, tracking each thread's lifecycle."""
        today_s = (today or dt.date.today()).isoformat()
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        n = {"new": 0, "rescheduled": 0, "next_occurrence": 0, "unchanged": 0}
        for e in snapshot:
            i = eid(e.ident)
            r = self.recs.get(i)
            point = {"date": e.date, "time": e.time, "source": e.source, "seen": now}
            if r is None:
                self.recs[i] = {"id": i, "ident": e.ident, **{k: v for k, v in asdict(e).items() if k != "seen_at"},
                                "status": "scheduled", "first_seen": now, "last_seen": now, "history": [point]}
                n["new"] += 1
                continue
            r["last_seen"] = now
            same = (r["date"], r.get("time")) == (e.date, e.time)
            if not same:
                if r["date"] < today_s and e.date > r["date"]:
                    r["status"] = "scheduled"           # previous hearing happened; this is the next one
                    n["next_occurrence"] += 1
                elif e.date != r["date"] or e.time != r.get("time"):
                    r["status"] = "rescheduled"
                    n["rescheduled"] += 1
                r["history"].append(point)
                r["changed"] = now
            else:
                n["unchanged"] += 1
            for k in ("date", "time", "title", "detail", "source", "doc_id", "petition"):
                if getattr(e, k) is not None:
                    r[k] = getattr(e, k)
        for r in self.recs.values():
            if r["date"] < today_s:
                r["status"] = "past"
        return n

    def save(self) -> None:
        groups: dict[str, list[dict]] = {}
        for r in self.recs.values():
            groups.setdefault(r["commission"], []).append(r)
        for code, recs in groups.items():
            recs.sort(key=lambda r: (r["date"], r.get("time") or "", r["id"]))
            (self.dir / f"{code}.jsonl").write_text(
                "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in recs))

    def upcoming(self, days: int, today: dt.date | None = None) -> list[dict]:
        t = today or dt.date.today()
        lo, hi = t.isoformat(), (t + dt.timedelta(days=days)).isoformat()
        return sorted((r for r in self.recs.values() if lo <= r["date"] <= hi),
                      key=lambda r: (r["date"], r.get("time") or "", r["commission"]))


# ------------------------------------------------------------------ watchlist

class Watchlist:
    def __init__(self, path: str | Path):
        cfg = yaml.safe_load(Path(path).read_text()) if Path(path).exists() else {}
        self.keywords = [re.compile(k, re.I) for k in cfg.get("keywords", [])]
        self.parties = [re.compile(re.escape(p), re.I) for p in cfg.get("parties", [])]
        self.petition_types = {t.upper() for t in cfg.get("petition_types", [])}
        self.commissions = {c.lower() for c in cfg.get("commissions", [])}
        self.kinds = set(cfg.get("kinds", []))
        self.cycles = {c.lower() for c in cfg.get("cycles", [])}

    def why(self, r: dict) -> str | None:
        hay = f"{r.get('title', '')} {r.get('detail', '')}"
        if r["kind"] == "cycle":
            return "tariff cycle" if r["commission"] in self.cycles else None
        for p in self.parties:
            if p.search(hay):
                return f"party: {p.pattern.replace(chr(92), '')}"
        for k in self.keywords:
            m = k.search(hay)
            if m:
                return f"keyword: {m.group(0)}"
        pet = r.get("petition") or ""
        parts = pet.split("/")
        if len(parts) == 3 and parts[1] in self.petition_types:
            return f"petition type: {parts[1]}"
        if r["commission"] in self.commissions and (not self.kinds or r["kind"] in self.kinds):
            return f"commission: {r['commission'].upper()}"
        if r["kind"] in self.kinds and not self.commissions:
            return f"kind: {r['kind']}"
        return None


# ------------------------------------------------------------------ rendering

def _when(r: dict) -> str:
    d = dt.date.fromisoformat(r["date"])
    return f"{d:%a %d %b %Y}" + (f", {r['time']} IST" if r.get("time") else "")


def _row(r: dict) -> str:
    flag = " ⚠ rescheduled" if r["status"] == "rescheduled" else ""
    src = f"[source]({r['source']})" if r.get("source", "").startswith("http") else ""
    return (f"| {r['date']} | {r.get('time') or ''} | {r['commission'].upper()} | "
            f"{r['title'].replace('|', '/')[:120]}{flag} | {src} |")


def render_views(store: EventStore, out: str | Path, watch: Watchlist) -> None:
    out = Path(out)
    (out / "by-commission").mkdir(parents=True, exist_ok=True)
    up = store.upcoming(30)
    head = "| Date | Time | Body | What | Source |\n|---|---|---|---|---|"
    watched = [r for r in up if watch.why(r)]
    md = [f"# Upcoming regulatory dates (next 30 days)",
          f"_Updated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC · {len(up)} events, {len(watched)} on your watchlist_", "",
          "## On your watchlist", head, *map(_row, watched), "", "## Everything", head, *map(_row, up)]
    (out / "UPCOMING.md").write_text("\n".join(md) + "\n")
    by: dict[str, list[dict]] = {}
    for r in store.upcoming(365):
        by.setdefault(r["commission"], []).append(r)
    for code, rs in by.items():
        (out / "by-commission" / f"{code}.md").write_text(
            f"# {code.upper()} – upcoming\n\n{head}\n" + "\n".join(map(_row, rs)) + "\n")


def calendar_issue_body(store: EventStore, watch: Watchlist, today: dt.date | None = None) -> str:
    up = store.upcoming(30, today)
    watched = [r for r in up if watch.why(r)]
    lines = [f"_Rewritten automatically every run. Last update {dt.datetime.now(dt.timezone.utc):%d %b %Y %H:%M} UTC._", "",
             f"**{len(watched)} watched** of {len(up)} events in the next 30 days. "
             "Watched events also get their own issue (label `reg-watch`). Edit `config/watchlist.yaml` to change what's watched.", "",
             "### Watched", "| Date | Time | Body | What | Source |", "|---|---|---|---|---|", *map(_row, watched), "",
             "<details><summary>All upcoming events</summary>", "", "| Date | Time | Body | What | Source |",
             "|---|---|---|---|---|", *map(_row, up[:400]), "", "</details>"]
    body = "\n".join(lines)
    return body[:64000]  # GitHub's issue body limit is 65536 characters


# ------------------------------------------------------------------ GitHub issues

class GitHub:
    """Thin wrapper over the gh CLI; swapped for a fake in tests."""

    def __init__(self, repo: str):
        self.repo = repo

    def _gh(self, *args: str, input: str | None = None) -> str:
        r = subprocess.run(["gh", *args, "--repo", self.repo], capture_output=True, text=True, input=input, timeout=120)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip()[:300])
        return r.stdout

    def ensure_labels(self, labels: dict[str, str]) -> None:
        for name, color in labels.items():
            subprocess.run(["gh", "label", "create", name, "--color", color, "--force", "--repo", self.repo],
                           capture_output=True, timeout=60)

    def find_issue(self, title: str) -> int | None:
        out = self._gh("issue", "list", "--state", "open", "--search", f"in:title \"{title}\"", "--json", "number,title")
        for it in json.loads(out or "[]"):
            if it["title"] == title:
                return it["number"]
        return None

    def create(self, title: str, body: str, labels: list[str]) -> int:
        url = self._gh("issue", "create", "--title", title, "--body-file", "-", "--label", ",".join(labels), input=body)
        return int(url.strip().rsplit("/", 1)[-1])

    def edit(self, number: int, title: str | None = None, body: str | None = None) -> None:
        args = ["issue", "edit", str(number)]
        if title:
            args += ["--title", title]
        if body is not None:
            args += ["--body-file", "-"]
        self._gh(*args, input=body)

    def comment(self, number: int, body: str) -> None:
        self._gh("issue", "comment", str(number), "--body-file", "-", input=body)

    def close(self, number: int, comment: str) -> None:
        self._gh("issue", "close", str(number), "--comment", comment)

    def pin(self, number: int) -> None:
        try:
            self._gh("issue", "pin", str(number))
        except RuntimeError:
            pass


def _issue_title(r: dict) -> str:
    return f"[{r['commission'].upper()}] {dt.date.fromisoformat(r['date']):%d %b} – {r['title'][:110]}"


def _issue_body(r: dict, why: str) -> str:
    hist = "\n".join(f"- {h['date']}{' ' + h['time'] if h.get('time') else ''} (seen {h['seen'][:10]})"
                     for h in r.get("history", []))
    return (f"**When:** {_when(r)}\n**Body:** {r['commission'].upper()}\n**Type:** {r['kind'].replace('_', ' ')}\n"
            f"{'**Petition:** ' + r['petition'] + chr(10) if r.get('petition') else ''}"
            f"**Watched because:** {why}\n\n> {r.get('detail', '')[:1500]}\n\n"
            f"**Source:** {r.get('source', '')}\n\n<details><summary>Date history</summary>\n\n{hist}\n</details>\n\n"
            f"_Event `{r['id']}` · kept up to date automatically; closes itself after the date passes._")


def sync_issues(store: EventStore, watch: Watchlist, gh, today: dt.date | None = None) -> dict:
    t = today or dt.date.today()
    horizon = (t + dt.timedelta(days=ISSUE_HORIZON_DAYS)).isoformat()
    close_before = (t - dt.timedelta(days=CLOSE_AFTER_DAYS)).isoformat()
    n = {"created": 0, "updated": 0, "closed": 0, "skipped_cap": 0}
    gh.ensure_labels({"reg-watch": "1f6feb", "reg-calendar": "8957e5", "rescheduled": "d29922"})

    # 1. the living calendar issue
    body = calendar_issue_body(store, watch, t)
    num = gh.find_issue(CAL_ISSUE_TITLE)
    if num is None:
        num = gh.create(CAL_ISSUE_TITLE, body, ["reg-calendar"])
        gh.pin(num)
    else:
        gh.edit(num, body=body)

    # 2. one issue per watched upcoming event
    for r in sorted(store.recs.values(), key=lambda r: r["date"]):
        issue = r.get("issue")
        if issue and r.get("issue_open"):
            if r["date"] < close_before:
                gh.close(issue, f"Date passed ({_when(r)}). Closing automatically.")
                r["issue_open"] = False
                n["closed"] += 1
            elif r.get("issue_date") != [r["date"], r.get("time")]:
                old = r.get("issue_date") or ["?", None]
                gh.edit(issue, title=_issue_title(r), body=_issue_body(r, r.get("watch_reason", "")))
                gh.comment(issue, f"🔁 **Date changed:** {old[0]}{' ' + old[1] if old[1] else ''} → {_when(r)}\n\n"
                                  f"Source: {r.get('source', '')}")
                r["issue_date"] = [r["date"], r.get("time")]
                n["updated"] += 1
            continue
        if issue or not (t.isoformat() <= r["date"] <= horizon):
            continue
        why = watch.why(r)
        if not why:
            continue
        if n["created"] >= MAX_NEW_ISSUES:
            n["skipped_cap"] += 1
            continue
        labels = ["reg-watch", r["commission"]] + (["rescheduled"] if r["status"] == "rescheduled" else [])
        gh.ensure_labels({r["commission"]: "c5def5"})
        r["issue"] = gh.create(_issue_title(r), _issue_body(r, why), labels)
        r.update(issue_open=True, issue_date=[r["date"], r.get("time")], watch_reason=why)
        n["created"] += 1
    return n
