"""Breadth-first crawl of a commission's site, collecting links to documents."""
from __future__ import annotations

import heapq
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urldefrag, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from .config import Commission, Seed
from .fetch import Fetcher, FetchError

log = logging.getLogger(__name__)

DOC_EXT = re.compile(r"\.(pdf|docx?|xlsx?|zip)$", re.I)
# Document links without a file extension at the end: download routes (GERC /viewdocument/<b64>,
# download.php?id=.., APTEL gen_pdf.php?filepath=..) and file paths with trailing route segments (CSERC .../x.pdf/1/428/53/34).
# Treated as pages they cost crawl budget and lose their listing row (anchor, context).
DOC_ROUTE = re.compile(
    r"/(viewdocument|view_document|viewfile|view_file|downloadfile|download_file|filedownload|getfile|get_file|showfile)"
    r"(/[^/?]+|\.php\?.+|\.aspx\?.+|\?.+)$"
    r"|/download\.php\?(.*&)?(id|file|fid|doc)="
    r"|/gen_pdf\.php\?(.*&)?filepath="   # APTEL's case system: cis.aptel.gov.in/aptel/aptelapi/gen_pdf.php?filepath=<b64>
    r"|\.(pdf|docx?|xlsx?)/[\w/-]*$",
    re.I,
)
NOT_PAGE_EXT = re.compile(r"\.(jpe?g|png|gif|svg|ico|css|js|mp4|mp3|avi|wmv|woff2?|ttf|eot|rar|7z|exe|apk|xml|rss)$", re.I)
# Links worth following first: listing pages, archives, pagination.
FOLLOW_HINT = re.compile(
    r"order|judg|petition|tariff|proceed|\brop\b|regulat|draft|notice|consult|discussion|hearing|"
    r"approv|adopt|licen|archive|year|20[0-3]\d|page=|\bnext\b|»|›|older|more|view all|"
    r"commission|decision|ruling|appeal|case|matter|true.?up|arr\b|myt|suo.?motu",
    re.I,
)
DOC_CDNS = ("s3waas.gov.in",)
PAGER_TEXT =re.compile(r"^\s*(\d{1,3}|next|›|»|>|>>|last|older)\s*$", re.I)


@dataclass
class Candidate:
    url: str
    commission: str
    found_on: str
    anchor: str
    context: str
    source: str


@dataclass
class CrawlReport:
    pages_ok: int = 0
    pages_failed: int = 0
    rendered: int = 0
    official_ok: int = 0       # pages of the commission's own site (not the ERC Hub mirror)
    official_failed: int = 0
    seeds_failed: list[str] = field(default_factory=list)
    errors: Counter = field(default_factory=Counter)
    candidates: dict[str, Candidate] = field(default_factory=dict)
    page_rows: dict[str, dict] = field(default_factory=dict)  # page -> {rows, with_doc, rowless}
    stopped_early: bool = False  # hit the time limit with pages still queued
    visited: set = field(default_factory=set)  # pages that loaded
    leaves_skipped: int = 0    # item pages not fetched because they yielded their document before
    robots_docs: Counter = field(default_factory=Counter)  # host -> linked documents its robots.txt disallows
    robots_held_hosts: set = field(default_factory=set)   # hosts whose robots.txt is erroring (files wait queued)
    optional_absent: list = field(default_factory=list)   # year seeds that answered 404/410 (the page does not exist)


def _robots_ok(f, url: str, rep: "CrawlReport | None" = None) -> bool:
    """False only when robots.txt disallows `url`. A host whose robots.txt is erroring (held) is not a no:
    its files are queued and wait, without spending attempts, until it answers."""
    verdict = getattr(f, "robots_verdict", None)
    try:
        if verdict is not None:
            v = verdict(url)
            if v == "hold" and rep is not None:
                rep.robots_held_hosts.add(urlsplit(url).netloc)
            return v != "disallow"
        allowed = getattr(f, "allowed", None)
        return True if allowed is None else bool(allowed(url))
    except Exception:
        return True


def official_site_down(rep: CrawlReport) -> bool:
    """True when none of the commission's own pages loaded. The ERC Hub mirror loading doesn't count:
    it used to hide geo-blocked sites behind "1 page ok"."""
    if rep.official_ok or rep.official_failed:
        return rep.official_ok == 0
    return rep.pages_ok == 0 and rep.pages_failed > 0


