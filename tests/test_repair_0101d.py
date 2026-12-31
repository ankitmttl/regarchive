"""1-Jan: Tata Power's /regulatory/Regulatory-Files serves no file links in its HTML (built by script); rendered
(hosted diagnostic run 53048721655) it lists ~140 PDFs, among them its licence petitions before MERC. A licensee
seed with `render: true` reads its own page through the browser; other licensee seeds stay plain fetches."""
from pathlib import Path

from regscraper import crawl as cr
from regscraper.config import load

FIX = Path(__file__).parent / "fixtures"
RENDERED = (FIX / "tatapower_regulatory_files_rendered.html").read_text("utf-8", "replace")
SERVED = "<html><head><title>Regulatory Files</title></head><body><div id='root'></div></body></html>"


def _merc():
    return next(x for x in load("config/commissions.yaml") if x.code == "merc")


def test_tata_power_seed_is_rendered_depth0_and_requires_merc():
    seeds = [s for s in _merc().seeds if s.source == "licensee:Tata Power"]
    assert len(seeds) == 1
    s = seeds[0]
    assert s.render and s.max_depth == 0 and s.require_head
    assert "www.tatapower.com" in s.hosts
    import re
    assert re.search(s.require, "BEFORE THE MAHARASHTRA ELECTRICITY REGULATORY COMMISSION, MUMBAI", re.I)
    assert all(not x.render for x in _merc().seeds if x.source != "licensee:Tata Power")


def test_rendered_seed_finds_merc_petitions():
    seeds = [s for s in _merc().seeds if s.source == "licensee:Tata Power"]
    calls = []

    class Resp:
        content_type, insecure = "text/html", False

        def __init__(self, url, text):
            self.url, self.text, self.body = url, text, text.encode()

    class F:
        def render(self, url):
            calls.append(("render", url))
            return Resp(url, RENDERED)

        def get(self, url, **k):
            calls.append(("get", url))
            return Resp(url, SERVED)
    rep = cr.crawl(_merc(), F(), seeds=seeds)
    assert calls == [("render", "https://www.tatapower.com/regulatory/Regulatory-Files")]
    urls = set(rep.candidates)
    assert len(urls) > 100
    assert ("https://www.tatapower.com/regulatory/license-area-maharashtra/fy-2024-2025/"
            "tata-power-company-limited-petition-for-pune-la-18-03-25.pdf") in urls
    assert all(c.source == "licensee:Tata Power" for c in rep.candidates.values())
