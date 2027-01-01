"""1-Jan: MERC source MSPGCL (Mahagenco). robots.txt on www.mahagenco.in answers 404 (none). Regulatory-Petitions
lists its petitions before MERC (MYT Case 187/MY/2024, Bhusawal Unit 6 Case 195/2025) and Approved-Tariff links
MERC's MYT order in Case 187 of 2024 (hosted diagnostic run 53075937974). Both pages carry the whole site menu, so
they are read on their own (depth 0), and a file is kept only if it opens before MERC."""
import re
from pathlib import Path

from regscraper import crawl as cr
from regscraper.config import load

FIX = Path(__file__).parent / "fixtures"
PAGES = {
    "https://www.mahagenco.in/Regulatory-Petitions": (FIX / "mspgcl_petitions.html").read_text("utf-8"),
    "https://www.mahagenco.in/Approved-Tariff": (FIX / "mspgcl_tariff.html").read_text("utf-8"),
}


def _merc():
    return next(x for x in load("config/commissions.yaml") if x.code == "merc")


def _seeds():
    return [s for s in _merc().seeds if s.source == "licensee:MSPGCL"]


def test_mspgcl_seeds_depth0_with_merc_head_filter():
    ss = _seeds()
    assert {s.url for s in ss} == set(PAGES)
    for s in ss:
        assert s.max_depth == 0 and s.require_head and not s.render
        assert re.search(s.require, "BEFORE THE MAHARASHTRA ELECTRICITY REGULATORY COMMISSION, MUMBAI", re.I)
        assert not re.search(s.require, "Frequently Asked Questions – MAHAGENCO 2026", re.I)


def test_mspgcl_pages_yield_petition_and_myt_order():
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
            raise RuntimeError("404")

    rep = cr.crawl(_merc(), F(), seeds=_seeds())
    got = set(rep.candidates)
    assert "https://www.mahagenco.in/Content/File_pdf/MSPGCL_MYT_Order_No_187_of_2024.pdf" in got
    assert "https://www.mahagenco.in/uploade/Petition/CoveringLetterAffidavit_Petition.pdf" in got
    assert "https://www.mahagenco.in/uploade/Petition/Annexure_1to21.pdf" in got
    assert set(calls) == set(PAGES)  # depth 0: no menu page followed
    assert all(c.source == "licensee:MSPGCL" for c in rep.candidates.values())