def official_site_broken(rep: CrawlReport) -> bool:
    """True when the commission's site answers but is broken as a whole: its pages that loaded gave no document
    and nearly everything else answered 404/410 (1-Jan: cserc.gov.in served an empty home page and 404 on all
    57 listing and petition pages it had served hours before). Such a crawl teaches nothing about the pages:
    learned listing pages are kept, no year page is marked absent and no seed counts a failure."""
    if official_site_down(rep) or rep.official_failed < 10 or rep.official_failed < 5 * rep.official_ok:
        return False
    if any(c.source == "official" for c in rep.candidates.values()):
        return False
    gone = max(sum(1 for x in rep.seeds_failed if x.endswith(("(http_404)", "(http_410)"))),
               rep.errors.get("http_404", 0) + rep.errors.get("http_410", 0))
    return gone >= 0.8 * rep.official_failed


def _clean(s: str, n: int) -> str:
    return re.sub(r"\s+", " ", s or "").strip()[:n]


def _context(a) -> str:
    """Text of the table row / list item holding a link: usually petition no., date, subject."""
    node = a
    for _ in range(6):
        node = node.parent
        if node is None:
            break
        if node.name in ("tr", "li"):
            if node.name == "tr":
                return _clean(" | ".join(c.get_text(" ", strip=True) for c in node.find_all(["td", "th"])), 700)
            return _clean(node.get_text(" ", strip=True), 700)
        if node.name in ("p", "div", "article") and 30 < len(node.get_text(strip=True)) < 900:
            return _clean(node.get_text(" ", strip=True), 700)
    return ""


def _slashes(url: str) -> str:
    """"\\" read as "/" before the query, as browsers do for http(s) (WHATWG URL standard). OERC, MSERC and
    TNERC link files as ORDERS\\2025\\C-118-2025.PDF (29-Dec)."""
    head, sep, query = url.partition("?")
    return head.replace("\\", "/") + sep + query


def page_key(url: str) -> str:
    """A short stable key for a page (state keeps thousands of harvested item pages)."""
    import hashlib
    return hashlib.sha1(normalise(url).encode()).hexdigest()[:12]


def normalise(url: str) -> str:
    url, _ = urldefrag(_slashes(url.strip()))
    parts = urlsplit(url)
    # spaces are common in gov.in file names
    return parts._replace(netloc=parts.netloc.lower(), path=parts.path.replace(" ", "%20")).geturl()


def is_document(url: str) -> bool:
    parts = urlsplit(url)
    if DOC_EXT.search(parts.path):
        return True
    return bool(DOC_ROUTE.search(parts.path + (f"?{parts.query}" if parts.query else "")))


# A document opened by script: onclick="window.open('uploads/x.pdf')", href="javascript:openPdf('x.pdf')",
# data-href="x.pdf". Only quoted strings that look like a document path are taken.
JS_DOC = re.compile(r"""['"]([^'"\s]{3,400}?\.(?:pdf|docx?|xlsx?|zip)(?:\?[^'"\s]*)?)['"]""", re.I)
JS_ATTRS = ("onclick", "data-href", "data-url", "data-src", "data-file", "data-pdf")
ROW_SERIAL = re.compile(r"^\s*(\d{1,4})\s*\.?\s*$")


def _js_doc(a) -> str:
    """Document path hidden in a link's script attributes, or ''."""
    for attr in JS_ATTRS:
        v = a.get(attr)
        if v:
            m = JS_DOC.search(v) if attr == "onclick" else (JS_DOC.search(f"'{v.strip()}'"))
            if m:
                return m.group(1)
    href = (a.get("href") or "").strip()
    if href.lower().startswith("javascript:"):
        m = JS_DOC.search(href)
        if m:
            return m.group(1)
    return ""


# PDF viewers that wrap the real file: pdf.js "viewer.html?file=<pdf>" (BERC's Joomla pdf_embed plugin, seen
# 26-Dec: every daily order is linked only this way), Google Docs "viewer?url=<pdf>".
VIEWER_PARAMS = ("file", "url", "src", "doc", "pdf")


def _unwrap_viewer(url: str) -> str:
    """The document a viewer link points at, or the link itself."""
    parts = urlsplit(url)
    if not parts.query or is_document(url):
        return url
    q = parse_qs(parts.query)
    for k in VIEWER_PARAMS:
        for v in q.get(k, []):
            inner = normalise(urljoin(url, v.strip()))
            if urlsplit(inner).scheme in ("http", "https") and DOC_EXT.search(urlsplit(inner).path):
                return inner
    return url


