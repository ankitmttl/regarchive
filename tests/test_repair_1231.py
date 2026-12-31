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
            self._send(page() if callable(page) else page)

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


def test_berc_order_pages_already_harvested_are_not_fetched_again(tmp_path):
    # real pages (coverage-probe 52900141639, 31-Dec): /orders/daily-orders lists 25 orders a page (~70 pages);
    # each row opens its own page that embeds one PDF (viewer.html?file=.../DO-CN_51_2026-DT-29122026.pdf).
    # Every crawl fetched those ~1,750 item pages again, so the 400-page deep crawl never got past the newest
    # ~150 (archive: daily orders only from ids 3455+; 2022-25 coverage 19-27%).
    from regscraper.pipeline import learn_after_crawl, harvested_pages

    pages = {}
    gets = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            gets.append(self.path)
            body, ctype = ((b"User-agent: *\nDisallow:\n", "text/plain") if self.path == "/robots.txt" else
                           (pages["item"].replace(b"DO-CN_51_2026", self.path.split("/")[-1][:4].encode()), "text/html")
                           if self.path.startswith("/orders/daily-orders/") else
                           (pages["listing"], "text/html") if self.path == "/orders/daily-orders" else
                           (b"<html></html>", "text/html"))
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host = f"127.0.0.1:{srv.server_port}"
    for k, name in (("listing", "berc_daily_orders_listing.html"), ("item", "berc_daily_order_item.html")):
        pages[k] = (FIX / name).read_bytes().replace(b"https://berc.co.in", f"http://{host}".encode())
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"""commissions:
  - code: berc
    name: Bihar ERC
    hosts: ["{host}"]
    seeds: [http://{host}/orders/daily-orders]
    max_depth: 1
    leaf_pages: '/orders/daily-orders/\\d+-'
""")
    (c,) = config.load(cfg)
    st: dict = {}
    f = Fetcher(contact="test", delay=0.0)
    try:
        rep1 = crawl(c, f, max_depth=1)
        first = [p for p in gets if p.startswith("/orders/daily-orders/")]
        learn_after_crawl(c, rep1, st, dt.datetime(2026, 12, 31, tzinfo=dt.timezone.utc))
        gets.clear()
        rep2 = crawl(c, f, max_depth=1, skip_pages=harvested_pages(st))
    finally:
        f.close()
        srv.shutdown()
    assert len(first) == 25
    assert f"http://{host}/images/pdf/daily-orders/2026/3591-DT-29122026.pdf" in rep1.candidates
    assert len(st["harvested"]) == 25 and not any("/orders/daily-orders/" in p for p in st.get("productive", {}))
    assert [p for p in gets if p.startswith("/orders/daily-orders/")] == []    # listing only, items skipped
    assert rep2.leaves_skipped == 25


def test_aptel_result_rows_link_cis_order_files(tmp_path):
    # real AJAX result (branch probe 52901086315, 31-Dec, Dec-2026: 710 rows): every order opens through
    # https://cis.aptel.gov.in/aptel/aptelapi/gen_pdf.php?filepath=<base64 path>; it was read as a page link on
    # another host, so 0 of 710 rows gave a document
    from regscraper.crawl import extract_links, is_document
    from regscraper.extract import petitions_for

    html = (FIX / "aptel_dailyorder_dec2026_trimmed.html").read_text()
    docs, _ = extract_links(html, "https://aptel.gov.in/en/dailyorder/tab3", {})
    assert len(docs) == 5 and all(is_document(u) and u.startswith("https://cis.aptel.gov.in/") for u, _, _ in docs)
    url, anchor, ctx = docs[0]
    assert "APL-306/2023" in ctx and "24/12/2026" in ctx
    assert "APL 306/2023" in petitions_for("", ctx)
    # cis.aptel.gov.in's robots.txt disallows everything (31-Dec 09:25): the host is no longer in the config,
    # see test_repair_1231d


def test_aptel_file_name_from_base64_path():
    from regscraper.pipeline import file_name
    u = ("https://cis.aptel.gov.in/aptel/aptelapi/gen_pdf.php?filepath=L2hvbWUvYXB0ZWxlZmlsaW5nX25hcy9kZW1vL3VwbG9hZF9k"
         "b2MvZWZpbGluZy8vYXB0ZWwvY2FzZWRvYy9vcmRlcnMvZGVsaGkvMjAyNi0xMi0yNC9jb3VydHMvMi8xNDIzMDUxKSBhcGwgLSAzMDYgb2YgMj"
         "AyMy5wZGY=")
    assert file_name(u) == "1423051) apl - 306 of 2023.pdf"
    assert file_name("https://x/a/b%20c.pdf") == "b c.pdf"


