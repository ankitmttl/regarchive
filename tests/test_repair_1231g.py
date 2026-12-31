"""31-Dec: MERC forbids crawling; BEST, a Mumbai licensee, lists MERC's orders and its own MERC petitions."""
from pathlib import Path

from regscraper import crawl as cr
from regscraper.config import load

FIX = Path(__file__).parent / "fixtures" / "best_regulatory_matters.html"


def test_best_regulatory_page_gives_merc_orders():
    c = next(x for x in load("config/commissions.yaml") if x.code == "merc")
    seeds = [s for s in c.seeds if s.source == "licensee:BEST"]
    assert [s.url for s in seeds] == ["https://www.bestundertaking.com/regulatory-matters.asp"]
    assert seeds[0].max_depth == 0 and seeds[0].require and seeds[0].require_head
    assert {"bestundertaking.com", "www.bestundertaking.com"} <= seeds[0].hosts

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
    assert any(u.endswith("MERC-MYT-Order-Dated-28.03.2025in-CaseNo-207of2024-BEST.pdf") for u in docs)
    assert any(u.endswith("MERCOrderinCaseNo212of2022forBEST.pdf") for u in docs)
    assert any(u.endswith("Full-Petition-207.pdf") for u in docs)
    # relative links resolve on the licensee's host; nothing off it is queued
    assert all("bestundertaking.com" in u for u in docs)
