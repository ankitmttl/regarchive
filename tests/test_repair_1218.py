"""Tests for the 18-Dec repair: lost daily crawl, stale-crawl catch-up, hidden geo-blocks, future dates."""
import datetime as dt
import gzip
import subprocess
from pathlib import Path

import yaml

from regscraper.config import Commission, Seed
from regscraper.crawl import Candidate, CrawlReport, crawl, official_site_down
from regscraper.fetch import FetchError
from regscraper.pipeline import RunStats, health, learn_after_crawl, redate_future, stale_crawls
from regscraper.store import Archive

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime(2026, 12, 18, 4, 0, tzinfo=dt.timezone.utc)


# -- 1. workflow: a queued run must start from the branch tip and survive a concurrent push ------------

def _steps():
    wf = yaml.safe_load((ROOT / ".github/workflows/scrape.yml").read_text())
    return wf["jobs"]["scrape"]["steps"]


def test_checkout_uses_branch_tip_not_trigger_sha():
    co = next(s for s in _steps() if str(s.get("uses", "")).startswith("actions/checkout"))
    # 27-Dec: the India runner checks out the public archive's main tip (never a stale trigger sha)
    assert co.get("with", {}).get("ref") in ("${{ github.ref_name }}", "main")


def test_commit_step_recovers_from_conflicting_push():
    run = next(s for s in _steps() if s.get("name") == "Commit archive")["run"]
    assert "--rebase -X theirs" in run and "rebase --abort" in run


def test_metrics_log_merges_by_union():
    assert "data/state/metrics.jsonl merge=union" in (ROOT / ".gitattributes").read_text()


def test_headless_browser_installed_for_backlog_runs_too():
    for s in _steps():
        if s.get("name", "").startswith("Headless browser"):
            assert "crawl == 'true'" not in s["if"]


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_concurrent_archive_commits_merge(tmp_path):
    """Two runs extract the same document and both write the health report: the later push must land."""
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", "origin.git")
    a, b = tmp_path / "a", tmp_path / "b"
    _git(tmp_path, "clone", "-q", "origin.git", "a")
    for repo in (a,):
        _git(repo, "checkout", "-q", "-b", "main")
    (a / ".gitattributes").write_text((ROOT / ".gitattributes").read_text())
    (a / "data/state").mkdir(parents=True)
    (a / "data/state/metrics.jsonl").write_text('{"run": 1}\n')
    (a / "health.json").write_text("0")
    for repo, name in ((a, "a"),):
        _git(repo, "-c", f"user.name={name}", "-c", "user.email=x@x", "add", "-A")
        _git(repo, "-c", f"user.name={name}", "-c", "user.email=x@x", "commit", "-qm", "init")
        _git(repo, "push", "-q", "origin", "main")
    _git(tmp_path, "clone", "-q", "-b", "main", "origin.git", "b")
    for repo, run in ((a, 2), (b, 3)):
        (repo / "doc.txt.gz").write_bytes(gzip.compress(f"text from run {run}".encode(), mtime=run))
        with open(repo / "data/state/metrics.jsonl", "a") as fh:
            fh.write(f'{{"run": {run}}}\n')
        (repo / "health.json").write_text(str(run))
        _git(repo, "-c", "user.name=r", "-c", "user.email=x@x", "add", "-A")
        _git(repo, "-c", "user.name=r", "-c", "user.email=x@x", "commit", "-qm", f"run {run}")
        if run == 2:
            _git(repo, "push", "-q", "origin", "main")
    _git(b, "-c", "user.name=r", "-c", "user.email=x@x", "pull", "-q", "--rebase", "-X", "theirs")
    assert (b / "health.json").read_text() == "3"
    assert gzip.decompress((b / "doc.txt.gz").read_bytes()) == b"text from run 3"
    assert (b / "data/state/metrics.jsonl").read_text().splitlines() == ['{"run": 1}', '{"run": 2}', '{"run": 3}']


# -- 2. backlog runs catch up on a crawl that never landed ------------------------------------------------

def _comm(code="x", seeds=("https://x.in/",)):
    return Commission(code, code.upper(), frozenset({"x.in"}), [Seed(u, 2, frozenset({"x.in"})) for u in seeds], 2023)


