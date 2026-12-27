"""End to end against a local mock commission site."""
import functools
import http.server
import shutil
import threading
from pathlib import Path

import pytest

from regscraper import config, pdfstore, pipeline
from regscraper.fetch import Fetcher
from regscraper.store import Archive, search

FIX = Path(__file__).parent / "fixtures"

LISTING = """<html><body><h1>Orders</h1>
<a href="recent_orders_hin.html">हिंदी</a>
<table>
<tr><th>Sl</th><th>Petition No.</th><th>Subject</th><th>Date of Order</th></tr>
<tr><td>1</td><td>563/TT/2025</td><td><a href="2026/Orders/563-TT-2025.pdf">Transmission tariff for NERSS-XIII</a> <b>PGCIL</b></td><td>07.12.2026</td></tr>
<tr><td>2</td><td>12/MP/2025</td><td><a href="2026/Orders/12-MP-2025.pdf">Scanned order</a></td><td>01.11.2026</td></tr>
<tr><td>3</td><td>9/MP/2026</td><td><a href="2026/Orders/fake.pdf">Broken upload</a></td><td>02.11.2026</td></tr>
<tr><td>4</td><td>8/MP/2026</td><td><a href="2026/Orders/missing.pdf">Dead link</a></td><td>03.11.2026</td></tr>
<tr><td>5</td><td>1/MP/2019</td><td><a href="2019/orders/1-MP-2019.pdf">Old order</a></td><td>05.03.2019</td></tr>
<tr><td>6</td><td>7/MP/2026</td><td><a href="private/secret.pdf">Robots says no</a></td><td>04.11.2026</td></tr>
</table>
<a href="recent_orders_p2.html">Next</a> <a href="about.html">About us</a> <a href="js_orders.html">Daily orders</a>
</body></html>"""

PAGE2 = """<html><body><ul>
<li>Re-upload: <a href="2026/Orders/563-TT-2025-copy.pdf">563/TT/2025 corrected</a> 08.12.2026</li>
</ul></body></html>"""

JS_PAGE = """<html><head><script>
document.addEventListener('DOMContentLoaded', () => {
  const a = document.createElement('a'); a.href = '2026/Orders/js-order.pdf';
  a.textContent = 'Order built by JavaScript'; document.body.appendChild(a);
});</script></head><body></body></html>"""


@pytest.fixture()
def site(tmp_path):
    root = tmp_path / "site"
    (root / "2026/Orders").mkdir(parents=True)
    (root / "2019/orders").mkdir(parents=True)
    (root / "private").mkdir()
    (root / "robots.txt").write_text("User-agent: *\nDisallow: /private/\n")
    (root / "recent_orders.html").write_text(LISTING)
    (root / "recent_orders_hin.html").write_text("<a href='2026/Orders/hindi.pdf'>x</a>")
    (root / "recent_orders_p2.html").write_text(PAGE2)
    (root / "js_orders.html").write_text(JS_PAGE)
    (root / "about.html").write_text("<p>about</p>")
    shutil.copy(FIX / "563-TT-2025.pdf", root / "2026/Orders/563-TT-2025.pdf")
    shutil.copy(FIX / "563-TT-2025.pdf", root / "2026/Orders/563-TT-2025-copy.pdf")
    shutil.copy(FIX / "scanned-order.pdf", root / "2026/Orders/12-MP-2025.pdf")
    shutil.copy(FIX / "page3.pdf", root / "2026/Orders/js-order.pdf")
    shutil.copy(FIX / "page3.pdf", root / "2019/orders/1-MP-2019.pdf")
    shutil.copy(FIX / "page3.pdf", root / "private/secret.pdf")
    (root / "2026/Orders/fake.pdf").write_text("<html>Session expired</html>")

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host = f"127.0.0.1:{srv.server_address[1]}"
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"""
defaults: {{since_year: 2023, skip: ["(?i)_hin\\\\.html"]}}
commissions:
  - code: mock
    name: Mock Commission
    hosts: ["{host}"]
    seeds: ["http://{host}/recent_orders.html"]
""")
    yield cfg, tmp_path
    srv.shutdown()


def test_full_run(site):
    cfg, tmp = site
    cs = config.load(cfg)
    arc = Archive(tmp / "data")
    f = Fetcher(contact="test", delay=0.01)
    try:
        st = pipeline.run(cs, arc, f, pdfstore.DirStore(tmp / "pdfs"),
                          pipeline.Options(max_minutes=10, workers=4), tmp / "reports")
    finally:
        f.close()
    recs = {r["url"].rsplit("/", 1)[-1]: r for r in arc.records.values()}

    good = recs["563-TT-2025.pdf"]
    assert good["status"] == "done"
    assert good["order_date"] == "2026-12-07"
    assert good["petitions"][0] == "563/TT/2025" and good["petition_type"] == "TT"
    assert good["kind"] == "order" and good["pages"] == 55
    assert "Transmission tariff for NERSS-XIII" in good["title"]
    assert Path(good["pdf_url"]).exists()

    scanned = recs["12-MP-2025.pdf"]
    assert scanned["status"] == "done" and scanned["ocr"] is True

    assert recs["563-TT-2025-copy.pdf"]["status"] == "duplicate"
    assert recs["fake.pdf"]["status"] == "not_a_document"
    assert recs["missing.pdf"]["status"] == "failed" and recs["missing.pdf"]["error"] == "http_404"
    assert recs["missing.pdf"]["retryable"] is False
    assert recs["1-MP-2019.pdf"]["status"] == "skipped_old"
    assert recs["secret.pdf"]["error"] == "robots"
    assert "hindi.pdf" not in recs                         # skip pattern respected
    assert recs["js-order.pdf"]["status"] == "done"        # found via headless browser
    assert st.crawl["mock"].rendered >= 1

    # second run: nothing new, nothing re-downloaded
    arc2 = Archive(tmp / "data")
    f2 = Fetcher(contact="test", delay=0.01)
    try:
        st2 = pipeline.run(cs, arc2, f2, pdfstore.DirStore(tmp / "pdfs"), pipeline.Options(max_minutes=5), tmp / "reports")
    finally:
        f2.close()
    assert sum(st2.new.values()) == 0 and sum(st2.processed.values()) == 0

    n = arc2.build_sqlite(tmp / "idx.sqlite")
    assert n == 3
    hits = search(tmp / "idx.sqlite", '"North Eastern Region Strengthening"')
    assert hits and hits[0]["commission"] == "mock" and "[" in hits[0]["snip"]
    hits = search(tmp / "idx.sqlite", "Strengthening", since="2026-12-01", kind="order")
    assert hits
    health = (tmp / "reports/health.md").read_text()
    assert "| mock |" in health
