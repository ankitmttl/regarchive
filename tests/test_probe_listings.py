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
