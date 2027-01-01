"""1-Jan 19:23 repair (v17): SSERC numbers its cases "P-NN/<type>/YYYY" – CERC_PET read "P-01/PDS/2026" but not a
mixed-case type ("Adjudicating Case No. P-02/Adj/2023", "CASE NO. P-01/Adj OF 2023") or a two-part one (listing row
"P-01/MYT/PDS/2023"), so those orders had no petition. Archived records without a petition are re-read once."""
from pathlib import Path

from regscraper import extract as ex

FIX = Path(__file__).parent / "fixtures"


def test_sserc_adjudication_heads():
    assert ex.petitions((FIX / "sserc_adj_p02_2023_head.txt").read_text())[:1] == ["2/ADJ/2023"]
    assert ex.petitions((FIX / "sserc_adj_p01_2023_head.txt").read_text())[:1] == ["1/ADJ/2023"]


def test_sserc_two_part_type_from_listing_row():
    row = "3 | P-01/MYT/PDS/2023 | 13-03-2024 | Tariff Order FY 2024-2025 For Power Department, Government Of Sikkim |"
    assert ex.petitions_for("ORDER ON TRUE UP FOR THE F.Y. 2022-23", row) == ["1/MYT-PDS/2023"]


def test_sserc_existing_and_not_petitions():
    assert ex.petitions("1 | P-01/PDS/2026 | 30-06-2026 | Tariff") == ["1/PDS/2026"]     # unchanged
    assert ex.petitions("Notification No. 01/SSERC/CB/2012") == []                       # a regulation number
    assert ex.petitions("P-01/SSERC/CB/2012") == []
    assert ex.petitions("Ref. 540/Accs/2011") == []                                      # no "P-"


def test_parser_version():
    assert ex.PARSER_VERSION >= 17
