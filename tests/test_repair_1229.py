"""29-Dec: links written with Windows backslashes. OERC's case-status page (Info_With_CaseNo.aspx?caseno=118/2025)
links the order as "http://www.orierc.org/ORDERS\\2025\\C-118-2025.PDF"; MSERC's true-up page and TNERC's appeal page
do the same. Browsers read "\\" as "/" in http(s) URLs (WHATWG URL standard); the crawler kept the backslashes, so
the OERC order timed out four times and MSERC's two true-up orders gave 404. Rows below are the archived listing
rows (data/index context) rebuilt as HTML."""
from regscraper.crawl import extract_links, normalise
from regscraper.pipeline import requeue_backslash_urls
from regscraper.store import DUPLICATE, FAILED, PENDING, Archive, doc_id

OERC_CASE_PAGE = """<table><tr><th>Sl.</th><th>Date</th><th>Type</th><th>Remarks</th><th>Order</th></tr>
<tr><td>2</td><td>24-Mar-26</td><td>FINAL</td><td>Order passed.</td>
<td><a href="http://www.orierc.org/ORDERS\\2025\\C-118-2025.PDF">ORDERS\\2025\\C-118-2025.PDF</a></td></tr></table>"""

MSERC_TRUEUP = """<ul><li><a href="orders/TrueUpOrders_2023_2024\\MePDCL True-Up Order FY 2023-24.pdf">MePDCL True-Up
Order FY 2023-24</a></li></ul>"""


def test_backslash_path_read_as_slash():
    docs, _ = extract_links(OERC_CASE_PAGE, "https://www.orierc.org/Info_With_CaseNo.aspx?caseno=118/2025")
    assert [d[0] for d in docs] == ["http://www.orierc.org/ORDERS/2025/C-118-2025.PDF"]
    docs, _ = extract_links(MSERC_TRUEUP, "https://mserc.gov.in/trueuporders.html")
    assert docs[0][0] == "https://mserc.gov.in/orders/TrueUpOrders_2023_2024/MePDCL%20True-Up%20Order%20FY%202023-24.pdf"


def test_backslash_in_query_kept():
    assert normalise("https://x.in/a\\b.pdf?p=c\\d") == "https://x.in/a/b.pdf?p=c\\d"


def test_requeue_backslash_records(tmp_path):
    arc = Archive(tmp_path)
    bad = "http://www.orierc.org/ORDERS\\2025\\C-118-2025.PDF"
    arc.upsert({"id": doc_id(bad), "url": bad, "commission": "oerc", "status": FAILED, "attempts": 4,
                "error": "timeout", "found_on": "https://www.orierc.org/Info_With_CaseNo.aspx?caseno=118/2025"})
    assert requeue_backslash_urls(arc) == 1
    good = "http://www.orierc.org/ORDERS/2025/C-118-2025.PDF"
    new = arc.records[doc_id(good)]
    assert new["url"] == good and new["status"] == PENDING and new["attempts"] == 0 and "error" not in new
    assert arc.records[doc_id(bad)]["status"] == DUPLICATE
    assert requeue_backslash_urls(arc) == 0


# ---- 29-Dec, runners back: live check from the India runner (fetch-pages run 52506084725)
# http://www.orierc.org/ORDERS/2025/C-118-2025.PDF timed out after 60 s; https:// served it (862,720 bytes).
# OERC's case listings (Final_Cases.aspx, Info_Without_CaseNo.aspx) are ASP.NET POST forms; each case's own page,
# Info_With_CaseNo.aspx?caseno=118/2025 (fixture), is a plain GET page that links the final order.

class _Resp:
    def __init__(self, url):
        self.status_code, self.url, self.headers = 200, url, {"Content-Type": "application/pdf"}

    def iter_content(self, n):
        yield b"%PDF-1.4"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_http_link_falls_back_to_https(monkeypatch):
    import requests

    from regscraper import fetch as fm
    f = fm.Fetcher(contact="t", delay=0, obey_robots=False)
    asked = []

    def get(url, **k):
        asked.append(url)
        if url.startswith("http://"):
            raise requests.exceptions.ConnectTimeout("port 80 closed")
        return _Resp(url)
    monkeypatch.setattr(f._session(), "get", get)
    r = f.get("http://www.orierc.org/ORDERS/2025/C-118-2025.PDF", tls_fallback=False)
    assert r.body == b"%PDF-1.4" and asked == ["http://www.orierc.org/ORDERS/2025/C-118-2025.PDF",
                                                "https://www.orierc.org/ORDERS/2025/C-118-2025.PDF"]
    asked.clear()
    f.get("http://www.orierc.org/ORDERS/2025/C-119-2025.PDF", tls_fallback=False)
    assert asked == ["https://www.orierc.org/ORDERS/2025/C-119-2025.PDF"]   # straight to https for that host


def test_oerc_case_page_yields_final_order():
    from pathlib import Path
    html = (Path(__file__).parent / "fixtures" / "oerc_case_118_2025.html").read_text()
    docs, _ = extract_links(html, "https://www.orierc.org/Info_With_CaseNo.aspx?caseno=118/2025")
    assert [d[0] for d in docs] == ["http://www.orierc.org/ORDERS/2025/C-118-2025.PDF"]
    assert "FINAL" in docs[0][2] and "24-Mar-26" in docs[0][2]


def test_case_page_seeds(tmp_path):
    import datetime as dt

    from regscraper.config import Commission
    from regscraper.pipeline import case_seeds, note_case_visits
    from regscraper.crawl import CrawlReport, Candidate
    tpl = "https://www.orierc.org/Info_With_CaseNo.aspx?caseno={n}/{year}"
    c = Commission(code="oerc", name="O", hosts=frozenset({"www.orierc.org"}), seeds=[], since_year=2025,
                   case_pages=tpl, case_per_slice=5)
    arc = Archive(tmp_path)
    for n, y in ((152, 2026), (3, 2026), (140, 2025)):
        u = f"https://x/{n}-{y}.pdf"
        arc.upsert({"id": doc_id(u), "url": u, "commission": "oerc", "status": "done", "petitions": [f"CASE {n}/{y}"]})
    st: dict = {}
    today = dt.date(2026, 6, 1)
    s = case_seeds(c, arc, st, today)
    # newest year first, highest number first; depth 0 and optional (a number may not exist)
    assert [x.url for x in s] == [tpl.format(n=n, year=2026) for n in (152, 151, 150, 149, 148)]
    assert all(x.max_depth == 0 and x.optional for x in s)
    rep = CrawlReport()
    rep.visited = {x.url for x in s}
    rep.candidates["d"] = Candidate("d", "oerc", s[0].url, "", "FINAL", "official")
    note_case_visits(c, rep, st, today)
    s2 = case_seeds(c, arc, st, today)
    assert tpl.format(n=152, year=2026) not in [x.url for x in s2] and s2[0].url == tpl.format(n=147, year=2026)
    # a case page with no final order is looked at again after CASE_REVISIT_DAYS; one with an order is not
    later = today + dt.timedelta(days=40)
    urls = [x.url for x in case_seeds(c, arc, st, later)]
    assert tpl.format(n=151, year=2026) in urls and tpl.format(n=152, year=2026) not in urls
