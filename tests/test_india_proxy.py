"""Geo-blocked commissions are fetched through the India proxy (INDIA_PROXY); everything else goes direct."""
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from regscraper.config import load, proxy_hosts
from regscraper.fetch import Fetcher, FetchError, _playwright_proxy

ROOT = Path(__file__).resolve().parents[1]
GEO_BLOCKED = {"kerc", "tgerc", "rerc", "tnerc", "aperc", "herc", "pserc", "wberc", "aerc", "terc", "merc", "jercjk"}  # merc: its gazette portal is searched from the India runner (28-Dec)


class _Recorder(BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):
        type(self).seen.append(self.path)
        body = b"<html>ok</html>"
        self.send_response(404 if self.path.endswith("/robots.txt") else 200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def proxy_server():
    _Recorder.seen = []
    srv = HTTPServer(("127.0.0.1", 0), _Recorder)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def test_only_marked_hosts_use_the_proxy(proxy_server, monkeypatch):
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    port = proxy_server.server_address[1]
    f = Fetcher(delay=0, proxy=f"http://u:p@127.0.0.1:{port}", proxy_hosts=frozenset({"tgerc.telangana.gov.in"}))
    r = f.get("http://tgerc.telangana.gov.in/currentyearorders.php")
    assert r.status == 200
    # a proxy receives the absolute URL; that's how we know the request went through it
    assert "http://tgerc.telangana.gov.in/currentyearorders.php" in _Recorder.seen
    assert f.proxies_for("https://cercind.gov.in/x") is None
    # direct requests reach the local server as plain paths, never as proxied absolute URLs
    f.get(f"http://127.0.0.1:{port}/direct")
    assert "/direct" in _Recorder.seen


def test_no_proxy_configured_means_direct():
    f = Fetcher(proxy=None, proxy_hosts=frozenset({"tgerc.telangana.gov.in"}))
    assert f.proxies_for("https://tgerc.telangana.gov.in/") is None


def test_dead_proxy_is_reported_as_proxy_failure():
    f = Fetcher(delay=0, timeout=3, obey_robots=False, proxy="http://127.0.0.1:9",
                proxy_hosts=frozenset({"tgerc.telangana.gov.in"}))
    with pytest.raises(FetchError) as e:
        f.get("http://tgerc.telangana.gov.in/")
    assert e.value.kind == "proxy"
    assert "127.0.0.1" not in str(e.value)  # never leak the proxy address/credentials into reports


def test_playwright_proxy_splits_credentials():
    assert _playwright_proxy("http://scraper:s%40cret@203.0.113.5:3128") == {
        "server": "http://203.0.113.5:3128", "username": "scraper", "password": "s@cret"}
    assert _playwright_proxy("http://203.0.113.5:3128") == {"server": "http://203.0.113.5:3128"}


def test_geo_blocked_commissions_are_marked():
    cs = load(ROOT / "config/commissions.yaml")
    assert {c.code for c in cs if c.proxy} == GEO_BLOCKED
    assert "tgerc.telangana.gov.in" in proxy_hosts(cs) and "cercind.gov.in" not in proxy_hosts(cs)


# -- monthly cap: a paid proxy bills per GB -------------------------------------------------------------

from regscraper.cli import _month, proxy_budget, record_proxy_usage  # noqa: E402


def test_proxy_stops_when_allowance_is_spent(proxy_server, monkeypatch):
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    port = proxy_server.server_address[1]
    f = Fetcher(delay=0, obey_robots=False, proxy=f"http://127.0.0.1:{port}",
                proxy_hosts=frozenset({"tgerc.telangana.gov.in"}))
    f.proxy_budget = 10  # bytes
    f.get("http://tgerc.telangana.gov.in/a")  # 15-byte page: allowed, then the allowance is gone
    assert f.proxy_used == 15 and f.proxy_exhausted("http://tgerc.telangana.gov.in/b")
    with pytest.raises(FetchError) as e:
        f.get("http://tgerc.telangana.gov.in/b")
    assert e.value.kind == "proxy_budget"
    assert len(_Recorder.seen) == 1  # the second request never reached the proxy
    assert not f.proxy_exhausted("https://cercind.gov.in/x")  # direct sites are never capped


def test_monthly_usage_adds_up_across_runs(tmp_path):
    usage = tmp_path / "proxy_usage.jsonl"
    assert proxy_budget(usage, None) == 2000 * 2**20
    record_proxy_usage(usage, 300 * 2**20)
    record_proxy_usage(usage, 200 * 2**20)
    usage.write_text(usage.read_text() + '{"month": "1999-01", "bytes": 99999999999}\n')  # old month ignored
    assert proxy_budget(usage, "1000") == 500 * 2**20
    assert all(f'"month": "{_month()}"' in l for l in usage.read_text().splitlines()[:2])
    record_proxy_usage(usage, 600 * 2**20)
    assert proxy_budget(usage, "1000") == 0


def test_capped_document_stays_pending(tmp_path):
    from regscraper.pipeline import Options, process_one
    from regscraper.store import PENDING, Archive

    class Capped:
        def get(self, url, **kw):
            raise FetchError("proxy_budget", "used up")

    arc = Archive(tmp_path)
    rec = {"id": "x", "url": "https://tgerc.telangana.gov.in/a.pdf", "commission": "tgerc",
           "status": PENDING, "attempts": 0}
    assert process_one(rec, arc, Capped(), None, Options(), True) == "fetch:proxy_budget"
    assert rec["status"] == PENDING and rec["attempts"] == 0
