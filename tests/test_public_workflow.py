import pathlib

import yaml

ROOT = pathlib.Path(__file__).parent.parent
WF = ROOT / ".github/workflows"


def _all_jobs():
    for f in WF.glob("*.yml"):
        for name, job in yaml.safe_load(f.read_text())["jobs"].items():
            yield f.name, name, job


def test_public_repo_never_uses_a_self_hosted_runner():
    # anyone can open a pull request on a public repo; a self-hosted runner here could be made to run their code
    for f, name, job in _all_jobs():
        assert "self-hosted" not in str(job["runs-on"]), (f, name)


def test_shards_hand_only_their_own_commissions_to_the_collector():
    wf = yaml.safe_load((WF / "scrape.yml").read_text())
    pack = next(s for s in wf["jobs"]["shard"]["steps"] if s.get("name") == "Package this shard's files")["run"]
    assert 'data/index/$c.jsonl' in pack and 'data/text/$c' in pack and 'data/state/crawl/$c.json' in pack
    assert "git push" not in "".join(s.get("run", "") for s in wf["jobs"]["shard"]["steps"])  # only the collector commits
    assert wf["jobs"]["collect"]["needs"] == "shard" and "--sync-issues" in str(wf["jobs"]["collect"]["steps"])
    assert "--runner hosted" in str(wf["jobs"]["plan"]["steps"])
