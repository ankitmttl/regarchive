"""31-Dec (09:25 repair, after slice 52927029256): APTEL's daily-order files sit on a robots-blocked host."""
import threading
import urllib.robotparser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from regscraper import config
from regscraper.crawl import crawl
from regscraper.fetch import Fetcher, _render_kind

FIX = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).resolve().parents[1]
# https://cis.aptel.gov.in/robots.txt as served on 31-Dec (run 52940087666; last-modified 06-Nov-2026)
CIS_ROBOTS = "User-agent: *\nDisallow: /\n"


def test_documents_on_a_robots_blocked_host_are_not_queued(tmp_path):
    # real result page of /en/dailyorder/tab3 (Dec 2026): every order links cis.aptel.gov.in/.../gen_pdf.php
    page = (FIX / "aptel_dailyorder_dec2026_trimmed.html").read_bytes()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body, ctype = (b"User-agent: *\nDisallow:\n", "text/plain") if self.path == "/robots.txt" else (page, "text/html")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host = f"127.0.0.1:{srv.server_port}"
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"""commissions:
  - code: aptel
    name: APTEL
    hosts: ["{host}", cis.aptel.gov.in]
    seeds: [http://{host}/en]
""")
    (c,) = config.load(cfg)
    cis = urllib.robotparser.RobotFileParser()
    cis.parse(CIS_ROBOTS.splitlines())

    class F(Fetcher):
        def robots_verdict(self, url):
            if urlsplit(url).netloc == "cis.aptel.gov.in":
                return "allow" if cis.can_fetch(self.ua, url) else "disallow"
            return super().robots_verdict(url)

    f = F(contact="test", delay=0.01)
    try:
        rep = crawl(c, f, max_depth=0)
    finally:
        f.close()
        srv.shutdown()
    assert rep.pages_ok == 1
    assert not [u for u in rep.candidates if "gen_pdf" in u]
    assert rep.robots_docs["cis.aptel.gov.in"] == 5


def test_aptel_config_has_no_blocked_host_or_date_forms():
    (c,) = config.load(ROOT / "config/commissions.yaml", {"aptel"})
    assert "cis.aptel.gov.in" not in c.hosts
    assert not c.form_seeds


def test_render_errors_keep_the_network_kind():
    class TimeoutError(Exception):  # playwright's own class name
        pass
    assert _render_kind(TimeoutError("Timeout 45000ms exceeded.")) == "timeout"
    assert _render_kind(Exception("Page.goto: Timeout 45000ms exceeded.\nCall log: navigating")) == "timeout"
    assert _render_kind(Exception("Page.goto: net::ERR_CONNECTION_TIMED_OUT at https://erckerala.org/")) == "connect"
    assert _render_kind(Exception("Page.goto: net::ERR_NAME_NOT_RESOLVED")) == "connect"
    assert _render_kind(Exception("Target page, context or browser has been closed")) == "render_failed"
