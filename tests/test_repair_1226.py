"""26-Dec repairs: pdf.js / Google viewer links unwrapped to their document; listing seeds for BERC, UPERC, RERC
(their homepages led only to annual reports, a handful of orders, and Act chapters)."""
import datetime as dt
from pathlib import Path
from urllib.parse import urlsplit

from regscraper import config, crawl

ROOT = Path(__file__).resolve().parents[1]
BERC_PDF = "https://berc.co.in/images/pdf/daily-orders/2026/DO_CN_11_of_2026__28_July_2026.pdf"


def _load(code):
    return config.load(ROOT / "config/commissions.yaml", {code}, today=dt.date(2026, 12, 26))[0]


def _official(c):
    return [s.url for s in c.seeds if s.source == "official"]


def test_berc_viewer_embedded_order_is_a_document():
    html = (ROOT / "tests/fixtures/berc_daily_order_trimmed.html").read_text()
    docs, pages = crawl.extract_links(html, "https://berc.co.in/orders/daily-orders/3393-petition-u-s-142")
    assert [d[0] for d in docs] == [BERC_PDF, BERC_PDF]  # iframe and link; candidates dedupe by URL
    assert not any("viewer.html" in p for p, _ in pages)
    assert "https://berc.co.in/orders/daily-orders?start=25" in [p for p, _ in pages]


def test_viewer_unwrap_relative_and_google_and_non_documents():
    u = crawl._unwrap_viewer
    assert u("https://x.gov.in/pdfjs/web/viewer.html?file=%2Fuploads%2Forder%201.pdf") == "https://x.gov.in/uploads/order%201.pdf"
    assert u("https://docs.google.com/viewer?url=https://x.gov.in/a/b.pdf&embedded=true") == "https://x.gov.in/a/b.pdf"
    # pages with query strings that aren't documents are left alone
    assert u("https://berc.co.in/orders/daily-orders?start=25") == "https://berc.co.in/orders/daily-orders?start=25"
    assert u("https://x.gov.in/view.php?file=notes.html") == "https://x.gov.in/view.php?file=notes.html"
    # a document URL with its own query is kept as is
    assert u("https://x.gov.in/a.pdf?file=b.pdf") == "https://x.gov.in/a.pdf?file=b.pdf"


def test_berc_order_listings_are_seeds():
    c = _load("berc")
    urls = _official(c)
    for path in ("orders/daily-orders", "orders/other-orders", "orders/tariff/generation", "arr-tariff-petitions"):
        assert f"https://berc.co.in/{path}" in urls
    assert urls.index("https://berc.co.in/orders/daily-orders") < urls.index("https://berc.co.in")
    assert all(urlsplit(x).hostname in c.hosts for x in urls)


def test_uperc_and_rerc_listing_seeds_come_before_homepage():
    for code, first, home in (
        ("uperc", "https://www.uperc.org/Order_Users.aspx", "https://www.uperc.org"),
        ("rerc", "https://rerc.rajasthan.gov.in/rerc-user-files/tariff-orders", "https://rerc.rajasthan.gov.in"),
    ):
        c = _load(code)
        urls = _official(c)
        assert urls[0] == first and home in urls and urls.index(home) == len(urls) - 1
        assert all(urlsplit(x).hostname in c.hosts for x in urls)
        assert not c.verified
