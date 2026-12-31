"""31-Dec (third repair): a trickling download held the berc,derc shard past its slice budget.

Slice 52918792719: shard (berc,derc) had nothing queued, so it paid off owed DERC copies (copy backfill,
1,520 owed, newest first a 40 MB TPDDL true-up petition). The fetch timeout (45 s) is per read, so a
server sending a little every few seconds never timed out; the shard ran 59 min on a 45-min budget and
was cancelled at its 60-min job timeout, losing the slice's work for both commissions."""
import hashlib
import time

import pytest

from regscraper import pdfstore
from regscraper.fetch import Fetcher, FetchError, Response
from regscraper.pipeline import Options, backfill_copies, process_one
from regscraper.store import DONE, PENDING, Archive

from test_repair_1221 import FAR, FakeFetcher, ok


class _Trickle:
    """A response that sends one small chunk every `gap` seconds, forever."""
    def __init__(self, url, gap=0.02):
        self.url, self.status_code, self.gap = url, 200, gap
        self.headers = {"Content-Type": "application/zip"}

    def iter_content(self, n):
        while True:
            time.sleep(self.gap)
            yield b"x" * 100

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fetcher(monkeypatch):
    f = Fetcher(delay=0, obey_robots=False)

    class S:
        def get(self, url, **k):
            return _Trickle(url)
    monkeypatch.setattr(f, "_session", lambda: S())
    return f


def test_whole_transfer_is_capped(monkeypatch):
    f = _fetcher(monkeypatch)
    f.max_seconds = 0.2
    t = time.monotonic()
    with pytest.raises(FetchError) as e:
        f.get("https://www.derc.gov.in/sites/default/files/BRPL_11.zip")
    assert e.value.kind == "slow"
    assert time.monotonic() - t < 2


def test_no_transfer_runs_past_the_slice(monkeypatch):
    f = _fetcher(monkeypatch)
    f.stop_at = time.monotonic() + 0.2
    with pytest.raises(FetchError) as e:
        f.get("https://www.derc.gov.in/a.pdf")
    assert e.value.kind == "out_of_time"
    with pytest.raises(FetchError) as e:  # and none starts after it
        f.get("https://www.derc.gov.in/b.pdf")
    assert e.value.kind == "out_of_time"


def test_cut_off_download_stays_queued_without_spending_an_attempt(tmp_path):
    arc = Archive(tmp_path / "data")
    rec = {"id": "x", "commission": "derc", "url": "https://www.derc.gov.in/a.pdf", "status": PENDING,
           "attempts": 1}
    f = FakeFetcher({rec["url"]: FetchError("out_of_time")})
    assert process_one(rec, arc, f, pdfstore.NoStore(), Options(), True) == "fetch:out_of_time"
    assert rec["status"] == PENDING and rec["attempts"] == 1


def _owed(arc, i, body, date, **extra):
    rec = {"id": f"d{i}", "commission": "derc", "url": f"https://www.derc.gov.in/{i}.pdf", "status": DONE,
           "sha256": hashlib.sha256(body).hexdigest(), "size": len(body), "file_kind": "pdf",
           "order_date": date, "copy_pending": True, **extra}
    arc.upsert(rec)
    return rec


def test_backfill_puts_files_that_failed_behind_the_rest(tmp_path, monkeypatch):
    monkeypatch.setattr(pdfstore.subprocess, "run", ok)
    arc = Archive(tmp_path / "data")
    slow = _owed(arc, 0, b"%PDF-big", "2023-02-26")
    other = _owed(arc, 1, b"%PDF-b", "2023-02-24")
    older_failed = _owed(arc, 2, b"%PDF-c", "2023-02-25", copy_fails=1)
    f = FakeFetcher({slow["url"]: FetchError("slow"), other["url"]: b"%PDF-b", older_failed["url"]: b"%PDF-c"})
    store = pdfstore.ReleaseStore(repo="o/r", batch=1, budget_mb=10)
    assert backfill_copies(arc, f, store, FAR) == ["d1", "d2"]
    assert f.calls == [slow["url"], other["url"], older_failed["url"]]
    assert arc.records["d0"]["copy_fails"] == 1 and arc.records["d0"]["copy_pending"] is True
    assert "copy_fails" not in arc.records["d2"]
    # next slice: the slow file waits behind files that never failed
    f2 = FakeFetcher({slow["url"]: FetchError("slow")})
    _owed(arc, 3, b"%PDF-d", "2023-01-01")
    f2.bodies[f"https://www.derc.gov.in/3.pdf"] = b"%PDF-d"
    backfill_copies(arc, f2, store, FAR)
    assert f2.calls[0].endswith("/3.pdf")


def test_backfill_stops_when_the_slice_is_up(tmp_path, monkeypatch):
    monkeypatch.setattr(pdfstore.subprocess, "run", ok)
    arc = Archive(tmp_path / "data")
    a = _owed(arc, 0, b"%PDF-a", "2023-02-26")
    b = _owed(arc, 1, b"%PDF-b", "2023-02-24")
    f = FakeFetcher({a["url"]: FetchError("out_of_time"), b["url"]: b"%PDF-b"})
    store = pdfstore.ReleaseStore(repo="o/r", batch=1, budget_mb=10)
    assert backfill_copies(arc, f, store, FAR) == []
    assert f.calls == [a["url"]] and "copy_fails" not in arc.records["d0"]
