"""One run: crawl every commission, download and extract new documents, write the health report."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import extract as ex
from .config import Commission, Seed
from .crawl import CrawlReport, crawl, normalise, official_site_broken, official_site_down, page_key
from .fetch import Fetcher, FetchError
from .store import DONE, DUPLICATE, FAILED, NOT_DOC, OLD, PENDING, Archive, doc_id

log = logging.getLogger(__name__)
URL_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
DEEP_EVERY_DAYS = 7
SHALLOW_PAGES = 80
# A backlog-only run (every hourly slice on the Mac runner) crawls any site not crawled for this long.
# Sites are crawled oldest-first, so each one is crawled about once a day whenever the runner is online.
STALE_CRAWL_HOURS = 20
# A deep crawl cut short by the slice's time limit is retried; after this many tries it counts as done
# for the week, so one very large site can't take every slice.
DEEP_MAX_TRIES = 3


@dataclass
class Options:
    max_minutes: float = 330
    crawl_share: float = 0.35
    max_docs: int = 2000
    workers: int = 8
    ocr: bool = True
    ocr_max_pages: int = 40
    force_deep: bool = False
    no_crawl: bool = False
    catch_up: bool = True     # with no_crawl, still crawl sites whose last crawl is stale
    crawl_every_hours: float | None = None  # what "stale" means for catch_up (default STALE_CRAWL_HOURS)


@dataclass
class RunStats:
    started: str = ""
    crawl: dict[str, CrawlReport] = field(default_factory=dict)
    mode: dict[str, str] = field(default_factory=dict)
    new: Counter = field(default_factory=Counter)
    processed: Counter = field(default_factory=Counter)
    failed: Counter = field(default_factory=Counter)
    ocr: Counter = field(default_factory=Counter)
    errors: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    gazette: dict = field(default_factory=dict)


def _hint_years(*texts: str) -> list[int]:
    years = []
    for t in texts:
        years += [d.year for _, d in ex.find_dates(t or "")]
    return years


def _url_years(url: str) -> list[int]:
    this = dt.date.today().year
    return [int(y) for y in URL_YEAR.findall(unquote(urlsplit(url).path)) if 1995 <= int(y) <= this + 1]


def discovered_year(url: str, anchor: str, context: str) -> int | None:
    ys = _hint_years(context, anchor) or _url_years(url)
    return max(ys) if ys else None


# ------------------------------------------------------------------ self-tuning
# What the crawler learns is kept in data/state/crawl.json, per commission:
#   productive  listing pages that yielded documents  -> re-crawled first in every shallow run
#   seed_fails  consecutive failures per configured seed; at RETIRE_AFTER the seed is retired
#   render      "always" once a site has needed the headless browser
#   absent      year pages ({year} seeds) that answered 404/410 -> left out of shallow crawls, tried again when deep
LEARNED_MAX = 60
RETIRE_AFTER = 3


def tune_before_crawl(c: Commission, st: dict) -> None:
    if c.render == "auto" and st.get("render") == "always":
        c.render = "always"
    retired = set(st.get("retired", []))
    if retired:
        c.seeds = [s for s in c.seeds if s.url not in retired]


def learned_seeds(st: dict, configured: set[str]) -> list[str]:
    prod = st.get("productive", {})
    ranked = sorted(prod, key=lambda u: (prod[u].get("last", ""), prod[u].get("docs", 0)), reverse=True)
    return [u for u in ranked if u not in configured][:LEARNED_MAX]


def absent_year_seeds(st: dict, today: dt.date) -> set[str]:
    """Year pages known not to exist, to leave out of a shallow crawl (1-Jan: CERC spent 26 of its 80 shallow pages
    every slice on recent_orders2003-2015 / sch_2003-2018, all 404). This year's and last year's pages are always
    tried: they may appear any day. A deep crawl tries every year again and forgets those that now load."""
    recent = (str(today.year), str(today.year - 1))
    return {u for u in st.get("absent", {}) if not any(y in u for y in recent)}


def harvested_pages(st: dict) -> set[str]:
    return set(st.get("harvested", []))


def learn_after_crawl(c: Commission, rep: CrawlReport, st: dict, now: dt.datetime) -> None:
    today = now.strftime("%Y-%m-%d")
    case_prefix = c.case_pages.split("{")[0] if getattr(c, "case_pages", "") else None
    leaf = getattr(c, "leaf_pages", None)
    if leaf:
        # item pages that yielded their document are not fetched again (31-Dec: BERC daily orders)
        got = {page_key(cand.found_on) for cand in rep.candidates.values() if leaf.search(cand.found_on)}
        if got:
            st["harvested"] = sorted(harvested_pages(st) | got)
    if official_site_broken(rep):
        return  # site answering 404 everywhere (an outage or a rebuild): keep what was learned until it is back
    yields = Counter(cand.found_on for cand in rep.candidates.values() if cand.source == "official"
                     and not (case_prefix and cand.found_on.startswith(case_prefix))  # case pages: own rota
                     and not (leaf and leaf.search(cand.found_on)))  # item pages: harvested, not re-crawled
    prod = st.setdefault("productive", {})
    for page, n in yields.items():
        prod[page] = {"docs": n, "last": today}
    # forget pages that stopped producing for 30 days
    cutoff = (now - dt.timedelta(days=30)).strftime("%Y-%m-%d")
    for page in [p for p, v in prod.items() if v.get("last", "") < cutoff]:
        del prod[page]
    if rep.pages_ok == 0 or official_site_down(rep):
        return  # whole site down or geo-blocked: not the seeds' fault, learn nothing
    absent = st.setdefault("absent", {})
    for u in rep.optional_absent:
        absent.setdefault(u, today)
    for u in [u for u in absent if u in rep.visited]:
        del absent[u]
    if not absent:
        del st["absent"]
    # a learned page that is now gone (APTEL's dated cause lists, list-finals-court-i-08122026) is forgotten
    # at once instead of failing every crawl for 30 days
    for x in rep.seeds_failed:
        page, _, kind = x.partition(" (")
        if kind.rstrip(")") in ("http_404", "http_410") and page in prod:
            del prod[page]
    failed = {x.split(" (")[0] for x in rep.seeds_failed}
    fails = st.setdefault("seed_fails", {})
    for s in c.seeds:
        if s.source != "official":
            continue
        fails[s.url] = fails.get(s.url, 0) + 1 if s.url in failed else 0
        if fails[s.url] >= RETIRE_AFTER and s.url not in st.get("retired", []):
            st.setdefault("retired", []).append(s.url)
            log.warning("%s: retiring seed after %d failed runs: %s", c.code, RETIRE_AFTER, s.url)
    # only switch the whole site to the (slow) browser if most of it is JS-built
    if c.render == "auto" and rep.rendered >= max(2, 0.3 * rep.pages_ok):
        st["render"] = "always"


# ------------------------------------------------------------------ case pages (29-Dec: OERC)
CASE_REVISIT_DAYS = 30  # a case page without a final order yet is looked at again after this


def _case_key_re(tpl: str) -> re.Pattern:
    pat = re.escape(tpl).replace(re.escape("{n}"), r"(?P<n>\d+)").replace(re.escape("{year}"), r"(?P<y>\d{4})")
    return re.compile("^" + pat + "$")


def case_seeds(c: Commission, arc: Archive, st: dict, today: dt.date) -> list[Seed]:
    """Up to case_per_slice case pages not yet seen with a final order, newest year and highest number first.
    A year's range is 1..the highest case number the archive cites for it; years with no citation use the
    median of the known highs."""
    if not c.case_pages:
        return []
    from .completeness import _key, year_high
    cited: dict[tuple[str, int], set[int]] = {}
    series = Counter()
    for r in arc.records.values():
        if r.get("commission") != c.code:
            continue
        for p in r.get("petitions") or []:
            k = _key(p)
            if k:
                s, y, n = k
                series[s] += 1
                if n < 2000:
                    cited.setdefault((s, y), set()).add(n)
    if not series:
        return []
    main = series.most_common(1)[0][0]
    by_year = {y: year_high(sorted(ns)) for (s, y), ns in cited.items() if s == main}
    known = sorted(by_year.values())
    default = known[len(known) // 2]
    seen = st.get("cases", {})
    out = []
    for y in range(today.year, c.since_year - 1, -1):
        for n in range(by_year.get(y, default), 0, -1):
            v = seen.get(f"{n}/{y}")
            if v and (v.get("order") or (today - dt.date.fromisoformat(v["seen"])).days < CASE_REVISIT_DAYS):
                continue
            out.append(Seed(c.case_pages.format(n=n, year=y), 0, c.hosts, optional=True))
            if len(out) >= c.case_per_slice:
                return out
    return out


def note_case_visits(c: Commission, rep: CrawlReport, st: dict, today: dt.date) -> None:
    """Remember which case pages loaded and whether they linked a final order."""
    if not c.case_pages:
        return
    rx = _case_key_re(c.case_pages)
    final = {cand.found_on for cand in rep.candidates.values() if "FINAL" in (cand.context or "").upper()}
    cases = st.setdefault("cases", {})
    for url in rep.visited:
        if m := rx.match(url):
            k = f"{int(m['n'])}/{m['y']}"
            cases[k] = {"seen": today.isoformat(), "order": url in final or cases.get(k, {}).get("order", False)}


# ------------------------------------------------------------------ crawl phase

def crawl_all(commissions: list[Commission], arc: Archive, f: Fetcher, opt: Options, stats: RunStats,
              deadline: float) -> None:
    state = arc.state()
    now = dt.datetime.now(dt.timezone.utc)

    def one(c: Commission) -> tuple[Commission, CrawlReport, str]:
        st = state.get(c.code, {})
        # A site that was down last time gets a 10-second TCP check first, so a dead server costs seconds
        # per slice, not minutes, while still being retried on every slice until it comes back.
        if st.get("down_since") and not any(host_answers(h) for h in sorted(c.hosts)[:2]):
            others = [s for s in c.seeds if s.source != "official"]  # ERC Hub, utilities: still crawled
            rep = crawl(c, f, seeds=others, deadline=deadline) if others else CrawlReport()
            rep.errors["site_down"] += 1
            rep.seeds_failed = [f"{s.url} (site_down)" for s in c.seeds if s.source == "official"][:3]
            return c, rep, "skipped_down"
        tune_before_crawl(c, st)
        cases = case_seeds(c, arc, st, now.date())  # their own page allowance, after the listings
        last = st.get("last_deep")
        deep = opt.force_deep or not last or (now - dt.datetime.fromisoformat(last)).days >= DEEP_EVERY_DAYS
        if deep:
            forms = c.form_seeds  # every past year's listing, once a deep cycle (past years change little)
            rep = crawl(c, f, max_pages=c.max_pages + len(cases) + len(forms), seeds=c.seeds + forms + cases,
                        deadline=deadline, skip_pages=harvested_pages(st))
        else:
            # shallow: configured seeds plus every page that has produced documents before
            absent = absent_year_seeds(st, now.date())   # year pages that answered 404: tried again when deep
            seeds = [s for s in c.seeds if not (s.optional and normalise(s.url) in absent)]
            seeds += [Seed(u, 1, c.hosts) for u in learned_seeds(st, {s.url for s in c.seeds})]
            # last year's listings (or a date form's last two months) still gain late orders; older ones wait for deep
            forms = [s for s in c.form_seeds if s.recent]
            rep = crawl(c, f, max_pages=SHALLOW_PAGES + len(cases) + len(forms), max_depth=1,
                        seeds=seeds + forms + cases,
                        deadline=deadline, skip_pages=harvested_pages(st))
        return c, rep, "deep" if deep else "shallow"

    # least recently crawled first, and no new site is started once the crawl phase is out of time:
    # the sites left over are the stalest ones for the next slice
    todo = sorted((c for c in commissions if c.seeds), key=lambda c: state.get(c.code, {}).get("last_crawl") or "")
    with ThreadPoolExecutor(max_workers=opt.workers) as pool:
        futs, queue = set(), list(todo)
        while queue or futs:
            while queue and len(futs) < opt.workers and time.monotonic() < deadline:
                futs.add(pool.submit(one, queue.pop(0)))
            if not futs:
                log.warning("crawl phase out of time; %d sites wait for the next slice: %s",
                            len(queue), ", ".join(c.code for c in queue))
                break
            fut = next(as_completed(futs))
            futs.discard(fut)
            try:
                c, rep, mode = fut.result()
            except Exception:  # one site's bug must never cost the other sites' crawl results (27-Dec)
                log.exception("a site's crawl crashed; the others' results are kept")
                continue
            stats.crawl[c.code], stats.mode[c.code] = rep, mode
            requires = {sd.source: {"require": sd.require} | ({"require_head": True} if sd.require_head else {})
                        for sd in c.seeds if sd.require}
            for cand in rep.candidates.values():
                alias = arc.get_alias(cand.url)  # a failed variant doesn't hide a new one, unless the file
                # itself is the reason (too large under any url – 1-Jan: CSERC, 18 files failed 138 times)
                if (old := arc.get(cand.url) or (alias if alias and (alias["status"] != FAILED
                                                                    or _file_failed(alias)) else None)) is not None:
                    enrich_from_listing(old, cand, arc)
                    continue
                y = discovered_year(cand.url, cand.anchor, cand.context)
                status = OLD if (y is not None and y < c.since_year) else PENDING
                arc.upsert({
                    "id": doc_id(cand.url), "url": cand.url, "commission": c.code, "source": cand.source,
                    "found_on": cand.found_on, "anchor": cand.anchor, "context": cand.context,
                    "year_hint": y, "status": status, "attempts": 0,
                    "discovered": now.strftime("%Y-%m-%dT%H:%MZ"),
                } | requires.get(cand.source, {}))
                if status == PENDING:
                    stats.new[c.code] += 1
            cst = state.setdefault(c.code, {})
            if mode == "skipped_down" or (official_site_down(rep) and not rep.official_ok):
                # Not a crawl: keep last_crawl as it was so the next slice tries again, and remember since when.
                cst.setdefault("down_since", now.isoformat())
                cst["last_attempt"] = now.isoformat()
                continue
            cst.pop("down_since", None)
            learn_after_crawl(c, rep, cst, now)
            note_case_visits(c, rep, cst, now.date())
            if mode == "deep" and rep.pages_ok > 0:
                cst["deep_tries"] = cst.get("deep_tries", 0) + 1 if rep.stopped_early else 0
                if not rep.stopped_early or cst["deep_tries"] >= DEEP_MAX_TRIES:
                    cst["last_deep"] = now.isoformat()
                    cst.pop("deep_tries", None)
            cst["last_crawl"] = now.isoformat()
    arc.save_state(state)
    arc.save()


def enrich_from_listing(rec: dict, cand, arc: Archive) -> bool:
    """A document first archived without its listing row (fetched as a 'page', so no anchor or context)
    gets the row when a listing links to it, and its missing date/petitions are re-derived."""
    if rec.get("context") or not (cand.context or cand.anchor) or cand.found_on == cand.url:
        return False
    rec.update(found_on=cand.found_on, anchor=cand.anchor, context=cand.context)
    if rec.get("status") == DONE:
        listing = cand.context + " " + cand.anchor
        text = arc.read_text(rec)
        if not rec.get("order_date"):
            od = ex.doc_date(text, listing, latest=_date_cap(rec), year_hint=rec.get("year_hint"),
                             url=rec.get("url", ""))
            if od:
                rec["order_date"] = od.isoformat()
        if not rec.get("petitions"):
            pets = ex.petitions_for(text[:6000], cand.context, text=text)
            if pets:
                rec["petitions"] = pets
                rec["petition_type"] = ex.cerc_type(pets)
        if not rec.get("title") or rec.get("title") == rec.get("filename"):
            rec["title"] = ex.title_from(cand.anchor, cand.context, text)
    arc.upsert(rec)
    return True


def host_answers(host: str, timeout: float = 10) -> bool:
    """True if the host accepts a TCP connection on 443 or 80 (honours INDIA_PROXY by skipping the check)."""
    import os
    import socket
    if os.environ.get("INDIA_PROXY"):
        return True  # the proxy decides reachability; let the normal fetch try
    name = host.split(":")[0]
    for port in (443, 80):
        try:
            with socket.create_connection((name, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def stale_crawls(commissions: list[Commission], state: dict, now: dt.datetime,
                 hours: float | None = None) -> list[Commission]:
    """Commissions whose last crawl is missing or older than `hours` (default STALE_CRAWL_HOURS)."""
    out = []
    for c in commissions:
        last = state.get(c.code, {}).get("last_crawl")
        if not last or now - dt.datetime.fromisoformat(last) >= dt.timedelta(hours=hours or STALE_CRAWL_HOURS):
            out.append(c)
    return sorted(out, key=lambda c: state.get(c.code, {}).get("last_crawl") or "")


# ------------------------------------------------------------------ process phase

def process_one(rec: dict, arc: Archive, f: Fetcher, store, opt: Options, tls_fallback: bool) -> str:
    rec["attempts"] = rec.get("attempts", 0) + 1
    rec["last_try"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    try:
        resp = f.get(rec["url"], tls_fallback=tls_fallback)
    except FetchError as e:
        # not the document's fault: try again next slice (out_of_time: the slice ended mid-download)
        if e.kind in ("proxy_budget", "host_unreachable", "out_of_time", "robots_unavailable"):
            rec["attempts"] -= 1
            return f"fetch:{e.kind}"
        rec.update(status=FAILED, error=e.kind, retryable=e.kind not in ("http_404", "http_410", "robots", "too_large"))
        return f"fetch:{e.kind}"
    require = re.compile(rec["require"], re.I) if rec.get("require") else None
    result = ingest(rec, resp.body, resp.url, resp.content_type, arc, store, opt, insecure=resp.insecure,
                    require=require, require_head=bool(rec.get("require_head")))
    if result == "not_relevant":  # a utility's file that does not name the commission (a tender, a notice)
        # a file kept under an earlier filter loses what was derived from it (re-checked by requeue_require_changed)
        if rec.get("text_path"):
            (arc.root / rec["text_path"]).unlink(missing_ok=True)
        for k in _DERIVED:
            rec.pop(k, None)
        rec.update(status=NOT_DOC, error="does not name the commission")
        arc.upsert(rec)
    return result


REQUIRE_HEAD_CHARS = 4000  # "opening text": a cover page and the first lines of an order or petition
# A file kept only if its whole text names the commission (a gazette issue) is OCR'd this far, not opt.ocr_max_pages:
# 1-Jan, hosted slice 53016624854: Nagaland Gazette issues are scans of 40-120 pages; with OCR stopping at page 40,
# 27 of 28 issues were judged "does not name the commission" on their first 40 pages only.
REQUIRE_OCR_MAX_PAGES = 160


def ingest(rec: dict, body: bytes, final_url: str, content_type: str, arc: Archive, store, opt: Options,
           insecure: bool = False, require: re.Pattern | None = None, require_head: bool = False) -> str:
    """Identify, de-duplicate, extract and store one downloaded file. `require`: keep the record only if the
    text matches (a gazette issue carries many departments' notices; only the commission's are archived)."""
    resp_body, resp_url = body, final_url
    kind = ex.sniff_kind(resp_body[:1024], resp_url, content_type)
    if kind is None:
        # name the page we got (soft 404, login wall, bot check), so the next repair can tell them apart
        m = re.search(rb"<title[^>]*>(.*?)</title>", resp_body[:20000], re.I | re.S)
        title = re.sub(r"\s+", " ", m.group(1).decode("utf-8", "replace")).strip()[:80] if m else ""
        rec.update(status=NOT_DOC, error=f"got {content_type or 'unknown'}" + (f": {title}" if title else ""))
        return "not_a_document"
    sha = hashlib.sha256(resp_body).hexdigest()
    kept_copy = rec.get("pdf_url") if rec.get("sha256") == sha else None  # re-processing an unchanged file
    rec.update(sha256=sha, size=len(resp_body), file_kind=kind, final_url=resp_url,
               insecure_tls=insecure or None)
    rec.pop("error", None)
    if sha in arc.by_sha and arc.by_sha[sha] != rec["id"]:
        rec.update(status=DUPLICATE, duplicate_of=arc.by_sha[sha])
        return "duplicate"
    with tempfile.NamedTemporaryFile(suffix=f".{kind}") as tmp:
        tmp.write(resp_body)
        tmp.flush()
        path = Path(tmp.name)
        try:
            ocr_max = opt.ocr_max_pages
            if require is not None and not require_head:
                ocr_max = max(ocr_max, REQUIRE_OCR_MAX_PAGES)
            t = ex.extract_text(path, kind, ocr=opt.ocr, ocr_max_pages=ocr_max)
        except ex.OutOfTime:  # slice ended mid-OCR: try again next slice, without spending an attempt
            rec.update(status=PENDING, attempts=rec["attempts"] - 1)
            return "deferred"
        if require is not None and not require.search(t.text[:REQUIRE_HEAD_CHARS] if require_head else t.text):
            return "not_relevant"
        head = t.text[:6000]
        od = ex.doc_date(t.text, rec.get("context", "") + " " + rec.get("anchor", ""), year_hint=rec.get("year_hint"),
                         url=rec["url"])
        pets = ex.petitions_for(head, rec.get("context", ""), text=t.text)
        od = ex.petition_floor(od, pets, rec["url"])
        rec.update(
            pages=t.pages, ocr=t.ocr or None, ocr_pages=t.ocr_pages or None, notes=t.notes or None,
            text_chars=len(t.text), order_date=od.isoformat() if od else None,
            petitions=pets, petition_type=ex.cerc_type(pets), parsed_v=ex.PARSER_VERSION,
            kind=ex.doc_kind(rec["url"], rec.get("anchor", ""), rec.get("context", ""), head),
            title=ex.title_from(rec.get("anchor", ""), rec.get("context", ""), t.text),
            filename=file_name(rec["url"]),
        )
        rec["text_path"] = arc.write_text(rec, t.text) if t.text.strip() else None
        rec["pdf_url"] = kept_copy or store.put(rec, path)
        # no copy stored this run (upload allowance used up): the text is archived; the copy is owed
        rec["copy_pending"] = True if (rec["pdf_url"] is None and getattr(store, "budget", None)) else None
    rec["status"] = DONE
    rec = {k: v for k, v in rec.items() if v is not None}
    arc.upsert(rec)
    return "ocr" if t.ocr else "ok"


def file_name(url: str) -> str:
    """The file's name from its URL; APTEL's gen_pdf.php?filepath=<base64 path> carries it in the query."""
    import base64
    parts = urlsplit(url)
    m = re.search(r"(?:^|&)filepath=([A-Za-z0-9+/=_-]+)", parts.query)
    if m:
        try:
            return base64.b64decode(m.group(1) + "=" * (-len(m.group(1)) % 4)).decode().rsplit("/", 1)[-1]
        except ValueError:
            pass
    return unquote(parts.path.rsplit("/", 1)[-1])


# What to download first when a queue is longer than a slice (28-Dec: TGERC had 5,181 queued, ~4,600 of them
# stakeholders' objection letters from public-consultation pages, while 484 commission orders waited behind them).
_RANK = [
    (0, re.compile(r"order|judg|regulat|ruling|decision|notification|gazette", re.I)),
    (1, re.compile(r"petition|\brop\b|record.of.proceed|daily|hearing|cause.?list|draft|consult|discussion", re.I)),
    (3, re.compile(r"objection|suggestion|comment|stakeholder|response|reply|rejoinder|annex", re.I)),
]
# "tariff" is a decision only when nothing says it is a utility's filing (31-Dec, India slice 52979755754:
# TGERC's queue led with SCCL's "Annual tariff petition scan volume-1/2" (6–22 MB each, from
# /Filings/ARR Filings/), ranked as decisions; the slow host spent the whole slice on 4 of them while
# 1,180 commission and daily orders waited. A "tariff order" still matches "order" above.
_TARIFF = re.compile(r"tariff|tarrif", re.I)
_FILING = re.compile(r"petition|filing|proposal|true.?up|\barr\b|scan.?vol", re.I)


def value_rank(rec: dict) -> int:
    """0 = the commission's decisions, 1 = proceedings, 2 = other, 3 = submissions from the public."""
    where = " ".join((rec.get("found_on") or "", rec.get("context") or "", rec.get("anchor") or ""))
    rank = 2
    if _TARIFF.search(where):
        rank = 1 if _FILING.search(where) else 0
    for r, pat in _RANK:
        if pat.search(where):
            rank = min(rank, r) if r < 3 else (3 if rank == 2 else rank)
    # a page of objections makes everything on it a submission, whatever its anchor says
    if _RANK[2][1].search(rec.get("found_on") or ""):
        rank = 3
    return rank


