"""31-Dec repairs."""
import datetime as dt
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from regscraper import config
from regscraper.crawl import crawl
from regscraper.fetch import Fetcher

FIX = Path(__file__).parent / "fixtures"


def _server(page: bytes, on_post):
    posted = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype="text/html"):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/robots.txt":
                return self._send(b"User-agent: *\nDisallow:\n", "text/plain")
            self._send(page)

        def do_POST(self):
            form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            posted.append((self.path, form))
            self._send(*on_post(self.path, form))

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, posted


def _aptel_cfg(tmp_path, host):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"""commissions:
  - code: aptel
    name: APTEL
    hosts: ["{host}"]
    seeds: [http://{host}/en]
    date_forms:
      - {{url: "http://{host}/en/dailyorder/tab3", form_id: daily-order-date-wise-form, from: from_date,
          to: to_date, since: "2026-09-15", submit: {{op: Submit}}, ajax: true}}
""")
    return cfg


def test_date_form_seeds_one_per_month_until_today(tmp_path):
    (c,) = config.load(_aptel_cfg(tmp_path, "h"), today=dt.date(2026, 12, 31))
    got = [(s.form["from_date"], s.form["to_date"]) for s in c.form_seeds]
    assert got == [("2026-12-01", "2026-12-31"), ("2026-11-01", "2026-11-30"), ("2026-10-01", "2026-10-31"),
                   ("2026-09-15", "2026-09-30")]
    assert all(s.form["op"] == "Submit" and s.form_id == "daily-order-date-wise-form" and s.form_ajax
               for s in c.form_seeds)
    # shallow crawls post the last two months (late uploads); the rest waits for the deep crawl
    assert [s.recent for s in c.form_seeds] == [True, True, False, False]


def test_year_form_recent_is_last_year():
    from regscraper.config import Seed
    assert Seed("u", 0, frozenset()).recent is False


def test_aptel_daily_orders_by_date_range(tmp_path):
    # real page (coverage-probe 52677641999, 30-Dec): /en/dailyorder/tab3 holds three forms; the first is the
    # language dropdown, the date-wise search is "daily-order-date-wise-form" (Drupal: form_build_id + form_id,
    # From/To dates, op=Submit; public, no login or captcha). Orders after 6-Nov-2019 are reachable only here.
    page = (FIX / "aptel_dailyorder_tab3.html").read_bytes()

    # coverage-probe on the branch (31-Dec): a plain POST only redraws the empty form; the Submit button is a
    # Drupal AJAX element (drupalSettings.ajax["edit-actions"]: url /en/dailyorder/tab3?ajax_form=1,
    # callback ::setMessage) whose JSON commands carry the result table, as a browser receives it
    import json

    def result(path, form):
        if "ajax_form=1" not in path:
            return page, "text/html"
        d = form["from_date"][0]
        table = (f'<table><tr><td>1</td><td>APL No. 12 of 2026</td><td>{d}</td>'
                 f'<td><a href="/sites/default/files/dailyorder/APL-12-2026-{d}.pdf">View</a></td></tr></table>')
        cmds = [{"command": "settings", "settings": {}, "merge": True},
                {"command": "insert", "method": "html", "selector": ".result-message", "data": table}]
        return json.dumps(cmds).encode(), "application/json"

    srv, posted = _server(page, result)
    host = f"127.0.0.1:{srv.server_port}"
    (c,) = config.load(_aptel_cfg(tmp_path, host), today=dt.date(2026, 10, 20))
    f = Fetcher(contact="test", delay=0.01)
    try:
        rep = crawl(c, f, seeds=c.form_seeds)
    finally:
        f.close()
        srv.shutdown()
    assert [p for p, _ in posted] == ["/en/dailyorder/tab3?ajax_form=1"] * 2
    for _, form in posted:
        assert form["form_id"] == ["daily_order_date_wise_form"]      # not the language dropdown
        assert form["form_build_id"][0].startswith("form-mQvPVkQ1")
        assert form["op"] == ["Submit"] and "lang_dropdown_select" not in form
        assert form["_drupal_ajax"] == ["1"] and form["_triggering_element_name"] == ["op"]
    assert sorted(form["from_date"][0] for _, form in posted) == ["2026-09-15", "2026-10-01"]
    url = f"http://{host}/sites/default/files/dailyorder/APL-12-2026-2026-10-01.pdf"
    assert url in rep.candidates
    found = rep.candidates[url].found_on
    assert found == f"http://{host}/en/dailyorder/tab3#from_date=2026-10-01&op=Submit&to_date=2026-10-20"
    assert "APL No. 12 of 2026" in rep.candidates[url].context
