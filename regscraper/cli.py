"""Command line: run | build-index | search | stats"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys
import textwrap
from collections import Counter
from pathlib import Path

from . import config, pdfstore, pipeline
from .fetch import Fetcher
from .store import DONE, Archive, search


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="regscraper", description="Archive of Indian electricity regulatory orders")
    p.add_argument("--data", default="data", help="archive folder (default: data)")
    p.add_argument("--config", default="config/commissions.yaml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="crawl, download new documents, extract text")
    r.add_argument("--only", help="comma-separated commission codes, e.g. cerc,derc")
    r.add_argument("--minutes", type=float, default=330, help="time budget for this run")
    r.add_argument("--max-docs", type=int, default=2000)
    r.add_argument("--workers", type=int, default=8)
    r.add_argument("--pdf-store", choices=["release", "dir", "none"],
                   default="release" if os.environ.get("GITHUB_ACTIONS") else "dir")
    r.add_argument("--pdf-dir", default="pdfs")
    r.add_argument("--no-ocr", action="store_true")
    r.add_argument("--deep", action="store_true", help="force a deep crawl of every site")
    r.add_argument("--no-crawl", action="store_true", help="only work through the download queue")
    r.add_argument("--crawl-every", type=float, default=None, metavar="HOURS",
                   help="crawl only sites not crawled for HOURS; otherwise work through the queue (short slices)")
    r.add_argument("--delay", type=float, default=1.5, help="seconds between requests to one host")
    r.add_argument("--ignore-robots", action="store_true")
    r.add_argument("--reports", default="reports")

    b = sub.add_parser("build-index", help="build the SQLite full-text index")
    b.add_argument("--out", default="build/regarchive.sqlite")

    s = sub.add_parser("search", help="full-text search the SQLite index")
    s.add_argument("query", help='FTS5 query, e.g. "energy storage" AND adoption')
    s.add_argument("--db", default="build/regarchive.sqlite")
    s.add_argument("--commission")
    s.add_argument("--kind", help="order, rop, judgment, tariff_order, regulation, draft_regulation, ...")
    s.add_argument("--since")
    s.add_argument("--until")
    s.add_argument("-n", type=int, default=20)

    sub.add_parser("stats", help="archive totals per commission and status")

    sh = sub.add_parser("shards", help="print a JSON matrix of commission groups for parallel jobs")
    sh.add_argument("--runner", choices=["hosted", "india", "all"], default="hosted",
                    help="india = sites that only answer from an Indian network (proxy: true in the config)")
    sh.add_argument("-n", type=int, default=12, help="number of shards")

    rt = sub.add_parser("retarget-copies", help="one-off: originals stored in another repo's Releases become copy_pending here")
    rt.add_argument("--from-repo", required=True)

    u = sub.add_parser("replace-asset", help="upload a release asset, replacing the old one only once the upload succeeded")
    u.add_argument("tag")
    u.add_argument("file")
    u.add_argument("--repo", default=os.environ.get("ARCHIVE_REPO") or os.environ.get("GITHUB_REPOSITORY"))

    pl = sub.add_parser("probe-listings", help="fast coverage check: crawl listing pages only, no downloads; "
                        "save each page whose numbered rows lack captured links, for building fixtures")
    pl.add_argument("--only", required=True, help="comma-separated commission codes")
    pl.add_argument("--pages", type=int, default=40, help="pages per commission")
    pl.add_argument("--minutes", type=float, default=4, help="time per commission")
    pl.add_argument("--out", default="probes")
    pl.add_argument("--all-pages", action="store_true", help="save every listing page, not only gaps")

    cp = sub.add_parser("completeness", help="write reports/completeness.md from petition numbering")
    cp.add_argument("--out", default="reports/completeness.md")
    cp.add_argument("--since", type=int, default=2022)

    k = sub.add_parser("calendar", help="build the regulatory calendar feeds (.ics) and UPCOMING.md")
    k.add_argument("--annual", default="config/calendar_annual.yaml")
    k.add_argument("--out", default="calendar")
    k.add_argument("--watchlist", default="config/watchlist.yaml")
    k.add_argument("--sync-issues", action="store_true", help="update the GitHub calendar issue and watched-event issues")

    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if a.cmd == "run":
        only = set(a.only.lower().split(",")) if a.only else None
        cs = config.load(a.config, only)
        if not cs:
            print("no commissions matched", file=sys.stderr)
            return 2
        f = Fetcher(contact=os.environ.get("SCRAPER_CONTACT", "unset"), delay=a.delay,
                    obey_robots=not a.ignore_robots, proxy=os.environ.get("INDIA_PROXY") or None,
                    proxy_hosts=config.proxy_hosts(cs), robots_dir=Path(a.data) / "state" / "robots")
        usage_file = Path(a.data) / "state" / "proxy_usage.jsonl"
        if f.proxy:
            f.proxy_budget = proxy_budget(usage_file, os.environ.get("INDIA_PROXY_MONTHLY_MB"))
            logging.info("India proxy on for %d hosts, %.0f MB left this month", len(f.proxy_hosts),
                         (f.proxy_budget or 0) / 2**20)
        opt = pipeline.Options(max_minutes=a.minutes, max_docs=a.max_docs, workers=a.workers,
                               ocr=not a.no_ocr, force_deep=a.deep,
                               no_crawl=a.no_crawl or a.crawl_every is not None, crawl_every_hours=a.crawl_every)
        try:
            st = pipeline.run(cs, Archive(a.data), f, pdfstore.make(a.pdf_store, a.pdf_dir), opt, a.reports)
        finally:
            f.close()
            if f.proxy:
                record_proxy_usage(usage_file, f.proxy_used)
        print(f"new {sum(st.new.values())}, processed {sum(st.processed.values())} "
              f"({sum(st.ocr.values())} OCR), failed {sum(st.failed.values())} - see {a.reports}/health.md")
        return 0

    if a.cmd == "build-index":
        n = Archive(a.data).build_sqlite(a.out)
        print(f"indexed {n} documents -> {a.out}")
        return 0

    if a.cmd == "replace-asset":
        return 0 if pdfstore.replace_asset(a.repo, a.tag, Path(a.file)) else 1

    if a.cmd == "search":
        for h in search(a.db, a.query, a.commission, a.kind, a.since, a.until, a.n):
            print(f"{h['order_date'] or '----------'}  {h['commission'].upper():6} {h['kind'] or '':16} "
                  f"{(h['petitions'] or '')[:40]}")
            print(textwrap.indent(textwrap.fill(h["title"] or "", 100), "    "))
            print(textwrap.indent(textwrap.fill((h["snip"] or "").replace("\n", " "), 100), "    > "))
            print(f"    {h['url']}\n")
        return 0

    if a.cmd == "completeness":
        from .completeness import report
        codes = [c.code for c in config.load(a.config)]
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(report(Archive(a.data).records, codes, range(a.since, dt.date.today().year + 1)))
        print(f"wrote {a.out}")
        return 0

    if a.cmd == "probe-listings":
        import hashlib
        import time as _time
        from .crawl import crawl as _crawl
        cs = config.load(a.config, set(a.only.lower().split(",")))
        f = Fetcher(contact=os.environ.get("SCRAPER_CONTACT", "unset"), delay=1.0)
        summary = {}
        for c in cs:
            out = Path(a.out) / c.code
            out.mkdir(parents=True, exist_ok=True)
            for old in out.glob("*.html"):
                old.unlink()
            saved = []
            orig_get, orig_render, orig_post = f.get, f.render, f.post_form

            def keep(resp, _c=c, _out=out, _saved=saved):
                # every HTML page is kept in memory by URL; gaps are written once the audit is known
                if "html" in (resp.content_type or "") or resp.body.lstrip()[:15].lower().startswith((b"<!doctype", b"<html")):
                    _saved.append((resp.url, resp.body))
                return resp
            f.get = lambda url, *x, **k: keep(orig_get(url, *x, **k))
            f.render = lambda url, *x, **k: keep(orig_render(url, *x, **k))
            f.post_form = lambda url, *x, **k: keep(orig_post(url, *x, **k))
            t0 = _time.monotonic()
            try:
                # year forms too, so a probe shows past years' listings (30-Dec: TNERC)
                rep = _crawl(c, f, max_pages=a.pages + len(c.form_seeds), seeds=c.seeds + c.form_seeds,
                             deadline=_time.monotonic() + a.minutes * 60)
            finally:
                f.get, f.render, f.post_form = orig_get, orig_render, orig_post
            pages = {}
            for url, body in saved:
                audit = rep.page_rows.get(url, {})
                gap = audit.get("missed", 0) > 0
                if gap or a.all_pages:
                    name = hashlib.sha1(url.encode()).hexdigest()[:10] + ".html"
                    (out / name).write_bytes(body[:1_500_000])
                    pages[url] = {"file": name, **{k: audit.get(k) for k in ("rows", "with_doc", "linked", "missed")}}
            summary[c.code] = {"pages_ok": rep.pages_ok, "pages_failed": rep.pages_failed,
                               "documents": len(rep.candidates), "errors": dict(rep.errors),
                               "seeds_failed": rep.seeds_failed, "gap_pages": pages,
                               "seconds": round(_time.monotonic() - t0)}
            (out / "summary.json").write_text(json.dumps(summary[c.code], indent=1))
            print(f"{c.code}: {rep.pages_ok} pages, {len(rep.candidates)} documents, {len(pages)} gap pages saved")
        f.close()
        return 0

    if a.cmd == "calendar":
        from . import events, regcal
        codes = [c.code for c in config.load(a.config)]
        st = regcal.write_all(Archive(a.data), a.annual, codes, a.out)
        snap, _ = regcal.build_events(Archive(a.data))
        store = events.EventStore(a.data)
        merged = store.merge(snap + regcal.cycle_events(a.annual, codes))
        watch = events.Watchlist(a.watchlist)
        events.render_views(store, a.out, watch)
        store.save()
        print("parse:", ", ".join(f"{k} {v}" for k, v in sorted(st.items())))
        print("store:", ", ".join(f"{k} {v}" for k, v in merged.items()), f"total {len(store.recs)}")
        if a.sync_issues:
            n = events.sync_issues(store, watch, events.GitHub(os.environ["GITHUB_REPOSITORY"]))
            store.save()
            print("issues:", ", ".join(f"{k} {v}" for k, v in n.items()))
        return 0

    if a.cmd == "shards":
        import json as _json
        cs = [c for c in config.load(a.config)
              if a.runner == "all" or (c.proxy if a.runner == "india" else not c.proxy)]
        arc = Archive(a.data)
        work = Counter(r["commission"] for r in arc.pending())
        # balance by queue size, with a floor so a site with an empty queue still gets its crawl
        weight = {c.code: work[c.code] + 200 for c in cs}
        bins: list[list[str]] = [[] for _ in range(max(1, min(a.n, len(cs))))]
        load = [0] * len(bins)
        for code in sorted(weight, key=weight.get, reverse=True):
            i = load.index(min(load))
            bins[i].append(code)
            load[i] += weight[code]
        print(_json.dumps({"shard": [",".join(sorted(b)) for b in bins if b]}))
        return 0

    if a.cmd == "retarget-copies":
        arc = Archive(a.data)
        n = 0
        for r in arc.records.values():
            if r.get("pdf_url") and f"/{a.from_repo}/releases/" in r["pdf_url"]:
                r["private_copy_url"] = r.pop("pdf_url")
                r["copy_pending"] = True
                n += 1
        arc.save()
        print(f"{n} originals marked copy_pending (old copies kept as private_copy_url)")
        return 0

    if a.cmd == "stats":
        arc = Archive(a.data)
        by: dict[str, Counter] = {}
        for r in arc.records.values():
            by.setdefault(r["commission"], Counter())[r["status"]] += 1
        for code in sorted(by):
            c = by[code]
            print(f"{code:8} done {c[DONE]:6}  " + "  ".join(f"{k} {v}" for k, v in sorted(c.items()) if k != DONE))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())


PROXY_MONTHLY_MB_DEFAULT = 2000  # 2 GB: the 9 geo-blocked sites' catch-up spreads over a few months at most


def _month() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")


def proxy_budget(usage_file: Path, monthly_mb: str | None) -> int:
    """Bytes the India proxy may still carry this month (INDIA_PROXY_MONTHLY_MB, default 2000).
    Usage is one appended line per run, so concurrent runs merge (union) instead of overwriting."""
    cap = int(float(monthly_mb or PROXY_MONTHLY_MB_DEFAULT) * 2**20)
    used = 0
    try:
        for line in usage_file.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("month") == _month():
                used += int(row.get("bytes", 0))
    except OSError:
        pass
    return max(0, cap - used)


def record_proxy_usage(usage_file: Path, n: int) -> None:
    if n <= 0:
        return
    usage_file.parent.mkdir(parents=True, exist_ok=True)
    with open(usage_file, "a") as fh:
        fh.write(json.dumps({"month": _month(), "bytes": n,
                             "run": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")}) + "\n")
