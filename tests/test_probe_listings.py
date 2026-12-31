"""28-Dec: a fast coverage check that saves listing pages with uncaptured rows, so fixes are built and
tested against real markup without waiting for a full scrape."""
import json

from regscraper import cli
from regscraper.fetch import Fetcher, Response

PAGE = b"""<html><table>
<tr><td>1</td><td>Order in Petition 5 of 2026</td><td><a href="o1.pdf">View</a></td></tr>
<tr><td>2</td><td>Order in Petition 6 of 2026</td><td><a onclick="showDoc(77)">View</a></td></tr>
</table></html>"""


def test_probe_saves_gap_pages(tmp_path, monkeypatch):
    def fake_get(self, url, *a, **k):
        return Response(url=url, status=200, content_type="text/html", body=PAGE, insecure=False)
    monkeypatch.setattr(Fetcher, "get", fake_get)
    cfg = tmp_path / "c.yaml"
    cfg.write_text("commissions:\n  - {code: xerc, name: X, hosts: [x.gov.in], seeds: [https://x.gov.in/orders]}\n")
    assert cli.main(["--config", str(cfg), "probe-listings", "--only", "xerc", "--out", str(tmp_path / "p")]) == 0
    s = json.loads((tmp_path / "p" / "xerc" / "summary.json").read_text())
    (page,) = s["gap_pages"].values()
    assert page["rows"] == 2 and page["with_doc"] == 1
    assert (tmp_path / "p" / "xerc" / page["file"]).read_bytes() == PAGE


def test_orders_are_downloaded_before_objection_letters():
    from regscraper.pipeline import value_rank
    order = {"found_on": "https://tgerc.telangana.gov.in/commissionorders2022.php", "anchor": "O.P.No.12 of 2022"}
    rop = {"found_on": "https://tgerc.telangana.gov.in/dailyorders.php", "anchor": "x"}
    objection = {"found_on": "https://tgerc.telangana.gov.in/x/Objections%20on%20CESS%20Filings.htm", "anchor": "Order copy"}
    other = {"found_on": "https://x.gov.in/annual-report", "anchor": "Annual report"}
    assert value_rank(order) == 0 and value_rank(rop) == 0  # "dailyorders" is still an order page
    assert value_rank(objection) == 3 and value_rank(other) == 2
    assert value_rank({"found_on": "https://x/petitions.php", "anchor": "Petition 5"}) == 1


def test_one_connect_timeout_does_not_kill_the_host(monkeypatch):
    """28-Dec: 515 OERC files 'timed out' without a request after one connect timeout marked the host dead."""
    import requests

    from regscraper import fetch as fm
    f = fm.Fetcher(contact="t", delay=0, obey_robots=False)
    calls = {"n": 0}

    class Ok:
        status_code, url, headers = 200, "https://h.gov.in/a.pdf", {"Content-Type": "application/pdf"}

        def iter_content(self, n):
            yield b"%PDF-1.4"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def get(url, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise requests.exceptions.ConnectTimeout("slow")
        return Ok()
    monkeypatch.setattr(f._session(), "get", get)
    try:
        f.get("https://h.gov.in/1.pdf", tls_fallback=False)
    except fm.FetchError as e:
        assert e.kind == "timeout"
    assert f.get("https://h.gov.in/2.pdf", tls_fallback=False).body == b"%PDF-1.4"   # still tried
    for i in range(fm.DEAD_AFTER):
        calls["n"] = 0
        try:
            f.get(f"https://h.gov.in/x{i}.pdf", tls_fallback=False)
        except fm.FetchError:
            pass
    try:
        f.get("https://h.gov.in/y.pdf", tls_fallback=False)
    except fm.FetchError as e:
        assert e.kind == "host_unreachable"      # skipped without spending the file's attempt


def test_a_utilitys_tariff_petition_is_not_a_decision():
    """31-Dec, India slice 52979755754: TGERC spent the slice on SCCL's 'Annual tariff petition scan' volumes
    (6-22 MB each, ranked as decisions because of 'tariff') while 1,180 commission orders waited."""
    from regscraper.pipeline import value_rank
    base = "https://tgerc.telangana.gov.in/file_upload/uploads/Filings/ARR%20Filings/2025-26/SCCL/"
    petition = {"found_on": base + "SCCL%20Annual%20tarrif%20for%20FY%202025-26/SCCL%20FY%202025-26.htm",
                "context": "SCCL,STPP Annual tariff petition scan volume-1",
                "anchor": "SCCL,STPP Annual tariff petition scan volume-1"}
    notice = {"found_on": "https://tgerc.telangana.gov.in/arrfilingsarchive.php", "anchor": "TSGENCO",
              "context": "Filings of TSGENCO for determination of tariff"}
    tariff_order = {"found_on": "https://tgerc.telangana.gov.in/earliertarifforders.php", "anchor": "View",
                    "context": "Retail Supply Tariff Order FY 2024-25"}
    plain_tariff = {"found_on": "https://x.gov.in/tariff", "anchor": "Tariff 2024-25"}
    assert value_rank(petition) == 1 and value_rank(notice) == 1
    assert value_rank(tariff_order) == 0 and value_rank(plain_tariff) == 0
