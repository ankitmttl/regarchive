"""28-Dec: MERC forbids crawling (robots.txt Disallow: /); its regulations come from the Maharashtra e-Gazette."""
import datetime as dt
import re
from pathlib import Path

from regscraper import gazette as gz
from regscraper import pipeline
from regscraper.config import Commission, load
from regscraper.fetch import Fetcher
from regscraper.pdfstore import NoStore
from regscraper.store import Archive

FIX = Path(__file__).parent / "fixtures_maha_gazette.html"


def test_parse_real_result_grid():
    issues = gz.parse_results(FIX.read_text())
    assert len(issues) == 5
    assert issues[0].date_from == dt.date(2026, 11, 26) and issues[0].date_to == dt.date(2026, 12, 2)
    assert issues[3].gtype == "Extra - Ordinary" and issues[3].date_from == issues[3].date_to
    assert issues[3].subject.startswith("भाग चार-क")      # subject, not a date
    assert issues[0].target == "ctl00$CPH$GridView2$ctl02$LinkButton1"
    assert len({i.key for i in issues}) == 5


def test_merc_config_uses_gazette_and_india_runner():
    c = next(x for x in load("config/commissions.yaml") if x.code == "merc")
    assert c.proxy and c.gazettes and c.gazettes[0].section == "10"
    assert c.gazettes[0].match.search("MAHARASHTRA ELECTRICITY REGULATORY COMMISSION")
    wf = Path(".github/workflows/scrape.yml").read_text()
    if "INDIA_CODES: " in wf:  # the private repo's India runner workflow
        assert "merc" in wf.split("INDIA_CODES: ")[1].split()[0]


def test_months_refresh_then_backfill():
    today = dt.date(2026, 12, 28)
    m = gz.months_to_search({}, dt.date(2026, 6, 1), today)
    assert m[0] == (dt.date(2026, 12, 1), today) and (dt.date(2026, 6, 1), dt.date(2026, 6, 30)) in m
    assert gz.months_to_search({"backfill_done": True}, dt.date(2003, 1, 1), today)[-1][0] >= dt.date(2026, 11, 1)


class FakePortal:
    def __init__(self, f, src):
        self.calls = 0

    def search(self, frm, to):
        if frm.month == 11 and frm.year == 2026:
            return [gz.Issue("k1", "t1", dt.date(2026, 11, 5), dt.date(2026, 11, 11), "Ordinary", "weekly"),
                    gz.Issue("k2", "t2", dt.date(2026, 11, 16), dt.date(2026, 11, 16), "Extra - Ordinary", "extra")]
        return []

    def download(self, issue):
        return b"%PDF-1.4 " + issue.key.encode()


def test_only_issues_naming_the_commission_are_kept(tmp_path, monkeypatch):
    monkeypatch.setitem(gz.KINDS, "maharashtra", FakePortal)
    texts = {"k1": "MAHARASHTRA ELECTRICITY REGULATORY COMMISSION Notification No. MERC/Legal/2026",
             "k2": "General Administration Department notification"}

    class T:
        def __init__(self, text):
            self.text, self.pages, self.ocr, self.ocr_pages, self.notes = text, 1, False, 0, None
    monkeypatch.setattr(pipeline.ex, "extract_text",
                        lambda path, kind, **k: T(texts[Path(path).read_bytes()[9:].decode()]))
    src = gz.GazetteSource("maharashtra", "10", re.compile("MAHARASHTRA ELECTRICITY REGULATORY COMMISSION", re.I),
                           label="Maharashtra Government Gazette, Part IV-C")
    c = Commission("merc", "Maharashtra ERC", frozenset(), [], 2026, gazettes=[src])
    arc = Archive(tmp_path)
    out = gz.run_gazettes([c], arc, Fetcher(contact="t"), NoStore(), pipeline.Options(), 10**12, pipeline.ingest)
    assert out["merc:maharashtra"]["kept"] == 1 and out["merc:maharashtra"]["irrelevant"] == 1
    recs = [r for r in arc.records.values() if r["commission"] == "merc"]
    assert len(recs) == 1 and recs[0]["source"] == "gazette" and recs[0]["status"] == "done"
    seen = arc.state()["merc"]["gazette"]["maharashtra:10"]["seen"]
    assert seen["k2"] == "irrelevant" and seen["k1"] == recs[0]["id"]
    # second run: nothing downloaded again
    out = gz.run_gazettes([c], arc, Fetcher(contact="t"), NoStore(), pipeline.Options(), 10**12, pipeline.ingest)
    assert out["merc:maharashtra"]["issues"] == 0


def test_merc_takes_msedcl_files_that_name_merc(tmp_path, monkeypatch):
    """28-Dec: utilities publish the commission's orders; their seeds keep only files naming the commission."""
    c = next(x for x in load("config/commissions.yaml") if x.code == "merc")
    lic = [s for s in c.seeds if s.source == "licensee:MSEDCL"]
    assert lic and all("portal.mahadiscom.in" in s.hosts for s in lic) and all(s.require for s in lic)
    arc = Archive(tmp_path)
    rec = {"id": "x", "url": "https://portal.mahadiscom.in/wp-content/uploads/a.pdf", "commission": "merc",
           "source": "licensee:MSEDCL", "status": "pending", "attempts": 0, "require": lic[0].require}

    class R:
        body, url, content_type, insecure = b"%PDF-1.4 x", rec["url"], "application/pdf", False

    class F:
        def get(self, *a, **k):
            return R()

    class T:
        text, pages, ocr, ocr_pages, notes = "Tender notice for supply of meters", 1, False, 0, None
    monkeypatch.setattr(pipeline.ex, "extract_text", lambda *a, **k: T())
    assert pipeline.process_one(rec, arc, F(), NoStore(), pipeline.Options(), True) == "not_relevant"
    assert arc.records["x"]["status"] == "not_a_document"
    T.text = "Draft prospectus " + "x " * 3000 + " litigation before the Maharashtra Electricity Regulatory Commission"
    rec3 = dict(rec, id="z", url=rec["url"] + "?3", status="pending", require_head=True)
    R.body = b"%PDF-1.4 z"
    assert pipeline.process_one(rec3, arc, F(), NoStore(), pipeline.Options(), True) == "not_relevant"
    T.text = "Before the MAHARASHTRA ELECTRICITY REGULATORY COMMISSION Case No. 68 of 2022 ORDER"
    rec2 = dict(rec, id="y", url=rec["url"] + "?2", status="pending")
    R.body = b"%PDF-1.4 y"
    assert pipeline.process_one(rec2, arc, F(), NoStore(), pipeline.Options(), True) == "ok"
    assert arc.records["y"]["status"] == "done"


def test_utility_pages_are_not_rendered(monkeypatch):
    """A rendered DataTables page shows its first 10 rows; the served HTML has all of them."""
    from regscraper import crawl as cr
    from regscraper.config import Seed
    used = []

    class Resp:
        content_type, url, insecure = "text/html", "https://portal.mahadiscom.in/p.php", False
        body = b"<html><a href='/a.pdf'>Case 1 of 2022</a></html>"
        text = body.decode()

    class F:
        def render(self, url):
            used.append("render"); return Resp()

        def get(self, url, **k):
            used.append("get"); return Resp()
    c = Commission("merc", "M", frozenset({"merc.gov.in"}), [], 2003, render="always")
    seed = Seed("https://portal.mahadiscom.in/p.php", 0, frozenset({"portal.mahadiscom.in"}), source="licensee:MSEDCL")
    rep = cr.crawl(c, F(), seeds=[seed])
    assert used == ["get"] and any(u.endswith("/a.pdf") for u in rep.candidates)