def _audit_rows(soup, doc_tags: set, audit: dict) -> None:
    """Numbered table rows (first cell a serial) on this page: which carry a document link, and a few
    trimmed samples of those that don't, so a listing gap can be diagnosed from health.json."""
    with_doc, total, rowless, linked, missed = set(), set(), [], set(), set()
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["td", "th"], recursive=False)
        if len(cells) < 2:
            continue
        m = ROW_SERIAL.match(cells[0].get_text(" ", strip=True))
        if not m:
            continue
        n = int(m.group(1))
        total.add(n)
        if any(id(t) in doc_tags for t in tr.find_all(["a", "area", "iframe", "embed", "button", "span", "div", "img"])):
            with_doc.add(n)
            continue
        # a row whose link leads to another page (a year page, a case page) or off the site is not a missed
        # document; a row with something clickable that yielded nothing is (onclick, form buttons, odd hrefs).
        # 28-Dec: TGERC's year index and KERC's case-status table were flagged as gaps by mere row counting.
        clickable = tr.find_all(lambda t: t.name in ("button", "input") or t.get("onclick")
                                or (t.name == "a" and (t.get("href") or "").strip().lower().startswith(("javascript", "#"))))
        if any(t.name == "a" and (t.get("href") or "").strip() and t not in clickable for t in tr.find_all("a")):
            linked.add(n)
        elif clickable:
            missed.add(n)
            if len(rowless) < 5:
                rowless.append(re.sub(r"\s+", " ", str(tr))[:600])
    audit.update(rows=len(total), with_doc=len(with_doc), linked=len(linked), missed=len(missed), rowless=rowless)


def extract_links(html: str, base: str, audit: dict | None = None) -> tuple[list[tuple[str, str, str]], list[tuple[str, str]]]:
    """Return (documents [(url, anchor, context)], pages [(url, anchor)]). With `audit`, also count the
    page's numbered rows that carry a document link (see _audit_rows)."""
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")
    base_tag = soup.find("base", href=True)
    if base_tag:
        base = urljoin(base, base_tag["href"])
    docs, pages = [], []
    doc_tags: set = set()
    for a in soup.find_all(["a", "area", "iframe", "embed", "button", "span", "div", "img"]):
        js = _js_doc(a) if (a.name in ("a", "button", "span", "div", "img") and
                            (a.get("onclick") or any(a.get(x) for x in JS_ATTRS[1:]) or
                             (a.get("href") or "").strip().lower().startswith("javascript:"))) else ""
        if a.name in ("button", "span", "div", "img") and not js:
            continue
        href = js or (a.get("href") or a.get("src") or "")
        href = href.strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#", "data:")):
            continue
        url = _unwrap_viewer(normalise(urljoin(base, _slashes(href))))
        if urlsplit(url).scheme not in ("http", "https"):
            continue
        anchor = _clean(a.get_text(" ", strip=True) or a.get("title", ""), 300)
        if is_document(url):
            docs.append((url, anchor, _context(a)))
            doc_tags.add(id(a))
        elif not js and not NOT_PAGE_EXT.search(urlsplit(url).path):
            pages.append((url, anchor))
    if audit is not None:
        _audit_rows(soup, doc_tags, audit)
    return docs, pages


def _looks_js_built(html: str, n_links: int) -> bool:
    return n_links < 8 and ("<script" in html.lower())


