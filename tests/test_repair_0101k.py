"""1-Jan (hosted slice 53104183962, first on v10): 265 archived CERC documents were still dated before the year of
their own petition. Four gaps in reading the head's date (v11):
- bilingual heads put the own-date label after a slash – "आदेश दिनांक/ Date of Order 19th of November, 2026" – which
  was not taken as a label, so the tender "dated 28.06.2024" in the subject won (94/AT/2026, 457/AT/2025);
- "Date of Order: 4 .11.2026" (a space before the first dot, 209/TT/2026) was not read as a date;
- "Date of Order: 23rd August , 2026" (a space before the comma, 12/SM/2026) was not read as a date;
- a CERC record of proceedings covering several petitions sets out each subject ("PPA dated 1.5.2024") before its one
  "Date of Hearing :" label, 6–12k characters in – past the 6,000-character head (188/MP/2026 and Anr.)."""
import datetime as dt
from pathlib import Path

from regscraper import extract as ex
from regscraper import pipeline
from regscraper.store import Archive

FIX = Path(__file__).parent / "fixtures"


def _t(name: str) -> str:
    return (FIX / name).read_text()


def test_own_label_after_slash_in_bilingual_head():
    assert ex.order_date(_t("cerc_order_94_at_2026_head.txt")) == dt.date(2026, 11, 19)  # not tender 28.06.2024


def test_space_before_first_dot():
    assert ex.order_date(_t("cerc_order_209_tt_2026_head.txt")) == dt.date(2026, 11, 4)
    # lists of numbered items still never read as dates
    assert ex.find_dates("items 1. 2. 2024 and 3. 4. 2025") == []


def test_space_before_comma_in_word_date():
    assert ex.order_date(_t("cerc_order_12_sm_2026_head.txt")) == dt.date(2026, 8, 23)
    assert [d for _, d in ex.find_dates("March2026 and 5 March2026")] == []


def test_hearing_label_deep_in_multi_petition_rop():
    text = _t("cerc_rop_188_mp_2026_head.txt")
    assert text.find("Date of Hearing") > 6000
    assert ex.doc_date(text, "") == dt.date(2026, 7, 9)   # not PPA 1.5.2024
    # an own-date label in the head still wins over a later hearing label
    assert ex.head_date("Date of Order : 30.4.2024\n" + "x" * 7000 + "\nDate of Hearing : 12.6.2024\n") \
        == dt.date(2024, 4, 30)


def test_reparse_v10_record(tmp_path):
    arc = Archive(tmp_path / "data")
    rec = {"id": "c1", "commission": "cerc", "status": "done", "parsed_v": 10, "kind": "rop",
           "url": "https://cercind.gov.in/2026/ROP/188-MP-2026-Anr_090726.pdf", "discovered": "2026-12-20T00:00Z",
           "order_date": "2024-05-01", "petitions": ["188/MP/2026"], "sha256": "ee" * 32}
    rec["text_path"] = arc.write_text(rec, _t("cerc_rop_188_mp_2026_head.txt"))
    arc.upsert(rec)
    pipeline.reparse_stale(arc)
    assert arc.records["c1"]["order_date"] == "2026-07-09"
    assert arc.records["c1"]["parsed_v"] == ex.PARSER_VERSION
