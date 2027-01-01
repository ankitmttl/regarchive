"""1-Jan (slice 53114127111): CERC hearing schedules were dated by a PPA or letter their table cites
("dated 12.08.2025" in the Advance Hearing Schedule for September 2026) - 186 of 394 dated in another year.
A "Hearing Schedule for the month of <Month>, <Year>" is dated by its first hearing date in that month."""
import datetime as dt
from pathlib import Path

from regscraper import extract as ex
from regscraper import pipeline
from regscraper.store import Archive

FIX = Path(__file__).parent / "fixtures"
LATEST = dt.date(2027, 1, 8)


def test_advance_schedule_dated_by_first_hearing():
    text = (FIX / "cerc_hearing_schedule_av_sep_2026_head.txt").read_text()
    assert ex.schedule_date(text, latest=LATEST) == dt.date(2026, 9, 3)
    assert ex.doc_date(text, "", latest=LATEST) == dt.date(2026, 9, 3)


def test_weekly_schedule_dated_by_range_start():
    text = (FIX / "cerc_hearing_schedule_wk_dec_2026_head.txt").read_text()
    assert ex.doc_date(text, "", latest=LATEST) == dt.date(2026, 12, 14)


def test_schedule_without_dates_is_first_of_month():
    assert ex.schedule_date("Hearing Schedule for the month of January 2027 (Advance)\nNo hearings.",
                            latest=LATEST) == dt.date(2027, 1, 1)


def test_advance_schedule_beyond_latest_is_capped():
    text = "Advance Hearing Schedule for the month of March, 2027\n3.3.2027  1. 12/MP/2027"
    assert ex.schedule_date(text, latest=LATEST) == LATEST


def test_orders_untouched():
    assert ex.schedule_date("Date of Order: 1st January, 2027\nthe hearing schedule for the month of May, 2026",
                            latest=LATEST) is None
    assert ex.PARSER_VERSION >= 12


def test_reparse_v11_schedule_record(tmp_path):
    arc = Archive(tmp_path / "data")
    rec = {"id": "s1", "commission": "cerc", "status": "done", "parsed_v": 11, "kind": "notice",
           "url": "https://cercind.gov.in/2026/hearing_schedule/AV-SepV16.pdf", "discovered": "2026-09-28T00:00Z",
           "title": "Advance Cause List Last modified: 28.09.2026 3:50PM",
           "order_date": "2025-08-12", "petitions": ["433/MP/2026"], "sha256": "ab" * 32}
    rec["text_path"] = arc.write_text(rec, (FIX / "cerc_hearing_schedule_av_sep_2026_head.txt").read_text())
    arc.upsert(rec)
    other = {"id": "o1", "commission": "cerc", "status": "done", "parsed_v": 11, "kind": "order",
             "url": "https://cercind.gov.in/2026/orders/1-MP-2026.pdf", "discovered": "2026-09-28T00:00Z",
             "order_date": "2026-05-01", "petitions": ["1/MP/2026"], "sha256": "cd" * 32}
    arc.upsert(other)   # no text: an order is not re-read for v12
    pipeline.reparse_stale(arc)
    assert arc.records["s1"]["order_date"] == "2026-09-03"
    assert arc.records["o1"]["order_date"] == "2026-05-01"
    assert arc.records["s1"]["parsed_v"] == arc.records["o1"]["parsed_v"] == ex.PARSER_VERSION