def test_stale_crawls():
    cs = [_comm("fresh"), _comm("stale"), _comm("never")]
    state = {"fresh": {"last_crawl": (NOW - dt.timedelta(hours=5)).isoformat()},
             "stale": {"last_crawl": "2026-12-17T01:09:02.190669+00:00"}}
    assert [c.code for c in stale_crawls(cs, state, NOW)] == ["never", "stale"]  # never-crawled first, then oldest (20-Dec)


# -- 3. a geo-blocked site is reported as such even when its ERC Hub mirror loads -------------------------

class _Fetcher:
    """Official host times out; the ERC Hub page loads but lists nothing."""
    stats: dict = {}
    def get(self, url, **kw):
        if "x.in" in url:
            raise FetchError("connect", url)
        return type("R", (), {"content_type": "text/html", "body": b"<html></html>", "text": "<html></html>",
                              "url": url, "insecure": False})()

    def render(self, url):
        return self.get(url)


def _geo_blocked_commission():
    c = _comm("kerc")
    c.seeds.append(Seed("https://erchub.example/kerc", 1, frozenset({"erchub.example"}), source="erchub"))
    return c


def test_erchub_page_does_not_hide_geo_block(tmp_path):
    c = _geo_blocked_commission()
    rep = crawl(c, _Fetcher())
    assert rep.pages_ok == 1 and official_site_down(rep)
    stats = RunStats(crawl={"kerc": rep})
    _, data = health([c], Archive(tmp_path), _Fetcher(), stats)
    assert any("possible geo-block" in f for f in data["kerc"]["flags"])


def test_geo_blocked_site_does_not_count_against_seeds():
    c, st = _comm(), {}
    rep = CrawlReport(pages_ok=1, pages_failed=1, official_ok=0, official_failed=1,
                      seeds_failed=["https://x.in/ (connect)"])
    for _ in range(4):
        learn_after_crawl(c, rep, st, NOW)
    assert "retired" not in st


def test_official_down_falls_back_to_page_counts():
    assert official_site_down(CrawlReport(pages_ok=0, pages_failed=2))
    assert not official_site_down(CrawlReport(pages_ok=3))


# -- 4. order dates in the future are re-derived ----------------------------------------------------------

DRAFT_TEXT = ("CENTRAL ELECTRICITY REGULATORY COMMISSION\nComments on Draft Fifth Amendment, dated 12.11.2026\n"
              "Proposed effective date 30.04.2027 for commissioning of ISTS projects.")


def test_future_order_date_redated_from_text(tmp_path):
    arc = Archive(tmp_path)
    rec = {"id": "a1", "url": "https://x.in/a.pdf", "commission": "cerc", "status": "done", "sha256": "f" * 64,
           "order_date": "2027-04-30", "discovered": "2026-12-17T12:10Z", "context": "", "anchor": "FEPL"}
    rec["text_path"] = arc.write_text(rec, DRAFT_TEXT)
    arc.upsert(rec)
    arc.upsert({"id": "b2", "url": "https://x.in/b.pdf", "commission": "cerc", "status": "done",
                "order_date": "2027-01-01", "discovered": "2026-12-17T12:10Z", "anchor": "Draft Amendment"})
    arc.upsert({"id": "c3", "url": "https://x.in/c.pdf", "commission": "cerc", "status": "done",
                "order_date": "2026-12-16", "discovered": "2026-12-17T12:10Z"})
    assert redate_future(arc) == 2
    assert arc.records["a1"]["order_date"] == "2026-11-12"
    assert "order_date" not in arc.records["b2"]
    assert arc.records["c3"]["order_date"] == "2026-12-16"


def test_latest_order_ignores_future_dates(tmp_path):
    arc = Archive(tmp_path)
    arc.upsert({"id": "a", "url": "https://x.in/a.pdf", "commission": "x", "status": "done",
                "order_date": "2027-04-30", "discovered": "2026-12-17T12:10Z"})
    arc.upsert({"id": "b", "url": "https://x.in/b.pdf", "commission": "x", "status": "done",
                "order_date": "2026-12-16", "discovered": "2026-12-17T12:10Z"})
    _, data = health([_comm()], arc, _Fetcher(), RunStats())
    assert data["x"]["latest_order"] == "2026-12-16"
