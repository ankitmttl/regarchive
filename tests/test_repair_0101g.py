"""1-Jan (hosted slice 53072575521): UERC 2025 read 60 % (57/95) – petitions 2–25 and 80–90/2025 had no document.
They are the tariff petitions (Business Plan, MYT, true-up) of UPCL, PTCUL, UJVN, SLDC and the generators, and
UERC's tariff orders dispose of them, but those orders open with long title pages and contents: the petition is
named only in the background section, tens of thousands of characters in, always as a definition –
"filed Application (Petition No. 92 of 2025 and hereinafter referred to as “Petition”)". Only the first 6,000
characters were searched, so 70 archived UERC orders carried no petition at all. Such a definition names the
petition the order itself is about (an order cited in passing is never "hereinafter referred to as … Petition"),
so it is now read from the whole text when the head and the listing row give none."""
from pathlib import Path

from regscraper import extract as ex

FIX = Path(__file__).parent / "fixtures"
PTCUL = (FIX / "uerc_ptcul_tariff_2026_27.txt").read_text()
UPCL = (FIX / "uerc_upcl_myt_2025_26.txt").read_text()


def test_head_alone_finds_nothing():
    assert ex.petitions_for(PTCUL[:6000], "") == []
    assert ex.petitions_for(UPCL[:6000], "") == []


def test_defined_petition_is_read_from_the_whole_text():
    assert ex.petitions_for(PTCUL[:6000], "", text=PTCUL) == ["PETITION 92/2025"]
    # Business Plan and MYT petitions both; the 2023 petition cited in passing is not taken
    assert ex.petitions_for(UPCL[:6000], "", text=UPCL) == ["PETITION 5/2025", "PETITION 4/2025"]


def test_head_or_row_still_wins():
    assert ex.petitions_for("Petition No. 7 of 2026", "", text=PTCUL) == ["PETITION 7/2026"]
    assert ex.petitions_for("", "3 | 12/2026 | 01-01-2026 | x", text=PTCUL) == ["CASE 12/2026"]


def test_only_a_definition_counts():
    t = "the Commission in its Order (Petition No. 35 of 2023) and in Petition No. 50 of 2024 held"
    assert ex.defined_petitions(t) == []
    t = "Order dated 1.4.2024 (Petition No. 9 of 2024 hereinafter referred to as the “Tariff Order”)"
    assert ex.defined_petitions(t) == []
    t = "filed the Petition (Petition No. 05 of 2026 and hereinafter referred to as “Petition”), giving"
    assert ex.defined_petitions(t) == ["PETITION 5/2026"]


def test_parser_version_bumped_for_reparse():
    assert ex.PARSER_VERSION >= 8
