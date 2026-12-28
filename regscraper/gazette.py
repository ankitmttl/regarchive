"""State e-Gazettes as an official source for a commission's regulations and notifications.

A commission's regulations take effect only on publication in the state's Official Gazette, so the gazette is
the government's own record of them. Used where the commission's site gives nothing: MERC's robots.txt forbids
all crawling (28-Dec), HERC's and RERC's servers accept no connections (27-Dec, tested from ~20 Indian ISPs).

An issue carries many departments' notices; it is archived under the commission only if its text names the
commission (`match`). Each issue seen is remembered in the commission's crawl state, so it is fetched once.

Sources (kind):
  maharashtra  egazzete.mahaonline.gov.in, an ASP.NET search (division, section, date range) whose "View"
               buttons post back and stream the PDF itself (no static URL). robots.txt: 404 (no rules).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import logging
import re
import time
from dataclasses import dataclass

from .fetch import Fetcher
from .store import DONE, DUPLICATE, Archive, doc_id

log = logging.getLogger(__name__)

# a month already searched is searched again while it is this recent (issues are uploaded late)
REFRESH_DAYS = 45
# backfill stops once this many consecutive months back return no issues at all (the portal's start)
EMPTY_MONTHS_STOP = 24


@dataclass
class GazetteSource:
    kind: str
    section: str              # the portal's value for the gazette part, e.g. "10" = Part 4 C (Maharashtra)
    match: re.Pattern
    division: str = "1"
    label: str = ""           # e.g. "Maharashtra Government Gazette, Part IV-C"
    max_issues: int = 40      # issues downloaded per run (backfill moves this many at most)


@dataclass
class Issue:
    key: str
    target: str               # the postback target of its View button
    date_from: dt.date
    date_to: dt.date
    gtype: str
    subject: str


def _hidden(page: str) -> dict:
    return {k: html.unescape(v) for k, v in
            re.findall(r'<input type="hidden" name="([^"]+)" id="[^"]*" value="([^"]*)"', page)}


def _date(s: str) -> dt.date | None:
    try:
        return dt.datetime.strptime(s.strip(), "%Y/%m/%d").date()
    except ValueError:
        return None


class Maharashtra:
    BASE = "https://egazzete.mahaonline.gov.in/Forms/GazetteSearch.aspx"

    def __init__(self, f: Fetcher, src: GazetteSource):
        self.f, self.src = f, src
        self.s = f._session()
        self._page = ""
        self._form: dict = {}

    def _post(self, data: dict) -> bytes:
        host = "egazzete.mahaonline.gov.in"
        lock = self.f._wait_turn(host)
        try:
            r = self.s.post(self.BASE, data=data, timeout=max(self.f.timeout, 120))
            r.raise_for_status()
            return r.content
        finally:
            self.f._done(host, lock)

    def _fields(self, frm: dt.date, to: dt.date) -> dict:
        return {"ctl00$CPH$ddldivision": self.src.division, "ctl00$CPH$ddlSection": self.src.section,
                "ctl00$CPH$txtfromDate": frm.strftime("%d/%m/%Y"), "ctl00$CPH$txtToDate": to.strftime("%d/%m/%Y"),
                "ctl00$CPH$ddlGazetteType": ""}

    def search(self, frm: dt.date, to: dt.date) -> list[Issue]:
        first = self.s.get(self.BASE, timeout=max(self.f.timeout, 60))
        first.raise_for_status()
        form = _hidden(first.text) | self._fields(frm, to) | {"ctl00$CPH$btnSearch": "Search"}
        page = self._post(form).decode("utf-8", "replace")
        self._range = (frm, to)
        issues = parse_results(page)
        self._pages = {i.key: page for i in issues}
        for arg in pages_after_first(page):  # a paged grid: every page's View buttons post back from that page
            nxt = self._post(_hidden(page) | self._fields(frm, to)
                             | {"__EVENTTARGET": "ctl00$CPH$GridView2", "__EVENTARGUMENT": arg}).decode("utf-8", "replace")
            more = parse_results(nxt)
            self._pages.update({i.key: nxt for i in more})
            issues += more
        return issues

    def download(self, issue: Issue) -> bytes:
        frm, to = self._range
        form = (_hidden(self._pages[issue.key]) | self._fields(frm, to)
                | {"__EVENTTARGET": issue.target, "__EVENTARGUMENT": ""})
        body = self._post(form)
        if not body.startswith(b"%PDF"):
            raise ValueError(f"View returned {body[:60]!r}, not a PDF")
        return body


def parse_results(page: str) -> list[Issue]:
    """Rows of the result grid (GridView2): each field is a span with an id like CPH_GridView2_lblFromdate_0."""
    def field(name: str, n: str) -> str:
        m = re.search(rf'id="CPH_GridView2_lbl{name}_{n}"[^>]*>(.*?)</span>', page, re.S | re.I)
        return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip() if m else ""
    out = []
    for n, target in re.findall(r'id="CPH_GridView2_LinkButton1_(\d+)" href="javascript:__doPostBack\(&#39;([^&]+)&#39;', page):
        d1, d2 = _date(field("Fromdate", n)), _date(field("ToDate", n))
        if not d1:
            continue
        gtype, subject = field("GAZETTETYPE", n), field("Subject", n)
        key = hashlib.sha1(f"{d1}|{d2 or d1}|{gtype}|{subject}".encode()).hexdigest()[:16]
        out.append(Issue(key, target, d1, d2 or d1, gtype, subject))
    return out


def pages_after_first(page: str) -> list[str]:
    """GridView pager arguments (Page$2, Page$3 ...) shown on a result page, if the grid is paged."""
    return sorted(set(re.findall(r"__doPostBack\(&#39;ctl00\$CPH\$GridView2&#39;,&#39;(Page\$\d+)&#39;", page)),
                  key=lambda x: int(x.split("$")[1]))


KINDS = {"maharashtra": Maharashtra}


def months_to_search(st: dict, since: dt.date, today: dt.date) -> list[tuple[dt.date, dt.date]]:
    """Recent months first (refresh), then the backfill cursor walking back to `since`."""
    def month(d: dt.date) -> tuple[dt.date, dt.date]:
        start = d.replace(day=1)
        nxt = (start + dt.timedelta(days=32)).replace(day=1)
        return start, min(nxt - dt.timedelta(days=1), today)
    out = []
    d = today
    while today - d.replace(day=1) <= dt.timedelta(days=REFRESH_DAYS):
        out.append(month(d))
        d = d.replace(day=1) - dt.timedelta(days=1)
    if st.get("backfill_done"):
        return out
    cur = dt.date.fromisoformat(st["cursor"]) if st.get("cursor") else d
    while cur >= since:
        out.append(month(cur))
        cur = cur.replace(day=1) - dt.timedelta(days=1)
    return out


def run_gazettes(commissions, arc: Archive, f: Fetcher, store, opt, deadline: float, ingest) -> dict:
    """Search each commission's gazettes, download new issues (up to max_issues), archive those naming it."""
    summary: dict[str, dict] = {}
    state = arc.state()
    today = dt.date.today()
    for c in commissions:
        for src in getattr(c, "gazettes", []) or []:
            gs = state.setdefault(c.code, {}).setdefault("gazette", {}).setdefault(f"{src.kind}:{src.section}", {})
            seen = gs.setdefault("seen", {})
            got = {"months": 0, "issues": 0, "kept": 0, "irrelevant": 0, "errors": 0}
            portal = KINDS[src.kind](f, src)
            budget = src.max_issues
            for frm, to in months_to_search(gs, dt.date(c.since_year, 1, 1), today):
                if time.monotonic() > deadline or budget <= 0:
                    break
                try:
                    issues = portal.search(frm, to)
                except Exception as e:  # a portal error must not lose the run
                    log.warning("%s gazette search %s..%s failed: %s", c.code, frm, to, e)
                    got["errors"] += 1
                    break
                got["months"] += 1
                new = [i for i in issues if i.key not in seen]
                for issue in new:
                    if time.monotonic() > deadline or budget <= 0:
                        break
                    budget -= 1
                    try:
                        body = portal.download(issue)
                    except Exception as e:
                        log.warning("%s gazette issue %s failed: %s", c.code, issue.subject[:60], e)
                        got["errors"] += 1
                        continue
                    got["issues"] += 1
                    url = f"{Maharashtra.BASE}#{src.section}/{issue.date_from}/{issue.key}"
                    rec = arc.records.get(doc_id(url)) or {
                        "id": doc_id(url), "url": url, "commission": c.code, "source": "gazette",
                        "found_on": Maharashtra.BASE, "anchor": issue.subject,
                        "context": f"{src.label} {issue.gtype} {issue.date_from:%d %B %Y}"
                                   + (f" to {issue.date_to:%d %B %Y}" if issue.date_to != issue.date_from else ""),
                        "year_hint": issue.date_from.year, "status": "pending", "attempts": 0,
                        "discovered": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")}
                    rec["attempts"] = rec.get("attempts", 0) + 1
                    result = ingest(rec, body, url, "application/pdf", arc, store, opt, require=src.match)
                    if result == "not_relevant":
                        seen[issue.key] = "irrelevant"
                        got["irrelevant"] += 1
                        continue
                    if rec.get("status") in (DONE, DUPLICATE):
                        rec.setdefault("order_date", issue.date_from.isoformat())
                        arc.upsert(rec)
                        seen[issue.key] = rec["id"]
                        got["kept"] += rec["status"] == DONE
                # the backfill cursor moves past a month only once all its issues are handled
                if all(i.key in seen for i in issues) and frm <= today - dt.timedelta(days=REFRESH_DAYS):
                    gs["cursor"] = (frm - dt.timedelta(days=1)).isoformat()
                    gs["empty_streak"] = 0 if issues else gs.get("empty_streak", 0) + 1
                    if gs["empty_streak"] >= EMPTY_MONTHS_STOP or frm.year < c.since_year:
                        gs["backfill_done"] = True
            summary[f"{c.code}:{src.kind}"] = got
            log.info("%s gazette %s: %s", c.code, src.kind, got)
    arc.save_state(state)
    arc.save()
    return summary
