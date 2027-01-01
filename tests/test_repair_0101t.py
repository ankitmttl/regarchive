"""1-Jan 17:22 repair (v16): a list of case numbers of one year – "Petition Nos. 4 and 5 of 2025" (UERC corrigendum),
"Clubbed Petition No. 07, 15 & 16 of 2025" (MPERC), "Case Nos.124, 128, 132 & 136 of 2025" (OERC), "O. P. Nos. 21 and
22 of 2025" (TGERC) – was not read: only its last number is followed by the year. Ranges of cases, O.P.s, appeals and
misc. applications ("Misc. Application Nos. 30 to 39 of 2026", UERC) were read only for petitions. Archived records
are re-read once (parsed_v < 16)."""
from pathlib import Path

from regscraper import extract as ex
from regscraper.completeness import completeness
from regscraper.pipeline import reparse_stale
from regscraper.store import DONE, Archive

FIX = Path(__file__).parent / "fixtures"


def _t(name):
    return (FIX / name).read_text()


def test_petition_list_in_head():
    assert ex.petitions(_t("uerc_corrigendum_4_5_2025_head.txt")) == ["PETITION 4/2025", "PETITION 5/2025"]


def test_clubbed_list_comes_before_cited_petition():
    # the order's own clubbed petitions head it; SMP 45/2024 is only cited further down
    assert ex.petitions(_t("mperc_clubbed_7_15_16_2025_head.txt"))[:4] == [
        "PETITION 7/2025", "PETITION 15/2025", "PETITION 16/2025", "SMP 45/2024"]


def test_other_lists_and_ranges():
    assert ex.petitions("Case\nNos.124,\n128, 132 & 136 of 2025") == [
        "CASE 124/2025", "CASE 128/2025", "CASE 132/2025", "CASE 136/2025"]
    assert ex.petitions("O. P.\n    Nos. 21 and 22 of 2025") == ["OP 21/2025", "OP 22/2025"]
    assert ex.petitions("Review Petition Nos. 12 and 13 of 2022") == ["REVIEWPETITION 12/2022", "REVIEWPETITION 13/2022"]
    assert ex.petitions(_t("uerc_ma_30_39_2026_head.txt")) == [f"MA {n}/2026" for n in range(30, 40)]
    assert ex.petitions("Case No. 11 to 20 of 2022") == [f"CASE {n}/2022" for n in range(11, 21)]


def test_not_a_list():
    assert ex.petitions("Appeal Nos. 5 and 2 of 2020") == []          # not ascending
    assert ex.petitions("Regulation 98, 201, 202 and 203 of 2019") == []  # no case label
    assert ex.petitions("Petition No. 12 of 2024 and 13 of 2024") == ["PETITION 12/2024"]  # unchanged
    assert ex.petitions("Petition Nos. 47 to 56 of 2026")[:2] == ["PETITION 47/2026", "PETITION 48/2026"]


def test_reparse_reads_list_once(tmp_path):
    arc = Archive(tmp_path / "data")
    rec = {"id": "m1", "commission": "mperc", "status": DONE, "parsed_v": 15, "discovered": "2026-12-20T09:05Z",
           "url": "https://mperc.in/MPERC_Petition_7_15_16_2025_Final_Order_25_08_20253.pdf",
           "order_date": "2025-08-25", "petitions": ["SMP 45/2024"], "sha256": "ee" * 32}
    rec["text_path"] = arc.write_text(rec, _t("mperc_clubbed_7_15_16_2025_head.txt"))
    keep = {"id": "m2", "commission": "mperc", "status": DONE, "parsed_v": 15, "discovered": "2026-12-20T09:05Z",
            "url": "https://mperc.in/x.pdf", "order_date": "2025-08-25", "petitions": ["PETITION 9/2025"],
            "sha256": "ff" * 32}
    keep["text_path"] = arc.write_text(keep, "Petition No. 9 of 2025\nORDER\n(Date of Order: 25.08.2025)\n")
    arc.upsert(rec)
    arc.upsert(keep)
    assert reparse_stale(arc) == 1
    assert arc.records["m1"]["petitions"][:3] == ["PETITION 7/2025", "PETITION 15/2025", "PETITION 16/2025"]
    assert arc.records["m2"]["petitions"] == ["PETITION 9/2025"]
    assert arc.records["m1"]["parsed_v"] == ex.PARSER_VERSION
    assert reparse_stale(arc) == 0
    got = completeness(list(arc.records.values()), range(2025, 2026), alias={"SMP": "PETITION"})[2025]
    assert got["with_document"] == 4  # 7, 9, 15, 16
