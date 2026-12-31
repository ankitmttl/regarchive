"""Load commissions.yaml into Commission objects."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import yaml

ERCHUB_HOST = "cer.iitk.ac.in"
ERCHUB_URL = "https://cer.iitk.ac.in/ERC_Hub/ercs?erc={code}"


@dataclass
class Seed:
    url: str
    max_depth: int
    hosts: frozenset[str]
    source: str = "official"  # official | erchub | licensee:<NAME>
    require: str | None = None  # licensee seeds: a document is kept only if its text matches (names the commission)
    require_head: bool = False  # match only the opening text (the document is before the commission)
    optional: bool = False    # a year page that may not exist (yet); a 404 is not an error
    # a listing that shows other years only after its search form is submitted (30-Dec: TNERC's CaseOrders.aspx
    # shows 2026; 2003-2025 need ddYear=<year> posted back): the fields to post, besides the page's hidden ones
    form: dict | None = None
    form_id: str = ""         # which form on the page (id or data-drupal-selector); "" = the first one
    recent: bool = False      # a form seed shallow crawls post too (last year / the last two months)
    form_ajax: bool = False   # submit as the page's Drupal AJAX button does (results come back as JSON commands)
    # a listing's own pagination (31-Dec: Nagaland Gazette egazette-latest/page/N/): links matching it keep the
    # page's depth, so the items of every older page stay one hop from a listing page
    pager: str | None = None
    # a utility page built by script (1-Jan: Tata Power's /regulatory/Regulatory-Files serves no file links in its
    # HTML; rendered, it lists ~140 PDFs): the seed page is read through the browser; files are fetched as served
    render: bool = False


@dataclass
class Commission:
    code: str
    name: str
    hosts: frozenset[str]
    seeds: list[Seed]
    since_year: int
    render: str = "auto"
    verified: bool = False
    tls_fallback: bool = True
    max_pages: int = 400
    max_depth: int = 4
    skip: list[re.Pattern] = field(default_factory=list)
    proxy: bool = False       # geo-blocked abroad: fetch through the India proxy (INDIA_PROXY) when set
    gazettes: list = field(default_factory=list)  # gazette.GazetteSource: state e-Gazettes carrying its notices
    # one page per case, "...?caseno={n}/{year}" (29-Dec: OERC lists its cases only through POST forms, but
    # each case's own page is a plain GET page linking its orders); numbers come from the archive's citations
    case_pages: str = ""
    case_per_slice: int = 60
    form_seeds: list = field(default_factory=list)  # year_forms: one Seed per past year and listing (deep crawls)
    # a site's one-document-per-page item pages (31-Dec: BERC /orders/daily-orders/<id>-...): once such a page
    # has yielded its document it is not fetched again, so the page budget reaches older items
    leaf_pages: re.Pattern | None = None

    def skipped(self, url: str) -> bool:
        return any(p.search(url) for p in self.skip)


def _expand(url: str, since: int, until: int) -> list[str]:
    if "{year}" not in url:
        return [url]
    return [url.replace("{year}", str(y)) for y in range(since, until + 1)]


def load(path: str | Path, only: set[str] | None = None, today: dt.date | None = None) -> list[Commission]:
    raw = yaml.safe_load(Path(path).read_text())
    d = raw.get("defaults", {})
    this_year = (today or dt.date.today()).year
    out: list[Commission] = []
    for c in raw["commissions"]:
        code = c["code"].lower()
        if only and code not in only:
            continue
        since = int(c.get("since_year", d.get("since_year", 2003)))
        hosts = frozenset(h.lower() for h in c.get("hosts", []))
        depth = int(c.get("max_depth", d.get("max_depth", 4)))
        seeds: list[Seed] = []
        for s in c.get("seeds", []):
            # Year templates are listing pages already; no need to crawl deep from each.
            for u in _expand(s, since, this_year):
                # a year page may not exist (not yet, or before the site began): a 404 there is not an error
                seeds.append(Seed(u, depth, hosts, optional="{year}" in s))
        if c.get("ercHub"):
            seeds.append(Seed(ERCHUB_URL.format(code=quote(c["ercHub"], safe="")), 0,
                              frozenset({ERCHUB_HOST}), source="erchub"))
        # A utility's own site, where the orders and petitions that bind it are published (28-Dec: HERC and
        # RERC closed their sites, MERC's robots.txt forbids crawling). Its files are archived under the
        # commission, tagged with the utility, and only those whose text names the commission.
        for lic in c.get("licensees", []):
            lhosts = frozenset(h.lower() for h in lic["hosts"])
            for u in lic["seeds"]:
                seeds.append(Seed(u, int(lic.get("max_depth", 2)), lhosts, source=f"licensee:{lic['name']}",
                                  require=lic["require"], require_head=bool(lic.get("require_head", False)),
                                  pager=lic.get("pager"), render=bool(lic.get("render", False))))
        form_seeds = [Seed(yf["url"], 0, hosts, optional=True, form_id=yf.get("form_id", ""),
                           form_ajax=bool(yf.get("ajax", False)),
                           recent=y == this_year - 1,
                           form={yf["field"]: str(y)} | {k: str(v) for k, v in (yf.get("submit") or {}).items()})
                      for yf in c.get("year_forms", [])
                      for y in range(min(this_year - 1, int(yf.get("until", this_year - 1))),
                                     max(since, int(yf.get("since", since))) - 1, -1)]
        form_seeds += [s for df in c.get("date_forms", []) for s in _date_seeds(df, hosts, today or dt.date.today())]
        skip = [re.compile(p) for p in d.get("skip", []) + c.get("skip", [])]
        out.append(Commission(
            code=code, name=c["name"], hosts=hosts, seeds=seeds, since_year=since,
            render=c.get("render", d.get("render", "auto")),
            verified=bool(c.get("verified", False)),
            tls_fallback=bool(c.get("tls_fallback", d.get("tls_fallback", True))),
            max_pages=int(c.get("max_pages", d.get("max_pages", 400))),
            max_depth=depth, skip=skip, proxy=bool(c.get("proxy", False)),
            gazettes=[_gazette(g) for g in c.get("gazettes", [])],
            case_pages=(c.get("case_pages") or {}).get("url", ""),
            case_per_slice=int((c.get("case_pages") or {}).get("per_slice", 60)),
            form_seeds=form_seeds,
            leaf_pages=re.compile(c["leaf_pages"]) if c.get("leaf_pages") else None,
        ))
    return out


def _date_seeds(df: dict, hosts: frozenset, today: dt.date) -> list[Seed]:
    """A search form that takes a From/To date range (31-Dec: APTEL's daily orders after 6-Nov-2019 are reachable
    only through /en/dailyorder/tab3): one seed per calendar month, newest first, from `since` to today."""
    since = dt.date.fromisoformat(str(df["since"]))
    submit = {k: str(v) for k, v in (df.get("submit") or {}).items()}
    out, end = [], today
    while end >= since:
        start = max(end.replace(day=1), since)
        out.append(Seed(df["url"], 0, hosts, optional=True, form_id=df.get("form_id", ""),
                        form_ajax=bool(df.get("ajax", False)),
                        recent=(today - end).days < 62 and len(out) < 2,
                        form={df["from"]: start.isoformat(), df["to"]: end.isoformat()} | submit))
        end = start - dt.timedelta(days=1)
    return out


def _gazette(g: dict):
    from .gazette import GazetteSource
    return GazetteSource(kind=g["kind"], section=str(g["section"]), match=re.compile(g["match"], re.I),
                         division=str(g.get("division", "1")), label=g.get("label", ""),
                         max_issues=int(g.get("max_issues", 40)))


def proxy_hosts(commissions: list[Commission]) -> frozenset[str]:
    return frozenset(h for c in commissions if c.proxy for h in c.hosts)
