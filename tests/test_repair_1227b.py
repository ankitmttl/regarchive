"""27-Dec (India slice 52120309436): a redirect loop escaped fetch() as requests.TooManyRedirects and the uncaught
exception in one site's crawl thread discarded every site's crawl results (TGERC 5,488 links, KERC 3,121, ...)."""
import functools
import http.server
import threading

import pytest

from regscraper.fetch import Fetcher, FetchError


class Loop(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(302)
        self.send_header("Location", self.path + "x")
        self.end_headers()

    def log_message(self, *a):
        pass


def test_redirect_loop_is_a_fetch_error():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Loop)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        f = Fetcher(contact="t", delay=0, obey_robots=False)
        with pytest.raises(FetchError) as e:
            f.get(f"http://127.0.0.1:{srv.server_address[1]}/a")
        assert e.value.kind == "redirect_loop"
    finally:
        srv.shutdown()


def test_one_site_crash_keeps_other_sites(monkeypatch, tmp_path):
    from regscraper import pipeline
    from regscraper.config import Commission, Seed
    from regscraper.crawl import Candidate, CrawlReport
    from regscraper.store import Archive

    def fake_crawl(c, f, **kw):
        if c.code == "bad":
            raise RuntimeError("boom")
        rep = CrawlReport(pages_ok=1)
        rep.candidates["https://good.in/2026/a.pdf"] = Candidate("https://good.in/2026/a.pdf", "good",
                                                                 "https://good.in/", "", "", "official")
        return rep

    monkeypatch.setattr(pipeline, "crawl", fake_crawl)
    cs = [Commission(code, code, frozenset({f"{code}.in"}), [Seed(f"https://{code}.in/", 1, frozenset({f"{code}.in"}))], 2003)
          for code in ("bad", "good")]
    arc = Archive(tmp_path)
    st = pipeline.RunStats()
    pipeline.crawl_all(cs, arc, Fetcher(contact="t"), pipeline.Options(workers=2), st, deadline=10**12)
    assert any(r["commission"] == "good" for r in arc.records.values())
