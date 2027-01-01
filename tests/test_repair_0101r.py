"""1-Jan 15:22 repair (v15): a document whose opening 6,000 characters hold no date at all is dated by an own-date
label further in, or by the date its file name carries – only within a year of its listing's year. UERC's order in
Petitions 67-74/2026 (eight BESS tariff adoptions) puts "Date of Order: September 30, 2026" 7,200 characters in;
CERC's combined RoP "Comb-33-TT-2026_270826.pdf" carries its date only in the file name. An undated document counts
in its listing's year in the completeness report."""
import datetime as dt
from pathlib import Path

from regscraper import extract as ex
from regscraper.completeness import completeness

FIX = Path(__file__).parent / "fixtures" / "uerc_bess_67_74_2026_head.txt"


def test_deep_own_date_label_when_head_has_no_date():
    # the fixture is the order's head; its closing signature block carries no date
    text = FIX.read_text() + "\n" + "The petitions are disposed of accordingly.\n" * 150 + "(Chairman)\n"
    assert ex.head_date(text) is None
    assert ex.doc_date(text, "", year_hint=2026, latest=dt.date(2026, 12, 27)) == dt.date(2026, 9, 30)


def test_file_name_date_when_text_has_none():
    url = "https://cercind.gov.in/2026/ROP/Comb-33-TT-2026_270826.pdf"
    assert ex.doc_date("no date here", "", year_hint=2026, url=url) == dt.date(2026, 8, 27)


def test_fallbacks_need_the_listing_year():
    url = "https://cseb.example/051517_100904.pdf"
    assert ex.doc_date("no date here", "", year_hint=None, url=url) is None
    assert ex.doc_date("no date here", "", year_hint=2025, url=url) is None  # 2004 is far from the listing year
    deep = "x" * 7000 + "\nDate of Order: 24.08.2004\n"
    assert ex.doc_date(deep, "", year_hint=2025) is None


def test_head_date_still_wins():
    text = "Date of Order: 01.02.2026\n" + "x" * 7000 + "\nDate of Order: 30.09.2026\n"
    assert ex.doc_date(text, "", year_hint=2026, url="a_270826.pdf") == dt.date(2026, 2, 1)


def test_undated_document_owns_its_petitions_in_listing_year():
    pets = [f"PETITION {n}/2026" for n in range(67, 75)]
    recs = [{"status": "done", "petitions": pets, "year_hint": 2026, "discovered": "2026-12-20T09:05Z"}]
    got = completeness(recs, range(2026, 2027))[2026]
    assert got["with_document"] == 8
