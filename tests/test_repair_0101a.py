"""1-Jan, hosted slice 53016624854: the Nagaland Gazette source (NERC) kept the wrong issue and judged the others
on their first 40 pages only.

- The one issue kept (31-Oct-2026, 96 scanned pages) carried no NERC notice: a BharatNet notice said meter rent is
  "as per notification of Nagaland Electricity Regulatory Commission (NERC)". The filter now wants the
  commission's own notice: its heading on a line of its own, or its reference "No. NERC/...".
- 27 issues were rejected with OCR stopped at page 40 of up to ~120: a file kept only if its whole text names
  the commission is now OCR'd up to REQUIRE_OCR_MAX_PAGES.
"""
import re
from pathlib import Path

from regscraper import extract as ex
from regscraper import pipeline as pl
from regscraper.config import load

FIX = Path(__file__).parent / "fixtures"


def _rx():
    c = next(x for x in load("config/commissions.yaml") if x.code == "nerc")
    sd = next(s for s in c.seeds if s.source == "licensee:Nagaland Gazette")
    return re.compile(sd.require, re.I)


def test_mention_in_another_departments_notice_is_not_kept():
    text = (FIX / "nagaland_gazette_bharatnet_excerpt.txt").read_text()
    assert "Nagaland Electricity" in text
    assert not _rx().search(text)


def test_commissions_own_notices_are_kept():
    rx = _rx()
    heads = (FIX / "nerc_notification_heads.txt").read_text().split("=====")
    heads = [h for h in heads if h.strip()]
    assert len(heads) == 3
    assert all(rx.search(h) for h in heads)
    assert rx.search("NAGALAND ELECTRICITY\nREGULATORY COMMISSION\nNOTIFICATION")
    assert rx.search("some notice\nNo.NERC/RPO/T-19/2019: In exercise of powers")
    assert not rx.search("Nagaland Pollution Control Board")


def test_required_files_are_ocrd_beyond_the_usual_cap(monkeypatch, tmp_path):
    seen = {}

    def fake_extract(path, kind, ocr=True, ocr_max_pages=40):
        seen["max"] = ocr_max_pages
        return ex.Text("nothing relevant", 100)
    monkeypatch.setattr(ex, "extract_text", fake_extract)

    class Arc:
        by_sha = {}

    opt = pl.Options()
    rec = {"id": "x", "url": "https://govtpress.nagaland.gov.in/a.pdf", "attempts": 1}
    out = pl.ingest(rec, b"%PDF-1.4 x", rec["url"], "application/pdf", Arc(), None, opt,
                    require=re.compile("nerc"))
    assert out == "not_relevant" and seen["max"] == pl.REQUIRE_OCR_MAX_PAGES > opt.ocr_max_pages
    # an opening-text filter reads only the first pages anyway: no extra OCR
    pl.ingest(dict(rec), b"%PDF-1.4 x", rec["url"], "application/pdf", Arc(), None, opt,
              require=re.compile("nerc"), require_head=True)
    assert seen["max"] == opt.ocr_max_pages


def test_changed_filter_requeues_the_files_it_decided(tmp_path):
    from regscraper.store import Archive
    c = next(x for x in load("config/commissions.yaml") if x.code == "nerc")
    new = next(s for s in c.seeds if s.source == "licensee:Nagaland Gazette").require
    old = "nagaland\\s+electricity\\s+regulatory\\s+commission"
    arc = Archive(tmp_path)
    src = "licensee:Nagaland Gazette"
    base = {"commission": "nerc", "source": src, "require": old, "attempts": 1}
    arc.upsert(base | {"id": "a", "url": "https://govtpress.nagaland.gov.in/a.pdf", "status": "done", "sha256": "1"})
    arc.upsert(base | {"id": "b", "url": "https://govtpress.nagaland.gov.in/b.pdf", "status": "not_a_document",
                       "error": "does not name the commission"})
    arc.upsert(base | {"id": "c", "url": "https://govtpress.nagaland.gov.in/c.pdf", "status": "failed",
                       "error": "http_404"})
    arc.upsert({"id": "d", "url": "https://www.nerc.org.in/d.pdf", "commission": "nerc", "source": "official",
                "status": "done"})
    assert pl.requeue_require_changed(arc, [c]) == 2
    r = arc.records
    assert r["a"]["status"] == r["b"]["status"] == "pending" and "error" not in r["b"]
    assert r["c"]["status"] == "failed" and r["c"]["require"] == new
    assert r["d"]["status"] == "done" and "require" not in r["d"]
    assert pl.requeue_require_changed(arc, [c]) == 0  # once only


def test_not_relevant_drops_what_an_earlier_filter_derived(monkeypatch, tmp_path):
    from regscraper.store import Archive
    arc = Archive(tmp_path)
    (tmp_path / "text/nerc/2026").mkdir(parents=True)
    (tmp_path / "text/nerc/2026/x.txt.gz").write_bytes(b"")
    rec = {"id": "a", "url": "https://govtpress.nagaland.gov.in/a.pdf", "commission": "nerc", "status": "pending",
           "require": "nerc", "text_path": "text/nerc/2026/x.txt.gz", "petitions": [], "order_date": "2026-09-18"}
    arc.upsert(rec)

    class Resp:
        body, url, content_type, insecure = b"%PDF-1.4", rec["url"], "application/pdf", False

    class F:
        def get(self, url, **k):
            return Resp()
    monkeypatch.setattr(pl, "ingest", lambda *a, **k: "not_relevant")
    assert pl.process_one(rec, arc, F(), None, pl.Options(), False) == "not_relevant"
    got = arc.records["a"]
    assert got["status"] == "not_a_document" and "text_path" not in got and "order_date" not in got
    assert not (tmp_path / "text/nerc/2026/x.txt.gz").exists()
