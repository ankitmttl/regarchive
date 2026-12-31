"""31-Dec: HERC's site is closed by the commission; UHBVN, a Haryana licensee, lists its own HERC petitions."""
import re
from pathlib import Path

from regscraper import crawl as cr
from regscraper.config import load

FIX = Path(__file__).parent / "fixtures" / "uhbvn_herc_petition.html"


def test_uhbvn_herc_petition_page_gives_its_herc_filings():
    c = next(x for x in load("config/commissions.yaml") if x.code == "herc")
    seeds = [s for s in c.seeds if s.source == "licensee:UHBVN"]
    assert [s.url for s in seeds] == ["https://www.uhbvn.org.in/web/portal/herc-petition"]
    assert seeds[0].max_depth == 0 and seeds[0].require and seeds[0].require_head
    assert {"uhbvn.org.in", "www.uhbvn.org.in"} <= seeds[0].hosts
    rx = re.compile(seeds[0].require, re.I)
    assert rx.search("BEFORE THE HARYANA ELECTRICITY REGULATORY COMMISSION AT PANCHKULA")
    assert not rx.search("Schedule of Tariff for supply of electricity, UHBVN")

    class Resp:
        content_type, insecure = "text/html", False
        url = seeds[0].url
        body = FIX.read_bytes()
        text = body.decode("utf-8", "replace")

    class F:
        def render(self, url):
            return Resp()

        def get(self, url, **k):
            return Resp()
    rep = cr.crawl(c, F(), seeds=seeds)
    docs = set(rep.candidates)
    assert any(u.endswith("HERC/2026/05_True_APR_ARR_2027_28.pdf") for u in docs)
    assert any(u.endswith("RA/04_FSA_2023_24.pdf") for u in docs)
    assert any(u.endswith("Petition_42_2013_06AG.pdf") for u in docs)
    assert all("uhbvn.org.in" in u for u in docs)
    assert all(rep.candidates[u].source == "licensee:UHBVN" for u in docs)
