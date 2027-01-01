"""1-Jan: MERC's second MSEDCL seed www.mahadiscom.in/en/petitions-filed-by-msedcl/ answered 404. The site's page
sitemap (hosted runs 53069245081 / 53070400974) lists a page per tariff petition – the MYT 2024 petition and the
MYT review petition in Case 75 of 2025 – and tariff-details links MERC's tariff orders. They are read on their
own (depth 0: the pages carry the whole site menu), each file kept only if it opens before MERC."""
import re
from pathlib import Path

from regscraper import crawl as cr
from regscraper.config import load

FIX = Path(__file__).parent / "fixtures"
PAGES = {
    "https://www.mahadiscom.in/en/myt-2024-petition-2/": (FIX / "msedcl_myt2024.html").read_text("utf-8"),
    "https://www.mahadiscom.in/en/consumer/tariff-details/": (FIX / "msedcl_tariff_details.html").read_text("utf-8"),
}


def _merc():
    return next(x for x in load("config/commissions.yaml") if x.code == "merc")


def _www_seeds():
    return [s for s in _merc().seeds if s.source == "licensee:MSEDCL" and "www.mahadiscom.in" in s.url]


def test_dead_seed_replaced_by_petition_pages_at_depth0():
    urls = [s.url for s in _merc().seeds]
    assert "https://www.mahadiscom.in/en/petitions-filed-by-msedcl/" not in urls
    assert "https://portal.mahadiscom.in/custom/petitions-filed-by-msedcl.php" in urls
    www = _www_seeds()
    assert {s.url for s in www} >= set(PAGES)
    for s in www:
        assert s.max_depth == 0 and s.require_head and not s.render
        assert re.search(s.require, "BEFORE THE MAHARASHTRA ELECTRICITY REGULATORY COMMISSION", re.I)
        assert not re.search(s.require, "MSEDCL CSR Policy, 20th November 2026", re.I)


def test_petition_pages_yield_petition_and_tariff_order():
    class Resp:
        content_type, insecure = "text/html", False

        def __init__(self, url, text):
            self.url, self.text, self.body = url, text, text.encode()

    calls = []

    class F:
        def get(self, url, **k):
            calls.append(url)
            if url in PAGES:
                return Resp(url, PAGES[url])
            raise cr.FetchError("http_404") if hasattr(cr, "FetchError") else RuntimeError("404")

    seeds = [s for s in _www_seeds() if s.url in PAGES]
    rep = cr.crawl(_merc(), F(), seeds=seeds)
    got = set(rep.candidates)
    assert ("https://www.mahadiscom.in/wp-content/uploads/2025/01/"
            "1.-MSEDCL-MYT-Petition_5th-Control-Period-21-Jan.pdf") in got
    assert ("https://www.mahadiscom.in/wp-content/uploads/2026/07/"
            "Tariff-Order_Case-No.-75-of-2025-dated-25th-March-2026.pdf") in got
    # depth 0: no menu page of the site is followed
    assert set(calls) <= set(PAGES)
    assert all(c.source == "licensee:MSEDCL" for c in rep.candidates.values())
