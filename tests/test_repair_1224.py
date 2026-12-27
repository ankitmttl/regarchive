"""24-Dec repairs: calendar issue uses the given day; a lost slice's unpushed work is rescued before checkout."""
import datetime as dt
import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _step(workflow, name):
    wf = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
    job = next(iter(wf["jobs"].values()))
    return job["steps"], next(s for s in job["steps"] if s.get("name") == name)


def _git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _repo(tmp_path):
    remote = tmp_path / "regarchive.git"   # the rescue only acts on a regarchive checkout
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", "-q", str(remote), str(seed))
    _git(seed, "checkout", "-q", "-b", "main")
    (seed / "data/index").mkdir(parents=True)
    (seed / "data/index/kerc.jsonl").write_text('{"id": "a", "status": "pending"}\n')
    _git(seed, "add", ".")
    _git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    _git(seed, "push", "-q", "origin", "main")
    ws = tmp_path / "ws"
    _git(tmp_path, "clone", "-q", str(remote), str(ws))
    return remote, seed, ws


def _rescue(ws, remote):
    _, step = _step("scrape.yml", "Rescue a lost slice's work")
    env = {**os.environ, "TOKEN": "t0ken", "REPO_URL": f"file://{remote}", "INDIA_CODES": "kerc,tgerc"}
    return subprocess.run(["bash", "-e", "-c", step["run"]], cwd=ws, env=env, capture_output=True, text=True, timeout=60)


def test_rescue_runs_before_checkout():
    steps, step = _step("scrape.yml", "Rescue a lost slice's work")
    assert steps.index(step) < next(i for i, s in enumerate(steps) if s.get("id") == "checkout")


def test_lost_slice_work_is_pushed_even_after_another_push(tmp_path):
    remote, seed, ws = _repo(tmp_path)
    (ws / "data/index/kerc.jsonl").write_text('{"id": "a", "status": "done"}\n')   # the lost slice's progress
    (ws / "data/text/kerc").mkdir(parents=True); (ws / "data/text/kerc/a.txt").write_text("order text")
    (ws / "data/index/cerc.jsonl").write_text('{"id": "b"}\n')                    # not this runner's: left alone
    (ws / "build").mkdir(); (ws / "build/x.pdf").write_text("scratch")            # not archived
    (seed / "reports").mkdir(); (seed / "reports/health.md").write_text("other run")  # remote moved on
    _git(seed, "add", "."); _git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x")
    _git(seed, "push", "-q", "origin", "main")
    p = _rescue(ws, remote)
    assert p.returncode == 0, p.stderr
    assert "rescued" in p.stdout
    files = _git(tmp_path, "--git-dir", str(remote), "ls-tree", "-r", "--name-only", "main").split()
    assert "data/text/kerc/a.txt" in files and "reports/health.md" in files and "build/x.pdf" not in files
    assert "data/index/cerc.jsonl" not in files
    assert '"done"' in _git(tmp_path, "--git-dir", str(remote), "show", "main:data/index/kerc.jsonl")


def test_clean_workspace_or_no_checkout_does_nothing(tmp_path):
    remote, _, ws = _repo(tmp_path)
    before = _git(tmp_path, "--git-dir", str(remote), "rev-parse", "main")
    p = _rescue(ws, remote)
    assert p.returncode == 0 and "nothing to rescue" in p.stdout
    assert _git(tmp_path, "--git-dir", str(remote), "rev-parse", "main") == before
    empty = tmp_path / "empty"; empty.mkdir()
    assert _rescue(empty, remote).returncode == 0


def test_test_workflow_does_not_share_the_scrape_checkout():
    wf = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    job = wf["jobs"]["test"]
    co = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout"))
    assert co["with"]["path"] == "_test" and job["defaults"]["run"]["working-directory"] == "_test"


def test_calendar_issue_uses_the_given_day(tmp_path):
    from regscraper.events import EventStore, Watchlist, calendar_issue_body
    from regscraper.regcal import Event
    st = EventStore(tmp_path)
    t = dt.date(2026, 12, 18)
    st.merge([Event(date="2026-12-22", time="11:00", title="CERC hearing 1/MP/2026: X", commission="cerc",
                    kind="hearing", petition="1/MP/2026", detail="X", seen_at="2026-12-10")], t)
    body = calendar_issue_body(st, Watchlist(ROOT / "config/watchlist.yaml"), t)
    assert "1/MP/2026" in body or "X" in body.split("All upcoming")[1]
