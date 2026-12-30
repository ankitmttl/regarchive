"""How complete the archive is, measured from the commissions' own numbering (28-Dec).

Petitions are numbered within each year, so the highest number seen anywhere in the archive's text for a
series and year is a floor on how many petitions that year had. Coverage = petition numbers that have at least
one archived document of their own (the number is the document's first petition) / that highest number.
It undercounts the true total (the last petitions of a year may never be cited) and so overstates coverage a
little; it never needs a list from the commission."""
from __future__ import annotations

import re
from collections import defaultdict

from .store import DONE

CERC_STYLE = re.compile(r"^(\d{1,4})/[A-Z]{2,4}/(\d{4})$")          # 639/TL/2026: one number series a year
PREFIXED = re.compile(r"^([A-Z][A-Z .()-]{0,24}?)\s*(\d{1,5})/(\d{4})$")  # PETITION 48/2026, MP 12/2026


RUNNING = {"jercut"}   # petition numbers never reset at the new year (see completeness())
APPELLATE = {"aptel"}  # an appeal is this body's own case (30-Dec): "APPEAL 277/2024" = "APL 277/2024"


def _key(p: str, appellate: bool = False) -> tuple[str, int, int] | None:
    p = p.strip().upper()
    if m := CERC_STYLE.match(p):
        return "PETITION", int(m.group(2)), int(m.group(1))
    if m := PREFIXED.match(p):
        series = re.sub(r"\s+", " ", m.group(1)).strip()
        if appellate and series in ("APPEAL", "APL"):
            return "APL", int(m.group(3)), int(m.group(2))
        if series in ("IA", "I.A.", "APPEAL", "RA", "R.P.", "RP"):
            return None  # applications inside a case and appeals elsewhere are not the commission's case series
        return series, int(m.group(3)), int(m.group(2))
    return None


def completeness(recs: list[dict], years: range, appellate: bool = False, running: bool = False) -> dict:
    """{year: {"series", "highest", "with_document", "coverage"}} for the commission's main case series."""
    seen = defaultdict(set)    # (series, year) -> numbers cited anywhere
    owned = defaultdict(set)   # (series, year) -> numbers with a document of their own
    for r in recs:
        if r.get("status") != DONE:
            continue
        keys = [k for k in (_key(p, appellate) for p in r.get("petitions") or []) if k]
        for s, y, n in keys:
            seen[(s, y)].add(n)
        # the document's own case: its first petition, or any petition of the year it was issued (or the year
        # before). Orders often cite an old petition first (JERC-UT orders of Dec 2026 opening with Petition 61/2012).
        oy = int((r.get("order_date") or "0")[:4] or 0)
        mine = {k for k in keys if oy and oy - 1 <= k[1] <= oy} | set(keys[:1])
        for s, y, n in mine:
            owned[(s, y)].add(n)
    if not seen:
        return {}
    totals = defaultdict(int)
    for (s, _), ns in seen.items():
        totals[s] += len(ns)
    main = max(totals, key=totals.get)
    def _hi(cited: list[int]) -> int:
        # a stray huge number (a misread, a diary number) would make every year look empty
        return cited[-1] if len(cited) < 5 or cited[-1] <= 3 * cited[int(len(cited) * 0.9) - 1] \
            else cited[int(len(cited) * 0.9) - 1]

    highs = {y: _hi(sorted(ns)) for (s, y), ns in seen.items() if s == main}
    out = {}
    for y in years:
        ns = seen.get((main, y), set())
        if not ns:
            continue
        cited = sorted(ns)
        hi = highs[y]
        # numbers that run on across years below 1000 (30-Dec: JERC-UT's 2026 petitions are 162-193, after
        # 2025's 128-167; its Dec-2026 orders still cite Petition 61/2012): the year's range starts at its own
        # lowest cited number, not at 1; a low stray far below the rest ("Petition 1/2022" before 74) is skipped
        lo = 0
        if running:
            i = 0
            while i < len(cited) - 1 and cited[i + 1] - cited[i] > 10:
                i += 1
            lo = min(cited[i] - 1, hi - 1)
        # running numbers that never reset (GERC 2720/2025, UPERC 2354/2025): the year's range is unknown, so the
        # numbers cited that year are the denominator instead
        basis = "highest" if hi <= 1000 else "cited"
        if basis == "highest" and lo:
            basis = "running"
        denom = hi - lo if basis != "cited" else len([n for n in cited if n <= hi])
        have = len([n for n in owned.get((main, y), set()) if lo < n <= hi])
        out[y] = {"series": main, "basis": basis, "expected": denom, "with_document": have,
                  "coverage": round(min(have / denom, 1), 2) if denom else None}
    return out


def report(arc_records: dict, codes: list[str], years: range) -> str:
    by = defaultdict(list)
    for r in arc_records.values():
        by[r["commission"]].append(r)
    lines = ["# Completeness by petition numbering", "",
             "Share of each year's petitions with at least one archived document of their own. Expected = the",
             "highest petition number seen that year (or, for running numbers, the numbers cited that year).", "",
             "| Commission | Series | " + " | ".join(str(y) for y in years) + " |",
             "|---|---|" + "---|" * len(years)]
    for c in codes:
        res = completeness(by.get(c, []), years, appellate=c in APPELLATE, running=c in RUNNING)
        cells = [f"{res[y]['coverage']:.0%} ({res[y]['with_document']}/{res[y]['expected']})" if y in res else "–" for y in years]
        series = next(iter(res.values()))["series"] if res else "no numbered cases found"
        lines.append(f"| {c} | {series} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
