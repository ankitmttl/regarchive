"""Repairs of 30-Dec-2026."""
from regscraper.completeness import completeness


def _rec(*pets, date="2026-12-23"):
    return {"status": "done", "order_date": date, "petitions": list(pets)}


def test_aptel_appeals_are_its_own_case_series():
    # real APTEL records (data/index/aptel.jsonl, 30-Dec): the judgment of APL 277/2024 is parsed as
    # ["APPEAL 277/2024", "APL 277/2024", "IA 839/2026"], but most daily orders only as "APPEAL n/yyyy".
    # "APPEAL" is skipped for SERCs (an appeal to APTEL), so APTEL looked 0-2% complete with 9,921 docs.
    recs = [_rec("APPEAL 277/2024", "APL 277/2024", "IA 839/2026"),
            _rec("IA 1819/2026", "APPEAL 196/2026", "IA 732/2026"),
            _rec("APPEAL 71/2023", "145/TT/2018", "IA 1484/2026", date="2026-12-22"),
            _rec("APPEAL 300/2024", date="2026-12-01")]
    c = completeness(recs, range(2023, 2027), appellate=True)
    assert c[2024]["series"] == "APL"
    assert c[2024]["with_document"] == 2 and c[2024]["expected"] == 300
    assert c[2026]["with_document"] == 1


def test_serc_appeals_still_not_the_commission_series():
    recs = [_rec("PETITION 12/2026", "APPEAL 40/2026"), _rec("PETITION 13/2026")]
    c = completeness(recs, range(2026, 2027))[2026]
    assert c["series"] == "PETITION" and c["expected"] == 13


def _arc(tmp_path, recs):
    import json
    from regscraper.store import Archive, doc_id
    d = tmp_path / "data" / "index"
    d.mkdir(parents=True)
    lines = []
    for r in recs:
        r = {"commission": "tnerc", "attempts": 0, "id": doc_id(r["url"])} | r
        lines.append(json.dumps(r))
    (d / "tnerc.jsonl").write_text("\n".join(lines) + "\n")
    return Archive(tmp_path / "data")


def test_tnerc_www_and_bare_host_queue_one_copy(tmp_path):
    # real queue (data/index/tnerc.jsonl, 30-Dec): each TNERC file was queued under both hosts
    from regscraper.pipeline import dedupe_alias_pending
    from regscraper.store import DONE, DUPLICATE, PENDING
    a = _arc(tmp_path, [
        {"url": "https://tnerc.tn.gov.in/Regulation/files/Reg-0912202417.pdf", "status": PENDING, "discovered": "2026-12-23T09:58Z"},
        {"url": "https://www.tnerc.tn.gov.in/Regulation/files/Reg-0912202417.pdf", "status": PENDING, "discovered": "2026-12-27T15:12Z"},
        {"url": "https://tnerc.tn.gov.in/Orders/files/TO-Ord-20.pdf", "status": DONE},
        {"url": "http://www.tnerc.tn.gov.in/Orders/files/TO-Ord-20.pdf", "status": PENDING},
        {"url": "https://www.tnerc.tn.gov.in/website/files/PR-290620211810Eng.pdf", "status": PENDING},
    ])
    assert dedupe_alias_pending(a) == 2
    st = {r["url"]: r["status"] for r in a.records.values()}
    assert st["https://www.tnerc.tn.gov.in/Regulation/files/Reg-0912202417.pdf"] == PENDING  # https + www kept
    assert st["https://tnerc.tn.gov.in/Regulation/files/Reg-0912202417.pdf"] == DUPLICATE
    assert st["http://www.tnerc.tn.gov.in/Orders/files/TO-Ord-20.pdf"] == DUPLICATE        # archived copy wins
    assert st["https://www.tnerc.tn.gov.in/website/files/PR-290620211810Eng.pdf"] == PENDING  # different path
    assert dedupe_alias_pending(a) == 0


