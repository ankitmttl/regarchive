# regscraper

A full-text archive of Indian electricity regulatory documents. It covers CERC, APTEL and the 28 SERCs/JERCs: orders, records of proceedings (ROPs), judgments, tariff orders, regulations, draft regulations and public notices.

It runs on GitHub Actions in this public repo, where GitHub-hosted runners are free: every 6 hours the commissions are split into parallel shards and one collector job commits their output. About ten state sites only answer from an Indian network; a separate India runner does those and pushes their files here. GitHub stores the archive. Every document is downloaded once, its text is extracted (with OCR for scanned orders, English and Hindi), and it's tagged with commission, order date, petition numbers and document type. The whole archive can be searched with one SQLite file.

## How it works

```
seeds (config/commissions.yaml)
  └─ crawl: follows listing pages, pagination and archives; uses a headless browser for JS-built sites
       └─ new document links → queue (everything since the Electricity Act, 2003)
            └─ download → check it really is a PDF → de-duplicate → pdftotext (OCR if scanned)
                 → parse order date, petition nos., kind → store
```

| What | Where |
|---|---|
| One record per document (metadata, status, source page) | `data/index/<commission>.jsonl`, committed |
| Extracted text | `data/text/<commission>/<year>/<sha>.txt.gz`, committed |
| Original PDFs | GitHub Releases, tagged `pdf-<commission>-<yyyy-mm>`; the record's `pdf_url` points to the file |
| Search index | Release `index` → `regarchive.sqlite.gz`, rebuilt daily (or locally: `python -m regscraper build-index`) |
| Per-site health | `reports/health.md`, also shown on each Actions run page |

**Schedule:**
- **Hourly 45-minute slices, whenever the Mac is on:** each slice crawls the sites not crawled for 20 hours (oldest first; a shallow crawl daily and a deep crawl weekly), then downloads and processes queued documents, newest first, and commits. A slice with nothing to do exits in seconds. When the Mac is off, one job waits and the work resumes where it stopped.

## Setup (about 5 minutes)

1. Create a GitHub repo, **private** recommended, and push this folder to it.
2. Under **Settings → Actions → General**, set workflow permissions to **Read and write**.
3. Under **Settings → Secrets and variables → Actions → Variables**, add `SCRAPER_CONTACT` with an email address. It goes in the User-Agent so site admins can reach you instead of blocking you.
4. Under **Actions → scrape → Run workflow**, start the first run with **deep** ticked.
5. Open the run page and read the health table.

## Reading the health report

The `Notes` column tells you what to fix:

| Note | Meaning | Fix |
|---|---|---|
| `site unreachable … possible geo-block` | Connections time out or are refused from GitHub's US runners | Mark the commission `proxy: true` in `config/commissions.yaml` so the India runner takes it over |
| `pages load but no documents found` | The seed isn't the orders listing, or the site's JS didn't render | Find the orders page in a browser, add it under `seeds:`, or set `render: always` |
| `N seed(s) failed` | A seed URL moved | Update it in `config/commissions.yaml` |
| `seeds unverified` | That site's seed is just its homepage, so the crawler finds the order pages itself | Replace it with direct listing URLs once you see what it found (`found_on` in the index) |
| `TLS fallback used` | The site's HTTPS certificate chain is broken, so the file was fetched without verification | Usually harmless for public PDFs. Set `tls_fallback: false` to refuse |

Seeds were checked by hand for **CERC, DERC, GERC and TGERC**. For every other site the crawler starts from the homepage. Each commission also pulls from IIT Kanpur's ERC Hub (curated regulations and tariff orders), so Sikkim, Arunachal and the J&K/Ladakh JERC get some coverage even without an official seed.

## It improves itself

**Every run (in code):**
- Pages that produced documents are remembered and re-crawled first.
- A seed that fails on 3 runs in a row while the rest of its site works is retired.
- A site that's mostly JavaScript is switched to the headless browser.

