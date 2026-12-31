"""31-Dec 13:19 (slice 52971604229): aptel.gov.in and www.derc.gov.in answer HTTP 403 to /robots.txt while
serving every order. The 12:55 policy read 401/403 as disallow-all and failed 2,000 APTEL files as `robots`.
RFC 9309 2.3.1.3: every 4xx means "unavailable" – the crawler MAY access any resource."""
import json

from regscraper.fetch import Fetcher
from test_repair_1231h import _server


def _f(tmp_path):
    f = Fetcher(delay=0, timeout=3, robots_dir=tmp_path / "robots")
    f.session_retries = 0
    return f


def test_robots_403_allows_the_documents(tmp_path):
    srv, base = _server(403, b"<html>Forbidden</html>", "text/html")
    try:
        f = _f(tmp_path)
        assert f.robots_verdict(base + "/sites/default/files/2026-11/APL%20No.360%20OF%202017-N.pdf") == "allow"
        assert f.robots_rule(base + "/x.pdf") is None
        assert f.get(base + "/x.pdf").body.startswith(b"%PDF")
    finally:
        srv.shutdown()


def test_saved_forbidden_state_no_longer_blocks_while_robots_errors(tmp_path):
    # state written by the 12:55 policy, then robots.txt stops answering (network error -> undefined)
    d = tmp_path / "robots"
    d.mkdir()
    (d / "127.0.0.1_9.json").write_text(json.dumps({"kind": "forbidden", "checked": "2026-12-31"}))
    f = Fetcher(delay=0, timeout=1, robots_dir=d)
    f.session_retries = 0
    assert f.robots_verdict("http://127.0.0.1:9/orders/a.pdf") == "allow"


def test_robots_failed_files_are_requeued_when_robots_allows(tmp_path):
    from regscraper.pipeline import requeue_robots_lifted
    from regscraper.store import FAILED, PENDING, Archive, doc_id

    ok, ok_base = _server(403)                                        # aptel.gov.in: 403 robots.txt
    shut, shut_base = _server(200, b"User-agent: *\nDisallow: /\n")   # cis.aptel.gov.in: Disallow: /
    try:
        arc = Archive(tmp_path / "arc")
        a = ok_base + "/old_website/daily_orders/Oct2014/A.No.241%20of%2014_15.10.2014.pdf"
        b = shut_base + "/aptel/aptelapi/gen_pdf.php?filepath=x"
        for u in (a, b):
            arc.upsert({"id": doc_id(u), "url": u, "commission": "aptel", "status": FAILED, "attempts": 1,
                        "error": "robots", "last_try": "2026-12-31T13:19Z"})
        assert requeue_robots_lifted(arc, _f(tmp_path)) == 1
        assert arc.records[doc_id(a)]["status"] == PENDING and arc.records[doc_id(a)]["attempts"] == 0
        assert "error" not in arc.records[doc_id(a)]
        assert arc.records[doc_id(b)]["status"] == FAILED
    finally:
        ok.shutdown()
        shut.shutdown()
