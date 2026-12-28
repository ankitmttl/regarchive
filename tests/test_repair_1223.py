"""Tests for the 23-Dec repair: more case-number labels (HPERC Filing/MA/CMA, UERC Misc. Application,
CSERC/MPERC "P. No.", TNERC D.R.P./P.P.A.P./M.P.), WBERC financial-year case numbers, spaced slash dates."""
from pathlib import Path

from regscraper import extract as ex
from regscraper.pipeline import reparse_stale
from regscraper.store import DONE, Archive

FIX = Path(__file__).resolve().parent / "fixtures"


# -- 1. labels the petition regex missed (571 HPERC, 20 UERC, 19 CSERC docs) ----------------------------

def test_hperc_filing_ma_cma_numbers():
    pets = ex.petitions((FIX / "hperc_daily_orders_head.txt").read_text())
    assert pets == ["FILING 492/2026", "FILING 282/2026", "CMA 198/2026", "MA 416/2025"]
    assert ex.petitions("SHIMLA CMA No: 219 of 2026 Instituted on: 27.01.2026") == ["CMA 219/2026"]


def test_uerc_misc_application():
    assert ex.petitions((FIX / "uerc_misc_application_head.txt").read_text()) == ["MA 8/2026"]
    assert ex.petitions("Misc. Appl. No. 03 of 2026 In the Matter of") == ["MA 3/2026"]


def test_p_no_is_a_petition():
    assert ex.petitions("Guidelines (P. No. 31/2025) DAILY ORDER") == ["PETITION 31/2025"]
    assert ex.petitions("Ltd. ...... P. No. 18 of 2026(T) Present") == ["PETITION 18/2026"]


def test_new_labels_need_no_and_word_boundary():
    # an electricity bill's "BP. No.", a bare "MA"/"Filing" without "No", and "MAP" are not case numbers
    assert ex.petitions("मेरे नाम से BP. No. 1005011507 का 13035") == []
    assert ex.petitions("Total MA 5 of 2020 units") == []
    assert ex.petitions("MAP No. 3 of 2020") == []
    assert ex.petitions("in M.P. state 5 of 2020") == []


def test_tnerc_dotted_labels():
    # rows of tnerc.tn.gov.in/website/CaseOrders.aspx (seen 23-Dec); D.R.P. must not read as R.P.
    assert ex.petitions("D.R.P.No.8 of 2024 Mytrah Vayu (Manjira) Pvt. Ltd.") == ["DRP 8/2024"]
    assert ex.petitions("P.P.A.P.No.1 of 2025") == ["PPAP 1/2025"]
    assert ex.petitions("M.P.No.6 of 2025") == ["MP 6/2025"]
    assert ex.petitions("R.P. No. 3 of 2024") == ["RP 3/2024"]


# -- 2. WBERC case numbers carry a financial-year suffix (WBERC petition 11% -> 73% in a dry run) ------

def test_wberc_case_numbers_in_text():
    head = (FIX / "wberc_order_head.txt").read_text()
    assert ex.petitions(head) == ["APR(R)-56/26-27", "FPPCA-121/23-24"]
    assert ex.petitions("IN CASE NO. OA – 567 / 26 – 27 ADOPTION") == ["OA-567/26-27"]
    assert ex.petitions("IN CASE NO. TP (R) - 53 / 25 - 26 REVIEW") == ["TP(R)-53/25-26"]


def test_wberc_case_cell_in_listing_row():
    assert ex.row_case("15. | OA-567/26-27 | Thursday, October 8, 2026 | ADOPTION OF TARIFF") == ["OA-567/26-27"]
    assert ex.row_case("6 | CESC Ltd | APR(R)-56/26-27 | Wednesday, October 14, 2026") == ["APR(R)-56/26-27"]
    # without "Case No" or a cell of its own, a financial-year pattern is not taken
    assert ex.petitions("FY-2023/24-25 Rs 5 crore") == []
    assert ex.row_case("1 | Tariff for FY-2023/24-25 under review | x") == []


# -- 3. "Date: 28/ 02/2024" --------------------------------------------------------------------------

