"""Tests for the 21-Dec repair: owed original copies, safe index swap, workflow gating, ERC Hub HTML recheck."""
import hashlib
import subprocess
import time
from pathlib import Path

import yaml

from regscraper import pdfstore, pipeline
from regscraper.config import Commission
from regscraper.fetch import FetchError, Response
from regscraper.pipeline import Options, RunStats, backfill_copies, process_all, process_one, recheck_erchub_html
from regscraper.store import DONE, NOT_DOC, PENDING, Archive

ROOT = Path(__file__).resolve().parents[1]
FAR = time.monotonic() + 3600


def ok(*a, **k):
    return subprocess.CompletedProcess([], 0, "", "")


class FakeFetcher:
    def __init__(self, bodies):
        self.bodies = bodies
        self.calls = []

    def get(self, url, tls_fallback=True, limit=None):
        self.calls.append(url)
        b = self.bodies[url]
        if isinstance(b, Exception):
            raise b
        return Response(url=url, status=200, content_type="application/pdf", body=b)

    def proxy_exhausted(self, url):
        return False


def _owed(arc, i, body, date):
    rec = {"id": f"d{i}", "commission": "cerc", "url": f"https://cercind.gov.in/{i}.pdf", "status": DONE,
           "sha256": hashlib.sha256(body).hexdigest(), "size": len(body), "file_kind": "pdf",
           "order_date": date, "copy_pending": True}
    arc.upsert(rec)
    return rec


# -- 1. owed original copies are uploaded with the slice's leftover allowance -------------------------------

def test_backfill_uploads_newest_owed_copies_within_allowance(tmp_path, monkeypatch):
    monkeypatch.setattr(pdfstore.subprocess, "run", ok)
    arc = Archive(tmp_path / "data")
    bodies = {}
    for i, date in enumerate(["2026-01-01", "2026-12-01", "2026-06-01"]):
        b = b"%PDF-" + bytes([i]) * 400_000
        bodies[_owed(arc, i, b, date)["url"]] = b
    store = pdfstore.ReleaseStore(repo="o/r", batch=1, budget_mb=1)
    got = backfill_copies(arc, FakeFetcher(bodies), store, FAR)
    assert got == ["d1", "d2"]  # newest first; the third no longer fits the 1 MB allowance
    assert arc.records["d1"]["pdf_url"].startswith("https://github.com/o/r/releases/download/")
    assert "copy_pending" not in arc.records["d1"]
    assert arc.records["d0"]["copy_pending"] is True and "pdf_url" not in arc.records["d0"]


def test_backfill_requeues_changed_file_and_skips_fetch_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(pdfstore.subprocess, "run", ok)
    arc = Archive(tmp_path / "data")
    a = _owed(arc, 0, b"%PDF-old", "2026-12-01")
    b = _owed(arc, 1, b"%PDF-b", "2026-11-01")
    f = FakeFetcher({a["url"]: b"%PDF-new", b["url"]: FetchError("timeout")})
    store = pdfstore.ReleaseStore(repo="o/r", batch=1, budget_mb=10)
    assert backfill_copies(arc, f, store, FAR) == []
    assert arc.records["d0"]["status"] == PENDING and arc.records["d0"]["attempts"] == 0
    assert arc.records["d1"]["status"] == DONE and arc.records["d1"]["copy_pending"] is True


def test_backfill_needs_a_budgeted_store_and_time(tmp_path, monkeypatch):
    monkeypatch.setattr(pdfstore.subprocess, "run", ok)
    arc = Archive(tmp_path / "data")
    a = _owed(arc, 0, b"%PDF-x", "2026-12-01")
    f = FakeFetcher({a["url"]: b"%PDF-x"})
    assert backfill_copies(arc, f, pdfstore.NoStore(), FAR) == []
    store = pdfstore.ReleaseStore(repo="o/r", batch=1, budget_mb=10)
    assert backfill_copies(arc, f, store, time.monotonic() - 1) == []
    assert f.calls == []


def test_failed_backfill_upload_keeps_text_and_owes_copy_again(tmp_path, monkeypatch):
    def gh(args, **k):
        fail = "upload" in args
        return subprocess.CompletedProcess(args, 1 if fail else 0, "", "network down" if fail else "")
    monkeypatch.setattr(pdfstore.subprocess, "run", gh)
    arc = Archive(tmp_path / "data")
    a = _owed(arc, 0, b"%PDF-x", "2026-12-01")
    c = Commission(code="cerc", name="CERC", hosts=frozenset({"cercind.gov.in"}), seeds=[], since_year=2023)
    store = pdfstore.ReleaseStore(repo="o/r", batch=10, budget_mb=10)
    process_all([c], arc, FakeFetcher({a["url"]: b"%PDF-x"}), store, Options(), RunStats(), FAR)
    r = arc.records["d0"]
    assert r["status"] == DONE and r["copy_pending"] is True and "pdf_url" not in r


# -- 2. the search index is replaced only after the new upload finished ------------------------------------

