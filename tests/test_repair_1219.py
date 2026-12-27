"""Tests for the 19-Dec repair: extension-less document links, listing backfill, robots diagnostics,
false listing gaps, UERC's new domain."""
import re
import urllib.robotparser
from pathlib import Path

from regscraper.config import Commission, Seed, load
from regscraper.crawl import Candidate, CrawlReport, crawl, extract_links, is_document
from regscraper.fetch import Fetcher
from regscraper.pipeline import DONE, enrich_from_listing, listing_gaps
from regscraper.store import Archive, doc_id

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests/fixtures"


# -- 1. download routes are documents, not pages ------------------------------------------------------

def test_download_routes_are_documents():
    yes = [
        "https://gercin.org/viewdocument/T3JkZXJzX2ZpbGVzXzU5NzZfMTYtMTItMjAyNl8zNjMxNzQw",
        "https://cserc.gov.in/Welcome/news_list_download/./upload_news/01-07-2026_1782901314.pdf/1/428/53/34",
        "https://x.gov.in/download.php?id=123",
        "https://x.gov.in/admin/download.php?type=order&file=55",
        "https://x.gov.in/getfile.aspx?fid=9",
    ]
    no = [
        "https://gercin.org/orders/tariff_orders",
        "https://gercin.org/downloads",
        "https://x.gov.in/download.php",
        "https://x.gov.in/viewdocument/",
        "https://x.gov.in/document-category/tariff-orders",
    ]
    assert all(is_document(u) for u in yes), [u for u in yes if not is_document(u)]
    assert not any(is_document(u) for u in no), [u for u in no if is_document(u)]


def test_gerc_listing_yields_documents_with_their_rows():
    html = (FIX / "gerc_tariff_orders.html").read_text()
    docs, pages = extract_links(html, "https://gercin.org/orders/tariff_orders")
    assert len(docs) == 3
    url, anchor, ctx = docs[1]
    assert url == "https://gercin.org/viewdocument/T3JkZXJzX2ZpbGVzXzU5NzVfMTYtMTItMjAyNl8zMjA0NDIy"
    assert "Petition No. 2421 of 2024" in ctx and "16-12-2026" in ctx
    assert not any("viewdocument" in p for p, _ in pages)


class _OnePage:
    stats: dict = {}

    def __init__(self, html):
        self.html, self.calls = html, []

    def get(self, url, **kw):
        self.calls.append(url)
        return type("R", (), {"content_type": "text/html", "body": self.html.encode(), "text": self.html,
                              "url": url, "insecure": False})()

    render = get


def test_crawl_finds_gerc_documents_without_spending_page_budget():
    hosts = frozenset({"gercin.org"})
    c = Commission("gerc", "GERC", hosts, [Seed("https://gercin.org/orders/tariff_orders", 1, hosts)], 2023)
    f = _OnePage((FIX / "gerc_tariff_orders.html").read_text())
    rep = crawl(c, f, max_pages=1)
    assert len(rep.candidates) == 3
    assert all(x.found_on == "https://gercin.org/orders/tariff_orders" and x.context for x in rep.candidates.values())
    assert set(f.calls) == {"https://gercin.org/orders/tariff_orders"}  # no download fetched as a page


def test_listing_row_backfills_a_document_archived_without_one(tmp_path):
    arc = Archive(tmp_path)
    url = "https://gercin.org/viewdocument/T3JkZXJzX2ZpbGVzXzU5NzVfMTYtMTItMjAyNl8zMjA0NDIy"
    rec = {"id": doc_id(url), "url": url, "commission": "gerc", "status": DONE, "found_on": url,
           "anchor": "", "context": "", "discovered": "2026-12-17T10:00Z", "sha256": "ab" * 32}
    rec["text_path"] = arc.write_text(rec, "TARIFF FRAMEWORK FOR PROCUREMENT OF POWER FROM SOLAR PROJECTS")
    arc.upsert(rec)
    cand = Candidate(url, "gerc", "https://gercin.org/orders/tariff_orders", "Download",
                     "2 | Petition No. 2421 of 2024 | 16-12-2026 | Truing up of MGVCL", "official")
    assert enrich_from_listing(arc.get(url), cand, arc)
    got = arc.get(url)
    assert got["found_on"] == "https://gercin.org/orders/tariff_orders"
    assert got["order_date"] == "2026-12-16"
    assert got["petitions"]
    # a second listing never overwrites the row we now have
    assert not enrich_from_listing(got, Candidate(url, "gerc", "https://gercin.org/x", "y", "z", "official"), arc)


