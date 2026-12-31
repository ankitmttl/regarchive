"""31-Dec (second repair): APSERC case numbers "TP-06 of 2025", "MP- 05 of 2026", "MP-04-2026".

Lines below are from APSERC orders and listing rows archived in data/text/apserc (slice 52912700792):
411 of 457 archived APSERC documents had no petition number, so completeness counted 7 of 28 for 2025."""
from regscraper import extract as ex
from regscraper.pipeline import reparse_stale
from regscraper.store import DONE


def test_apserc_series_numbers():
    assert ex.petitions("            Petition No. TP-06 of 2025\nIn the matter of: Admission") == ["TP 6/2025"]
    assert ex.petitions("Petition No. TP- 08 of 2025") == ["TP 8/2025"]
    assert ex.petitions("MP- 05 of 2026.") == ["MP 5/2026"]
    assert ex.petitions("                      MP-04-2026 Admission") == ["MP 4/2026"]
    assert ex.petitions("Order in Petition No. TP-08-2025") == ["TP 8/2025"]
    assert ex.petitions("            Petition No. MP-04 ot 2025    In the matter of:") == ["MP 4/2025"]  # OCR "ot"
    assert ex.petitions("Income ........... 04 | TP - 03 of 2026 | Petition") == ["TP 3/2026"]
    assert ex.petitions("Arunachal Pradesh [DOWNLOAD] | MP 02 of 2025 15/05/2025") == ["MP 2/2025"]
    assert ex.petitions(" 17.10.2025 [DOWNLOAD] | SMP 01 of 2026 (Suo Motu") == ["SMP 1/2026"]


def test_apserc_forms_do_not_misread_others():
    assert ex.petitions("Petition No. 12/MP/2025") == ["12/MP/2025"]          # CERC style stays as it was
    assert ex.petitions("Case No: TP (R) - 53 / 25 - 26") == ["TP(R)-53/25-26"]  # WBERC financial year
    assert ex.petitions("the MP 2025 elections, Madhya Pradesh") == []
    assert ex.petitions("tp-06 of 2025") == []  # upper-case series only


def test_archived_apserc_records_gain_numbers():
    class Arc:
        def __init__(self):
            self.records = {"a1": {"id": "a1", "commission": "apserc", "kind": "order", "status": DONE,
                                   "parsed_v": 5, "petitions": [], "order_date": "2025-12-08",
                                   "context": "21 | TP-06 of 2025 | Admission Hearing on Tariff Petition"}}

        def read_text(self, rec):
            return "ARUNACHAL PRADESH STATE ELECTRICITY REGULATORY COMMISSION ITANAGAR Petition No. TP-06 of 2025"

        def upsert(self, rec):
            self.records[rec["id"]] = rec

    arc = Arc()
    assert ex.PARSER_VERSION >= 6
    assert reparse_stale(arc) == 1
    assert arc.records["a1"]["petitions"] == ["TP 6/2025"]
