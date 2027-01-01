"""1-Jan 14:22 repair: a page on which tesseract runs past its timeout no longer fails the whole document as a
crash (SSERC's scanned 16 MB petition 699d98d40e2bd270158792.pdf, page 7, given up after 4 attempts); the page is
left blank, the rest is read, and the documents so failed go back in the queue."""
import subprocess
from pathlib import Path

from regscraper import extract
from regscraper.pipeline import requeue_ocr_timeouts
from regscraper.store import DONE, FAILED, PENDING, Archive


def _fake_ocr(monkeypatch, slow_pages):
    def fake_run(cmd, capture_output=True, timeout=None):
        if cmd[0] == "pdftoppm":
            page = int(cmd[cmd.index("-f") + 1])
            Path(f"{cmd[-1]}-{page:02d}.png").write_bytes(b"png")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    def fake_text(cmd, timeout):
        page = int(Path(cmd[1]).stem.split("-")[-1])
        if page in slow_pages:
            raise subprocess.TimeoutExpired(cmd, timeout)
        return f"page {page} text"

    monkeypatch.setattr(extract, "_LANGS", "eng+hin")
    monkeypatch.setattr(extract.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(extract.subprocess, "run", fake_run)
    monkeypatch.setattr(extract, "_run", fake_text)


def test_timed_out_page_is_blank_and_rest_is_read(tmp_path, monkeypatch):
    _fake_ocr(monkeypatch, {7})
    notes = []
    text, n = extract.ocr_pdf(tmp_path / "x.pdf", 9, notes=notes)
    assert n == 9
    pages = text.split("\f")
    assert pages[6] == "" and pages[7] == "page 8 text" and pages[0] == "page 1 text"
    assert notes == ["OCR timed out on page 7"]


def test_ocr_stops_after_repeated_timeouts(tmp_path, monkeypatch):
    _fake_ocr(monkeypatch, {2, 3, 4, 5, 6})
    text, n = extract.ocr_pdf(tmp_path / "x.pdf", 10, notes=[])
    assert n == 4  # page 1 read, pages 2–4 timed out, then OCR gives up
    assert text.startswith("page 1 text")


def test_ocr_timeout_crashes_are_requeued(tmp_path):
    arc = Archive(tmp_path / "data")
    err = ("crash: TimeoutExpired: Command '['tesseract', '/tmp/tmp9he3umyp/p-07.png', '-', '-l', 'eng+hin', "
           "'--psm', '3']' timed out after 180 seconds")
    arc.upsert({"id": "s1", "commission": "sserc", "status": FAILED, "attempts": 4, "error": err,
                "url": "http://www.sserc.org/pdf/others/699d98d40e2bd270158792.pdf", "last_try": "2026-12-28T22:41Z"})
    arc.upsert({"id": "s2", "commission": "sserc", "status": FAILED, "attempts": 1, "error": "http_404",
                "url": "https://sserc.org/pdf/others/666f95e002d81505048574.pdf"})
    arc.upsert({"id": "s3", "commission": "sserc", "status": DONE, "url": "https://sserc.org/pdf/others/a.pdf"})
    assert requeue_ocr_timeouts(arc) == 1
    r = arc.records["s1"]
    assert r["status"] == PENDING and r["attempts"] == 0 and "error" not in r
    assert arc.records["s2"]["status"] == FAILED
    assert requeue_ocr_timeouts(arc) == 0