def test_cserc_orders_by_year_form(tmp_path):
    # real page (coverage-probe on the India runner, 31-Dec): show_order_passed_in_petition_new lists one year
    # (default) and takes cmbYear + cmdShow=Show for 2020-2026; it is the page's third form (after the site search
    # and a keyword search), with no id. The old list (show_order_passed_in_petition) has 2004-2020.
    # 2022-25 coverage was 21-34 %.
    raw = (FIX / "cserc_orders_new_form.html").read_bytes()
    box = {}

    def result(path, form):
        y = form["cmbYear"][0]
        return (f'<html><body><table><tr><td>{y}</td><td>Petition No. 7/{y}</td><td>X vs CSPDCL</td>'
                f'<td><a href="/upload/order/O-7-{y}.pdf">Order</a></td></tr></table></body></html>').encode(), "text/html"

    srv, posted = _server(lambda: box["page"], result)
    host = f"127.0.0.1:{srv.server_port}"
    box["page"] = raw.replace(b"https://cserc.gov.in", f"http://{host}".encode())   # absolute form actions
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"""commissions:
  - code: cserc
    name: CSERC
    hosts: ["{host}"]
    seeds: []
    year_forms:
      - {{url: "http://{host}/Welcome/show_order_passed_in_petition_new", field: cmbYear, submit: {{cmdShow: Show}}, since: 2024}}
      - {{url: "http://{host}/Welcome/show_order_passed_in_petition", field: cmbYear, submit: {{cmdShow: Show}}, until: 2020, since: 2019}}
""")
    (c,) = config.load(cfg, today=dt.date(2026, 12, 31))
    assert [s.form["cmbYear"] for s in c.form_seeds] == ["2025", "2024", "2020", "2019"]
    f = Fetcher(contact="test", delay=0.01)
    try:
        rep = crawl(c, f, seeds=c.form_seeds[:2])
    finally:
        f.close()
        srv.shutdown()
    # posted to the year form's action, not the site search (GET) or the keyword search (find_order)
    assert [p for p, _ in posted] == ["/Welcome/show_order_passed_in_petition_new"] * 2
    assert all(form["cmdShow"] == ["Show"] and "txt_search" not in form for _, form in posted)
    assert f"http://{host}/upload/order/O-7-2024.pdf" in rep.candidates


def test_crawl_every_hours_crawls_only_sites_due():
    # 31-Dec: hosted slices become ~50-minute runs, one after another; sites are still crawled about every 6 h
    # and the slices in between only work through the download queue
    from regscraper.config import Commission
    from regscraper.pipeline import stale_crawls
    now = dt.datetime(2026, 12, 31, 12, tzinfo=dt.timezone.utc)
    cs = [Commission(code=k, name=k, hosts=frozenset(), seeds=[], since_year=2020) for k in ("a", "b", "c")]
    st = {"a": {"last_crawl": (now - dt.timedelta(hours=2)).isoformat()},
          "b": {"last_crawl": (now - dt.timedelta(hours=7)).isoformat()}}
    assert [c.code for c in stale_crawls(cs, st, now, hours=6)] == ["c", "b"]
    assert [c.code for c in stale_crawls(cs, st, now)] == ["c"]          # default stays 20 h


def test_cli_crawl_every_sets_no_crawl_with_catch_up(monkeypatch, tmp_path):
    from regscraper import cli, pipeline
    seen = {}
    monkeypatch.setattr(pipeline, "run", lambda cs, arc, f, store, opt, rep: seen.setdefault("opt", opt) or
                        pipeline.RunStats())
    cfg = tmp_path / "c.yaml"
    cfg.write_text("commissions:\n  - {code: x, name: X, hosts: [h], seeds: [http://h/]}\n")
    try:
        cli.main(["--config", str(cfg), "--data", str(tmp_path / "d"), "run", "--reports", str(tmp_path / "r"),
                  "--only", "x", "--minutes", "45", "--crawl-every", "6", "--pdf-store", "none"])
    except (SystemExit, Exception):
        pass
    opt = seen["opt"]
    assert opt.no_crawl and opt.catch_up and opt.crawl_every_hours == 6 and opt.max_minutes == 45
