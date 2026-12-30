"""27-Dec: archive split into a public repo (hosted shards) + India runner; they must never edit the same files."""
import json

from regscraper.cli import main
from regscraper.store import Archive


def test_crawl_state_is_one_file_per_commission(tmp_path):
    arc = Archive(tmp_path)
    (arc.state_dir / "crawl.json").write_text(json.dumps({"cerc": {"last_crawl": "x"}, "tgerc": {"last_crawl": "y"}}))
    st = arc.state()                                  # legacy file still read
    assert st["tgerc"]["last_crawl"] == "y"
    st["cerc"]["last_crawl"] = "z"
    arc.save_state(st)
    assert not (arc.state_dir / "crawl.json").exists()
    assert json.loads((arc.state_dir / "crawl/cerc.json").read_text()) == {"last_crawl": "z"}
    assert Archive(tmp_path).state() == {"cerc": {"last_crawl": "z"}, "tgerc": {"last_crawl": "y"}}


def test_shards_split_hosted_and_india(capsys, tmp_path):
    main(["--data", str(tmp_path), "shards", "-n", "6"])
    hosted = {c for s in json.loads(capsys.readouterr().out)["shard"] for c in s.split(",")}
    main(["--data", str(tmp_path), "shards", "--runner", "india", "-n", "1"])
    india = json.loads(capsys.readouterr().out)["shard"]
    assert len(india) == 1 and set(india[0].split(",")) >= {"tgerc", "kerc", "tnerc"}
    assert not hosted & set(india[0].split(","))     # no site in both
    assert {"cerc", "aptel", "derc"} <= hosted and len(hosted) + len(india[0].split(",")) == 31


def test_retarget_copies(tmp_path):
    arc = Archive(tmp_path)
    arc.upsert({"id": "a", "url": "u", "commission": "cerc", "status": "done",
                "pdf_url": "https://github.com/ankitmttl/regscraper/releases/download/pdf-cerc-2026-12/x.pdf"})
    arc.save()
    main(["--data", str(tmp_path), "retarget-copies", "--from-repo", "ankitmttl/regscraper"])
    r = Archive(tmp_path).records["a"]
    assert r["copy_pending"] and "pdf_url" not in r and r["private_copy_url"].endswith("x.pdf")


def test_india_runner_codes_match_config():
    import pathlib
    import re
    from regscraper.config import load
    root = pathlib.Path(__file__).parent.parent
    wf = root / ".github/workflows/scrape.yml"
    m = re.search(r"INDIA_CODES: ([a-z,]+)", wf.read_text())
    if not m:  # the public repo has no India runner workflow
        return
    assert set(m.group(1).split(",")) == {c.code for c in load(root / "config/commissions.yaml") if c.proxy}


def test_plan_step_python_not_in_nested_heredoc():
    # bash 3.2 (macOS) brace-expanded a dict comprehension inside `<(python3 - <<'EOF' ...)` on 27-Dec
    import pathlib
    import yaml
    wf = pathlib.Path(__file__).parent.parent / ".github/workflows/scrape.yml"
    jobs = yaml.safe_load(wf.read_text())["jobs"]
    if "scrape" not in jobs:
        return
    plan = next((s for s in jobs["scrape"]["steps"] if s.get("id") == "plan"), None)
    if plan:
        assert "<(python3 - <<" not in plan["run"]
