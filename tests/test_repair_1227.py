"""Repairs of 27-Dec-2026: dates from an order's closing signature block, old Word (.doc) text without antiword,
filing/admission dates no longer taken for the order date, and .doc files re-queued for extraction."""
import datetime as dt
from pathlib import Path

from regscraper import extract as ex
from regscraper.pipeline import DONE, PENDING, requeue_unextracted_zips, reparse_stale
from regscraper.store import Archive

FIX = Path(__file__).parent / "fixtures"

# A tariff order whose first 6000 characters are a contents list (NERC, Tizit 20 MW solar, seen 27-Dec):
TOC_HEAD = "Tariff Order - 20 MW Solar Power PV Plant at Tizit, Nagaland\nContents\n" + (
    "1.1. Nagaland Electricity Regulatory Commission ........................................ 3\n" * 80)
CLOSING = ("\n9. The petition is disposed of accordingly.\n\nSd/-\n(Er. T. Walling)\nChairman-cum-Member\n"
           "Place: Kohima\nDate: 14.03.2024\n")


# -- 1. signature-block date ---------------------------------------------------------------------------

def test_signed_date_from_closing_block():
    text = TOC_HEAD + "body " * 3000 + CLOSING
    assert ex.order_date(text[:6000]) is None
    assert ex.signed_date(text) == dt.date(2024, 3, 14)
    assert ex.doc_date(text, "") == dt.date(2024, 3, 14)


def test_signed_date_ignores_cited_order_far_from_listing_year():
    text = TOC_HEAD + "\nas held in the order dated 02.03.2015 of this Commission.\n"
    assert ex.signed_date(text, year_hint=2023) is None
    assert ex.signed_date(text, year_hint=2015) == dt.date(2015, 3, 2)


def test_listing_date_still_wins_over_signature():
    text = TOC_HEAD + CLOSING
    assert ex.doc_date(text, "Order dated 20.03.2024 | Download") == dt.date(2024, 3, 20)


def test_reparse_dates_archived_order_from_signature(tmp_path):
    arc = Archive(tmp_path / "data")
    rec = {"id": "t1", "commission": "nerc", "kind": "order", "status": DONE, "parsed_v": 4, "petitions": [],
           "url": "https://www.nerc.org.in/images/doc/NERC%20Tariff%2020MW%20Tizit.pdf", "anchor": "",
           "context": "", "discovered": "2026-12-20T00:00Z", "sha256": "ee" * 32, "year_hint": 2024}
    rec["text_path"] = arc.write_text(rec, TOC_HEAD + "body " * 3000 + CLOSING)
    arc.upsert(rec)
    assert reparse_stale(arc) == 1
    assert arc.records["t1"]["order_date"] == "2024-03-14"


# -- 2. old Word files ---------------------------------------------------------------------------------

def test_word97_text_reads_nerc_order(monkeypatch):
    # NERC's PSA approval order of 22-Jul-2026, published only as a .doc
    monkeypatch.setattr(ex.shutil, "which", lambda name: None)  # no antiword, as on the Mac
    t = ex.extract_text(FIX / "nerc_psa_order_2026.doc", "doc")
    assert not t.notes
    assert "NAGALAND ELECTRICITY REGULATORY COMMISSION" in t.text
    assert "Case No: 01/2026-27" in t.text
    assert "Power Sale Agreement" in t.text
    assert "\x13" not in t.text and "\r" not in t.text


def test_word97_rejects_non_ole():
    try:
        ex.word97_text(b"Not Found")
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_doc_without_text_is_requeued(tmp_path):
    arc = Archive(tmp_path / "data")
    arc.upsert({"id": "d1", "commission": "nerc", "status": DONE, "notes": ["no text extractor for doc"],
                "url": "https://www.nerc.org.in/images/doc/x.doc"})
    assert requeue_unextracted_zips(arc) == 1
    assert arc.records["d1"]["status"] == PENDING


# -- 3. filing/admission dates are not the order's date ------------------------------------------------

def test_filing_date_not_taken_as_order_date(monkeypatch):
    monkeypatch.setattr(ex.shutil, "which", lambda name: None)
    t = ex.extract_text(FIX / "nerc_psa_order_2026.doc", "doc")
    assert ex.doc_date(t.text, "") == dt.date(2026, 7, 22)  # "Date of approval", not "Date of filing" 13-05-2026
    assert ex.order_date("Date of filing : 13-05-2026\nDate of Admission : 14-07-2026\n"
                         "Date of Order : 22-07-2026") == dt.date(2026, 7, 22)


# -- 4. scope widened to everything since the Electricity Act, 2003 ------------------------------------

def test_since_year_default_is_2003(tmp_path):
    from regscraper import config
    cs = config.load(Path(__file__).parent.parent / "config" / "commissions.yaml", only={"cerc"},
                     today=dt.date(2026, 12, 27))
    assert cs[0].since_year == 2003
    years = [s for s in cs[0].seeds if "recent_orders20" in s.url]
    assert years[0].url.endswith("recent_orders2003.html") and len(years) == 24
    assert all(s.optional for s in years)  # a year page that never existed is not a failed seed


def test_skipped_old_requeued_when_in_scope(tmp_path):
    from regscraper.config import Commission
    from regscraper.pipeline import OLD, requeue_in_scope
    arc = Archive(tmp_path / "data")
    for i, y in enumerate([2015, 2003, 2001]):
        arc.upsert({"id": f"o{i}", "commission": "aptel", "status": OLD, "year_hint": y,
                    "url": f"https://aptel.gov.in/{i}.pdf"})
    c = Commission(code="aptel", name="APTEL", hosts=frozenset(), seeds=[], since_year=2003)
    assert requeue_in_scope(arc, [c]) == 2
    assert [arc.records[f"o{i}"]["status"] for i in range(3)] == [PENDING, PENDING, OLD]
