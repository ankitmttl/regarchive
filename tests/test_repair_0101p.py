"""1-Jan 13:22 repair: owed copies whose site robots.txt now disallows the scraper (NERC, Disallow: /) are left
untouched each slice – no copy_fails counting, no index rewrite – and tried again as soon as robots.txt allows."""
import hashlib
import subprocess
import time

from regscraper import pdfstore
from regscraper.fetch import FetchError, Response
from regscraper.pipeline import backfill_copies
from regscraper.store import DONE, Archive

FAR = time.monotonic() + 3600


class Fetcher:
    def __init__(self, bodies):
        self.bodies = bodies

    def get(self, url, tls_fallback=True, limit=None):
        b = self.bodies[url]
        if isinstance(b, Exception):
            raise b
        return Response(url=url, status=200, content_type="application/pdf", body=b)

    def proxy_exhausted(self, url):
        return False


def _nerc(arc, i, body, fails=29):
    # shape of the real record: data/index/nerc.jsonl, id f0208b10a1ebb735 (archived 20-Dec before the block)
    rec = {"id": f"n{i}", "commission": "nerc", "status": DONE, "copy_pending": True, "copy_fails": fails,
           "url": f"https://www.nerc.org.in/images/doc/Establishment_of_CGRF_{i}.pdf", "file_kind": "pdf",
           "sha256": hashlib.sha256(body).hexdigest(), "size": len(body), "order_date": "2026-08-06"}
    arc.upsert(rec)
    return rec


def test_robots_blocked_copy_is_not_counted_or_rewritten(tmp_path, monkeypatch):
    monkeypatch.setattr(pdfstore.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, "", ""))
    arc = Archive(tmp_path / "data")
    a = _nerc(arc, 0, b"%PDF-a")
    b = _nerc(arc, 1, b"%PDF-b")
    f = Fetcher({a["url"]: FetchError("robots", a["url"]), b["url"]: FetchError("robots_unavailable", "held")})
    store = pdfstore.ReleaseStore(repo="o/r", batch=1, budget_mb=10)
    writes = []
    orig = arc.upsert
    monkeypatch.setattr(arc, "upsert", lambda r: (writes.append(r["id"]), orig(r)))
    assert backfill_copies(arc, f, store, FAR) == []
    assert writes == []
    assert arc.records["n0"]["copy_fails"] == 29 and arc.records["n0"]["copy_pending"] is True
    assert arc.records["n1"]["copy_fails"] == 29


def test_other_fetch_errors_still_count(tmp_path, monkeypatch):
    monkeypatch.setattr(pdfstore.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, "", ""))
    arc = Archive(tmp_path / "data")
    a = _nerc(arc, 0, b"%PDF-a", fails=0)
    store = pdfstore.ReleaseStore(repo="o/r", batch=1, budget_mb=10)
    backfill_copies(arc, Fetcher({a["url"]: FetchError("timeout")}), store, FAR)
    assert arc.records["n0"]["copy_fails"] == 1


def test_copy_goes_up_once_robots_allows_again(tmp_path, monkeypatch):
    monkeypatch.setattr(pdfstore.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, "", ""))
    arc = Archive(tmp_path / "data")
    a = _nerc(arc, 0, b"%PDF-a")
    store = pdfstore.ReleaseStore(repo="o/r", batch=1, budget_mb=10)
    assert backfill_copies(arc, Fetcher({a["url"]: b"%PDF-a"}), store, FAR) == ["n0"]
    assert "copy_pending" not in arc.records["n0"] and "copy_fails" not in arc.records["n0"]