def crawl(c: Commission, f: Fetcher, max_pages: int | None = None, max_depth: int | None = None,
          seeds: list[Seed] | None = None, deadline: float | None = None,
          skip_pages: set[str] | None = None) -> CrawlReport:
    rep = CrawlReport()
    budget = max_pages if max_pages is not None else c.max_pages
    seen: set[str] = set()
    # priority queue: (priority, order, url, depth, seed)
    heap: list = []
    order = 0
    for s in seeds if seeds is not None else c.seeds:
        # a form seed's key carries its fields, so each year of one listing is its own page
        key = normalise(s.url) + ("#" + urlencode(sorted(s.form.items())) if s.form else "")
        heapq.heappush(heap, (0, order, key, 0, s))
        order += 1
    seed_urls = {normalise(s.url) for s in (seeds if seeds is not None else c.seeds) if not s.optional}

    while heap and (rep.pages_ok + rep.pages_failed) < budget:
        if deadline is not None and time.monotonic() > deadline:
            rep.stopped_early = True  # the runner works in time slices; the rest waits for the next one
            break
        _, _, url, depth, seed = heapq.heappop(heap)
        if url in seen:
            continue
        seen.add(url)
        if c.skipped(url) and url not in seed_urls:
            continue
        if skip_pages and url not in seed_urls and page_key(url) in skip_pages:
            rep.leaves_skipped += 1   # an item page whose document is already known: costs no page
            continue
        try:
            # "always" is about the commission's own site; a utility's or ERC Hub's pages are read as served
            # (28-Dec: MSEDCL's petitions table holds 73 rows in its HTML; the rendered page shows 10)
            if seed.form and depth == 0:
                resp = f.post_form(url.split("#")[0], seed.form, tls_fallback=c.tls_fallback, form_id=seed.form_id,
                                   ajax=seed.form_ajax)
            elif (c.render == "always" and seed.source == "official") or (seed.render and depth == 0):
                resp = f.render(url)
            else:
                resp = f.get(url, tls_fallback=c.tls_fallback, limit=15 * 2**20)
        except FetchError as e:
            rep.pages_failed += 1
            rep.official_failed += seed.source == "official"
            rep.errors[e.kind] += 1
            if url in seed_urls:
                rep.seeds_failed.append(f"{url} ({e.kind})")
            elif depth == 0 and seed.optional and e.kind in ("http_404", "http_410"):
                rep.optional_absent.append(url)
            continue

        if "html" not in resp.content_type and not resp.body.lstrip()[:15].lower().startswith((b"<!doctype", b"<html")):
            # A "page" link that was really a document (e.g. download.php?id=..)
            if "pdf" in resp.content_type or resp.body[:5] == b"%PDF-":
                rep.candidates.setdefault(url, Candidate(url, c.code, url, "", "", seed.source))
            rep.pages_ok += 1
            rep.official_ok += seed.source == "official"
            continue

        rep.visited.add(url)
        html = resp.text
        audit: dict = {}
        docs, pages = extract_links(html, resp.url, audit)
        if c.render == "auto" and seed.source == "official" and not seed.form and _looks_js_built(html, len(docs) + len(pages)):
            try:
                resp = f.render(url)
                rep.rendered += 1
                audit = {}
                docs, pages = extract_links(resp.text, resp.url, audit)
            except FetchError as e:
                rep.errors[e.kind] += 1
        rep.pages_ok += 1
        rep.official_ok += seed.source == "official"
        if audit.get("rows"):
            rep.page_rows[resp.url] = audit

        for durl, anchor, ctx in docs:
            if c.skipped(durl):
                continue
            host = urlsplit(durl).netloc
            # Keep the commission's own files (plus the gov.in S3WaaS CDN many state sites use);
            # skip linked documents of other bodies (MoP, CEA, news sites).
            if host not in seed.hosts and not (seed.source == "official" and host.endswith(DOC_CDNS)):
                continue
            # A file on another host whose robots.txt disallows it is never fetched: don't queue it as a
            # failure (31-Dec: 956 APTEL daily orders on cis.aptel.gov.in, robots.txt "Disallow: /").
            if durl not in rep.candidates and host != urlsplit(resp.url).netloc and not _robots_ok(f, durl, rep):
                rep.robots_docs[host] += 1
                continue
            if durl not in rep.candidates:
                rep.candidates[durl] = Candidate(durl, c.code, resp.url, anchor, ctx, seed.source)

        # the listing's own older pages keep its depth (seed.pager), however deep the seed may go
        if seed.pager:
            for purl, _a in pages:
                if purl not in seen and urlsplit(purl).netloc in seed.hosts and re.search(seed.pager, purl):
                    heapq.heappush(heap, (depth, order, purl, depth, seed))
                    order += 1
        limit_depth = seed.max_depth if max_depth is None else min(max_depth, seed.max_depth)
        if depth >= limit_depth:
            continue
        for purl, anchor in pages:
            if purl in seen or urlsplit(purl).netloc not in seed.hosts or c.skipped(purl):
                continue
            if seed.pager and re.search(seed.pager, purl):
                continue
            hinted = bool(FOLLOW_HINT.search(purl) or FOLLOW_HINT.search(anchor) or PAGER_TEXT.match(anchor))
            # Unhinted links are only explored near the seed, so the budget goes to listing pages.
            if not hinted and depth >= 1:
                continue
            prio = depth + 1 + (0 if hinted else 3)
            heapq.heappush(heap, (prio, order, purl, depth + 1, seed))
            order += 1
    log.info("%s: %d pages ok, %d failed, %d rendered, %d documents", c.code, rep.pages_ok,
             rep.pages_failed, rep.rendered, len(rep.candidates))
    return rep
