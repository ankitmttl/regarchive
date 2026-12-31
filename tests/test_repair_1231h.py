"""31-Dec: robots.txt answers handled by one policy (RFC 9309), not per site.

DHBVN/UHBVN's robots.txt answered HTTP 500; the fetcher took any unreadable robots.txt as allow-all."""
import datetime as dt
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from regscraper import fetch as fm
from regscraper.fetch import FetchError, Fetcher


def _server(robots_status, robots_body=b"", ctype="text/plain"):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/robots.txt":
                self.send_response(robots_status)
                self.send_header("Content-Type", ctype)
                self.end_headers()
                self.wfile.write(robots_body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.end_headers()
            self.wfile.write(b"%PDF-1.4 x")

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def _f(tmp_path):
    f = Fetcher(delay=0, timeout=3, robots_dir=tmp_path / "robots")
    f.session_retries = 0
    return f


@pytest.mark.parametrize("status,body,ctype,verdict", [
    (200, b"User-agent: *\nDisallow: /private/\n", "text/plain", "allow"),
    (404, b"", "text/html", "allow"),
    (410, b"", "text/plain", "allow"),
    (200, b"<html>home page</html>", "text/html", "allow"),   # soft 404
    (403, b"", "text/plain", "allow"),   # RFC 2.3.1.3: any 4xx (see test_repair_1231j)
    (401, b"", "text/plain", "allow"),
    (500, b"Liferay error", "text/html", "hold"),
    (503, b"", "text/plain", "hold"),
])
def test_every_robots_answer_has_a_verdict(tmp_path, status, body, ctype, verdict):
    srv, base = _server(status, body, ctype)
    try:
        assert _f(tmp_path).robots_verdict(base + "/orders/a.pdf") == verdict
    finally:
        srv.shutdown()


def test_held_host_waits_without_failing_and_remembers_since(tmp_path):
    srv, base = _server(500)
    try:
        f = _f(tmp_path)
        with pytest.raises(FetchError) as e:
            f.get(base + "/a.pdf")
        assert e.value.kind == "robots_unavailable"          # pipeline: no attempt spent, stays queued
        assert "held" in f.robots_held()[base[7:]]
        saved = json.loads(next((tmp_path / "robots").glob("*.json")).read_text())
        assert saved["undefined_since"] == dt.date.today().isoformat()
    finally:
        srv.shutdown()


def test_last_good_copy_is_used_while_robots_errors(tmp_path):
    srv, base = _server(200, b"User-agent: *\nDisallow: /private/\n")
    _f(tmp_path).robots_verdict(base + "/x")
    srv.shutdown()
    srv, base2 = _server(500)
    try:
        # same host file name: copy the saved state onto the new port's host
        src = next((tmp_path / "robots").glob("*.json"))
        (tmp_path / "robots" / (base2[7:].replace(":", "_") + ".json")).write_text(src.read_text())
        f = _f(tmp_path)
        assert f.robots_verdict(base2 + "/orders/a.pdf") == "allow"
        assert f.robots_verdict(base2 + "/private/a.pdf") == "disallow"
        assert not f.robots_held()
    finally:
        srv.shutdown()


def test_robots_erroring_30_days_is_taken_as_absent(tmp_path):
    srv, base = _server(500)
    try:
        d = tmp_path / "robots"
        d.mkdir()
        since = (dt.date.today() - dt.timedelta(days=fm.ROBOTS_HOLD_DAYS)).isoformat()
        (d / (base[7:].replace(":", "_") + ".json")).write_text(json.dumps({"undefined_since": since}))
        f = _f(tmp_path)
        assert f.robots_verdict(base + "/a.pdf") == "allow"
        assert "taken as absent" in next(iter(f.robots_notes.values()))
    finally:
        srv.shutdown()


def test_a_good_answer_clears_the_hold(tmp_path):
    d = tmp_path / "robots"
    srv, base = _server(200, b"User-agent: *\nDisallow:\n")
    try:
        d.mkdir()
        p = d / (base[7:].replace(":", "_") + ".json")
        p.write_text(json.dumps({"undefined_since": "2026-12-01"}))
        assert _f(tmp_path).robots_verdict(base + "/a.pdf") == "allow"
        assert "undefined_since" not in json.loads(p.read_text())
    finally:
        srv.shutdown()


def test_unreachable_host_is_held_not_allowed(tmp_path):
    f = Fetcher(delay=0, timeout=1, robots_dir=tmp_path / "robots")
    assert f.robots_verdict("http://127.0.0.1:9/a.pdf") == "hold"
