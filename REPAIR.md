# Daily repair playbook

The procedure the daily improvement run follows. Goal: each day, raise coverage and parse quality and fix whatever broke, without making the scraper worse.

## 1. Read the evidence
- `reports/health.json`: the latest run, per commission. Look at `flags`, `seeds_failed`, `listing_gaps`, `quality` and `errors`.
- `data/state/metrics.jsonl`: one line per run. Compare today's numbers with the past few days to see the trend.
- `data/state/crawl.json`: what the crawler has learned (productive pages, retired seeds, render mode).
- `data/index/<code>.jsonl`: per-document records. Check `found_on`, `status`, `error`, and the parsed fields.

## 2. Pick at most 5 fixes, highest value first
1. **Unreachable site** (`site unreachable`, connect/timeout): if it's a geo-block, code can't fix it. Note it in the summary and move on. If the domain moved, search for the new one and update `hosts` and `seeds`.
2. **No documents found / seeds unverified:** open the site in a browser and find the real listing pages for orders, ROPs, tariff orders, regulations, drafts and notices. Replace the homepage seed with them. Set `verified: true` only after you've seen documents listed on each seed.
3. **Failed or retired seeds:** find where the page moved, then update the config.
4. **Listing gaps** (rows without captured links): inspect the page and fix extraction in `crawl.py`. Typical causes are links in `onclick`, forms, or `download.php?id=`.
5. **Low parse quality** (order date or petition number below 80%): sample about 10 affected documents from the index, find the pattern the regexes miss, and extend `extract.py`.
6. **Calendar.** Run `python -m regscraper calendar` and read its stats and `calendar/UPCOMING.md`.
   - **Cause lists:** if `cause_lists_without_events` > 0 or any events look wrong, open that list's archived text (`data/text/cerc/...`) and fix `parse_cause_list` in `regcal.py` against the real layout. Add the real text as a test fixture.
   - **ROPs and notices:** sample about 5 recent ROPs and notices. If a next-hearing date, comment deadline or public-hearing date was missed, extend the patterns in `regcal.py`.
   - **Annual cycles:** verify 3 commissions a day in `config/calendar_annual.yaml`. Read that commission's current MYT/tariff regulations (search the archive or its site), record the real deadlines, control period and source, and set `verified: true`. Start with DERC, UPERC, RERC, MERC, GERC, KERC, TNERC and HERC, then the rest.
   - **Other states' hearing schedules:** if a SERC publishes cause lists or hearing schedules, add the page as a seed and make sure its format parses.
7. **Recurring download errors** (`errors` in health.json): handle the cause in `fetch.py` or `pipeline.py`.

## 3. Every fix comes with a test
- Save the real page or a trimmed copy under `tests/fixtures/` and add a test that fails without the fix.
- Run `python -m pytest -q`. Never push red tests, and never weaken or delete an existing test to get green.

## 4. Ship
- Commit with a message in the form `repair(<code>): <what> – <evidence>`. Rebase on `origin/main`, then push to `main`.
- Append a dated entry to `CHANGELOG-repair.md`: what you changed, why, and what you expect in the next run's metrics.
- Check yesterday's changelog entry against today's metrics. If a change made things worse, revert it.

## Limits
- Architecture (since 27-Dec): this repo is public, so GitHub-hosted runners are free here. `scrape.yml` runs every 6 h: `plan` splits the hosted commissions into up to 12 shards, each `shard` job crawls and processes its own commissions and uploads only their files, and `collect` merges, builds the calendar and commits once. Commissions marked `proxy: true` (geo-blocked abroad) are done by the India runner, a self-hosted Mac/Windows machine attached to the private repo ankitmttl/regscraper; it pushes only those commissions' files here. Never put a self-hosted runner on this public repo. Moving a site between the two groups = flipping `proxy:` in the config (plus `INDIA_CODES` in the private workflow).
- Don't raise request rates, ignore robots.txt, or add workarounds for logins, captchas or paywalls.
- Don't touch `data/` by hand; only the scraper writes it.
- If something needs a human (a geo-block runner, a site that needs a login), say so in the summary rather than working around it.
