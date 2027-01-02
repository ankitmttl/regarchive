"""2-Jan 05:24 repair (v19): a daily order's caption sets the sitting's date bare under the case number ("Case No.
62/2023" / "25.07.2023", OERC; "Petition No. 138 of 2026" / "29.09.2026", HPERC). The body cites the order it executes
("execution of order dated 30.12.2014 passed by the Appellate Authority") or an earlier daily order ("pointed out vide
order dated 16.09.2026"), and the "order dated" cue took that date: OERC's Case 62/2023 (slice 53247208287) was dated
2014, 139 HPERC daily orders weeks early. The caption date now wins."""
import datetime as dt
from pathlib import Path

from regscraper import extract as ex

FIX = Path(__file__).parent / "fixtures"
D = dt.date


def test_oerc_daily_order_caption_beats_cited_order():
    t = (FIX / "oerc_c62_2023_daily_head.txt").read_text()
    assert ex.caption_date(t) == D(2023, 7, 25)
    assert ex.doc_date(t, "ORDERS\\2023\\C-62-2023.PDF", year_hint=2023) == D(2023, 7, 25)


def test_hperc_daily_order_caption():
    t = (FIX / "hperc_int138_26_daily.txt").read_text()
    assert ex.doc_date(t, "", year_hint=2026) == D(2026, 9, 29)


def test_hperc_ia_in_petition_caption():
    t = (FIX / "hperc_int207_26_ia_daily.txt").read_text()
    assert ex.doc_date(t, "", year_hint=2026) == D(2026, 12, 17)


def test_no_caption_in_running_text():
    t = "The Petitioner filed Case No. 12/2023\nthrough counsel. Order dated 30.12.2014 was passed."
    assert ex.caption_date(t) is None
    assert ex.caption_date("Petition No. 5 of 2024\nfiled on 01.02.2024 before us") is None
    # a caption date far down the document is not a caption
    assert ex.caption_date("x" * 1600 + "\nCase No. 1/2024\n02.02.2024\n") is None


def test_own_date_label_still_wins():
    t = "Case No. 7/2025\n03.03.2025\nDate of Order: 10.04.2025\nheard on ..."
    assert ex.doc_date(t, "") == D(2025, 4, 10)


def test_reparse_corrects_caption_date_once(tmp_path):
    from regscraper.pipeline import reparse_stale
    from regscraper.store import DONE, Archive
    arc = Archive(tmp_path / "data")
    rec = {"id": "o62", "commission": "oerc", "status": DONE, "parsed_v": 18, "discovered": "2027-01-02T04:20Z",
           "url": "http://www.orierc.org/ORDERS/2023/C-62-2023.PDF", "order_date": "2014-12-30",
           "petitions": ["CASE 62/2023"], "sha256": "cd" * 32}
    rec["text_path"] = arc.write_text(rec, (FIX / "oerc_c62_2023_daily_head.txt").read_text())
    arc.upsert(rec)
    assert reparse_stale(arc) == 1
    assert arc.records["o62"]["order_date"] == "2023-07-25"
    assert reparse_stale(arc) == 0
