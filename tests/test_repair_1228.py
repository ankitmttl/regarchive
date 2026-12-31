"""28-Dec: the first 12-shard run spent the shared GITHUB_TOKEN quota on uploads; the index job then died on 403."""
import subprocess
from pathlib import Path

from regscraper.pdfstore import ReleaseStore


def _rec(i):
    return {"commission": "cerc", "order_date": "2025-01-02", "url": f"https://x/{i}.pdf", "sha256": f"{i:064d}",
            "filename": f"{i}.pdf"}


def test_rate_limit_stops_further_uploads(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    st = ReleaseStore(batch=1)
    calls = []

    def fake(*a):
        calls.append(a)
        if a[1] == "upload":
            return subprocess.CompletedProcess(a, 1, "", "HTTP 403: API rate limit exceeded for installation")
        return subprocess.CompletedProcess(a, 0, "", "")
    monkeypatch.setattr(st, "_gh", fake)
    f = tmp_path / "a.pdf"; f.write_bytes(b"%PDF")
    st.put(_rec(1), f)
    n = len(calls)
    assert st.rate_limited
    assert st.put(_rec(2), f) is None          # copy left pending, no API call spent
    assert len(calls) == n


def test_file_cap_per_run(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("PDF_UPLOAD_FILES_PER_RUN", "2")
    st = ReleaseStore(batch=50)
    f = tmp_path / "a.pdf"; f.write_bytes(b"%PDF")
    assert st.put(_rec(1), f) and st.put(_rec(2), f)
    assert st.put(_rec(3), f) is None


def test_hosted_shards_cap_uploads_and_index_waits_for_quota():
    wf = Path(".github/workflows/scrape.yml").read_text()
    assert 'PDF_UPLOAD_FILES_PER_RUN: "40"' in wf   # 31-Dec: per hourly slice (was 150 per 6-h run)
    assert "rate_limit --jq .resources.core.remaining" in wf
