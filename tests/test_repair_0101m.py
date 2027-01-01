"""1-Jan repair: CERC's shallow crawl spent 26 of its 80 pages every slice on year pages that do not exist
(recent_orders2003-2015.html, sch_2003-2018.html answer 404; the archive holds no document found on any of them).
A year seed that answered 404/410 is remembered as absent and left out of shallow crawls; deep crawls (weekly)
try it again, and this year's and last year's pages are always tried (they may appear any day)."""
import datetime as dt

from regscraper.config import Commission, Seed
from regscraper.crawl import CrawlReport, crawl
from regscraper.fetch import FetchError, Response
from regscraper.pipeline import absent_year_seeds, learn_after_crawl

NOW = dt.datetime(2027, 1, 1, 9, 0, tzinfo=dt.timezone.utc)
H = frozenset({"cercind.gov.in"})
LIVE = {"https://cercind.gov.in/recent_orders.html", "https://cercind.gov.in/recent_orders2016.html"}


def cerc():
    seeds = [Seed("https://cercind.gov.in/recent_orders.html", 4, H)]
    seeds += [Seed(f"https://cercind.gov.in/recent_orders{y}.html", 4, H, optional=True) for y in range(2014, 2028)]
    return Commission("cerc", "CERC", H, seeds, 2014)


class Site:
    def __init__(self):
        self.asked = []

    def get(self, url, *a, **k):
        self.asked.append(url)
        if url in LIVE:
            return Response(url, 200, "text/html", b"<html><a href='/2016/orders/1-MP-2016.pdf'>order</a></html>")
        raise FetchError("http_404")


def test_crawl_reports_absent_year_pages():
    rep = crawl(cerc(), Site(), max_pages=80)
    assert "https://cercind.gov.in/recent_orders2014.html" in rep.optional_absent
    assert "https://cercind.gov.in/recent_orders2016.html" not in rep.optional_absent
    assert not rep.seeds_failed            # optional pages are still no seed failure


def test_absent_year_pages_skipped_in_shallow_but_recent_years_kept():
    c, st = cerc(), {}
    rep = crawl(c, Site(), max_pages=80)
    learn_after_crawl(c, rep, st, NOW)
    skip = absent_year_seeds(st, NOW.date())
    assert "https://cercind.gov.in/recent_orders2015.html" in skip
    assert "https://cercind.gov.in/recent_orders2026.html" not in skip   # last year: always tried
    assert "https://cercind.gov.in/recent_orders2027.html" not in skip   # this year: always tried
    assert "https://cercind.gov.in/recent_orders2016.html" not in skip   # it exists
    site = Site()
    crawl(c, site, max_pages=80, seeds=[s for s in c.seeds if s.url not in skip])
    assert len(site.asked) == 4   # recent_orders, 2016, 2026, 2027 – was 15


def test_year_page_that_appears_is_forgotten_as_absent():
    c, st = cerc(), {}
    learn_after_crawl(c, crawl(c, Site(), max_pages=80), st, NOW)
    LIVE.add("https://cercind.gov.in/recent_orders2015.html")
    try:
        learn_after_crawl(c, crawl(c, Site(), max_pages=80), st, NOW)   # a deep crawl tries it again
    finally:
        LIVE.discard("https://cercind.gov.in/recent_orders2015.html")
    assert "https://cercind.gov.in/recent_orders2015.html" not in absent_year_seeds(st, NOW.date())


def test_outage_teaches_nothing():
    c, st = cerc(), {}
    learn_after_crawl(c, CrawlReport(pages_failed=15, optional_absent=["https://cercind.gov.in/recent_orders2014.html"]),
                      st, NOW)
    assert not absent_year_seeds(st, NOW.date())
