"""1-Jan (slice 53123112921): documents dated before their own petition's year (CERC 104, MPERC, DERC, UERC, APTEL).
- a "Date of Hearing :" label after a form feed (page break) was not read as a line start (CERC RoP 302/MP/2026);
- a RoP covering 30 petitions puts its hearing label 23k characters in, past the 16k span (202/MP/2023 and Ors.);
- a letter-spaced own date ("3 r d M a r c h , 2025", "11 th August 2005", "30thJune, 2017") was not read;
- a document of a petition is never dated before the petition's year when its file name carries a later date
  ("202-MP-2023_200126.pdf", "322-TD-2026 (IE-24.7.2026).pdf").
PARSER_VERSION 13."""
import datetime as dt
from pathlib import Path

from regscraper import extract as ex
from regscraper import pipeline
from regscraper.store import Archive

FIX = Path(__file__).parent / "fixtures"
LATEST = dt.date(2027, 1, 8)


def test_letter_spaced_own_date():
    text = (FIX / "cerc_312_at_2024_spaced_date_head.txt").read_text()
    assert ex.doc_date(text, "", latest=LATEST) == dt.date(2025, 3, 3)   # not the cited guidelines of 09.06.2023


def test_spaced_ordinal_suffix():
    text = (FIX / "uerc_6_2005_spaced_suffix_head.txt").read_text()
    assert ex.own_date(text[:6000], latest=LATEST) == dt.date(2005, 8, 11)
    assert ex.own_date("Date of Order: 30thJune, 2017\n\nIn the matter of", latest=LATEST) == dt.date(2017, 6, 30)


def test_spaced_date_only_after_label():
    assert ex.own_date("the Order 3 r d M a r c h , 2025", latest=LATEST) is None
    assert ex.own_date("Date of Order: see below\n3 r d M a r c h , 2025", latest=LATEST) is None


def test_hearing_label_after_form_feed():
    text = (FIX / "cerc_rop_302_mp_2026_formfeed_head.txt").read_text()
    assert "\f" in text
    assert ex.doc_date(text, "", latest=LATEST) == dt.date(2026, 8, 25)  # not the PPA of 13.10.2021


def test_hearing_label_23k_in():
    text = (FIX / "cerc_rop_202_mp_2023_long_head.txt").read_text()
    assert text.index("Date of Hearing") > 16000
    assert ex.doc_date(text, "", latest=LATEST) == dt.date(2026, 1, 20)  # not the PPA of 8.12.2021


def test_url_date():
    assert ex.url_date("https://cercind.gov.in/2026/ROP/202-MP-2023_200126.pdf") == dt.date(2026, 1, 20)
    assert ex.url_date("https://cercind.gov.in/SPN/322-TD-2026%20(IE-24.7.2026).pdf") == dt.date(2026, 7, 24)
    assert ex.url_date("https://cercind.gov.in/2026/ROP/302.pdf") is None
    assert ex.url_date("https://cercind.gov.in/2026/ROP/302-MP-2026_311299.pdf", latest=LATEST) is None


def test_petition_floor():
    url = "https://cercind.gov.in/SPN/322-TD-2026%20(IE-24.7.2026).pdf"
    # OCR read "21.7.2026" as "21.7.2021": the file name's newspaper date is taken
    assert ex.petition_floor(dt.date(2021, 7, 21), ["322/TD/2026"], url) == dt.date(2026, 7, 24)
    # a date from the petition's year on is kept; no petition or no date in the name: unchanged
    assert ex.petition_floor(dt.date(2026, 7, 21), ["322/TD/2026"], url) == dt.date(2026, 7, 21)
    assert ex.petition_floor(dt.date(2021, 7, 21), [], url) == dt.date(2021, 7, 21)
    assert ex.petition_floor(dt.date(2021, 7, 21), ["322/TD/2026"], "https://x/a.pdf") == dt.date(2021, 7, 21)
    # a file-name date still before the petition year is no better
    assert ex.petition_floor(dt.date(2021, 7, 21), ["5/MP/2026"], "https://x/Notice_050525.pdf") == dt.date(2021, 7, 21)


def test_reparse_v12_records(tmp_path):
    arc = Archive(tmp_path / "data")
    rop = {"id": "r1", "commission": "cerc", "status": "done", "parsed_v": 12, "kind": "rop",
           "url": "https://cercind.gov.in/2026/ROP/202-MP-2023_200126.pdf", "discovered": "2026-01-22T00:00Z",
           "order_date": "2021-12-08", "petitions": ["202/MP/2023", "272/MP/2023"], "sha256": "ab" * 32}
    rop["text_path"] = arc.write_text(rop, (FIX / "cerc_rop_202_mp_2023_long_head.txt").read_text())
    spn = {"id": "n1", "commission": "cerc", "status": "done", "parsed_v": 12, "kind": "notice",
           "url": "https://cercind.gov.in/SPN/322-TD-2026%20(IE-24.7.2026).pdf", "discovered": "2026-07-25T00:00Z",
           "order_date": "2021-07-21", "petitions": ["322/TD/2026"], "sha256": "cd" * 32}
    sched = {"id": "s1", "commission": "cerc", "status": "done", "parsed_v": 12, "kind": "cause_list",
             "url": "https://cercind.gov.in/2026/hearing_schedule/AV-SepV16.pdf", "discovered": "2026-09-28T00:00Z",
             "title": "Advance Cause List", "order_date": "2026-09-03", "petitions": ["433/MP/2026"],
             "sha256": "ef" * 32}
    sched["text_path"] = arc.write_text(sched, (FIX / "cerc_hearing_schedule_av_sep_2026_head.txt").read_text())
    for r in (rop, spn, sched):
        arc.upsert(r)
    pipeline.reparse_stale(arc)
    assert arc.records["r1"]["order_date"] == "2026-01-20"
    assert arc.records["n1"]["order_date"] == "2026-07-24"
    assert arc.records["s1"]["order_date"] == "2026-09-03"   # a schedule keeps its v12 date
    assert {r["parsed_v"] for r in arc.records.values()} == {ex.PARSER_VERSION} and ex.PARSER_VERSION >= 13