# -- 2. robots.txt blocks are explained -----------------------------------------------------------------

def _fetcher_with_robots(host, text):
    f = Fetcher()
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(text.splitlines())
    f._robots[f"https://{host}"] = rp
    return f


def test_robots_rule_names_the_blocking_line():
    f = _fetcher_with_robots("merc.gov.in", "User-agent: Googlebot\nAllow: /\n\nUser-agent: *\nDisallow: /\n")
    assert not f.allowed("https://merc.gov.in")
    assert f.robots_rule("https://merc.gov.in") == "User-agent: * / Disallow: /"
    f = _fetcher_with_robots("x.in", "User-agent: *\nDisallow: /wp-admin/\n")
    assert f.robots_rule("https://x.in/orders/") is None


# -- 3. petition numbers at the start of a row are not a numbered listing --------------------------------

def _rep(page, contexts):
    rep = CrawlReport()
    for i, ctx in enumerate(contexts):
        u = f"https://x.in/{i}.pdf"
        rep.candidates[u] = Candidate(u, "x", page, "", ctx, "official")
    return rep


def test_cerc_rop_page_is_not_a_listing_gap():
    ctxs = ["Petition under Section 79(1)(c) of the Electricity Act"] * 1900
    ctxs += [f"{n} | MP | 2025 | ROP" for n in (170, 285, 587, 608, 752, 1253, 1290, 1504, 1610, 1840)]
    assert listing_gaps(_rep("https://cercind.gov.in/recent_rops2025.html", ctxs)) == []


def test_real_listing_gap_still_reported():
    ctxs = [f"{n} | Order | 2026" for n in range(1, 101) if n % 3]  # every third row lost
    gaps = listing_gaps(_rep("https://jserc.org/dailyorder.aspx", ctxs))
    assert gaps and gaps[0]["expected"] == 100 and gaps[0]["found"] == 67


# -- 4. UERC moved to uerc.uk.gov.in ------------------------------------------------------------------

def test_uerc_follows_its_new_domain():
    notice = (FIX / "uerc_url_change_notice.txt").read_text()
    new_host = re.findall(r"https://([\w.]+)", notice)[-1]
    assert new_host == "uerc.uk.gov.in"
    uerc = next(c for c in load(ROOT / "config/commissions.yaml") if c.code == "uerc")
    assert new_host in uerc.hosts
    official = [s for s in uerc.seeds if s.source == "official"]
    assert official and all(s.url.startswith(f"https://{new_host}/") for s in official)


# -- 5. KSERC's documents live on dev.erckerala.org ------------------------------------------------------

def test_kserc_document_host_is_allowed():
    html = ('<ul><li><a href="https://dev.erckerala.org/api/storage/final-regulations/'
            's300swGy2mMCpaqHrcyaxV87gtrh0tL6yKfbT25E.pdf">KSERC (Renewable Purchase Obligation and its '
            'Compliance) Regulations 2010</a></li></ul>')
    kserc = next(c for c in load(ROOT / "config/commissions.yaml") if c.code == "kserc")
    seed = next(s for s in kserc.seeds if s.source == "official")
    f = _OnePage(html)
    rep = crawl(kserc, f, max_pages=1, seeds=[seed])
    assert [u for u in rep.candidates] == [
        "https://dev.erckerala.org/api/storage/final-regulations/s300swGy2mMCpaqHrcyaxV87gtrh0tL6yKfbT25E.pdf"]
