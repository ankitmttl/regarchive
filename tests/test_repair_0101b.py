"""1-Jan, hosted slice 53023536786: CSERC found ~360 "new" files every slice and spent its 40-minute shard
fetching them, processing none – each was a file already held. CSERC links its news files through
news_list_download/./upload_news/<file>.pdf/<file no.>/<news id>/<row>/<page>; the row and page shift whenever a
news item is added, so every slice met every file under a new url (31-08-2026_1788162794.pdf: 10 records,
23-Dec … 31-Dec). The alias key now drops trailing listing positions after a document's file name, and a
duplicate whose file is archived answers for its variants too. Urls below are real records of
data/index/cserc.jsonl.
"""
import json

from regscraper.pipeline import dedupe_alias_pending
from regscraper.store import DONE, DUPLICATE, PENDING, Archive, alias_key, doc_id

BASE = "https://cserc.gov.in/Welcome/news_list_download/./upload_news/"


def _arc(tmp_path, recs):
    d = tmp_path / "data" / "index"
    d.mkdir(parents=True)
    lines = [json.dumps({"commission": "cserc", "attempts": 0, "id": doc_id(r["url"])} | r) for r in recs]
    (d / "cserc.jsonl").write_text("\n".join(lines) + "\n")
    return Archive(tmp_path / "data")


def test_listing_positions_are_not_part_of_the_files_identity():
    a = alias_key(BASE + "31-07-2025_17539625451.pdf/2/380/57/28")
    assert a == alias_key(BASE + "31-07-2025_17539625451.pdf/2/380/48/31")
    assert a == alias_key(BASE + "31-07-2025_17539625451.pdf")
    # another file of the same news item, and ordinary paths, stay distinct
    assert a != alias_key(BASE + "31-07-2025_1753962545.pdf/1/380/57/28")
    assert alias_key("https://x.gov.in/orders/2025/12") != alias_key("https://x.gov.in/orders/2025/13")
    assert alias_key("https://x.gov.in/a.pdf/view") != alias_key("https://x.gov.in/a.pdf")


def test_refound_variant_of_archived_file_is_not_queued(tmp_path):
    a = _arc(tmp_path, [{"url": BASE + "31-07-2025_17539625451.pdf/2/380/57/28", "status": DONE, "sha256": "s1"}])
    old = a.get_alias(BASE + "31-07-2025_17539625451.pdf/2/380/48/31")
    assert old is not None and old["status"] == DONE


def test_variant_of_a_duplicate_is_held_too(tmp_path):
    # 31-08-2026_1788162794.pdf was archived as upload/merge_pdf/89Of2026.pdf; every news_list_download
    # record of it is a duplicate, and each slice queued it once more
    merged = {"url": "https://cserc.gov.in/upload/merge_pdf/89Of2026.pdf", "status": DONE, "sha256": "s2"}
    dup = {"url": BASE + "31-08-2026_1788162794.pdf/1/443/38/22", "status": DUPLICATE,
           "duplicate_of": doc_id(merged["url"])}
    queued = {"url": BASE + "31-08-2026_1788162794.pdf/1/443/13/24", "status": PENDING}
    a = _arc(tmp_path, [merged, dup])
    assert a.get_alias(queued["url"])["id"] == doc_id(dup["url"])
    a = _arc(tmp_path / "b", [merged, dup, queued])
    assert dedupe_alias_pending(a) == 1
    r = a.records[doc_id(queued["url"])]
    assert r["status"] == DUPLICATE and r["duplicate_of"] == doc_id(merged["url"])
    assert dedupe_alias_pending(a) == 0


def test_duplicate_of_a_queued_variant_does_not_hide_the_queue(tmp_path):
    first = {"url": BASE + "30-12-2025_1767088129.pdf/1/396/7/16", "status": PENDING, "discovered": "2026-12-20T09:05Z"}
    other = {"url": BASE + "30-12-2025_1767088129.pdf/1/396/38/37", "status": PENDING, "discovered": "2026-12-31T19:17Z"}
    a = _arc(tmp_path, [first, other])
    assert dedupe_alias_pending(a) == 1
    assert dedupe_alias_pending(a) == 0
    assert sum(r["status"] == PENDING for r in a.records.values()) == 1
