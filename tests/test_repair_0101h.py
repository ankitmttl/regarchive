"""1-Jan (hosted slice 53082021846): UERC's suo motu order in Petition 15 of 2026 (PDF dated "Date of Order:
October 23, 2026") was archived as 2025-04-11 – the date of the tariff order it cites in its subject line. The
order-date parser took the first cue followed by a date ("Order dated", "Date of Hearing", "dated", …), so any
head that cites an order or gives the hearing date before the order date got the wrong date. Checked on the
archive: ~4,750 documents (CERC 1,741, DERC 780, UERC 510, MPERC 360, PSERC 333, HPERC 330, JERC-UT 298, OERC
230, …), nearly all hearing-date-first heads. A date the head labels as the order's own ("Date of Order: …",
"(Date of order 12th January, 2012)", "Decided on: …") now wins; PARSER_VERSION 9 corrects archived records."""
import datetime as dt
from pathlib import Path

from regscraper import extract as ex
from regscraper.pipeline import reparse_stale
from regscraper.store import DONE, Archive

FIX = Path(__file__).parent / "fixtures"


def _t(name):
    return (FIX / name).read_text()


def test_own_label_beats_cited_order_and_hearing_date():
    assert ex.order_date(_t("uerc_suo_motu_15_2026_head.txt")) == dt.date(2026, 10, 23)  # not 11.04.2025 (cited)
    assert ex.order_date(_t("cerc_hearing_then_order_head.txt")) == dt.date(2016, 5, 23)  # not hearing 14.03.2016
    assert ex.order_date(_t("hperc_decided_on_head.txt")) == dt.date(2025, 4, 19)  # "Decided on:", not heard on


def test_cited_dates_in_running_text_are_not_labels():
    # APTEL: "the date of the Order 28.5.2009" (the order appealed); KSERC: a line-wrapped "decided on 14.07.2022"
    assert ex.own_date(_t("aptel_cited_date_of_order.txt")) is None
    assert ex.order_date(_t("aptel_cited_date_of_order.txt")) == dt.date(2010, 7, 19)
    assert ex.own_date(_t("kserc_decided_on_in_text.txt")) is None
    assert ex.own_date("the Order shall take effect from the date of order i.e. 1.4.2026") is None
    assert ex.own_date("(Date of order 12th January, 2012)") == dt.date(2012, 1, 12)
    assert ex.own_date("Respondent Date of Order -13.8.2026 Quorum") == dt.date(2026, 8, 13)


def test_reparse_corrects_archived_date_once(tmp_path):
    arc = Archive(tmp_path / "data")
    rec = {"id": "u1", "commission": "uerc", "status": DONE, "parsed_v": 8, "discovered": "2026-12-20T09:05Z",
           "url": "https://cdnbbsr.s3waas.gov.in/x/uploads/2026/10/20261023174446247.pdf",
           "order_date": "2025-04-11", "petitions": ["PETITION 15/2026"], "sha256": "cc" * 32}
    rec["text_path"] = arc.write_text(rec, _t("uerc_suo_motu_15_2026_head.txt"))
    keep = {"id": "a1", "commission": "aptel", "status": DONE, "parsed_v": 8, "discovered": "2026-12-20T09:05Z",
            "url": "https://aptel.gov.in/x.pdf", "order_date": "2010-07-19", "petitions": ["IA 88/2010"],
            "sha256": "dd" * 32}
    keep["text_path"] = arc.write_text(keep, _t("aptel_cited_date_of_order.txt"))
    arc.upsert(rec)
    arc.upsert(keep)
    assert reparse_stale(arc) == 1
    assert arc.records["u1"]["order_date"] == "2026-10-23"
    assert arc.records["u1"]["petitions"] == ["PETITION 15/2026"]
    assert arc.records["a1"]["order_date"] == "2010-07-19"
    assert arc.records["u1"]["parsed_v"] == ex.PARSER_VERSION
    assert reparse_stale(arc) == 0