def test_spaced_slash_date():
    import datetime as dt
    assert ex.order_date((FIX / "nerc_tariff_order_head.txt").read_text()) == dt.date(2024, 2, 28)
    assert ex.order_date("clause 1. 2. 2024 list") is None


# -- re-parse applies all of the above to the archive once ---------------------------------------------

def test_reparse_fills_new_labels(tmp_path):
    arc = Archive(tmp_path / "data")
    rec = {"id": "h1", "commission": "hperc", "kind": "order", "status": DONE, "parsed_v": 3, "petitions": [],
           "url": "https://hperc.org/x.pdf", "anchor": "", "context": "", "order_date": "2026-12-17",
           "discovered": "2026-12-18T00:00Z", "sha256": "cc" * 32}
    rec["text_path"] = arc.write_text(rec, (FIX / "hperc_daily_orders_head.txt").read_text())
    wb = {"id": "w1", "commission": "wberc", "kind": "order", "status": DONE, "parsed_v": 3, "petitions": [],
          "url": "https://wberc.gov.in/x.pdf", "anchor": "",
          "context": "15. | OA-567/26-27 | Thursday, October 8, 2026 | ADOPTION", "order_date": "2026-10-08",
          "discovered": "2026-12-18T00:00Z", "sha256": "dd" * 32}
    wb["text_path"] = arc.write_text(wb, "ORDER")
    arc.upsert(rec)
    arc.upsert(wb)
    assert reparse_stale(arc) == 2
    assert arc.records["h1"]["petitions"][0] == "FILING 492/2026"
    assert arc.records["w1"]["petitions"] == ["OA-567/26-27"]
    assert arc.records["h1"]["parsed_v"] == ex.PARSER_VERSION >= 4


# -- 4. upload right after creating a release: "release not found" is retried ---------------------------

def _gh_stub(responses, calls):
    import subprocess

    def run(args, **k):
        calls.append(args[1:3])
        rc, err = responses.pop(0) if responses else (0, "")
        return subprocess.CompletedProcess(args, rc, "", err)
    return run


def test_upload_retries_when_new_release_not_visible(tmp_path, monkeypatch):
    from regscraper import pdfstore
    calls = []
    # view: missing -> create: ok -> upload: not found -> upload: ok
    monkeypatch.setattr(pdfstore.subprocess, "run",
                        _gh_stub([(1, "release not found"), (0, ""), (1, "release not found"), (0, "")], calls))
    st = pdfstore.ReleaseStore(repo="o/r", batch=1)
    st.retry_waits = (0, 0)
    f = tmp_path / "a.pdf"
    f.write_bytes(b"%PDF-1.4")
    st.put({"commission": "cerc", "order_date": "2016-06-01", "sha256": "ab" * 32, "file_kind": "pdf"}, f)
    assert st.uploaded == 1 and st.failed == []
    assert [c[1] for c in calls] == ["view", "create", "upload", "upload"]


def test_upload_other_errors_not_retried(tmp_path, monkeypatch):
    from regscraper import pdfstore
    calls = []
    monkeypatch.setattr(pdfstore.subprocess, "run", _gh_stub([(0, ""), (1, "HTTP 422: asset too large")], calls))
    st = pdfstore.ReleaseStore(repo="o/r", batch=1)
    st.retry_waits = (0, 0)
    f = tmp_path / "a.pdf"
    f.write_bytes(b"%PDF-1.4")
    st.put({"commission": "cerc", "sha256": "cd" * 32, "file_kind": "pdf"}, f)
    assert st.uploaded == 0 and len(st.failed) == 1
    assert [c[1] for c in calls] == ["view", "upload"]


# -- 5. a host whose certificate fails verification is fetched unverified for the rest of the slice -----

