"""31-Dec: the Nagaland Gazette lists ~9 issues a page on egazette-latest/; older issues sit behind
"« Older Entries" (egazette-latest/page/N/?et_blog). A `pager` pattern keeps those pages at the seed's depth,
so every issue page stays one hop from a listing page and the whole back-catalogue is reached."""
import re
from pathlib import Path

from regscraper import crawl as cr
from regscraper.config import load

FIX = Path(__file__).parent / "fixtures"
LATEST = (FIX / "nagaland_egazette_latest.html").read_text("utf-8", "replace")
ISSUE = (FIX / "nagaland_egazette_issue.html").read_text("utf-8", "replace")


def _page(n):
    # page N: the real listing with its issue links renamed to that page's issues and its pager moved on by one
    html = re.sub(r"/egazette-(\d[\w-]*)/", lambda m: f"/egazette-p{n}-{m.group(1)}/", LATEST)
    html = html.replace("egazette-latest/page/2/", f"egazette-latest/page/{n + 1}/") if n < 4 else \
        html.replace("egazette-latest/page/2/", "egazette-none/")
    return html


def test_pager_pages_keep_depth_and_reach_old_issues():
    c = next(x for x in load("config/commissions.yaml") if x.code == "nerc")
    seeds = [s for s in c.seeds if s.source == "licensee:Nagaland Gazette"]
    assert seeds[0].max_depth == 1 and seeds[0].pager
    fetched = []

    class Resp:
        content_type, insecure = "text/html", False

        def __init__(self, url):
            self.url = url
            fetched.append(url)
            m = re.search(r"/page/(\d+)/", url)
            if re.search(r"/egazette-(p\d+-)?\d", url):
                text = ISSUE
            else:
                text = _page(int(m.group(1))) if m else LATEST
            self.text, self.body = text, text.encode()

    class F:
        def render(self, url):
            return Resp(url)

        def get(self, url, **k):
            return Resp(url)
    cr.crawl(c, F(), seeds=seeds)
    assert any("/egazette-latest/page/4/" in u for u in fetched)
    assert any(re.search(r"/egazette-p4-15-december-2026/", u) for u in fetched)   # an issue page from page 4


def test_pager_is_ignored_without_pattern():
    c = next(x for x in load("config/commissions.yaml") if x.code == "nerc")
    assert all(s.pager is None for s in c.seeds if s.source != "licensee:Nagaland Gazette")
