"""Tests for the 20-Dec repair: 'Petition No:-' numbers, month-year and Hindi dates, text from ZIP archives,
re-parsing archived records, re-queuing text-less ZIPs."""
import datetime as dt
import io
import zipfile
from pathlib import Path

from regscraper import extract as ex
from regscraper.pipeline import reparse_stale, requeue_unextracted_zips
from regscraper.store import DONE, PENDING, Archive

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests/fixtures"


# -- 1. CSERC order sheets write "Petition No:- 76/2026" (381 CSERC docs had no petition) -----------------

def test_petition_number_after_colon_dash():
    head = (FIX / "cserc_proceeding_head.txt").read_text()
    assert ex.petitions(head) == ["PETITION 76/2026"]
    assert ex.petitions("Case No.:- 12 of 2025") == ["CASE 12/2025"]
    assert ex.petitions("Petition No – 4/2024") == ["PETITION 4/2024"]


def test_existing_petition_forms_unchanged():
    assert ex.petitions("Petition No. 12 of 2024 and 563/TT/2025") == ["563/TT/2025", "PETITION 12/2024"]
    assert ex.petitions("O.P. No. 29 of 2025") == ["OP 29/2025"]


# -- 2. month-year and Hindi dates ---------------------------------------------------------------------

def test_month_year_cover_page_gets_first_of_month():
    head = (FIX / "gerc_wind_framework_head.txt").read_text()  # cover says only "August 2024"
    assert ex.order_date(head) == dt.date(2024, 8, 1)


def test_garbled_day_falls_back_to_month():
    # UPERC notice, OCR turned the day into "ly"
    assert ex.order_date("Reference No.: UPERC/Secy/tios\nDated: ly December, 2026\n",
                         latest=dt.date(2026, 12, 20)) == dt.date(2026, 12, 1)


def test_full_date_still_wins_over_month_year():
    assert ex.order_date("August 2024\n...\nDated: 14th August, 2024") == dt.date(2024, 8, 14)


def test_may_only_counts_capitalised():
    assert ex.order_date("the Commission may 2005 regulations") is None
    assert ex.order_date("Notified in May 2005") == dt.date(2005, 5, 1)


def test_month_year_not_in_future():
    assert ex.order_date("December 2026", latest=dt.date(2026, 11, 30)) is None


def test_hindi_month_and_devanagari_digits():
    head = (FIX / "uerc_hindi_memo_head.txt").read_text()  # "दिनांक: |३-.अगस्त, 2025" (day garbled)
    assert ex.order_date(head) == dt.date(2025, 8, 1)
    assert ex.order_date("दिनांक: १३ अगस्त, २०२५") == dt.date(2025, 8, 13)
    assert ex.order_date("दिनांक 05 दिसम्बर 2024") == dt.date(2024, 12, 5)


# -- 3. text from ZIP archives (151 OERC/CSERC/DERC filings had none) -----------------------------------

def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in members.items():
            z.writestr(name, body)
    return buf.getvalue()


def test_zip_members_are_extracted(tmp_path):
    pdf = (FIX / "563-TT-2025.pdf").read_bytes()
    p = tmp_path / "filing.zip"
    p.write_bytes(_zip({"../../evil/Summary.pdf": pdf, "readme.txt": b"hello", "sub/": b""}))
    t = ex.extract_text(p, "zip", ocr=False)
    assert "=== ../../evil/Summary.pdf ===" in t.text
    assert "563/TT/2025" in t.text
    assert t.pages >= 1
    assert not (tmp_path.parent / "evil").exists()


def test_zip_without_documents_is_noted(tmp_path):
    p = tmp_path / "x.zip"
    p.write_bytes(_zip({"a.txt": b"nothing"}))
    t = ex.extract_text(p, "zip", ocr=False)
    assert t.text == "" and "zip: no readable documents inside" in t.notes


def test_corrupt_zip_does_not_raise(tmp_path):
    p = tmp_path / "bad.zip"
    p.write_bytes(b"PK\x03\x04garbage")
    assert ex.extract_text(p, "zip", ocr=False).notes[0].startswith("zip unreadable")