def test_replace_asset_keeps_old_index_when_upload_fails(tmp_path, monkeypatch):
    calls = []

    def gh(args, **k):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1 if "upload" in args else 0, "", "timeout")
    monkeypatch.setattr(pdfstore.subprocess, "run", gh)
    f = tmp_path / "regarchive.sqlite.gz"
    f.write_bytes(b"x")
    assert pdfstore.replace_asset("o/r", "index", f) is False
    assert not any("DELETE" in c for c in calls)
    assert "--clobber" in calls[0] and calls[0][4].endswith("regarchive.sqlite.gz.part")


def test_replace_asset_swaps_after_upload(tmp_path, monkeypatch):
    calls = []

    def gh(args, **k):
        calls.append(args)
        out = "11 regarchive.sqlite.gz\n22 regarchive.sqlite.gz.part\n" if "--jq" in args else ""
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(pdfstore.subprocess, "run", gh)
    f = tmp_path / "regarchive.sqlite.gz"
    f.write_bytes(b"x")
    assert pdfstore.replace_asset("o/r", "index", f) is True
    assert ["gh", "api", "-X", "DELETE", "repos/o/r/releases/assets/11"] in calls
    assert ["gh", "api", "-X", "PATCH", "repos/o/r/releases/assets/22", "-f", "name=regarchive.sqlite.gz"] in calls
    assert calls.index(["gh", "api", "-X", "DELETE", "repos/o/r/releases/assets/11"]) > 0  # after the upload


# -- 3. workflow: index in its own daily job; post steps need a checkout; the Mac stays awake -------------

def _wf():
    return yaml.safe_load((ROOT / ".github/workflows/scrape.yml").read_text())


def test_index_published_in_own_job_without_clobbering():
    wf = _wf()
    if "index" not in wf["jobs"]:  # 27-Dec: the public archive builds the index; the India runner doesn't
        return
    assert not any("index" in (s.get("name") or "").lower() for s in wf["jobs"]["scrape"]["steps"])
    job = wf["jobs"]["index"]
    assert job["needs"] == "scrape" and job["runs-on"] == ["self-hosted", "macOS"]
    run = "\n".join(s.get("run", "") for s in job["steps"])
    assert "replace-asset index" in run and "regarchive.sqlite.gz --clobber" not in run
    assert "hours=24" in run and "taskpolicy -c background" in run


def test_post_steps_need_a_checkout():
    steps = {s.get("name"): s for s in _wf()["jobs"]["scrape"]["steps"]}
    for name in ("Commit archive", "Queue next slice", "Health report"):
        assert "steps.checkout.outcome == 'success'" in steps[name]["if"], name
    if "Build calendar" in steps:  # the public collector builds the calendar since 27-Dec
        assert "steps.venv.outcome == 'success'" in steps["Build calendar"]["if"]


def test_mac_kept_awake_for_whole_job():
    plan = next(s for s in _wf()["jobs"]["scrape"]["steps"] if s.get("id") == "plan")
    assert "caffeinate -i -t" in plan["run"]


# -- 4. ERC Hub links that returned HTML are tried once more, and the page title is kept --------------------

def test_recheck_erchub_html_once(tmp_path):
    arc = Archive(tmp_path / "data")
    arc.upsert({"id": "e1", "commission": "rerc", "url": "https://cer.iitk.ac.in//cer_docs_uploaded/RJ_1.pdf",
                "source": "erchub", "status": NOT_DOC, "error": "got text/html; charset=utf-8", "attempts": 1})
    arc.upsert({"id": "e2", "commission": "kerc", "url": "https://kerc.karnataka.gov.in/x.pdf",
                "source": "official", "status": NOT_DOC, "error": "got text/html"})
    assert recheck_erchub_html(arc) == 1
    assert arc.records["e1"]["status"] == PENDING and arc.records["e1"]["attempts"] == 0
    assert arc.records["e2"]["status"] == NOT_DOC
    arc.records["e1"].update(status=NOT_DOC, error="got text/html")
    assert recheck_erchub_html(arc) == 0


def test_not_a_document_records_page_title(tmp_path):
    arc = Archive(tmp_path / "data")
    rec = {"id": "e1", "commission": "rerc", "url": "https://cer.iitk.ac.in//cer_docs_uploaded/RJ_1.pdf"}
    html = b"<html><head><title>\n  404 - File  Not Found </title></head></html>"

    class F(FakeFetcher):
        def get(self, url, tls_fallback=True, limit=None):
            return Response(url=url, status=200, content_type="text/html", body=html)
    assert process_one(rec, arc, F({}), pdfstore.NoStore(), Options(), True) == "not_a_document"
    assert rec["error"] == "got text/html: 404 - File Not Found"


# -- 5. PSERC: yearly petition registers as seeds -------------------------------------------------------------

def test_pserc_petition_registers_seeded():
    from regscraper import config
    c = config.load(ROOT / "config/commissions.yaml", {"pserc"}, today=__import__("datetime").date(2026, 12, 21))[0]
    urls = [s.url for s in c.seeds]
    assert "https://pserc.punjab.gov.in/pages/Petitions2025.html" in urls
    assert "pserc.punjab.gov.in" in c.hosts and c.verified is False