class _Resp:
    def __init__(self, url):
        self.url, self.status_code, self.headers = url, 200, {"Content-Type": "application/pdf"}

    def iter_content(self, n):
        yield b"%PDF-1.4"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_bad_tls_host_skips_verified_attempt(monkeypatch):
    import requests
    from regscraper.fetch import Fetcher
    f = Fetcher(delay=0, obey_robots=False)
    calls = []

    class S:
        def get(self, url, verify=True, **k):
            calls.append((url.rsplit("/", 1)[-1], verify))
            if verify and "aptel.gov.in" in url:
                raise requests.exceptions.SSLError("CERTIFICATE_VERIFY_FAILED")
            return _Resp(url)
    monkeypatch.setattr(f, "_session", lambda: S())
    r1 = f.get("https://aptel.gov.in/a.pdf")
    r2 = f.get("https://aptel.gov.in/b.pdf")
    f.get("https://cercind.gov.in/c.pdf")
    assert r1.insecure and r2.insecure
    assert calls == [("a.pdf", True), ("a.pdf", False), ("b.pdf", False), ("c.pdf", True)]
    # without the fallback (strict callers) the verified attempt is still made
    import pytest as _pt
    from regscraper.fetch import FetchError
    with _pt.raises(FetchError):
        f.get("https://aptel.gov.in/d.pdf", tls_fallback=False)


# -- 6. a host that cannot be connected to is skipped fast for the rest of the slice --------------------

def test_unreachable_host_fails_fast(monkeypatch):
    import requests
    import pytest as _pt
    from regscraper.fetch import Fetcher, FetchError
    f = Fetcher(delay=0, obey_robots=False)
    calls = []

    class S:
        def get(self, url, **k):
            calls.append(url)
            if "herc.gov.in" in url:
                raise requests.exceptions.ConnectTimeout("Connection to herc.gov.in timed out")
            return _Resp(url)
    monkeypatch.setattr(f, "_session", lambda: S())
    # 28-Dec: the host is skipped after DEAD_AFTER connect timeouts in a row (was: after one), and the skip
    # is a distinct kind that does not spend the file's attempt
    from regscraper.fetch import DEAD_AFTER
    urls = [f"https://herc.gov.in/p/{i}.aspx" for i in range(DEAD_AFTER + 1)]
    for u in urls[:DEAD_AFTER]:
        with _pt.raises(FetchError) as e:
            f.get(u)
        assert e.value.kind == "timeout"
    with _pt.raises(FetchError) as e:
        f.get(urls[-1])
    assert e.value.kind == "host_unreachable"
    assert f.get("https://cercind.gov.in/x.pdf").status == 200
    assert calls == urls[:DEAD_AFTER] + ["https://cercind.gov.in/x.pdf"]


def test_read_timeout_does_not_mark_host_dead(monkeypatch):
    import requests
    import pytest as _pt
    from regscraper.fetch import Fetcher, FetchError
    f = Fetcher(delay=0, obey_robots=False)
    n = []

    class S:
        def get(self, url, **k):
            n.append(url)
            if len(n) == 1:
                raise requests.exceptions.ReadTimeout("slow")
            return _Resp(url)
    monkeypatch.setattr(f, "_session", lambda: S())
    with _pt.raises(FetchError):
        f.get("https://cercind.gov.in/big.pdf")
    assert f.get("https://cercind.gov.in/next.pdf").status == 200


# -- 7. documents opened by script, and an exact per-page row audit for listing gaps -------------------

JS_PAGE = """<html><body><table>
<tr><th>Sl.</th><th>Subject</th><th>Order</th></tr>
<tr><td>1</td><td>Petition 12/2026</td><td><a href="javascript:void(0)" onclick="window.open('uploads/orders/12_2026.pdf','_blank')">View</a></td></tr>
<tr><td>2</td><td>Petition 13/2026</td><td><a href="javascript:openPdf('/docs/13_2026.pdf')">View</a></td></tr>
<tr><td>3</td><td>Petition 14/2026</td><td><button onclick="location.href='files/14_2026.pdf'">PDF</button></td></tr>
<tr><td>4</td><td>Petition 15/2026</td><td><span data-href="files/15_2026.pdf">PDF</span></td></tr>
<tr><td>5</td><td>Petition 16/2026</td><td><a href="files/16_2026.pdf">PDF</a></td></tr>
<tr><td>6</td><td>Petition 17/2026</td><td>Order awaited</td></tr>
<tr><td>7</td><td>Menu</td><td><a href="javascript:void(0)" onclick="toggle('menu')">More</a></td></tr>
</table></body></html>"""


