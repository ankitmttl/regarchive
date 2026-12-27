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


def test_down_site_is_retried_every_slice_cheaply(monkeypatch, tmp_path):
    """27-Dec: HERC and RERC refuse TCP from every location (check-host.net, 40 nodes incl. Mumbai/Rajpura);
    a failed crawl must not count as a crawl, and while still down only a 10 s TCP check is spent per slice."""
    from regscraper import pipeline
    from regscraper.config import Commission, Seed
    from regscraper.crawl import CrawlReport
    from regscraper.store import Archive

    calls = []

    def fake_crawl(c, f, **kw):
        calls.append(c.code)
        rep = CrawlReport(pages_ok=1)            # ERC Hub mirror loaded...
        rep.official_failed = 4                    # ...the site itself did not
        rep.seeds_failed = ["https://herc.gov.in/ (timeout)"]
        return rep

    monkeypatch.setattr(pipeline, "crawl", fake_crawl)
    c = Commission("herc", "HERC", frozenset({"herc.gov.in"}), [Seed("https://herc.gov.in/", 1, frozenset({"herc.gov.in"}))], 2003)
    arc = Archive(tmp_path)
    pipeline.crawl_all([c], arc, Fetcher(contact="t"), pipeline.Options(workers=1), pipeline.RunStats(), deadline=10**12)
    st = arc.state()["herc"]
    assert "down_since" in st and "last_crawl" not in st           # still stale: next slice retries

    monkeypatch.setattr(pipeline, "host_answers", lambda h, timeout=10: False)
    pipeline.crawl_all([c], arc, Fetcher(contact="t"), pipeline.Options(workers=1), pipeline.RunStats(), deadline=10**12)
    assert calls == ["herc"]                                       # second slice: TCP check only, no crawl

    monkeypatch.setattr(pipeline, "host_answers", lambda h, timeout=10: True)
    def back(c, f, **kw):
        rep = CrawlReport(pages_ok=5)
        rep.official_ok = 5
        return rep
    monkeypatch.setattr(pipeline, "crawl", back)
    pipeline.crawl_all([c], arc, Fetcher(contact="t"), pipeline.Options(workers=1), pipeline.RunStats(), deadline=10**12)
    st = arc.state()["herc"]
    assert "down_since" not in st and "last_crawl" in st