def test_sniff_extensionless_zip_vs_docx():
    plain = _zip({"TPCODL/Petition.pdf": b"%PDF-1.4"})
    word = _zip({"[Content_Types].xml": b"<x/>", "word/document.xml": b"<x/>"})
    sheet = _zip({"xl/workbook.xml": b"<x/>"})
    assert ex.sniff_kind(plain[:1024], "https://x/download?id=1", "") == "zip"
    assert ex.sniff_kind(word[:1024], "https://x/download?id=2", "") == "docx"
    assert ex.sniff_kind(sheet[:1024], "https://x/download?id=3", "") == "xlsx"
    assert ex.sniff_kind(plain[:1024], "https://x/TPSODL_TARIFF.ZIP", "") == "zip"


# -- 4./5. existing archive records benefit without re-downloading ----------------------------------------

def _arc(tmp_path) -> Archive:
    return Archive(tmp_path / "data")


def test_reparse_stale_fills_missing_fields_once(tmp_path):
    arc = _arc(tmp_path)
    rec = {"id": "a1", "commission": "cserc", "url": "https://cserc.gov.in/upload/Proceeding/90-2026.pdf",
           "status": DONE, "discovered": "2026-12-18T00:00Z", "order_date": "2026-10-08", "petitions": [], "sha256": "aa" * 32}
    rec["text_path"] = arc.write_text(rec, (FIX / "cserc_proceeding_head.txt").read_text())
    old = {"id": "b2", "commission": "gerc", "url": "https://gercin.org/viewdocument/x", "status": DONE,
           "discovered": "2026-12-18T00:00Z", "petitions": [], "sha256": "bb" * 32}
    old["text_path"] = arc.write_text(old, (FIX / "gerc_wind_framework_head.txt").read_text())
    arc.upsert(rec)
    arc.upsert(old)
    assert reparse_stale(arc) == 2
    assert arc.records["a1"]["petitions"] == ["PETITION 76/2026"]
    assert arc.records["a1"]["order_date"] == "2026-10-08"  # kept
    assert arc.records["b2"]["order_date"] == "2024-08-01"
    assert reparse_stale(arc) == 0  # parsed_v is now current


def test_requeue_unextracted_zips(tmp_path):
    arc = _arc(tmp_path)
    arc.upsert({"id": "z1", "commission": "oerc", "url": "https://orierc.org/a.zip", "status": DONE,
                "file_kind": "zip", "attempts": 1, "notes": ["no text extractor for zip"]})
    arc.upsert({"id": "z2", "commission": "oerc", "url": "https://orierc.org/b.zip", "status": DONE,
                "file_kind": "zip", "text_path": "text/oerc/b.txt.gz"})
    assert requeue_unextracted_zips(arc) == 1
    assert arc.records["z1"]["status"] == PENDING and arc.records["z1"]["attempts"] == 0
    assert arc.records["z2"]["status"] == DONE
    assert [r["id"] for r in arc.pending()] == ["z1"]
    assert requeue_unextracted_zips(arc) == 0


# -- 6. time-sliced crawling for the part-time Mac runner ---------------------------------------------------

import time as _time  # noqa: E402

from regscraper import pipeline  # noqa: E402
from regscraper.config import Commission, Seed  # noqa: E402
from regscraper.crawl import crawl  # noqa: E402
from regscraper.pipeline import Options, RunStats, crawl_all, stale_crawls  # noqa: E402


class _SiteFetcher:
    """Every page links to five more pages, so a crawl never runs out on its own."""
    def __init__(self, delay=0.0):
        self.delay, self.calls, self.stats = delay, [], {}

    def get(self, url, **kw):
        self.calls.append(url)
        _time.sleep(self.delay)
        n = len(self.calls)
        html = "<html>" + "".join(f'<a href="/p{n}-{i}">page</a>' for i in range(5)) + "</html>"
        return type("R", (), {"content_type": "text/html", "body": html.encode(), "text": html, "url": url,
                              "insecure": False, "status": 200})()

    render = get


def _c(code):
    h = frozenset({f"{code}.in"})
    return Commission(code, code.upper(), h, [Seed(f"https://{code}.in/", 3, h)], 2023)


def test_crawl_stops_at_deadline():
    f = _SiteFetcher()
    rep = crawl(_c("x"), f, deadline=_time.monotonic() - 1)
    assert rep.stopped_early and f.calls == []
    rep = crawl(_c("x"), _SiteFetcher(), max_pages=3)
    assert not rep.stopped_early and rep.pages_ok == 3


