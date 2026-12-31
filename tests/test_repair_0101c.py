"""1-Jan, hosted slice 53029499708: the CSERC shard ran 38 minutes, processed 0 and failed 11 – each a
variant of 10-04-2026_1775816079.pdf (news 416) streamed to the 100 MB cap and failed `too_large` once more.
CSERC's 138 `too_large` failures are 18 files, each failed under ~8 listing-position urls: a failed variant
never hid a re-found one. A file too large under one url is too large under all of them, so a `too_large`
variant now answers for the rest (discovery and the queue). Urls are real records of data/index/cserc.jsonl.
"""
import json

from regscraper.pipeline import dedupe_alias_pending
from regscraper.store import DONE, FAILED, PENDING, Archive, doc_id

BASE = "https://cserc.gov.in/Welcome/news_list_download/./upload_news/"
BIG = {"url": BASE + "10-04-2026_1775816079.pdf/1/416/62/0", "status": FAILED, "error": "too_large",
       "retryable": False, "attempts": 1}


def _arc(tmp_path, recs):
    d = tmp_path / "data" / "index"
    d.mkdir(parents=True)
    lines = [json.dumps({"commission": "cserc", "attempts": 0, "id": doc_id(r["url"])} | r) for r in recs]
    (d / "cserc.jsonl").write_text("\n".join(lines) + "\n")
    return Archive(tmp_path / "data")


def test_too_large_variant_hides_a_refound_url(tmp_path):
    a = _arc(tmp_path, [BIG])
    old = a.get_alias(BASE + "10-04-2026_1775816079.pdf/1/416/57/0")
    assert old is not None and old["error"] == "too_large"


def test_queued_variant_of_a_too_large_file_is_not_fetched(tmp_path):
    q = {"url": BASE + "10-04-2026_1775816079.pdf/1/416/14/0", "status": PENDING}
    other = {"url": BASE + "10-04-2026_1775816996.pdf/1/421/10/48", "status": PENDING}  # another file
    a = _arc(tmp_path, [BIG, q, other])
    assert dedupe_alias_pending(a) == 1
    r = a.records[doc_id(q["url"])]
    assert r["status"] == FAILED and r["error"] == "too_large" and r["retryable"] is False
    assert a.records[doc_id(other["url"])]["status"] == PENDING
    assert dedupe_alias_pending(a) == 0
    assert q["url"] not in {p["url"] for p in a.pending()}


def test_url_specific_failure_still_lets_a_variant_through(tmp_path):
    f = dict(BIG, error="http_404")
    q = {"url": BASE + "10-04-2026_1775816079.pdf/1/416/14/0", "status": PENDING}
    a = _arc(tmp_path, [f, q])
    assert dedupe_alias_pending(a) == 0
    assert a.records[doc_id(q["url"])]["status"] == PENDING


def test_an_archived_copy_still_wins(tmp_path):
    done = {"url": BASE + "10-04-2026_1775816079.pdf/1/416/40/0", "status": DONE, "sha256": "s"}
    q = {"url": BASE + "10-04-2026_1775816079.pdf/1/416/14/0", "status": PENDING}
    a = _arc(tmp_path, [BIG, done, q])
    assert dedupe_alias_pending(a) == 1
    assert a.records[doc_id(q["url"])]["status"] != PENDING
    assert a.get_alias(q["url"])["status"] == DONE