def process_all(commissions: list[Commission], arc: Archive, f: Fetcher, store, opt: Options,
                stats: RunStats, deadline: float) -> None:
    by_code = {c.code: c for c in commissions}
    todo = [r for r in arc.pending() if r["commission"] in by_code]
    # decisions before proceedings before the public's submissions; within each, newest first
    todo.sort(key=lambda r: (-value_rank(r), r.get("year_hint") or 0, r.get("discovered", "")), reverse=True)
    # one queue per host so the per-host delay doesn't serialise everything; every host gets a fair
    # share of the run's budget so one big site (CERC) can't starve the rest
    by_host: dict[str, list[dict]] = defaultdict(list)
    for r in todo:
        by_host[urlsplit(r["url"]).netloc].append(r)
    share = max(25, opt.max_docs // max(len(by_host), 1))
    by_host = {h: rs[:share] for h, rs in by_host.items()}
    todo = [r for rs in by_host.values() for r in rs]
    log.info("processing %d documents across %d hosts", len(todo), len(by_host))
    done_since_save = 0

    def drain(host: str, recs: list[dict]) -> list[tuple[dict, str]]:
        out = []
        for r in recs:
            if time.monotonic() > deadline:
                break
            c = by_code[r["commission"]]
            if f.proxy_exhausted(r["url"]):
                break  # leave the rest pending for next month rather than burning their attempts
            try:
                res = process_one(r, arc, f, store, opt, c.tls_fallback)
            except Exception as e:  # never let one bad file kill the run
                log.exception("unexpected error on %s", r["url"])
                r.update(status=FAILED, error=f"crash: {type(e).__name__}: {str(e)[:150]}")
                res = "crash"
            if r["status"] != DONE:
                arc.upsert(r)
            out.append((r, res))
        return out

    with ThreadPoolExecutor(max_workers=max(opt.workers, min(len(by_host), 32))) as pool:
        futs = [pool.submit(drain, h, rs) for h, rs in by_host.items()]
        for fut in as_completed(futs):
            for r, res in fut.result():
                code = r["commission"]
                if r["status"] == DONE:
                    stats.processed[code] += 1
                    if res == "ocr":
                        stats.ocr[code] += 1
                elif r["status"] in (FAILED,):
                    stats.failed[code] += 1
                    stats.errors[code][res] += 1
                done_since_save += 1
            if done_since_save >= 100:
                arc.save()
                done_since_save = 0
    # upload allowance left over (the queue for this slice ran out early): pay off owed original copies
    backfilled = set(backfill_copies(arc, f, store, deadline, set(by_code)))
    store.flush()
    failed_assets = {Path(p).name for p in getattr(store, "failed", [])}
    if failed_assets:
        for r in arc.records.values():
            if r.get("status") == DONE and r.get("sha256") and f"{r['sha256'][:20]}.{r.get('file_kind')}" in failed_assets:
                r.pop("pdf_url", None)
                if r["id"] in backfilled:  # the text is fine; only the copy is still owed
                    r["copy_pending"] = True
                else:
                    r.update(status=PENDING, note="original file upload failed; will retry")
    arc.save()


# ------------------------------------------------------------------ repairs to stored records

def _date_cap(rec: dict) -> dt.date:
    """An order can't be dated much later than the day we found it."""
    try:
        seen = dt.date.fromisoformat(rec.get("discovered", "")[:10])
    except ValueError:
        seen = dt.date.today()
    return min(seen, dt.date.today()) + dt.timedelta(days=7)


def reparse_stale(arc: Archive) -> int:
    """Re-derive a missing order date or petition list from the archived text when the parser has improved
    since the record was made (parsed_v < PARSER_VERSION). Values already found are kept. Returns how many
    records gained something. Since v9 an order date is also corrected when the head labels another date as
    the order's own ("Date of Order: …"); since v10 also when it
    is before the head's labelled hearing date ("Date of Hearing : …"); since v12 a month's hearing schedule is
    dated by its first hearing in that month; since v15 an undated record is dated by an own-date label further in or
    its file name's date (within a year of the listing's year); since v16 a list or range of case numbers in the
    head is read; since v17 SSERC's "P-02/Adj/2023", "P-01/MYT/PDS/2023" case numbers are read; since v19 a daily order's
    caption date ("Case No. 62/2023" / "25.07.2023") corrects an order date taken from a cited order."""
    gained = 0
    for rec in list(arc.records.values()):
        if rec.get("status") != DONE or rec.get("parsed_v", 1) >= ex.PARSER_VERSION:
            continue
        old_v = rec.get("parsed_v", 1)
        rec["parsed_v"] = ex.PARSER_VERSION
        relabel = rec.get("kind") == "judgment"  # APTEL notices were labelled judgments before v3
        text = None
        meta = " ".join(str(rec.get(k) or "") for k in ("url", "title", "anchor", "context")).lower()
        if rec.get("order_date") and old_v < 19:
            # v19: a daily order's caption date ("Case No. 62/2023\n 25.07.2023") beats a cited "order dated …"
            text = arc.read_text(rec)
            capd = ex.caption_date(text[:1500], latest=_date_cap(rec))
            if capd and capd.isoformat() != rec["order_date"]:
                rec["order_date"] = capd.isoformat()
                gained += 1
                arc.upsert({k: v for k, v in rec.items() if v is not None})
        if rec.get("order_date") and old_v < 12 and ("schedule" in meta or "cause" in meta):
            # v12: a month's hearing schedule is dated by its first hearing date in that month, not by a PPA or
            # letter its table cites (only records whose link or title names a schedule/cause list are re-read)
            text = arc.read_text(rec)
            sched = ex.schedule_date(text, latest=_date_cap(rec))
            if sched:
                if sched.isoformat() != rec["order_date"]:
                    rec["order_date"] = sched.isoformat()
                    gained += 1
                arc.upsert({k: v for k, v in rec.items() if v is not None})
                continue
        if rec.get("order_date") and old_v < 14 and not (text is None and ("schedule" in meta or "cause" in meta)
                                                          and ex.schedule_date(arc.read_text(rec))):
            # v9: the head's own "Date of Order: …" label beats a hearing date or cited order picked up before
            # (v10: also "10th of January, 2020"); v10: a document is never dated before its labelled hearing date
            # (v11: the label after "/" in bilingual heads, "4 .11.2026", "23rd August , 2026", and a hearing label
            # up to HEARING_SPAN characters in)
            # (v13: a form feed counts as a line start, the hearing label up to 40k characters in, a letter-spaced
            # own date, and a document of a petition is never dated before the petition's year when its file name
            # carries a date from then on)
            # (v14: "Date of Daily/Interim/Final Order", "Date of Motion Hearing", "11th June’ 2025", and MPERC's
            # underscored file-name dates "…_DO_30_07_2025.pdf")
            text = arc.read_text(rec)
            own = ex.own_date(text[:6000], latest=_date_cap(rec))
            fix = own
            if not own:
                heard = ex.hearing_date(text[:ex.HEARING_SPAN], latest=_date_cap(rec))
                if heard and heard.isoformat() > rec["order_date"]:
                    fix = heard
            floored = ex.petition_floor(fix or dt.date.fromisoformat(rec["order_date"]), rec.get("petitions") or [],
                                        rec.get("url", ""), latest=_date_cap(rec))
            if floored and floored.isoformat() != rec["order_date"]:
                fix = floored
            if fix and fix.isoformat() != rec["order_date"]:
                rec["order_date"] = fix.isoformat()
                gained += 1
                if rec.get("petitions") and not relabel:
                    arc.upsert({k: v for k, v in rec.items() if v is not None})
                    continue
        if rec.get("petitions") and old_v < 16:
            # v16: a list or range of case numbers in the head ("Petition Nos. 4 and 5 of 2025", "Case Nos. 124,
            # 128, 132 & 136 of 2025", "Misc. Application Nos. 30 to 39 of 2026") is read, in the text's order
            if text is None:
                text = arc.read_text(rec)
            if ex.has_case_list(text[:6000]):
                pets = ex.petitions_for(text[:6000], rec.get("context", ""), text=text)
                if pets and pets != rec["petitions"]:
                    rec.update(petitions=pets, petition_type=ex.cerc_type(pets))
                    gained += 1
                    arc.upsert({k: v for k, v in rec.items() if v is not None})
                    if rec.get("order_date") and not relabel:
                        continue
        if rec.get("petitions") and old_v < 18:
            # v18: a grievance forum's "C.C. Case No. 325 of 2022" cited in an order is not the commission's case
            if text is None:
                text = arc.read_text(rec)
            if ex.has_forum_case(text[:6000]):
                pets = ex.petitions_for(text[:6000], rec.get("context", ""), text=text)
                if pets != rec["petitions"]:
                    rec.update(petitions=pets, petition_type=ex.cerc_type(pets))
                    gained += 1
                    arc.upsert({k: v for k, v in rec.items() if v is not None})
                    if rec.get("order_date") and pets and not relabel:
                        continue
        if rec.get("order_date") and rec.get("petitions") and not relabel:
            if text is not None:
                arc.upsert({k: v for k, v in rec.items() if v is not None})
            continue
        if text is None:
            text = arc.read_text(rec)
        head = text[:6000]
        if relabel:
            rec["kind"] = ex.doc_kind(rec.get("url", ""), rec.get("anchor", ""), rec.get("context", ""), head)
        ctx = rec.get("context", "") + " " + rec.get("anchor", "")
        before = (rec.get("order_date"), bool(rec.get("petitions")))
        if not rec.get("order_date"):
            cap = _date_cap(rec)
            od = ex.doc_date(text, ctx, latest=cap, year_hint=rec.get("year_hint"), url=rec.get("url", ""))
            if od:
                rec["order_date"] = od.isoformat()
        if not rec.get("petitions"):
            pets = ex.petitions_for(head, rec.get("context", ""), text=text)
            if pets:
                rec.update(petitions=pets, petition_type=ex.cerc_type(pets))
        if (rec.get("order_date"), bool(rec.get("petitions"))) != before:
            gained += 1
        arc.upsert({k: v for k, v in rec.items() if v is not None})
    if gained:
        log.info("re-parsed archived text: %d documents gained (or corrected) an order date or petition number", gained)
    return gained


def requeue_unextracted_zips(arc: Archive) -> int:
    """ZIPs and old Word (.doc) files archived before their text extraction existed have no text: download and
    process them once more."""
    n = 0
    for rec in list(arc.records.values()):
        notes = rec.get("notes") or []
        if rec.get("status") == DONE and ("no text extractor for zip" in notes or "no text extractor for doc" in notes):
            rec.update(status=PENDING, attempts=0)
            rec.pop("notes", None)
            arc.upsert(rec)
            n += 1
    if n:
        log.info("re-queued %d ZIP/.doc files for text extraction", n)
    return n


def backfill_copies(arc: Archive, f: Fetcher, store, deadline: float, codes: set[str] | None = None) -> list[str]:
    """Upload owed original copies (copy_pending) with whatever upload allowance this slice has left.
    Newest first; a file that no longer fits the allowance is skipped for a smaller one. A file that changed
    since its text was archived goes back in the queue to be processed in full. Returns the ids stored."""
    budget = getattr(store, "budget", None)
    if budget is None:
        return []
    owed = [r for r in arc.records.values() if r.get("status") == DONE and r.get("copy_pending")
            and (codes is None or r["commission"] in codes)]
    owed.sort(key=lambda r: (r.get("order_date") or "", r.get("discovered", "")), reverse=True)
    # a file that failed to download before goes behind the rest, so one slow file can't eat every slice
    owed.sort(key=lambda r: r.get("copy_fails", 0))
    stored: list[str] = []
    for rec in owed:
        if time.monotonic() > deadline or budget - store.spent < 64 * 1024:
            break
        if rec.get("size") and store.spent + rec["size"] > budget:
            continue
        try:
            resp = f.get(rec["url"])
        except FetchError as e:
            log.info("copy backfill: %s: %s", rec["url"], e.kind)
            if e.kind == "out_of_time":
                break
            if e.kind in ("robots", "robots_unavailable"):
                # the site's robots.txt disallows (or holds) us now: nothing was fetched, so nothing is counted
                # or rewritten (NERC's 44 owed copies rewrote the index every slice); retried once it allows
                continue
            rec["copy_fails"] = rec.get("copy_fails", 0) + 1
            arc.upsert(rec)
            continue
        if hashlib.sha256(resp.body).hexdigest() != rec.get("sha256"):
            rec.update(status=PENDING, attempts=0, note="file changed since its text was archived")
            rec.pop("copy_pending", None)
            arc.upsert(rec)
            continue
        with tempfile.NamedTemporaryFile(suffix=f".{rec.get('file_kind') or 'bin'}") as tmp:
            tmp.write(resp.body)
            tmp.flush()
            url = store.put(rec, Path(tmp.name))
        if url:
            rec["pdf_url"] = url
            rec.pop("copy_pending", None)
            rec.pop("copy_fails", None)
            arc.upsert(rec)
            stored.append(rec["id"])
    if stored:
        log.info("copy backfill: %d original files queued for upload", len(stored))
    return stored


def requeue_backslash_urls(arc: Archive) -> int:
    """Records found before "\\" in a link's path was read as "/" (29-Dec: OERC's case-status orders timed out,
    MSERC's true-up orders gave 404) go back in the queue under the corrected address; the old record is kept
    as a duplicate so its id is not re-created. Returns how many were re-queued."""
    from .crawl import normalise
    n = 0
    for rec in list(arc.records.values()):
        url = rec.get("url") or ""
        if "\\" not in url.partition("?")[0] or rec.get("status") not in (FAILED, PENDING):
            continue
        good = normalise(url)
        if doc_id(good) not in arc.records:
            new = {k: v for k, v in rec.items() if k not in ("error", "retryable", "last_try", "final_url")}
            new.update(id=doc_id(good), url=good, status=PENDING, attempts=0)
            arc.upsert(new)
            n += 1
        rec.update(status=DUPLICATE, note=f"backslash link, re-queued as {good}")
        arc.upsert(rec)
    if n:
        log.info("re-queued %d documents linked with backslashes", n)
    return n


def requeue_ocr_timeouts(arc: Archive) -> int:
    """Files failed as a crash because one page ran tesseract past its timeout (1-Jan: 3 SSERC scans, given
    up after 4 attempts) go back in the queue: such a page is now left blank and the rest is read.
    Returns how many were re-queued."""
    n = 0
    for rec in list(arc.records.values()):
        err = rec.get("error") or ""
        if rec.get("status") != FAILED or not err.startswith("crash: TimeoutExpired") or "tesseract" not in err:
            continue
        rec.update(status=PENDING, attempts=0)
        for k in ("error", "retryable", "last_try"):
            rec.pop(k, None)
        arc.upsert(rec)
        n += 1
    if n:
        log.info("re-queued %d documents failed by an OCR page timeout", n)
    return n


def requeue_robots_lifted(arc: Archive, f: Fetcher) -> int:
    """Files failed as `robots` go back in the queue when their host's robots.txt now allows them (31-Dec:
    the 12:55 policy read aptel.gov.in's 403 robots.txt as disallow-all and failed 2,000 queued orders; also
    a site that lifts a Disallow). One robots.txt read per host; held hosts stay as they are. Returns how many."""
    n = 0
    for rec in list(arc.records.values()):
        if rec.get("status") != FAILED or rec.get("error") != "robots":
            continue
        try:
            verdict = f.robots_verdict(rec["url"])
        except Exception:   # noqa: BLE001 – a robots.txt read must never stop the slice
            continue
        if verdict == "allow":
            for k in ("error", "retryable", "last_try"):
                rec.pop(k, None)
            rec.update(status=PENDING, attempts=0)
            arc.upsert(rec)
            n += 1
    if n:
        log.info("re-queued %d files whose robots.txt now allows them", n)
    return n


def _file_failed(rec: dict) -> bool:
    """Failed for a reason that belongs to the file, not to the url it was fetched under."""
    return rec.get("status") == FAILED and rec.get("error") == "too_large"


def dedupe_alias_pending(arc: Archive) -> int:
    """Queued files that are another record's file under a www./http(s) variant become duplicates (30-Dec:
    TNERC's queue held each file twice, via tnerc.tn.gov.in and www.tnerc.tn.gov.in; 1-Jan: CSERC's download
    route with shifting listing positions). An archived copy wins, then a duplicate of one; otherwise the https, then www., then earliest-found variant stays queued. Returns how many were dropped."""
    from .store import _alias_rank, alias_key
    groups = defaultdict(list)
    for r in arc.records.values():
        if r.get("status") in (DONE, PENDING, DUPLICATE) or _file_failed(r):
            groups[(r.get("commission"), alias_key(r["url"]))].append(r)
    n = 0
    for recs in groups.values():
        if len(recs) < 2 or not any(r["status"] == PENDING for r in recs):
            continue
        # a variant of a file that failed too large is too large too: don't download it to the cap again
        # (1-Jan: CSERC spent its shard streaming 11 such variants of 100 MB+ files, processing none)
        big = next((r for r in recs if _file_failed(r)), None)
        if big is not None and not any(r["status"] == DONE for r in recs):
            for r in recs:
                if r["status"] == PENDING:
                    r.update(status=FAILED, error="too_large", retryable=False, note=f"same file as {big['url']}")
                    arc.upsert(r)
                    n += 1
            continue
        recs = [r for r in recs if not _file_failed(r)]
        # a duplicate's file is held too (under its duplicate_of), so it beats a queued variant (1-Jan: CSERC)
        recs = [r for r in recs if r["status"] != DUPLICATE or _alias_rank(r, arc.records) == 1]
        if len(recs) < 2:
            continue
        recs.sort(key=lambda r: (_alias_rank(r, arc.records), not r["url"].startswith("https://"),
                                 "://www." not in r["url"], r.get("discovered") or ""))
        keep = recs[0]
        held = {0: keep["id"], 1: keep.get("duplicate_of")}.get(_alias_rank(keep, arc.records))
        for r in recs[1:]:
            if r["status"] == PENDING:
                r.update(status=DUPLICATE, note=f"same file as {keep['url']}")
                if held:
                    r["duplicate_of"] = held
                arc.upsert(r)
                n += 1
    if n:
        log.info("dropped %d queued files that another record already holds under a www./https variant", n)
    return n


_DERIVED = ("pages", "ocr", "ocr_pages", "notes", "text_chars", "order_date", "petitions", "petition_type",
            "parsed_v", "kind", "title", "filename", "text_path", "pdf_url", "copy_pending")


def requeue_require_changed(arc: Archive, commissions: list[Commission]) -> int:
    """A source's `require` filter is copied into each record when it is found. When the configured filter
    changes, its records take the new one, and those it decided (kept, or "does not name the commission") are
    checked again (1-Jan: the Nagaland Gazette filter kept an issue for a mere mention of NERC and judged the
    rest on 40 OCR'd pages). Returns how many were re-queued."""
    want = {(c.code, sd.source): (sd.require, bool(sd.require_head)) for c in commissions for sd in c.seeds
            if sd.require}
    n = 0
    for rec in list(arc.records.values()):
        cur = want.get((rec.get("commission"), rec.get("source")))
        if cur is None or (rec.get("require"), bool(rec.get("require_head"))) == cur:
            continue
        rec["require"] = cur[0]
        rec.pop("require_head", None)
        if cur[1]:
            rec["require_head"] = True
        decided = rec.get("status") == DONE or (rec.get("status") == NOT_DOC
                                                and rec.get("error") == "does not name the commission")
        if decided:
            rec.update(status=PENDING, attempts=0)
            rec.pop("error", None)
            n += 1
        arc.upsert(rec)
    if n:
        log.info("re-queued %d files to check against their source's changed filter", n)
    return n


def requeue_in_scope(arc: Archive, commissions: list[Commission]) -> int:
    """Documents skipped as older than since_year go back in the queue once since_year is lowered (2023 -> 2003
    on 27-Dec, to cover everything since the Electricity Act, 2003). The queue is newest first, so recent
    documents still come before the backfill. Returns how many were re-queued."""
    since = {c.code: c.since_year for c in commissions}
    n = 0
    for rec in list(arc.records.values()):
        y, floor = rec.get("year_hint"), since.get(rec.get("commission"))
        if rec.get("status") == OLD and floor is not None and (y is None or y >= floor):
            rec.update(status=PENDING, attempts=0)
            arc.upsert(rec)
            n += 1
    if n:
        log.info("re-queued %d documents now inside since_year", n)
    return n


def recheck_erchub_html(arc: Archive) -> int:
    """ERC Hub links that returned an HTML page from GitHub's US runners (692 between 17 and 18 Dec, while
    others from the same listings downloaded fine) are tried once more from the Mac in India, now recording
    the page title. Returns how many were re-queued."""
    n = 0
    for rec in list(arc.records.values()):
        if (rec.get("status") == NOT_DOC and rec.get("source") == "erchub" and not rec.get("rechecked")
                and (rec.get("error") or "").startswith("got text/html")):
            rec.update(status=PENDING, attempts=0, rechecked=True)
            rec.pop("error", None)
            arc.upsert(rec)
            n += 1
    if n:
        log.info("re-queued %d ERC Hub links that had returned an HTML page", n)
    return n


def redate_future(arc: Archive) -> int:
    """Re-derive order dates that lie in the future (e.g. a comment deadline picked up before the
    future-date guard existed), from the archived text, else the listing context. Returns how many changed."""
    changed = 0
    for rec in list(arc.records.values()):
        od = rec.get("order_date")
        if rec.get("status") != DONE or not od:
            continue
        cap = _date_cap(rec)
        if od <= cap.isoformat():
            continue
        new = (ex.head_date(arc.read_text(rec), latest=cap)
               or ex.order_date(rec.get("context", "") + " " + rec.get("anchor", ""), latest=cap))
        if new:
            rec["order_date"] = new.isoformat()
        else:
            rec.pop("order_date", None)
        arc.upsert(rec)
        changed += 1
    if changed:
        log.info("re-dated %d documents whose order date was in the future", changed)
    return changed


# ------------------------------------------------------------------ report

SERIAL = re.compile(r"^(\d{1,4})\s*\|")


def quality(recs: list[dict]) -> dict:
    """How well documents were parsed: share with an order date, petition numbers, real text."""
    done = [r for r in recs if r["status"] == DONE]
    if not done:
        return {}
    pct = lambda n: round(100 * n / len(done))
    return {"with_date": pct(sum(bool(r.get("order_date")) for r in done)),
            "with_petition": pct(sum(bool(r.get("petitions")) for r in done)),
            "with_text": pct(sum(r.get("text_chars", 0) > 500 for r in done))}


def freshness(recs: list[dict], days: int = 14) -> float | None:
    """Median days from order date to archiving, for documents discovered recently."""
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    lags = sorted((dt.date.fromisoformat(r["discovered"][:10]) - dt.date.fromisoformat(r["order_date"])).days
                  for r in recs if r["status"] == DONE and r.get("order_date") and r.get("discovered", "") >= since)
    lags = [x for x in lags if 0 <= x < 365]
    return lags[len(lags) // 2] if lags else None


def listing_gaps(rep: CrawlReport | None) -> list[dict]:
    """Numbered listings (Sl.No. 639, 638, ...) say how many documents a page should have."""
    if not rep:
        return []
    by_page: dict[str, list[int]] = defaultdict(list)
    links = Counter(cand.found_on for cand in rep.candidates.values())
    for cand in rep.candidates.values():
        m = SERIAL.match(cand.context or "")
        if m:
            by_page[cand.found_on].append(int(m.group(1)))
    gaps = []
    # Pages audited row by row while crawling: exact counts, independent of which page first linked a PDF
    # or of two rows sharing one PDF (both made the serial-range count overstate gaps: JSERC 2881 vs 1306).
    audited = getattr(rep, "page_rows", {}) or {}
    for page, a in audited.items():
        # rows with nothing clickable (case-status tables) or with links to other pages are not gaps
        if a["rows"] >= 10 and a.get("missed", a["rows"] - a["with_doc"]) >= max(1, 0.05 * a["rows"]):
            gaps.append({"page": page, "expected": a["rows"], "found": a["with_doc"], "missed": a.get("missed"),
                         "rows_without_link": a.get("rowless", [])[:3]})
    for page, serials in by_page.items():
        if page in audited:
            continue
        # Only a page whose rows mostly start with a serial is a numbered listing. On CERC's ROP pages
        # 13 of 1914 rows start with a petition number ("170 | ..."), which looked like a 1671-row gap.
        if len(serials) < 0.5 * links[page]:
            continue
        expected = max(serials) - min(serials) + 1
        found = len(set(serials))
        if expected >= 10 and found < 0.95 * expected:
            gaps.append({"page": page, "expected": expected, "found": found})
    return gaps

def health(commissions: list[Commission], arc: Archive, f: Fetcher, stats: RunStats) -> tuple[str, dict]:
    status_by: dict[str, Counter] = defaultdict(Counter)
    latest: dict[str, str] = {}
    queue = Counter(r["commission"] for r in arc.pending())
    for r in arc.records.values():
        status_by[r["commission"]][r["status"]] += 1
        if r["status"] == DONE and r.get("order_date") and r["order_date"] <= _date_cap(r).isoformat():
            latest[r["commission"]] = max(latest.get(r["commission"], ""), r["order_date"])
    rows, data = [], {}
    recs_by: dict[str, list[dict]] = defaultdict(list)
    for r in arc.records.values():
        recs_by[r["commission"]].append(r)
    for c in commissions:
        rep = stats.crawl.get(c.code)
        st = status_by[c.code]
        flags = []
        if not c.seeds:
            flags.append("no official seed (ERC Hub only)")
        if c.proxy and getattr(f, "proxy", None) and f.proxy_budget is not None and f.proxy_used >= f.proxy_budget:
            flags.append("India proxy monthly cap reached – raise INDIA_PROXY_MONTHLY_MB or wait for next month")
        if rep:
            if official_site_down(rep):
                kinds = ", ".join(f"{k}×{v}" for k, v in rep.errors.most_common(3))
                if "proxy" in rep.errors:
                    flags.append(f"site unreachable ({kinds}) – the India proxy failed: check the INDIA_PROXY VM")
                elif {"connect", "timeout"} & set(rep.errors):
                    if c.proxy and getattr(f, "proxy", None):
                        flags.append(f"site unreachable ({kinds}) even through the India proxy – site may be down")
                    elif c.proxy:
                        flags.append(f"site unreachable ({kinds}) – possible geo-block: set the INDIA_PROXY secret")
                    else:
                        flags.append(f"site unreachable ({kinds}) – possible geo-block: mark `proxy: true` in commissions.yaml")
                else:
                    flags.append(f"all pages failed ({kinds})")
            elif official_site_broken(rep):
                flags.append("site answers 404 on nearly every page (outage or rebuilt site) – learned pages kept; "
                             "if it lasts, find the new listing URLs")
            elif rep.official_ok and not any(x.source == "official" for x in rep.candidates.values()):
                flags.append("pages load but no documents found – fix seeds")
            if rep.seeds_failed:
                flags.append(f"{len(rep.seeds_failed)} seed(s) failed")
            if rep.robots_docs:
                flags.append("linked documents blocked by robots.txt, not queued (" + ", ".join(
                    f"{h}×{n}" for h, n in rep.robots_docs.most_common(3)) + ")")
            mine = set(rep.robots_held_hosts) | {urlsplit(x.rsplit(" (", 1)[0]).netloc for x in rep.seeds_failed
                                                 if x.endswith("(robots_unavailable)")}
            held = {h: why for h, why in getattr(f, "robots_held", dict)().items() if h in mine}
            if held:
                flags.append("robots.txt not answering, host held (" + "; ".join(
                    f"{h}: {why}" for h, why in sorted(held.items())) + ")")
            if rep.errors.get("robots"):
                rules = sorted({r for s in rep.seeds_failed if s.endswith("(robots)")
                                if (r := f.robots_rule(s.rsplit(" (", 1)[0]))})
                if rules:
                    flags.append("blocked by robots.txt (" + "; ".join(rules) + ") – needs the site's permission, not a code fix")
        if not c.verified:
            flags.append("seeds unverified")
        q, lag, gaps = quality(recs_by[c.code]), freshness(recs_by[c.code]), listing_gaps(rep)
        if q and q["with_date"] < 80:
            flags.append(f"only {q['with_date']}% have an order date – improve date parsing")
        if q and q["with_text"] < 85:
            flags.append(f"only {q['with_text']}% have usable text – check OCR")
        for g in gaps:
            flags.append(f"listing shows {g['expected']} rows, {g['found']} links captured")
        hosts = c.hosts | ({"cer.iitk.ac.in"} if any(s.source == "erchub" for s in c.seeds) else set())
        insecure = sum(v for k, v in f.stats.items() if k.endswith("ok_insecure_tls") and k.split()[0] in hosts)
        if insecure:
            flags.append(f"TLS fallback used {insecure}×")
        d = {
            "mode": stats.mode.get(c.code), "pages_ok": rep.pages_ok if rep else 0,
            "pages_failed": rep.pages_failed if rep else 0, "rendered": rep.rendered if rep else 0,
            "found_this_run": len(rep.candidates) if rep else 0, "new": stats.new[c.code],
            "processed": stats.processed[c.code], "ocr": stats.ocr[c.code], "failed": stats.failed[c.code],
            "errors": dict(stats.errors[c.code]), "archive": dict(st), "queue": queue[c.code], "latest_order": latest.get(c.code),
            "seeds_failed": rep.seeds_failed if rep else [], "flags": flags,
            "quality": q, "lag_days_median": lag, "listing_gaps": gaps,
        }
        data[c.code] = d
        rows.append(f"| {c.code} | {d['mode'] or '–'} | {d['pages_ok']}/{d['pages_failed']} | "
                    f"{d['new']} | {d['processed']} ({d['ocr']} OCR) | {st.get(DONE, 0)} | "
                    f"{queue[c.code]} | {d['latest_order'] or '–'} | "
                    f"{'/'.join(str(q.get(k, '–')) for k in ('with_date', 'with_petition', 'with_text')) if q else '–'} | "
                    f"{lag if lag is not None else '–'} | "
                    f"{'; '.join(flags) or 'ok'} |")
    md = [f"# Scraper health – {stats.started}", "",
          "| Commission | Crawl | Pages ok/failed | New docs | Processed | Archived | Queue | Latest order | "
          "Parsed % date/petition/text | Lag days | Notes |",
          "|---|---|---|---|---|---|---|---|---|---|---|", *rows, ""]
    for c in commissions:
        sf = data[c.code]["seeds_failed"]
        if sf:
            md += [f"**{c.code} failed seeds:** " + ", ".join(sf), ""]
    return "\n".join(md), data


def run(commissions: list[Commission], arc: Archive, f: Fetcher, store, opt: Options,
        report_dir: str | Path = "reports") -> RunStats:
    stats = RunStats(started=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    t0 = time.monotonic()
    end = t0 + opt.max_minutes * 60
    redate_future(arc)
    reparse_stale(arc)
    requeue_unextracted_zips(arc)
    requeue_in_scope(arc, commissions)
    requeue_require_changed(arc, commissions)
    requeue_backslash_urls(arc)
    requeue_robots_lifted(arc, f)
    requeue_ocr_timeouts(arc)
    dedupe_alias_pending(arc)
    recheck_erchub_html(arc)
    to_crawl = commissions
    if opt.no_crawl:
        to_crawl = (stale_crawls(commissions, arc.state(), dt.datetime.now(dt.timezone.utc), opt.crawl_every_hours)
                    if opt.catch_up else [])
        if to_crawl:
            log.info("catching up on stale crawls: %s", ", ".join(c.code for c in to_crawl))
    if to_crawl:
        crawl_all(to_crawl, arc, f, opt, stats, t0 + opt.max_minutes * 60 * opt.crawl_share)
    if any(c.gazettes for c in commissions):
        from .gazette import run_gazettes
        stats.gazette = run_gazettes(commissions, arc, f, store, opt,
                                     time.monotonic() + opt.max_minutes * 60 * 0.25, ingest)
    # leave time after processing for the last uploads and the commit (home upload links are slow)
    proc_end = end - max(120, opt.max_minutes * 60 * 0.15)
    ex.DEADLINE = proc_end
    f.stop_at = proc_end + 60  # a download still running a minute after processing ends is cut off
    try:
        process_all(commissions, arc, f, store, opt, stats, proc_end)
    finally:
        ex.DEADLINE = None
        f.stop_at = None
    md, data = health(commissions, arc, f, stats)
    rd = Path(report_dir)
    rd.mkdir(parents=True, exist_ok=True)
    (rd / "health.md").write_text(md)
    (rd / "health.json").write_text(json.dumps({"run": stats.started, "commissions": data}, indent=1))
    # one line per run, so improvement (or decay) is visible over time
    summary = {"run": stats.started, "crawled": bool(stats.crawl), "by": {
        k: {x: v[x] for x in ("archive", "quality", "lag_days_median", "pages_ok", "pages_failed", "new", "processed")}
        | {"flags": len(v["flags"])} for k, v in data.items()}}
    with open(arc.state_dir / "metrics.jsonl", "a") as fh:
        fh.write(json.dumps(summary, sort_keys=True) + "\n")
    return stats
