"""1-Jan (hosted slices 53090928838, 53095307435): after the v9 re-parse ~5,000 archived CERC documents were still
dated before the year of their own petition – "78-MP-2023_281123.pdf", the ROP of the 28.11.2023 hearing, was dated
2021-08-20. CERC ROP heads cite the PPA or letter the petition is about in the subject line ("Power Purchase
Agreement dated 20.8.2021") before "Date of Hearing : 28.11.2023", and the first "dated" cue won. An order or ROP is
never dated before its own labelled hearing date, so that date now wins over an earlier one (v10). Also "Date of
Order: 10th of January, 2020" was not read as a date at all ("10th of January")."""
import datetime as dt
from pathlib import Path

from regscraper import extract as ex
from regscraper import pipeline
from regscraper.store import Archive

FIX = Path(__file__).parent / "fixtures"


def _t(name: str) -> str:
    return (FIX / name).read_text()


def test_rop_dated_by_its_hearing_not_the_ppa_it_cites():
    assert ex.order_date(_t("cerc_rop_186_mp_2026_head.txt")) == dt.date(2026, 8, 4)   # not 1.2.2024 (cited)
    assert ex.order_date(_t("cerc_rop_78_mp_2023_head.txt")) == dt.date(2023, 11, 28)  # not PPA 20.8.2021


def test_day_of_month_word_date():
    assert ex.order_date(_t("cerc_order_236_mp_2017_head.txt")) == dt.date(2020, 1, 10)
    assert [d for _, d in ex.find_dates("Date of Order: 10th of January, 2020")] == [dt.date(2020, 1, 10)]


def test_own_label_still_wins_and_later_dates_kept():
    # an order heard earlier and dated by its own label keeps the label
    head = "Petition No. 5/MP/2024\nDate of Hearing : 12.3.2024\nDate of Order : 30.4.2024\n"
    assert ex.order_date(head) == dt.date(2024, 4, 30)
    # a first cue dated after the hearing is kept
    head = "Petition No. 5/MP/2024\nOrder dated 30.4.2024\nDate of Hearing : 12.3.2024\n"
    assert ex.order_date(head) == dt.date(2024, 4, 30)
    # "heard on" in running text is not a label
    assert ex.hearing_date("the matter was finally heard on 12.3.2024 and reserved") is None


def test_reparse_moves_rop_to_its_hearing_date(tmp_path):
    arc = Archive(tmp_path / "data")
    rec = {"id": "c1", "commission": "cerc", "status": "done", "parsed_v": 9, "kind": "rop",
           "url": "https://cercind.gov.in/2023/ROP/78-MP-2023_281123.pdf", "discovered": "2026-12-20T00:00Z",
           "order_date": "2021-08-20", "petitions": ["78/MP/2023"], "sha256": "dd" * 32}
    rec["text_path"] = arc.write_text(rec, _t("cerc_rop_78_mp_2023_head.txt"))
    arc.upsert(rec)
    pipeline.reparse_stale(arc)
    assert arc.records["c1"]["order_date"] == "2023-11-28"
    assert arc.records["c1"]["parsed_v"] == ex.PARSER_VERSION


def test_petition_years_after_discovery_are_not_counted():
    from regscraper.completeness import completeness
    recs = [{"status": "done", "discovered": "2026-12-20T00:00Z", "order_date": "2026-03-18",
             "petitions": ["PETITION 22/2017", "PETITION 22/2027"]},
            {"status": "done", "discovered": "2026-12-20T00:00Z", "order_date": "2026-05-01",
             "petitions": ["PETITION 3/2026"]}]
    res = completeness(recs, range(2017, 2028))
    assert 2027 not in res and 2026 in res and 2017 in res
