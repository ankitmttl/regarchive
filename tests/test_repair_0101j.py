"""1-Jan (hosted slice 53099655568): HPERC 2025 read 86 % (216/251). The 35 missing numbers – 14, 15, 29, 30, 151,
173, 178, 181-199, 205, 208 – were almost exactly HPERC's review petitions of 2025 ("Review Petition No: 199 of
2025", file 199-25.pdf beside 198-25.pdf and 200-25.pdf): HPERC numbers review petitions in its one petition register,
so a review petition fills its number in the petition series. Counted as the petition series (like MPERC's SMPs);
HPERC 2025 86 -> 97 %, 2023 94 -> 99 %, 2026 93 -> 95 %. Filing numbers stay apart (a separate diary: they run to
~330 while petitions end near 250)."""
from pathlib import Path

from regscraper import extract as ex
from regscraper.completeness import SAME_SERIES, completeness

FIX = Path(__file__).parent / "fixtures"


def _rec(petitions, date="2025-08-26"):
    return {"status": "done", "petitions": petitions, "order_date": date, "discovered": "2025-09-01"}


def test_hperc_review_petition_fills_its_register_number():
    head = (FIX / "hperc_review_199_2025_head.txt").read_text()
    review = ex.petitions_for(head, "")
    assert review[0] == "REVIEWPETITION 199/2025"
    recs = [_rec(["PETITION 197/2025"]), _rec(["PETITION 198/2025"]), _rec(["PETITION 200/2025"]), _rec(review)]
    before = completeness(recs, range(2025, 2026))[2025]
    after = completeness(recs, range(2025, 2026), alias=SAME_SERIES["hperc"])[2025]
    assert before["series"] == after["series"] == "PETITION"
    assert after["with_document"] == before["with_document"] + 1


def test_filings_and_other_commissions_unchanged():
    assert "FILING" not in SAME_SERIES["hperc"]
    assert "REVIEWPETITION" not in SAME_SERIES.get("cerc", {})