def test_stalest_sites_first_and_none_started_after_deadline(tmp_path):
    arc = Archive(tmp_path / "data")
    arc.save_state({"a": {"last_crawl": "2026-12-19T10:00:00+00:00"},
                    "b": {"last_crawl": "2026-12-18T10:00:00+00:00"}})  # c: never crawled
    cs = [_c("a"), _c("b"), _c("c")]
    assert [c.code for c in stale_crawls(cs, arc.state(), dt.datetime(2026, 12, 20, 12, tzinfo=dt.timezone.utc))] \
        == ["c", "b", "a"]
    stats = RunStats()
    crawl_all(cs, arc, _SiteFetcher(delay=0.05), Options(workers=1), stats, deadline=_time.monotonic() + 0.3)
    st = arc.state()
    assert list(stats.crawl) == ["c"]                     # stalest first; out of time before b and a
    assert st["c"].get("last_crawl") and st["b"]["last_crawl"].startswith("2026-12-18")


def test_cut_short_deep_crawl_retried_then_accepted(tmp_path):
    arc = Archive(tmp_path / "data")
    for i in range(pipeline.DEEP_MAX_TRIES):
        crawl_all([_c("big")], arc, _SiteFetcher(delay=0.02), Options(workers=1), RunStats(),
                  deadline=_time.monotonic() + 0.1)
        st = arc.state()["big"]
        if i < pipeline.DEEP_MAX_TRIES - 1:
            assert "last_deep" not in st and st["deep_tries"] == i + 1
    assert "last_deep" in st and "deep_tries" not in st


# -- 7. a missing `gh` CLI must not abort the slice ---------------------------------------------------------

def test_release_store_survives_missing_gh(tmp_path, monkeypatch):
    from regscraper import pdfstore

    def boom(*a, **k):
        raise FileNotFoundError(2, "No such file or directory: 'gh'")
    monkeypatch.setattr(pdfstore.subprocess, "run", boom)
    st = pdfstore.ReleaseStore(repo="o/r", batch=1)
    f = tmp_path / "a.pdf"
    f.write_bytes(b"%PDF-1.4")
    url = st.put({"commission": "kerc", "sha256": "ab" * 32, "file_kind": "pdf"}, f)
    st.flush()
    assert url.startswith("https://github.com/o/r/releases/download/pdf-kerc-")
    assert st.uploaded == 0 and len(st.failed) == 1


# -- 8. OCR respects the slice deadline and the CPU ----------------------------------------------------------

import pytest  # noqa: E402


def test_ocr_stops_at_deadline(monkeypatch):
    monkeypatch.setattr(ex, "DEADLINE", _time.monotonic() - 1)
    with pytest.raises(ex.OutOfTime):
        ex.extract_text(FIX / "scanned-order.pdf", "pdf", ocr=True)


def test_ocr_without_deadline_reads_pages():
    assert ex.DEADLINE is None
    t = ex.extract_text(FIX / "scanned-order.pdf", "pdf", ocr=True, ocr_max_pages=2)
    assert t.ocr and 1 <= t.ocr_pages <= 2 and len(t.text.strip()) > 50


def test_ocr_concurrency_is_bounded():
    import os
    want = int(os.environ.get("OCR_WORKERS") or 0) or max(1, (os.cpu_count() or 2) // 2)
    assert ex.OCR_SLOTS._initial_value == want


# -- 9. per-slice upload allowance for original-file copies --------------------------------------------------

def test_release_store_upload_budget(tmp_path, monkeypatch):
    from regscraper import pdfstore
    calls = []
    monkeypatch.setattr(pdfstore.subprocess, "run",
                        lambda args, **k: calls.append(args) or subprocess_ok())
    st = pdfstore.ReleaseStore(repo="o/r", batch=100, budget_mb=1)
    files = []
    for i in range(3):
        f = tmp_path / f"{i}.pdf"
        f.write_bytes(b"%PDF" + b"x" * 400_000)
        files.append(f)
    urls = [st.put({"commission": "oerc", "sha256": f"{i:02d}" * 32, "file_kind": "pdf"}, f)
            for i, f in enumerate(files)]
    assert urls[0] and urls[1] and urls[2] is None
    assert st.skipped == 1


def subprocess_ok():
    import subprocess
    return subprocess.CompletedProcess([], 0, "", "")


def test_no_budget_means_unlimited(tmp_path, monkeypatch):
    from regscraper import pdfstore
    monkeypatch.delenv("PDF_UPLOAD_MB_PER_RUN", raising=False)
    st = pdfstore.ReleaseStore(repo="o/r")
    assert st.budget is None
