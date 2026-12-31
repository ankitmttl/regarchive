"""31-Dec (after slices 52933379433, 52939540832): CSERC's year form posted like a browser."""
import datetime as dt
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bs4 import BeautifulSoup

from regscraper import config
from regscraper.crawl import crawl
from regscraper.fetch import Fetcher, form_controls

FIX = Path(__file__).parent / "fixtures"
DATE_FIELDS = ("txtSubject", "txtPartyName", "txtFromDate", "txtToDate")


def test_form_controls_are_what_a_browser_submits():
    html = """<form><input type=hidden name=h value=1><input name=t><input type=text name=e value="">
      <input type=checkbox name="o[]" value=1><input type=checkbox name="o[]" value=2 checked>
      <input type=radio name=r value=a><input type=radio name=r value=b checked>
      <select name=s><option value=x>X</option><option value=y selected>Y</option></select>
      <select name=f><option value=first>F</option><option value=second>S</option></select>
      <select name=m multiple><option value=1>1</option></select>
      <textarea name=ta>hi</textarea><input type=submit name=go value=Go><input type=password name=p value=z>
      <input name=d value=q disabled></form>"""
    data = form_controls(BeautifulSoup(html, "lxml").form)
    assert data == {"h": "1", "t": "", "e": "", "o[]": "2", "r": "b", "s": "y", "f": "first", "ta": "hi"}


def test_cserc_year_form_posts_the_empty_date_fields(tmp_path):
    # coverage-probe 52947770415 (hosted): show_order_passed_in_petition_new#cmbYear=2020..2025 all came back with
    # the same 135 rows (the default 2026 list) and "The From Date must be in format dd-mm-yyyy" – only hidden
    # inputs were posted, and the CodeIgniter form rejects a post without its (empty) text fields. 2022-25
    # coverage stayed at 21-34 % although the year forms ran.
    form_page = (FIX / "cserc_orders_new_form.html").read_bytes()
    rejected = (FIX / "cserc_orders_new_rejected.html").read_bytes()
    assert b"must be in format" in rejected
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
            self._send(form_page.replace(b"https://cserc.gov.in", f"http://{host}".encode()))

        def do_POST(self):
            form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode(),
                                         keep_blank_values=True)
            posted.append(form)
            if not all(k in form for k in DATE_FIELDS):
                return self._send(rejected)
            y = form["cmbYear"][0]
            self._send((f'<html><body><table><tr><td>{y}</td><td>Petition No. 9/{y}</td><td>X vs CSPDCL</td>'
                        f'<td><a href="/upload/order/O-9-{y}.pdf">Order</a></td></tr></table></body></html>').encode())

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host = f"127.0.0.1:{srv.server_port}"
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"""commissions:
  - code: cserc
    name: CSERC
    hosts: ["{host}"]
    seeds: []
    year_forms:
      - {{url: "http://{host}/Welcome/show_order_passed_in_petition_new", field: cmbYear, submit: {{cmdShow: Show}}, since: 2024}}
""")
    (c,) = config.load(cfg, today=dt.date(2026, 12, 31))
    f = Fetcher(contact="test", delay=0.01)
    try:
        rep = crawl(c, f, seeds=c.form_seeds)
    finally:
        f.close()
        srv.shutdown()
    assert len(posted) == 2
    for form, year in zip(posted, ("2025", "2024")):
        assert form["cmbYear"] == [year]                      # the year asked for, not the page's selected one
        assert all(form[k] == [""] for k in DATE_FIELDS)      # empty, as a browser sends them
        assert "options[]" not in form and "txt_search" not in form   # unchecked boxes, other forms: not sent
        assert form["cmdShow"] == ["Show"]
    assert {f"http://{host}/upload/order/O-9-2025.pdf", f"http://{host}/upload/order/O-9-2024.pdf"} <= set(rep.candidates)