def test_script_opened_documents_are_captured():
    from regscraper.crawl import extract_links
    docs, pages = extract_links(JS_PAGE, "https://xerc.gov.in/orders/list.php")
    urls = [d[0] for d in docs]
    assert urls == ["https://xerc.gov.in/orders/uploads/orders/12_2026.pdf", "https://xerc.gov.in/docs/13_2026.pdf",
                    "https://xerc.gov.in/orders/files/14_2026.pdf", "https://xerc.gov.in/orders/files/15_2026.pdf",
                    "https://xerc.gov.in/orders/files/16_2026.pdf"]
    assert docs[0][2].startswith("1 | Petition 12/2026")  # the row's context is kept
    assert not any("javascript" in p[0] for p in pages)


def test_row_audit_counts_rows_and_samples_those_without_links():
    from regscraper.crawl import extract_links
    audit = {}
    extract_links(JS_PAGE, "https://xerc.gov.in/orders/list.php", audit)
    assert audit["rows"] == 7 and audit["with_doc"] == 5
    # 28-Dec: a row with nothing clickable ("Order awaited") is not a missed link; a row with a script link is
    assert audit["missed"] == 1 and "toggle" in audit["rowless"][0]


def test_listing_gap_uses_audit_and_ignores_shared_pdfs():
    from regscraper.crawl import Candidate, CrawlReport
    from regscraper.pipeline import listing_gaps
    rep = CrawlReport()
    # 12 rows, all with a link, but rows 3..12 link a PDF already credited to another page:
    # the old serial-range count would report a gap, the audit doesn't
    for i in (1, 2):
        u = f"https://jserc.org/d/{i}.pdf"
        rep.candidates[u] = Candidate(u, "jserc", "https://jserc.org/dailyorder.aspx", "", f"{i} | x", "official")
    rep.page_rows["https://jserc.org/dailyorder.aspx"] = {"rows": 12, "with_doc": 12, "rowless": []}
    assert listing_gaps(rep) == []
    rep.page_rows["https://jserc.org/dailyorder.aspx"] = {"rows": 20, "with_doc": 12, "rowless": ["<tr>..</tr>"]}
    g = listing_gaps(rep)
    assert g == [{"page": "https://jserc.org/dailyorder.aspx", "expected": 20, "found": 12, "missed": None,
                  "rows_without_link": ["<tr>..</tr>"]}]
    # 28-Dec: the 8 rows without a document had nothing clickable (a case-status table): not a gap
    rep.page_rows["https://jserc.org/dailyorder.aspx"] = {"rows": 20, "with_doc": 12, "linked": 0, "missed": 0,
                                                          "rowless": []}
    assert listing_gaps(rep) == []


# -- 8. a learned page that now 404s is forgotten at once ----------------------------------------------

def test_learned_page_404_is_forgotten():
    import datetime as dt
    from regscraper.crawl import CrawlReport
    from regscraper.pipeline import learn_after_crawl
    from regscraper import config
    c = config.load(Path(__file__).resolve().parents[1] / "config/commissions.yaml", {"aptel"},
                    today=dt.date(2026, 12, 23))[0]
    gone = "https://aptel.gov.in/en/upload-documents/list-finals-court-i-08122026"
    st = {"productive": {gone: {"docs": 1, "last": "2026-12-20"},
                         "https://aptel.gov.in/en/judgements": {"docs": 50, "last": "2026-12-20"}}}
    rep = CrawlReport(pages_ok=10, official_ok=10)
    rep.seeds_failed = [f"{gone} (http_404)", "https://aptel.gov.in/en/judgements (timeout)"]
    learn_after_crawl(c, rep, st, dt.datetime(2026, 12, 23, tzinfo=dt.timezone.utc))
    assert gone not in st["productive"]
    assert "https://aptel.gov.in/en/judgements" in st["productive"]  # a timeout is not "gone"