All of this lives in `data/state/crawl.json`.

**What each run measures:**
- Parse quality: the share of documents with an order date, petition numbers, and readable text.
- Lag: days from the order date to the day it was archived.
- Coverage: numbered listings (e.g. CERC Sl.No.) are compared with the links captured from them.

History is kept in `data/state/metrics.jsonl`.

**Daily repair run:** a scheduled Claude session follows `REPAIR.md`. It fixes seeds, extraction and parsing, adds a test for each fix, and records what changed in `CHANGELOG-repair.md`.

## Regulatory calendar (inside GitHub)

The calendar has four parts:

- **Event store:** `data/events/<commission>.jsonl`. Each record is one thread: a petition's hearings, a consultation, or a tariff-cycle milestone. It carries a status (`scheduled`, `rescheduled`, `past`) and its full date history. Git history is the audit trail.
- **Sources:** CERC advance and weekly cause lists (latest version only), next hearing dates in ROPs and orders, comment deadlines and public hearings in notices, and annual cycles from `config/calendar_annual.yaml`. New extractors feed the same store, so nothing downstream changes.
- **Watchlist:** `config/watchlist.yaml` (keywords, parties, petition types, event kinds) decides what gets its own issue.
- **Surfaces:**
  - **pinned issue "📅 Regulatory calendar – next 30 days":** rewritten every run.
  - **one issue per watched event** (label `reg-watch`): date changes are posted as comments, and the issue closes itself after the date passes. Watch the repo in the GitHub app to get push notifications.
  - **`calendar/UPCOMING.md` and `calendar/by-commission/<code>.md`.**
  - **`calendar/regulatory.ics`:** a by-product, for anyone who wants it.

## Searching

```bash
gh release download index -p regarchive.sqlite.gz && gunzip regarchive.sqlite.gz
pip install -r requirements.txt

python -m regscraper search '"energy storage" AND adoption' --db regarchive.sqlite --since 2025-01-01
python -m regscraper search 'BESS OR "battery energy storage"' --commission cerc --kind order --db regarchive.sqlite
python -m regscraper search '"change in law" AND GNA' --db regarchive.sqlite -n 50
```

The query uses SQLite FTS5 syntax: `AND`, `OR`, `NOT`, `"exact phrase"`, `prefix*`, `NEAR(a b, 10)`.

`--kind` takes one of: `order`, `rop`, `judgment`, `tariff_order`, `regulation`, `draft_regulation`, `consultation`, `notice`, `other`.

The `.sqlite` file can also be opened in DB Browser for SQLite, Datasette, or pandas. Use the `docs` table for metadata and the `fts` table for text.

You can also just grep the committed text, e.g. `zgrep -il "battery energy storage" data/text/cerc/2026/*.gz`.

## Running locally

```bash
sudo apt install poppler-utils tesseract-ocr tesseract-ocr-hin   # macOS: brew install poppler tesseract tesseract-lang
pip install -r requirements.txt && python -m playwright install chromium
python -m regscraper run --only cerc --minutes 30                 # PDFs go to ./pdfs
python -m regscraper stats
python -m regscraper build-index && python -m regscraper search 'storage'
python -m pytest -q                                               # offline tests against a mock site
```

## Limits to know

- **Repo size.** Text adds roughly 15 KB per order, so 40,000 documents come to about 0.6 GB. That's within GitHub's limits. PDFs are kept out of git.
- **Actions minutes.** A public repo gets unlimited minutes. A private repo uses about 300–600 minutes a month once the backfill is done, which fits the free 2,000. The backfill month uses more.
- **Politeness.** The scraper obeys robots.txt, waits 1.5 s between requests to each host, and identifies itself. Keep it that way: these are small government servers.
- **Metadata is parsed, not given.** Order dates and petition numbers come from the text. Both are reliable for CERC and good for most SERCs, but check them against the original PDF before relying on them in a filing.
