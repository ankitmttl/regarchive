"""1-Jan repair (slice 53157214571): cserc.gov.in answered an empty home page and 404 on all 57 listing and
petition pages it had served hours before. The crawl counted as "pages load" (3 ok), so it taught: 57 learned
listing pages were forgotten (productive 168 -> 111) and the 2026 year form was marked absent. A crawl where the
site's loaded pages give no document and nearly every other page answers 404/410 now teaches nothing."""
import datetime as dt
import json
from pathlib import Path

from regscraper.config import Commission, Seed
from regscraper.crawl import Candidate, CrawlReport, official_site_broken
from regscraper.pipeline import learn_after_crawl

NOW = dt.datetime(2027, 1, 1, 15, 16, tzinfo=dt.timezone.utc)
H = frozenset({"cserc.gov.in", "www.cserc.gov.in"})
FIX = json.loads((Path(__file__).parent / "fixtures" / "cserc_outage_0101_seeds_failed.json").read_text())
YEAR_FORM = "https://cserc.gov.in/Welcome/show_order_passed_in_petition_new#cmbYear=2026&cmdShow=Show"


def cserc():
    return Commission("cserc", "CSERC", H, [Seed("https://cserc.gov.in", 3, H)], 2004)


def outage_report():
    failed = FIX["seeds_failed"]
    return CrawlReport(pages_ok=FIX["pages_ok"], pages_failed=FIX["pages_failed"], official_ok=1,
                       official_failed=len(failed) + 1, seeds_failed=list(failed),
                       errors={"http_404": len(failed) + 1}, optional_absent=[YEAR_FORM])


def learned_state():
    pages = [x.split(" (")[0] for x in FIX["seeds_failed"]]
    return {"productive": {p: {"docs": 3, "last": "2027-01-01"} for p in pages}, "seed_fails": {"https://cserc.gov.in": 0}}


def test_real_cserc_outage_is_a_broken_site():
    assert official_site_broken(outage_report())


def test_outage_keeps_learned_pages_and_marks_nothing_absent():
    st = learned_state()
    learn_after_crawl(cserc(), outage_report(), st, NOW)
    assert len(st["productive"]) == 57
    assert "absent" not in st
    assert st["seed_fails"]["https://cserc.gov.in"] == 0


def test_a_few_gone_pages_on_a_working_site_are_still_forgotten():
    rep = outage_report()
    rep.official_ok = 40
    rep.candidates = {"u": Candidate("https://cserc.gov.in/uploads/a.pdf", "cserc", "https://cserc.gov.in/x", "order", "", "official")}
    assert not official_site_broken(rep)
    st = learned_state()
    learn_after_crawl(cserc(), rep, st, NOW)
    assert len(st["productive"]) < 57


def test_site_down_is_not_broken():
    assert not official_site_broken(CrawlReport(pages_failed=20, official_failed=20, errors={"timeout": 20}))
