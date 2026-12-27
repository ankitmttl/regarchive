import datetime as dt
from pathlib import Path

from regscraper import extract as ex
from regscraper.pipeline import discovered_year

FIX = Path(__file__).parent / "fixtures"


def test_cerc_petitions_and_type():
    pets = ex.petitions("Petition No. 563/TT/2025 ... 17/RP/2024 In 161/TT/2021")
    assert pets[:3] == ["563/TT/2025", "17/RP/2024", "161/TT/2021"]
    assert ex.cerc_type(pets) == "TT"


def test_serc_petitions():
    pets = ex.petitions("O. P. No. 29 of 2025 and I.A.No. 20 of 2021; Case No. 04/2026-27; Appeal No.218 of 2025")
    assert "OP 29/2025" in pets
    assert "IA 20/2021" in pets
    assert "CASE 4/2026-27" in pets
    assert "APPEAL 218/2025" in pets


def test_order_date_cues():
    assert ex.order_date("Coram: ...\nDate of Order: 7.12.2026\nIn the matter") == dt.date(2026, 12, 7)
    assert ex.order_date("O.P. No. 69 of 2022\n Dated 26.10.2022") == dt.date(2022, 10, 26)
    assert ex.order_date("Date of Order: 17th October, 2017") == dt.date(2017, 10, 17)
    assert ex.order_date("issued on October 17, 2017") == dt.date(2017, 10, 17)
    assert ex.order_date("no dates at all") is None


def test_doc_kind():
    assert ex.doc_kind("https://cercind.gov.in/2023/ROP/1.pdf", "", "", "") == "rop"
    assert ex.doc_kind("https://x/a.pdf", "Draft Regulations on DSM", "", "") == "draft_regulation"
    assert ex.doc_kind("https://cercind.gov.in/2026/Orders/1-SM-2026.pdf", "", "", "") == "order"
    assert ex.doc_kind("https://x/tarriff-orders/t.pdf", "Tariff Order FY 2025-26", "", "") == "tariff_order"


def test_discovered_year():
    assert discovered_year("https://c/2026/Orders/579-TT-2025.pdf", "", "639 | 579/TT/2025 | 16.12.2026") == 2026
    assert discovered_year("https://c/x.pdf", "", "") is None
    assert discovered_year("https://cer.iitk.ac.in/cer_docs_uploaded/ML_DESM_REG_NT_2025-10-27_Original_1.pdf", "", "") == 2025


def test_real_cerc_order_text():
    t = ex.extract_text(FIX / "563-TT-2025.pdf", "pdf", ocr=False)
    assert t.pages == 55 and not t.ocr
    assert ex.order_date(t.text[:6000]) == dt.date(2026, 12, 7)
    assert ex.petitions(t.text[:6000])[0] == "563/TT/2025"


def test_scanned_order_goes_through_ocr():
    t = ex.extract_text(FIX / "scanned-order.pdf", "pdf", ocr=True)
    assert t.ocr and t.ocr_pages == 2
    assert "Power Grid" in t.text or "POWER GRID" in t.text.upper()
    assert ex.order_date(t.text[:6000]) == dt.date(2026, 12, 7)


def test_sniff():
    assert ex.sniff_kind(b"%PDF-1.7", "a.pdf", "") == "pdf"
    assert ex.sniff_kind(b"<html><body>", "a.pdf", "text/html") is None


def test_order_date_never_future():
    assert ex.order_date("Date of Order: 30.04.2027", latest=dt.date(2026, 12, 17)) is None
    assert ex.order_date("Hearing on 30.04.2027. Date of Order: 10.12.2026", latest=dt.date(2026, 12, 17)) == dt.date(2026, 12, 10)
