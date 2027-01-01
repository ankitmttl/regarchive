"""2-Jan 23:23 repair (v18): OERC's orders on non-compliance of grievance-forum orders cite the forum's own case
("the Learned GRF, Khordha which was registered as C.C. Case No.325 of 2022", "before Learned GRF, Rourkela and vide
order dated 19.09.2022 in Case No.552 of 2022"). Those numbers were read as OERC cases, so OERC's 2022 looked 325
cases long (115 real) after slice 53204512183. A forum's "Case No." is no longer taken; the Commission's own case
named after a forum ("remanded to the learned GRF ... by the Commission, vide order ... in Case No.71 of 2024") is."""
from pathlib import Path

from regscraper import extract as ex

FIX = Path(__file__).parent / "fixtures"


def test_oerc_cc_case_of_grf_is_not_a_commission_case():
    pets = ex.petitions((FIX / "oerc_c22_2024_head.txt").read_text())
    assert pets[0] == "CASE 22/2024"
    assert "CASE 325/2022" not in pets


def test_oerc_grf_case_without_cc_prefix():
    pets = ex.petitions((FIX / "oerc_c129_2023_head.txt").read_text())
    assert pets == ["CASE 129/2023"]


def test_commission_case_after_forum_is_kept():
    pets = ex.petitions((FIX / "oerc_c56_2025_head.txt").read_text())
    assert pets[0] == "CASE 56/2025"
    assert "CASE 71/2024" in pets and "CASE 32/2024" not in pets


def test_cgrf_forms():
    assert ex.petitions("order passed by the Consumer Grievance Redressal Forum (CGRF), Goa, in Case No. 17/2025") == []
    assert ex.petitions("passed by CGRF, Samastipur in Case No. 52/2025") == []
    assert ex.petitions("in C. C. Case No.157 of 2024") == []


def test_forum_in_regulation_title_and_plain_cases_unchanged():
    t = ("(Consumer Grievance Redressal Forum, Electricity Ombudsman and Consumer Advocacy) (4th Amendment) "
         "Regulations, 2025 No.-BERC-Case No. 40/2025")
    assert ex.petitions(t) == ["CASE 40/2025"]
    assert ex.petitions("HPERC (CGRF and Electricity Ombudsman) Regulations, 2013 ... Case No. 10/2025") == ["CASE 10/2025"]
    assert ex.petitions("Case No. 104 of 2025. The GRF, Dhenkanal had heard it.") == ["CASE 104/2025"]
    assert ex.petitions("Appeal No. 223/2024 against the order of the CGRF") == ["APPEAL 223/2024"]


def test_parser_version():
    assert ex.PARSER_VERSION >= 18


def test_reparse_drops_forum_case_once(tmp_path):
    from regscraper.pipeline import reparse_stale
    from regscraper.store import DONE, Archive
    arc = Archive(tmp_path / "data")
    rec = {"id": "o1", "commission": "oerc", "status": DONE, "parsed_v": 17, "discovered": "2027-01-01T21:48Z",
           "url": "http://www.orierc.org/ORDERS/2023/C-129-2023.PDF", "order_date": "2023-11-20",
           "petitions": ["CASE 129/2023", "CASE 552/2022"], "sha256": "ab" * 32}
    rec["text_path"] = arc.write_text(rec, (FIX / "oerc_c129_2023_head.txt").read_text())
    arc.upsert(rec)
    assert reparse_stale(arc) == 1
    assert arc.records["o1"]["petitions"] == ["CASE 129/2023"]
    assert arc.records["o1"]["parsed_v"] == ex.PARSER_VERSION
    assert reparse_stale(arc) == 0