def test_alias_lookup_finds_other_host_variant(tmp_path):
    from regscraper.store import DONE
    a = _arc(tmp_path, [{"url": "https://tnerc.tn.gov.in/Orders/files/TO-Ord-20.pdf", "status": DONE}])
    assert a.get_alias("https://www.tnerc.tn.gov.in/Orders/files/TO-Ord-20.pdf")["status"] == DONE
    assert a.get_alias("https://tnerc.tn.gov.in/Orders/files/TO-Ord-20.pdf") is None  # itself
    assert a.get_alias("https://www.tnerc.tn.gov.in/Orders/files/TO-Ord-21.pdf") is None


def test_numbers_running_on_across_years_start_after_last_years_highest():
    # JERC-UT (data/index/jercut.jsonl, 30-Dec): 2026 cites petitions 162..193, 2025 ran to 161, so 2026 had
    # ~32 petitions, not 193 (the report said 14%)
    recs = [_rec(f"PETITION {n}/2025", date="2025-06-01") for n in list(range(128, 161, 3)) + [161]]
    recs += [_rec(f"PETITION {n}/2026") for n in list(range(162, 189)) + [193]]
    c = completeness(recs, range(2025, 2027), running=True)
    assert c[2026]["basis"] == "running" and c[2026]["expected"] == 32 and c[2026]["with_document"] == 28
    assert c[2025]["expected"] == 34
    stray = recs + [_rec("PETITION 1/2026")] + [_rec(f"PETITION {n}/2026") for n in range(189, 193)]
    assert completeness(stray, range(2026, 2027), running=True)[2026]["expected"] == 32  # stray "1" ignored
    assert completeness(recs, range(2026, 2027))[2026]["expected"] == 193  # other commissions: from 1


def test_tnerc_past_years_via_year_form(tmp_path):
    # real page (coverage-probe 52801306373, India runner, 30-Dec): CaseOrders.aspx shows 2026 only; a ddYear
    # select + Search button post the page back for 2002-2025 (ASP.NET __VIEWSTATE / __EVENTVALIDATION)
    import threading
    import urllib.parse
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    from regscraper import config
    from regscraper.crawl import crawl
    from regscraper.fetch import Fetcher

    page = (Path(__file__).parent / "fixtures/tnerc_caseorders_2026.html").read_bytes()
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
            y = form["ddYear"][0]
            self._send(f'<html><body><form action="./CaseOrders.aspx" method="post"><table>'
                       f'<tr><td>3</td><td>M.P.No.7 of {y}</td><td>X</td><td>TNPDCL</td>'
                       f'<td><a href="../Orders/files/CO-MP7-{y}.pdf">Order</a></td><td>02/03/{y}</td></tr>'
                       f'</table></form></body></html>'.encode())

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host = f"127.0.0.1:{srv.server_port}"
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"""commissions:
  - code: tnerc
    name: Tamil Nadu ERC
    hosts: ["{host}"]
    since_year: 2024
    seeds: [http://{host}/website/CaseOrders.aspx]
    year_forms:
      - {{url: "http://{host}/website/CaseOrders.aspx", field: ddYear, submit: {{btnUpdate: Search}}}}
""")
    import datetime as dt
    (c,) = config.load(cfg, today=dt.date(2026, 12, 30))
    assert [s.form for s in c.form_seeds] == [{"ddYear": "2025", "btnUpdate": "Search"},
                                              {"ddYear": "2024", "btnUpdate": "Search"}]
    f = Fetcher(contact="test", delay=0.01)
    try:
        rep = crawl(c, f, seeds=c.seeds + c.form_seeds)
    finally:
        f.close()
        srv.shutdown()
    assert [p for p, _ in posted] == ["/website/CaseOrders.aspx"] * 2
    assert all(form["__VIEWSTATE"][0].startswith("/wEPDw") and "__EVENTVALIDATION" in form
               and form["btnUpdate"] == ["Search"] for _, form in posted)
    urls = set(rep.candidates)
    assert f"http://{host}/Orders/files/CO-MP7-2025.pdf" in urls and f"http://{host}/Orders/files/CO-MP7-2024.pdf" in urls
    assert f"http://{host}/Orders/files/CO-IANo1%20o241220261721.pdf" in urls   # the 2026 page as before
    cand = rep.candidates[f"http://{host}/Orders/files/CO-MP7-2024.pdf"]
    assert "M.P.No.7 of 2024" in cand.context and cand.found_on.endswith("#btnUpdate=Search&ddYear=2024")
