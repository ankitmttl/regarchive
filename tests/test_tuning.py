import datetime as dt

from regscraper.config import Commission, Seed
from regscraper.crawl import Candidate, CrawlReport
from regscraper.pipeline import learn_after_crawl, learned_seeds, listing_gaps, quality, tune_before_crawl

NOW = dt.datetime(2026, 12, 18, tzinfo=dt.timezone.utc)


def comm(*seeds):
    return Commission("x", "X", frozenset({"x.in"}), [Seed(u, 2, frozenset({"x.in"})) for u in seeds], 2023)


def rep(cands=(), failed=(), ok=5, rendered=0):
    r = CrawlReport(pages_ok=ok, rendered=rendered, seeds_failed=[f"{u} (http_404)" for u in failed])
    for url, page, ctx in cands:
        r.candidates[url] = Candidate(url, "x", page, "", ctx, "official")
    return r


def test_productive_pages_become_seeds():
    c, st = comm("https://x.in/"), {}
    learn_after_crawl(c, rep([("https://x.in/a.pdf", "https://x.in/orders?page=3", "")]), st, NOW)
    assert learned_seeds(st, {"https://x.in/"}) == ["https://x.in/orders?page=3"]


def test_seed_retired_after_three_failed_runs_but_not_when_site_down():
    c, st = comm("https://x.in/", "https://x.in/moved"), {}
    for _ in range(2):
        learn_after_crawl(c, rep(failed=["https://x.in/moved"]), st, NOW)
    learn_after_crawl(c, rep(failed=["https://x.in/moved"], ok=0), st, NOW)   # outage: ignored
    assert "retired" not in st
    learn_after_crawl(c, rep(failed=["https://x.in/moved"]), st, NOW)
    assert st["retired"] == ["https://x.in/moved"]
    tune_before_crawl(c, st)
    assert [s.url for s in c.seeds] == ["https://x.in/"]


def test_render_remembered():
    c, st = comm("https://x.in/"), {}
    learn_after_crawl(c, rep(rendered=2), st, NOW)
    c2 = comm("https://x.in/")
    tune_before_crawl(c2, st)
    assert c2.render == "always"


def test_listing_gap_detected():
    cands = [(f"https://x.in/{i}.pdf", "https://x.in/list", f"{i} | 1/MP/2026 | x") for i in range(1, 41) if i % 4]
    gaps = listing_gaps(rep(cands))
    assert gaps == [{"page": "https://x.in/list", "expected": 39, "found": 30}]


def test_quality():
    recs = [{"status": "done", "order_date": "2026-01-01", "petitions": ["1/MP/2026"], "text_chars": 900},
            {"status": "done", "text_chars": 10}, {"status": "pending"}]
    assert quality(recs) == {"with_date": 50, "with_petition": 50, "with_text": 50}
