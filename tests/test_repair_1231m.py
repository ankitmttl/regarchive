"""31-Dec: NERC forbids crawling (robots.txt Disallow: /); the Nagaland Gazette (govtpress.nagaland.gov.in)
publishes its notifications, one PDF per fortnightly issue page."""
import re
from pathlib import Path

from regscraper import crawl as cr
from regscraper.config import load

FIX = Path(__file__).parent / "fixtures"


def test_nagaland_gazette_issues_reach_their_pdfs():
    c = next(x for x in load("config/commissions.yaml") if x.code == "nerc")
    seeds = [s for s in c.seeds if s.source == "licensee:Nagaland Gazette"]
    assert [s.url for s in seeds] == ["https://govtpress.nagaland.gov.in/egazette-latest/"]
    assert seeds[0].max_depth == 1 and not seeds[0].require_head
    rx = re.compile(seeds[0].require, re.I)
    assert rx.search("NAGALAND ELECTRICITY\nREGULATORY COMMISSION\nNOTIFICATION")
    assert not rx.search("Nagaland Pollution Control Board")

    class Resp:
        content_type, insecure = "text/html", False

        def __init__(self, url):
            self.url = url
            name = "nagaland_egazette_issue.html" if re.search(r"/egazette-\d", url) else "nagaland_egazette_latest.html"
            self.body = (FIX / name).read_bytes()
            self.text = self.body.decode("utf-8", "replace")

    class F:
        def render(self, url):
            return Resp(url)

        def get(self, url, **k):
            return Resp(url)
    rep = cr.crawl(c, F(), seeds=seeds)
    docs = set(rep.candidates)
    assert "https://govtpress.nagaland.gov.in/wp-content/uploads/2026/12/15-December-Gb_compressed.pdf" in docs
    assert all(u.startswith("https://govtpress.nagaland.gov.in/") for u in docs)
    assert all(rep.candidates[u].source == "licensee:Nagaland Gazette" for u in docs)
