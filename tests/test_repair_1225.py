"""25-Dec repairs: official seeds for APSERC, SSERC and JERC J&K (they had none); PSERC's dead domain dropped."""
import datetime as dt
from pathlib import Path
from urllib.parse import urlsplit

from regscraper import config, crawl

ROOT = Path(__file__).resolve().parents[1]


def _load(code):
    return config.load(ROOT / "config/commissions.yaml", {code}, today=dt.date(2026, 12, 25))[0]


def _official(c):
    return [s.url for s in c.seeds if s.source == "official"]


def test_apserc_listing_pages_are_seeds():
    c = _load("apserc")
    urls = _official(c)
    for page in ("orders.html", "tariff_order_for_licencees.html", "regulation.html", "petitions.html", "rop24.html"):
        assert f"https://apserc.nic.in/{page}" in urls
    assert all(urlsplit(u).hostname in c.hosts for u in urls)
    assert c.verified


def test_apserc_rows_with_spaced_file_names_are_captured():
    html = (ROOT / "tests/fixtures/apserc_rop24_trimmed.html").read_text()
    audit = {}
    docs, _ = crawl.extract_links(html, "https://apserc.nic.in/rop24.html", audit)
    urls = [d[0] for d in docs]
    assert "https://apserc.nic.in/pdf/rop/2-Record%20of%20%20Proceeding%20-%20MP-05%20of%202024.pdf" in urls
    assert len(urls) == 4
    assert all(urlsplit(u).hostname in _load("apserc").hosts for u in urls)
    assert audit["rows"] == audit["with_doc"] == 3


def test_sserc_and_jercjk_have_official_seeds():
    for code, host in (("sserc", "www.sserc.org"), ("jercjk", "jercjkl.jk.gov.in")):
        c = _load(code)
        urls = _official(c)
        assert urls, code
        assert all(urlsplit(u).hostname in c.hosts for u in urls)
        assert host in c.hosts
        assert not c.verified  # not inspected page by page yet


def test_pserc_dead_domain_not_seeded():
    c = _load("pserc")
    urls = _official(c)
    assert not any(urlsplit(u).hostname in ("pserc.gov.in", "www.pserc.gov.in") for u in urls)
    assert "https://pserc.punjab.gov.in/pages/Petitions2026.html" in urls
    assert "https://pserc.punjab.gov.in/pages/tariff-orders.html" in urls
