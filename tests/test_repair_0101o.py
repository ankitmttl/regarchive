"""1-Jan (slice 53133202697): MPERC daily orders dated by a PPA, notification or regulation their subject cites.
MPERC daily-order heads label their own date "(Date of Daily Order: 30th July’ 2025)" – "Daily" between "Date of"
and "Order" was not an own-date label, and "July’ 2025" (apostrophe after the month) was not read as a date; the
hearing label reads "Date of Motion Hearing". The file names carry the date too ("…_DO_30_07_2025.pdf").
PARSER_VERSION 14."""
import datetime as dt
from pathlib import Path

from regscraper import extract as ex
from regscraper import pipeline
from regscraper.store import Archive

FIX = Path(__file__).parent / "fixtures"
LATEST = dt.date(2027, 1, 8)


def test_daily_order_label():
    text = (FIX / "mperc_do_14_2025_head.txt").read_text()
    assert ex.own_date(text, latest=LATEST) == dt.date(2025, 7, 30)
    assert ex.doc_date(text, "", latest=LATEST) == dt.date(2025, 7, 30)   # not the GOI notification of 4.12.2024


def test_motion_hearing_label():
    text = (FIX / "mperc_do_58_2026_head.txt").read_text()
    assert ex.doc_date(text, "", latest=LATEST) == dt.date(2026, 11, 11)  # not the tariff period from 01.04.2025
    assert ex.hearing_date("(Date of Motion Hearing: 11th November’ 2026)", latest=LATEST) == dt.date(2026, 11, 11)


def test_apostrophe_after_month():
    assert [d for _, d in ex.find_dates("11th June’ 2025")] == [dt.date(2025, 6, 11)]
    assert [d for _, d in ex.find_dates("11th June' 2025")] == [dt.date(2025, 6, 11)]
    assert ex.find_dates("June’s 2025 figures") == []


def test_interim_and_final_order_labels():
    assert ex.own_date("(Date of Final Order: 3rd March, 2026)", latest=LATEST) == dt.date(2026, 3, 3)
    assert ex.own_date("Date of Interim Order: 05.02.2026", latest=LATEST) == dt.date(2026, 2, 5)
    # JERC-UT appeal 239/2025: the interim order's date yields to the order's own
    head = "Date of Video Conferencing: 28.07.2025,\nDate of Interim Order:09.09.2025\nDate of Order: 09.10.2025\n"
    assert ex.own_date(head, latest=LATEST) == dt.date(2025, 10, 9)


def test_url_date_underscored():
    u = "https://mperc.in/uploads/hearing_document/MPERC_PNo_14_2025_DO_30_07_2025.pdf"
    assert ex.url_date(u) == dt.date(2025, 7, 30)
    assert ex.url_date("https://mperc.in/x/MPERC_PNo_04_2026_Final_Order_29_05_2026.pdf") == dt.date(2026, 5, 29)
    # IA numbers "05_06_2026" before the labelled date are not a date
    assert ex.url_date("https://mperc.in/x/MPERC_PNo_10_2026_IA_No_05_06_2026_DO_27_02_2026.pdf") == dt.date(2026, 2, 27)
    assert ex.url_date("https://mperc.in/x/MPERC_PNo_22_2017_IA_05_06_2026.pdf") is None


def test_reparse_v13_records(tmp_path):
    arc = Archive(tmp_path / "data")
    do = {"id": "d1", "commission": "mperc", "status": "done", "parsed_v": 13, "kind": "notice",
          "url": "https://mperc.in/uploads/hearing_document/MPERC_PNo_14_2025_DO_30_07_2025.pdf",
          "discovered": "2026-12-17T12:09Z", "order_date": "2024-12-04", "petitions": ["PETITION 14/2025"],
          "sha256": "ab" * 32}
    do["text_path"] = arc.write_text(do, (FIX / "mperc_do_14_2025_head.txt").read_text())
    arc.upsert(do)
    pipeline.reparse_stale(arc)
    assert arc.records["d1"]["order_date"] == "2025-07-30"
    assert arc.records["d1"]["parsed_v"] == ex.PARSER_VERSION >= 14
