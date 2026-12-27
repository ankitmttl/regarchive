"""Tests for the 22-Dec repair: case numbers from listing rows, APTEL notices no longer labelled judgments,
TNERC on its new domain, HERC listing seeds."""
import datetime as dt
from pathlib import Path

from regscraper import config
from regscraper import extract as ex
from regscraper.pipeline import reparse_stale
from regscraper.store import DONE, Archive

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests/fixtures"


# -- 1. case-number cell in listing rows (228 CSERC, 47 MPERC, 24 JERC-UT docs had no petition) ----------

def test_row_case_number_from_real_rows():
    # real rows from data/index (CSERC ombudsman register, MPERC, JERC-UT, CSERC Raipur bench)
    assert ex.row_case("80 | 192/2026 | 18-11-2026 | श्री विकास मदनकर, कुम्हारी। Vs 1. कार्यपालन अभियंता") == ["CASE 192/2026"]
    assert ex.row_case("1 | 72/2026 | 15-Dec-2026 | |") == ["CASE 72/2026"]
    assert ex.row_case("2 | 182/2026 | STU, UT Chandigarh | Petition for Business Plan") == ["CASE 182/2026"]
    assert ex.row_case("7 | 07/RAIPUR/2026 | 13-03-2026 | श्री दिनेश कुमार देवांगन") == ["7/RAIPUR/2026"]


def test_row_case_ignores_other_cells():
    # a date or regulation number later in the row is not a case number
    assert ex.row_case("2 | Tariff Order FY 2025-26 | 11-07-2025 | Order") == []
    assert ex.row_case("Hindi | 17/CSERC/2006 | Regulations, 2006") == []
    assert ex.row_case("") == []


def test_text_petitions_win_over_row():
    head = (FIX / "cserc_proceeding_head.txt").read_text()
    assert ex.petitions_for(head, "8 | 99/2026 | 19-03-2026 |") == ["PETITION 76/2026"]
    assert ex.petitions_for("no number here", "8 | 08/2026 | 19-03-2026 |") == ["CASE 8/2026"]


# -- 2. APTEL rosters and court-sitting notices were labelled "judgment" (letterhead / "Judges") ----------

def test_aptel_admin_documents_are_notices():
    roster = (FIX / "aptel_roster_head.txt").read_text()
    assert ex.doc_kind("http://www.aptel.gov.in/sites/default/files/uploads/Judges%20Roster%20%20July%202026.pdf",
                       "Download", "5 | Judges Roster w.e.f. 01.07.2026 to 31.07.2026 | 09/06/2026 | PDF", roster) == "notice"
    sitting = (FIX / "aptel_no_sitting_head.txt").read_text()
    assert ex.doc_kind("http://www.aptel.gov.in/sites/default/files/uploads/Notification%20dt%2029.04.2026.pdf",
                       "Download", "47 | There will be no sitting of Court-I on 30.04.2026. | 29/04/2026 | PDF",
                       sitting) == "notice"


def test_aptel_judgments_stay_judgments():
    head = (FIX / "aptel_judgment_head.txt").read_text()
    url = "https://aptel.gov.in/sites/default/files/2026-12/JP%20in%20Appeal%20No.%20278%20of%202018%20on%2016.12.2026.pdf"
    ctx = "3379 | APPEAL No. 278 OF 2018 | M/s. Rosa Power Supply Company Ltd VERSUS Uttar Pradesh ERC"
    assert ex.doc_kind(url, "APPEAL No. 278 OF 2018", ctx, head) == "judgment"
    # an order under the letterhead with only a case number in its row is still a judgment
    assert ex.doc_kind("https://aptel.gov.in/x.pdf", "", "64 | APL No. 367 OF 2024 & IA No. 1275 OF 2024 | JBVNL",
                       "IN THE APPELLATE TRIBUNAL FOR ELECTRICITY") == "judgment"


def test_reparse_relabels_and_fills_row_case(tmp_path):
    arc = Archive(tmp_path / "data")
    notice = {"id": "n1", "commission": "aptel", "kind": "judgment", "status": DONE, "parsed_v": 2,
              "url": "http://www.aptel.gov.in/sites/default/files/uploads/Notification%20dt%2029.04.2026.pdf",
              "anchor": "Download", "context": "47 | There will be no sitting of Court-I on 30.04.2026. | 29/04/2026 | PDF",
              "order_date": "2026-04-29", "discovered": "2026-12-18T00:00Z", "sha256": "aa" * 32}
    notice["text_path"] = arc.write_text(notice, (FIX / "aptel_no_sitting_head.txt").read_text())
    row = {"id": "c1", "commission": "cserc", "kind": "order", "status": DONE, "parsed_v": 2, "petitions": [],
           "url": "https://cserc.gov.in/upload/x.pdf", "anchor": "Order Passed 30-06-2026",
           "context": "125 | 65/2026 | 08-05-2026 | अधीक्षण यंत्री, नगर निगम भिलाई Vs", "order_date": "2026-06-30",
           "discovered": "2026-12-18T00:00Z", "sha256": "bb" * 32}
    row["text_path"] = arc.write_text(row, "आदेश")
    arc.upsert(notice)
    arc.upsert(row)
    reparse_stale(arc)
    assert arc.records["n1"]["kind"] == "notice"
    assert arc.records["c1"]["petitions"] == ["CASE 65/2026"]
    assert arc.records["c1"]["kind"] == "order"  # only judgments are re-labelled


# -- 3. TNERC moved to tnerc.tn.gov.in; HERC's listing pages as seeds ----------------------------------

def _load(code):
    return config.load(ROOT / "config/commissions.yaml", {code}, today=dt.date(2026, 12, 22))[0]


def test_tnerc_seeds_on_new_domain():
    c = _load("tnerc")
    assert "tnerc.tn.gov.in" in c.hosts and "www.tnerc.tn.gov.in" in c.hosts
    urls = [s.url for s in c.seeds if s.source == "official"]
    assert "https://www.tnerc.tn.gov.in/website/CaseOrders.aspx" in urls
    # every official seed (and the Orders/files PDFs seen in search results) is on an allowed host
    from urllib.parse import urlsplit
    assert all(urlsplit(u).hostname in c.hosts for u in urls)
    assert urlsplit("https://tnerc.tn.gov.in/Orders/files/DO-13022025140220250337.pdf").hostname in c.hosts
    assert c.proxy  # its hosts are still routed via the India proxy when that is enabled


def test_herc_listing_seeds_before_homepage():
    c = _load("herc")
    urls = [s.url for s in c.seeds if s.source == "official"]
    assert urls[0] == "https://herc.gov.in/CurrentYearOrders/1.aspx"
    assert "https://herc.gov.in/petition/1.aspx" in urls
