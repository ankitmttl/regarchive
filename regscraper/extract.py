"""Text extraction (pdftotext, OCR fallback) and metadata parsing for regulatory orders."""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
# Hindi month names as they appear in SERC orders and notices (both common spellings)
HINDI_MONTHS = {
    "जनवरी": 1, "फरवरी": 2, "फ़रवरी": 2, "मार्च": 3, "अप्रैल": 4, "अप्रेल": 4, "मई": 5, "जून": 6,
    "जुलाई": 7, "अगस्त": 8, "सितम्बर": 9, "सितंबर": 9, "अक्टूबर": 10, "अक्तूबर": 10,
    "नवम्बर": 11, "नवंबर": 11, "दिसम्बर": 12, "दिसंबर": 12,
}
_HINDI_MON = "|".join(sorted(HINDI_MONTHS, key=len, reverse=True))
_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
# bump when date/petition parsing changes, so already-archived records get re-parsed once
PARSER_VERSION = 19

# CERC-style petition numbers: 563/TT/2025, 17/RP/2024
CERC_PET = re.compile(r"\b(\d{1,4})\s*/\s*([A-Z]{2,4})\s*/\s*((?:19|20)\d{2})\b")
# SERC/APTEL style: Petition No. 12 of 2024, O.P. No. 29 of 2025, Appeal No. 218 of 2025, Case No. 04/2026-27,
# P. No. 72 of 2026 (CSERC/MPERC), Filing No. 495 of 2026 / CMA No: 219 of 2026 / MA No. 416 of 2025 (HPERC),
# Misc. Application No. 08 of 2026 / Misc. Appl. No. 03 of 2026 (UERC),
# D.R.P.No.8 of 2024 / P.P.A.P.No.1 of 2025 / M.P.No.6 of 2025 (TNERC; D.R.P. must not read as R.P.)
SERC_PET = re.compile(
    r"\b(D\.\s?R\.\s?P\.?|P\.\s?P\.\s?A\.\s?P\.?|M\.\s?P\.(?=\s*No)|Petition|Case|O\.\s?P\.?|OP|Appeal|APL|I\.\s?A\.?|IA|R\.\s?P\.?|Review Petition|Execution Petition|"
    r"E\.\s?P\.?|Suo[- ]?Mot[ou](?: Petition)?|SMP|Misc(?:ellaneous|\.)?\s*Appl(?:ication|n)?\.?|C\.?\s?M\.?\s?A\.?|"
    r"M\.\s?A\.?|(?:MA|Filing|P\.)(?=\s*No))\s*(?:No\.?|Nos\.?|Number)?\s*[:.\-–]{0,3}\s*"
    r"(\d{1,5})\s*(?:of|/)\s*((?:19|20)\d{2}(?:\s*-\s*\d{2})?)",
    re.I,
)
# APSERC style (31-Dec): "Petition No. TP-06 of 2025", "TP- 08 of 2025", "MP-04-2026", "MP 02 of 2025",
# "MP-04 ot 2025" (OCR). Upper-case series only, and the number must be followed by its year, so "12/MP/2025"
# (CERC) and "TP (R) - 53 / 25 - 26" (WBERC) are left to their own patterns.
# SSERC (Sikkim) case numbers: "Adjudicating Case No. P-02/Adj/2023", "CASE NO. P-01/Adj OF 2023", listing row
# "P-01/MYT/PDS/2023" – a mixed-case or two-part type after "P-" that CERC_PET (upper case, one part) misses (v17).
# "01/SSERC/CB/2012" (regulation numbers, no "P-") never matches.
SSERC_PET = re.compile(r"\bP\s*[-–]\s*(\d{1,3})\s*/\s*(?!SSERC)([A-Za-z]{2,5}(?:\s*/\s*[A-Za-z]{2,5})?)\s*(?:/|\s+(?i:of)\s+)\s*((?:19|20)\d{2})\b")
SERIES_PET = re.compile(r"\b(TP|MP|SMP|RP|EP)\s*[-–]?\s*(\d{1,3})\s*(?:[Oo][FfTt]|[-–/])\s*((?:19|20)\d{2})\b(?!\s*[-–/]\s*\d)")
# A clubbed range (31-Dec, MPERC): "Clubbed Suo Moto Petitions No. 48 to 112 of 2025", listing row "SMP 48 to 112/2025",
# "Petition Nos. 6 to 8 of 2019". Every number of the range is one case; only "to", only ascending, at most 150.
PET_RANGE = re.compile(
    r"\b(Suo[- ]?Mot[ou](?: Petitions?)?|SMPs?|Petitions?|P\.)\s*(?:Nos?\.?)?\s*[:.\-–]{0,3}\s*"
    r"(\d{1,4})\s+to\s+(\d{1,4})\s*(?:of|/)\s*((?:19|20)\d{2})\b", re.I)
RANGE_MAX = 150
# (1-Jan, v16) the range also for cases, O.P.s, appeals and misc. applications: UERC "Misc. Application Nos. 30 to 39
# of 2026", TGERC "O.P. Nos. 43 to 47 of 2026", MSERC "Case No. 11 to 20 of 2022", CERC "Appeal Nos. 139 to 142/2006"
OTHER_RANGE = re.compile(
    r"\b(Cases?|O\.\s?P\.?|Appeals?|Misc(?:ellaneous|\.)?\s*Appl(?:ications?|ns?)?\.?|M\.\s?A\.?)\s*(?:No\.?|Nos\.?)\s*"
    r"[:.\-–]{0,3}\s*(\d{1,4})\s+to\s+(\d{1,4})\s*(?:of|/)\s*((?:19|20)\d{2})\b", re.I)
# (1-Jan, v16) a list of cases of one year: UERC "Petition Nos. 4 and 5 of 2025", MPERC "Clubbed Petition No. 07, 15 &
# 16 of 2025", OERC "Case Nos.124, 128, 132 & 136 of 2025", TGERC "O. P. Nos. 21 and 22 of 2025". Only the last number
# is followed by its year, so none of them was read before. Ascending numbers only, at most 30.
PET_LIST = re.compile(
    r"\b(Suo[- ]?Mot[ou](?: Petitions?)?|SMPs?|Review Petitions?|Petitions?|Cases?|O\.\s?P\.?|OP|Appeals?|"
    r"Misc(?:ellaneous|\.)?\s*Appl(?:ications?|ns?)?\.?|M\.\s?A\.?)\s*(?:No\.?|Nos\.?|Numbers?)\s*[:.\-–]{0,3}\s*"
    r"((?:\d{1,4}\s*(?:,\s*(?:and\s+)?|&\s*|and\s+)){1,29}\d{1,4})\s*(?:of|/)\s*((?:19|20)\d{2})\b(?!\s*[-–/]\s*\d)", re.I)
LIST_MAX = 30


def _list_kind(label: str) -> str:
    k = _kind(label)
    k = re.sub(r"^(CASE|APPEAL|REVIEWPETITION|SUOMOTUPETITION)S$", r"\1", k)
    k = re.sub(r"APPLICATIONS$", "APPLICATION", re.sub(r"APPLNS$", "APPLN", k))
    return PET_ALIASES.get(k, k)


def _listed(m: re.Match) -> list[str]:
    nums = [int(n) for n in re.findall(r"\d+", m.group(2))]
    if len(nums) > LIST_MAX or any(b <= a for a, b in zip(nums, nums[1:])):
        return []
    kind = _list_kind(m.group(1))
    return [f"{kind} {n}/{m.group(3)}" for n in nums]


def _kind(label: str) -> str:
    """A case label as one word: "Suo Moto Petitions" -> SUOMOTUPETITION, "P." -> PETITION, "SMPs" -> SMP."""
    k = re.sub(r"[\s.]", "", label).upper().replace("MOTO", "MOTU")
    k = re.sub(r"(PETITION|SMP)S$", r"\1", k)
    return PET_ALIASES.get(k, k)


# WBERC style: "CASE NO. OA – 567 / 26 – 27", "Case No: APR(R)-56/26-27", "TP (R) - 53 / 25 - 26" (financial-year suffix).
# Taken only after "Case(s) No" in the text, or as a whole cell of the listing row ("| OA-567/26-27 |").
_WB = r"([A-Z]{2,6})\s*(\(\s*R\s*\))?\s*[-–]\s*(\d{1,4})\s*/\s*(\d{2})\s*[-–]\s*(\d{2})"
WB_CASE = re.compile(r"\bCases?\s*No[s.]*\s*[:.\-–]?\s*" + _WB + r"(?![\d/])", re.I)
WB_CELL = re.compile(r"(?:^|\|)\s*" + _WB + r"\s*(?=\||$)")


def _wb(m: re.Match) -> str:
    return f"{m.group(1).upper()}{'(R)' if m.group(2) else ''}-{int(m.group(3))}/{m.group(4)}-{m.group(5)}"


# label spellings that mean the same case type
PET_ALIASES = {"P": "PETITION", "MISCAPPLICATION": "MA", "MISCAPPL": "MA", "MISCAPPLN": "MA",
               "MISCELLANEOUSAPPLICATION": "MA", "MISCELLANEOUSAPPL": "MA"}
CERC_TYPES = {
    "TT": "transmission tariff", "GT": "generation tariff", "MP": "miscellaneous",
    "AT": "adoption of tariff", "TL": "transmission licence", "TD": "trading licence",
    "RP": "review", "SM": "suo motu", "IA": "interlocutory application", "RC": "regulatory compliance",
    "EP": "execution", "ADP": "adoption", "CP": "contempt",
}
# "28/ 02/2024" (OCR/typesetting puts a space around a slash; only slashes, so "1. 2. 2024" lists never match);
# "4 .11.2026" (a space before the first dot, CERC 209/TT/2026 head, v11)
NUM_DATE = re.compile(r"\b(\d{1,2})(?: ?\.|-| ?/ ?)(\d{1,2})(?:[.-]| ?/ ?)((?:19|20)\d{2})\b")
ISO_DATE = re.compile(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b")
WORD_DATE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:(?:day\s+)?of\s+)?([A-Za-z]{3,9}|" + _HINDI_MON + r")(?:\s?[,.’']\s*|\s+)((?:19|20)\d{2})\b"
    r"|\b([A-Za-z]{3,9})\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+((?:19|20)\d{2})\b"
)
# Month and year only ("August 2024", "December, 2026", "अगस्त, 2025"): a last resort when no full date is
# legible (cover pages of tariff frameworks, OCR that garbled the day). "May" counts only when capitalised.
MONTH_YEAR = re.compile(
    r"(?<![A-Za-z])((?i:january|february|march|april|june|july|august|september|sept|october|november|december)|May|MAY"
    r"|" + _HINDI_MON + r")\.?,?\s+((?:19|20)\d{2})\b"
)
ORDER_DATE_CUE = re.compile(
    r"(दिनांक|date\s+of\s+(?:the\s+)?(?:order|judg(?:e)?ment|hearing|approval|decision)|order\s+dated|dated|pronounced\s+on"
    r"|decided\s+on|date(?!\s+of\s+(?:filing|admission|registration|receipt|submission|institution)))\s*[:\-]?\s*",
    re.I,
)


# The order's own date, set out as a label in the head: "Date of Order: 23.05.2016", "(Date of order 12th January,
# 2012)", "Decided on: 19.04.2025". It wins over the first generic cue, which is often "Date of Hearing" or a cited
# "Order dated …" (UERC, CERC, DERC, PSERC, JERC, OERC heads give the hearing date first). Taken only as a label –
# at a line start or after "(" / "|" / "/" (bilingual CERC heads: "आदेश दिनांक/ Date of Order 20th of March, 2026", v11), or followed by ":" ("Decided on" only with ":") – so "the date of the Order i.e. 28.5.2009" in running
# text (a cited order) never counts.
_OWN = r"date\s+of\s+(?:the\s+)?(?:(?:(?:daily|interim|final)\s+)?order(?:\s*sheet)?|judg(?:e)?ment|decision|pronouncement)"
OWN_DATE_CUE = re.compile(
    r"(?:(?:^|(?<=[\n\f(|/]))[ \t]*(?:" + _OWN + r")\b\s*[:\-–.]?"
    r"|\b(?:" + _OWN + r"|(?:decided|pronounced|delivered)\s+on)\b\s*[:\-–])\s*(?:the\s+)?",
    re.I | re.M)


def own_date(head: str, latest: dt.date | None = None) -> dt.date | None:
    """The date an order's head labels as its own ("Date of Order: …", "Decided on: …"), else None."""
    latest = latest or dt.date.today() + dt.timedelta(days=7)
    head = head.translate(_DEVANAGARI_DIGITS)
    dates = [(p, d) for p, d in find_dates(head) if d <= latest]
    interim = None  # "Date of Interim Order: …" yields to a later "Date of Order: …" (JERC-UT appeals, v14)
    for cue in OWN_DATE_CUE.finditer(head):
        after = [d for pos, d in dates if cue.end() <= pos <= cue.end() + 3]
        got = after[0] if after else _despaced_date(head[cue.end():cue.end() + 80].split("\n", 1)[0], latest)
        if not got:
            continue
        if "interim" not in cue.group(0).lower():
            return got
        interim = interim or got
    return interim


# A date typeset letter by letter ("Date of Order: 3 r d M a r c h , 2025", CERC 312/AT/2024, v13): read with the
# spaces taken out, only right after an own-date label.
_SPACED_DATE = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?(?:of)?([A-Za-z]{3,9})[,.]?((?:19|20)\d{2})")


def _despaced_date(line: str, latest: dt.date) -> dt.date | None:
    m = _SPACED_DATE.match(re.sub(r"\s+", "", line))
    if not m:
        return None
    mi = MONTHS.get(m.group(2)[:3].lower())
    d = _mk(int(m.group(3)), mi, int(m.group(1))) if mi else None
    return d if d and d <= latest else None


# The hearing date set out as a label in the head ("Date of Hearing : 4.8.2026", CERC/DERC ROPs and orders). An order
# or record of proceedings is never dated before its own hearing (1-Jan, v10: 5,000 CERC ROPs were dated by the PPA or
# letter their subject line cites – "Agreement dated 17.11.2021" – which comes before the hearing label).
HEARING_LABEL = re.compile(
    r"(?:^|(?<=[\n\f(|]))[ \t]*(?:date\s+of\s+(?:the\s+)?(?:(?:final|motion)\s+)?hearing|hearing\s+date|heard\s+on)\s*[:\-–]", re.I | re.M)


def hearing_date(head: str, latest: dt.date | None = None) -> dt.date | None:
    """The latest date on the head's first "Date of Hearing:" label line, else None."""
    latest = latest or dt.date.today() + dt.timedelta(days=7)
    head = head.translate(_DEVANAGARI_DIGITS)
    m = HEARING_LABEL.search(head)
    if not m:
        return None
    line = head[m.end():].split("\n", 1)[0][:120]
    ds = [d for _, d in find_dates(line) if d <= latest]
    return max(ds) if ds else None


def _mk(y: int, m: int, d: int) -> dt.date | None:
    try:
        date = dt.date(y, m, d)
    except ValueError:
        return None
    return date if 1990 <= y <= dt.date.today().year + 1 else None


def find_dates(text: str) -> list[tuple[int, dt.date]]:
    """All dates in text with their positions (Indian dd.mm.yyyy convention)."""
    out = []
    for m in NUM_DATE.finditer(text):
        d = _mk(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if d:
            out.append((m.start(), d))
    for m in ISO_DATE.finditer(text):
        d = _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            out.append((m.start(), d))
    for m in WORD_DATE.finditer(text):
        if m.group(1):
            day, mon, yr = m.group(1), m.group(2), m.group(3)
        else:
            mon, day, yr = m.group(4), m.group(5), m.group(6)
        mi = HINDI_MONTHS.get(mon) or MONTHS.get(mon[:3].lower())
        if mi:
            d = _mk(int(yr), mi, int(day))
            if d:
                out.append((m.start(), d))
    return sorted(out)


# A daily order's caption (2-Jan, v19; OERC, HPERC): the case number on a line of its own, and the date of the sitting on
# the next line, bare – "Case No. 62/2023\n 25.07.2023", "Petition No. 138 of 2026\n29.09.2026", "IA No. 286 of 2026 in
# Petition No.207 of 2026\n17.12.2026". The body then cites the order it executes ("execution of order dated
# 30.12.2014 passed by the Appellate Authority") or an earlier daily order ("discrepancies pointed out vide order dated
# 16.09.2026"), and the "order dated" cue took that date: OERC's Case 62/2023 was dated 2014, 139 HPERC daily orders
# weeks early. Only in the first 1,500 characters, only a bare date line right under such a number line.
CAPTION = re.compile(
    r"^[ \t]*(?:Case|Petition|Filing|O\.\s?P\.?|Appeal|Review\s+Petition|R\.\s?P\.?|I\.\s?A\.?|IA|M\.\s?A\.?|"
    r"Suo[- ]?Mot[ou]\s+Petition)\s*Nos?\.?\s*[:.\-]?\s*\d[\d\s/,&of-]*?(?:(?:and|to)\s+[\d/\s-]+?)?"
    r"(?:19|20)\d{2}(?:\s*-\s*\d{2})?[ \t]*\n(?:[ \t]*\n){0,2}[ \t]*(?:Dated?\s*[:.\-]?\s*)?"
    r"(\d{1,2}[./-]\d{1,2}[./-](?:19|20)\d{2})[ \t]*$",
    re.I | re.M)


def caption_date(head: str, latest: dt.date | None = None) -> dt.date | None:
    """The sitting's date set out bare under the case number of a daily order's caption, else None."""
    latest = latest or dt.date.today() + dt.timedelta(days=7)
    m = CAPTION.search(head[:1500])
    if not m:
        return None
    ds = [d for _, d in find_dates(m.group(1)) if d <= latest]
    return ds[0] if ds else None


def order_date(head: str, latest: dt.date | None = None) -> dt.date | None:
    """Best guess at the order's date from the first part of its text (never in the future)."""
    latest = latest or dt.date.today() + dt.timedelta(days=7)
    head = head.translate(_DEVANAGARI_DIGITS)
    dates = [(p, d) for p, d in find_dates(head) if d <= latest]
    if not dates:
        return month_year(head, latest)
    own = own_date(head, latest) or caption_date(head, latest)
    if own:
        return own
    best = dates[0][1]
    for cue in ORDER_DATE_CUE.finditer(head):
        after = [d for pos, d in dates if cue.end() <= pos <= cue.end() + 40]
        if after:
            best = after[0]
            break
    heard = hearing_date(head, latest)
    return heard if heard and heard > best else best


# The signature block that closes an order: "Place: Kohima  Date: 22.07.2026", "Dated: 14th March, 2023".
SIGN_CUE = re.compile(
    r"(?:\bdated\b|\bdate\b|\bdecided\s+on|\bpronounced\s+on|\bissued\s+on|दिनांक)\s*[:\-–.,]?\s*(?:the\s+)?", re.I)


def signed_date(text: str, latest: dt.date | None = None, year_hint: int | None = None,
                tail: int = 5000) -> dt.date | None:
    """The date in the closing signature block (the last "Date:"/"Dated" cue in the final `tail` characters),
    for documents whose opening pages (a long contents list, a cover page) carry no date. A date more than a
    year away from the listing's year is ignored (likely a cited order, not this one)."""
    latest = latest or dt.date.today() + dt.timedelta(days=7)
    end = text[-tail:].translate(_DEVANAGARI_DIGITS)
    dates = [(p, d) for p, d in find_dates(end) if d <= latest]
    best = None
    for cue in SIGN_CUE.finditer(end):
        after = [d for pos, d in dates if cue.end() <= pos <= cue.end() + 25]
        if after and (not year_hint or abs(after[0].year - year_hint) <= 1):
            best = after[0]
    return best


# How far into the text a "Date of Hearing :" label is looked for. A CERC record of proceedings that covers several
# petitions sets out each one's subject (citing PPAs "dated 1.5.2024") before the single hearing label, 6–12k
# characters in (188/MP/2026 and Anr., v11); one covering 30 petitions puts it 23k in (202/MP/2023 and Ors., v13).
HEARING_SPAN = 40000


# A hearing schedule / cause list for a month ("Advance Hearing Schedule for the month of September, 2026",
# "Weekly Hearing Schedule for the month of December,2026 (14.12.2026 to 18.12.2026)"), set out at the top of the
# document. It is dated by its first hearing date in that month, not by a PPA or letter its table cites (1-Jan, v12:
# 186 of 394 CERC schedules were dated "12.08.2025" and the like).
SCHEDULE_HEAD = re.compile(
    r"(?:hearing\s+schedule|cause\s*list)\s+for\s+the\s+month\s+(?:of\s+)?([A-Za-z]{3,9})\.?\s*,?\s*((?:19|20)\d{2})\b",
    re.I)


def schedule_date(text: str, latest: dt.date | None = None) -> dt.date | None:
    """A month's hearing schedule: its first hearing date in that month (else the 1st), never after `latest`;
    None when the opening lines are not a schedule head."""
    latest = latest or dt.date.today() + dt.timedelta(days=7)
    top = text[:800]
    m = SCHEDULE_HEAD.search(top)
    if not m or OWN_DATE_CUE.search(top[:m.start()]):
        return None
    mi = MONTHS.get(m.group(1)[:3].lower())
    if not mi:
        return None
    yr = int(m.group(2))
    ds = [d for _, d in find_dates(text[m.start():m.start() + 3000]) if (d.year, d.month) == (yr, mi)]
    first = ds[0] if ds else _mk(yr, mi, 1)
    if first is None:
        return None
    return min(first, latest)


def head_date(text: str, latest: dt.date | None = None) -> dt.date | None:
    """Order date from the opening pages: `order_date` of the first 6,000 characters, never before a labelled
    hearing date further in (unless the head labels its own date). A month's hearing schedule: `schedule_date`."""
    sched = schedule_date(text, latest=latest)
    if sched:
        return sched
    head = text[:6000]
    od = order_date(head, latest=latest)
    if od and not own_date(head, latest=latest) and not caption_date(head, latest=latest):
        heard = hearing_date(text[:HEARING_SPAN], latest=latest)
        if heard and heard > od:
            od = heard
    return od


def doc_date(text: str, listing: str, latest: dt.date | None = None,
             year_hint: int | None = None, url: str = "") -> dt.date | None:
    """Order date: the opening pages first, then the listing row, then the closing signature block; when none of
    them gives one, an own-date label further in ("Date of Order: …" up to HEARING_SPAN characters in), then the
    date the file name carries – these two only within a year of the listing's year (v15)."""
    got = (head_date(text, latest=latest) or order_date(listing, latest=latest)
           or signed_date(text, latest=latest, year_hint=year_hint))
    if got or not year_hint:
        return got
    # 1-Jan, v15: UERC's order in Petitions 67-74/2026 (eight BESS tariff adoptions) sets out every petition's
    # subject before "Date of Order: September 30, 2026", 7,200 characters in, so the 6,000-character head held no
    # date at all; CERC's combined RoPs ("Comb-33-TT-2026_270826.pdf") carry their date only in the file name. An
    # undated document owns only its first petition in the completeness count.
    for d in (own_date(text[:HEARING_SPAN], latest=latest), url_date(url, latest=latest) if url else None):
        if d and abs(d.year - year_hint) <= 1:
            return d
    return None


# A date in the file name: "202-MP-2023_200126.pdf" (ddmmyy, CERC RoPs), "322-TD-2026 (IE-24.7.2026).pdf" (CERC
# newspaper notices).
_URL_DDMMYY = re.compile(r"[_-](\d{2})(\d{2})(\d{2})(?:[_-]?\d)?\.(?:pdf|docx?)$", re.I)
# MPERC file names label the date with underscores: "MPERC_PNo_14_2025_DO_30_07_2025.pdf", "…_Final_Order_29_05_2026.pdf"
# (v14). Only after a DO / Order / Dated label, so IA numbers ("IA_No_05_06_2026") are never read as a date.
_URL_LABELLED = re.compile(r"(?i)(?:^|_)(?:DO|Order|Dt|Dated)_(\d{1,2})_(\d{1,2})_((?:19|20)\d{2})(?!\d)")


def url_date(url: str, latest: dt.date | None = None) -> dt.date | None:
    """The date a link's file name carries, else None."""
    from urllib.parse import unquote
    latest = latest or dt.date.today() + dt.timedelta(days=7)
    name = unquote(url.rsplit("/", 1)[-1])
    lab = [d for d in (_mk(int(m.group(3)), int(m.group(2)), int(m.group(1))) for m in _URL_LABELLED.finditer(name))
           if d and d <= latest]
    if lab:
        return lab[-1]
    ds = [d for _, d in find_dates(name) if d <= latest]
    if ds:
        return ds[-1]
    m = _URL_DDMMYY.search(name)
    if m:
        d = _mk(2000 + int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if d and d <= latest:
            return d
    return None


def petition_floor(od: dt.date | None, pets: list[str], url: str, latest: dt.date | None = None) -> dt.date | None:
    """A document of a petition is never dated before the petition's year: when the text gave an earlier date (a
    PPA or letter its subject cites, OCR that misread the year), a date the file name carries from that year on
    is taken instead (v13). Otherwise `od` unchanged."""
    if not od or not pets:
        return od
    years = [int(m.group(1)) for m in (re.search(r"((?:19|20)\d{2})$", p) for p in pets) if m]
    if not years or od.year >= min(years):
        return od
    ud = url_date(url, latest)
    return ud if ud and ud.year >= min(years) else od


def month_year(text: str, latest: dt.date) -> dt.date | None:
    """First "Month YYYY" in the text, as the 1st of that month (never after `latest`)."""
    for m in MONTH_YEAR.finditer(text.translate(_DEVANAGARI_DIGITS)):
        mon = m.group(1)
        mi = HINDI_MONTHS.get(mon) or MONTHS.get(mon[:3].lower())
        d = _mk(int(m.group(2)), mi, 1) if mi else None
        if d and d <= latest:
            return d
    return None


# A consumer grievance forum's case cited in an order (2-Jan, v18; OERC): "the Learned GRF, Khordha which was
# registered as C.C. Case No.325 of 2022", "before Learned GRF, Rourkela and vide order dated 19.09.2022 in Case
# No.552 of 2022", "order passed by the Consumer Grievance Redressal Forum (CGRF), Goa, in Case No. 17/2025". Those
# are the forum's numbers, not the commission's (or the Ombudsman's) – OERC's 2022 cases looked 325 long, not 115.
# Only "Case No." is dropped, only after "C.C." or with a forum named earlier in the same sentence; a forum named in
# a regulation's title ("HPERC (CGRF and Electricity Ombudsman) Regulations") does not count, nor does a case of the
# Commission named between the forum and the number.
FORUM = re.compile(r"\b(?:C\.?\s?G\.?\s?R\.?\s?F|G\.?\s?R\.?\s?F|Grievance\s+Redress(?:al)?\s+Forum)\b(?![^.]{0,120}\bRegulations?\b)", re.I)
_CC_BEFORE = re.compile(r"\bC\.?\s?C\.?\s*$", re.I)
_SENTENCE_END = re.compile(r"(?<!\bNo)(?<!\bNos)(?<!\bSri)(?<!\bSmt)(?<!\bDr)(?<!\bM/s)[.;]\s+(?=[A-Z])|\n\s*\n")


def forum_case(text: str, m: re.Match) -> bool:
    """The SERC_PET match `m` is a grievance forum's "Case No.", cited, not one of the commission's cases."""
    if _kind(m.group(1)) != "CASE":
        return False
    pre = text[max(0, m.start() - 150):m.start()]
    if _CC_BEFORE.search(pre):
        return True
    cut = max((x.end() for x in _SENTENCE_END.finditer(pre)), default=0)
    f = None
    for f in FORUM.finditer(pre, cut):
        pass
    # "remanded to the learned GRF, Paradeep by the Commission, vide order dated 05.11.2024 in Case No.71 of 2024"
    return bool(f) and not re.search(r"\bCommission\b", pre[f.end():])


def has_forum_case(head: str) -> bool:
    return any(forum_case(head, m) for m in SERC_PET.finditer(head))


def petitions(text: str) -> list[str]:
    seen, out = set(), []
    for m in CERC_PET.finditer(text):
        p = f"{int(m.group(1))}/{m.group(2)}/{m.group(3)}"
        if p not in seen:
            seen.add(p)
            out.append(p)
    # SERC-style numbers and lists of them in the order the text gives them, so a list heading the order
    # ("Petition Nos. 4 and 5 of 2025") comes before a petition the order cites further down (v16)
    serc = [(m.start(), [f"{_kind(m.group(1))} {int(m.group(2))}/{re.sub(r'\s', '', m.group(3))}"])
            for m in SERC_PET.finditer(text) if not forum_case(text, m)]
    serc += [(m.start(), _listed(m)) for m in PET_LIST.finditer(text)]
    for _, ps in sorted(serc, key=lambda x: x[0]):
        for p in ps:
            if p not in seen:
                seen.add(p)
                out.append(p)
    for m in SSERC_PET.finditer(text):
        p = f"{int(m.group(1))}/{re.sub(r'\s', '', m.group(2)).upper().replace('/', '-')}/{m.group(3)}"
        if p not in seen:
            seen.add(p)
            out.append(p)
    for m in SERIES_PET.finditer(text):
        p = f"{m.group(1)} {int(m.group(2))}/{m.group(3)}"
        if p not in seen:
            seen.add(p)
            out.append(p)
    for m in WB_CASE.finditer(text):
        p = _wb(m)
        if p not in seen:
            seen.add(p)
            out.append(p)
    out = out[:12]
    # a clubbed range names every case it disposes of, so it is kept whole beyond the usual 12
    for m in list(PET_RANGE.finditer(text)) + list(OTHER_RANGE.finditer(text)):
        a, b = int(m.group(2)), int(m.group(3))
        if not a < b <= a + RANGE_MAX:
            continue
        kind = _list_kind(m.group(1))
        for n in range(a, b + 1):
            p = f"{kind} {n}/{m.group(4)}"
            if p not in seen:
                seen.add(p)
                out.append(p)
    return out


# A listing row whose second cell is a bare case number: "80 | 192/2026 | 18-11-2026 | ...", "7 | 07/RAIPUR/2026 | ..."
# (CSERC, MPERC, JERC-UT, KSERC, GERC registers). Only the cell right after the serial counts, so dates and
# regulation numbers elsewhere in the row are never taken for a case number.
ROW_CASE = re.compile(r"^\s*\d{1,4}\s*\|\s*(\d{1,4})\s*/\s*(?:([A-Za-z]{2,10})\s*/\s*)?((?:19|20)\d{2})\s*\|")


def row_case(context: str) -> list[str]:
    m = ROW_CASE.match(context or "")
    if not m:
        w = WB_CELL.search(context or "")
        return [_wb(w)] if w else []
    n, infix, year = int(m.group(1)), m.group(2), m.group(3)
    return [f"{n}/{infix.upper()}/{year}" if infix else f"CASE {n}/{year}"]


# A petition the order itself is about, defined in its background section (1-Jan, UERC tariff orders, often tens of
# thousands of characters in): "filed Application (Petition No. 92 of 2025 and hereinafter referred to as “Petition”)",
# "(Petition No. 5 of 2025 hereinafter referred to as the “Business Plan Petition”)". An order cited in passing is
# never defined as a "… Petition", so this is safe to read from the whole text.
DEFINED_PET = re.compile(
    r"\(\s*Petition\s+Nos?\.?\s*(\d{1,4})\s*(?:of|/)\s*((?:19|20)\d{2})\s*,?\s*(?:and\s+)?here\s*in\s*after\s+"
    r"(?:referred\s+to\s+)?as\s+(?:the\s+)?[“\"‘']\s*(?:[A-Za-z\-]+\s+){0,4}Petition\s*[”\"’']", re.I)


def defined_petitions(text: str) -> list[str]:
    out: list[str] = []
    for m in DEFINED_PET.finditer(text or ""):
        p = f"PETITION {int(m.group(1))}/{m.group(2)}"
        if p not in out:
            out.append(p)
    return out[:12]


def has_case_list(head: str) -> bool:
    """The head holds a list or range of case numbers that parsers before v16 did not read."""
    return any(_listed(m) for m in PET_LIST.finditer(head)) or bool(OTHER_RANGE.search(head))


def petitions_for(head: str, context: str, text: str = "") -> list[str]:
    """Petition numbers from a document's text and its listing row; the row's case-number cell is the fallback,
    then a petition the whole text defines as the one it is about."""
    return petitions(head + " " + (context or "")) or row_case(context) or defined_petitions(text)


def cerc_type(pets: list[str]) -> str | None:
    for p in pets:
        parts = p.split("/")
        if len(parts) == 3 and parts[1] in CERC_TYPES:
            return parts[1]
    return None


ADMIN = re.compile(
    r"roster|no sitting|sitting of court|vacation|holiday|remain closed|circular|office order|nominations?\b|"
    r"\bforms?\b|committee|tender|recruit|empanel|advertisement|vacanc", re.I)


def _has_case(text: str) -> bool:
    return bool(CERC_PET.search(text) or SERC_PET.search(text) or re.search(r"\b(?:DFR|AFR|OP\.?|I\.?\s?A)\s*No", text, re.I))


def doc_kind(url: str, anchor: str, context: str, head: str) -> str:
    s = f"{url} {anchor} {context}".lower()
    h = head[:1500].lower()
    if re.search(r"hearing_schedule|cause[\s_-]*list|sched_hear|hearing schedule", s):
        return "cause_list"
    if re.search(r"record[\s_-]*of[\s_-]*proceeding|/rop/|\brop\b", s) or "record of proceedings" in h:
        return "rop"
    # APTEL's letterhead is on its circulars, rosters and court-sitting notices too: a judgment needs the word
    # "judgment" or a case number under the letterhead, and an administrative listing row is a notice.
    named = re.search(r"judg(?:e)?ment", s)
    letterhead = "appellate tribunal" in h[:400]
    if named or "judgment" in h[:600] or (letterhead or "judg" in s) and _has_case(f"{anchor} {context} {h[:2000]}"):
        return "notice" if ADMIN.search(f"{anchor} {context}") and not named else "judgment"
    if letterhead or "judg" in s:
        return "notice"
    if "draft" in s and "regulation" in s or "draft" in h[:400] and "regulation" in h[:400]:
        return "draft_regulation"
    if re.search(r"discussion|consultation|staff paper|concept paper", s):
        return "consultation"
    if "regulation" in s and "order" not in s:
        return "regulation"
    if re.search(r"tariff[\s_-]*order|\barr\b|true[\s_-]*up|myt", s):
        return "tariff_order"
    if re.search(r"notice|hearing|cause[\s_-]*list|schedule", s):
        return "notice"
    if re.search(r"order|petition|/orders?/", s) or "order" in h[:800]:
        return "order"
    return "other"


# ---------------------------------------------------------------- text extraction

@dataclass
class Text:
    text: str
    pages: int
    ocr: bool = False
    ocr_pages: int = 0
    notes: list[str] = field(default_factory=list)


def _run(cmd: list[str], timeout: int) -> str:
    r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    return r.stdout.decode("utf-8", errors="replace")


def pdf_pages(path: Path) -> int:
    out = _run(["pdfinfo", str(path)], 60)
    m = re.search(r"^Pages:\s+(\d+)", out, re.M)
    return int(m.group(1)) if m else 0


def _ocr_langs() -> str:
    if not shutil.which("tesseract"):
        return ""
    have = set(_run(["tesseract", "--list-langs"], 30).split())
    return "+".join(l for l in ("eng", "hin") if l in have) or "eng"


_LANGS: str | None = None


class OutOfTime(Exception):
    """The slice's deadline passed mid-OCR: the document goes back in the queue for the next slice."""


# Set by the pipeline to the slice's deadline (time.monotonic()); None = no limit.
DEADLINE: float | None = None
# OCR is CPU-bound: at most half the cores at once. 32 parallel tesseracts on a laptop made every one of them
# crawl and the first Mac slice overran its 20-minute budget by over half an hour.
# Env OCR_WORKERS overrides (the Mac runner uses 1 to keep its fans quiet).
OCR_SLOTS = threading.BoundedSemaphore(int(os.environ.get("OCR_WORKERS") or 0) or max(1, (os.cpu_count() or 2) // 2))


def _check_time() -> None:
    if DEADLINE is not None and time.monotonic() > DEADLINE:
        raise OutOfTime


OCR_PAGE_TIMEOUT = 180
OCR_MAX_TIMEOUTS = 3


def ocr_pdf(path: Path, max_pages: int, dpi: int = 200, notes: list[str] | None = None) -> tuple[str, int]:
    global _LANGS
    if _LANGS is None:
        _LANGS = _ocr_langs()
    if not _LANGS or not shutil.which("pdftoppm"):
        return "", 0
    _check_time()
    with OCR_SLOTS, tempfile.TemporaryDirectory() as td:
        parts, timeouts = [], 0
        for page in range(1, max_pages + 1):  # page by page, so the deadline is checked between pages
            _check_time()
            subprocess.run(["pdftoppm", "-r", str(dpi), "-gray", "-png", "-f", str(page), "-l", str(page),
                            str(path), f"{td}/p"], capture_output=True, timeout=120)
            imgs = sorted(Path(td).glob("p*.png"))
            if not imgs:
                break
            try:
                parts.append(_run(["tesseract", str(imgs[0]), "-", "-l", _LANGS, "--psm", "3"], OCR_PAGE_TIMEOUT))
            except subprocess.TimeoutExpired:
                # 1-Jan: one dense page (SSERC's 16 MB scans) ran tesseract past 180 s and the whole document
                # failed as a crash, four times over, then was given up. A page that times out is left blank
                # and the rest of the document is still read; after OCR_MAX_TIMEOUTS such pages OCR stops.
                parts.append("")
                timeouts += 1
                if notes is not None:
                    notes.append(f"OCR timed out on page {page}")
                if timeouts >= OCR_MAX_TIMEOUTS:
                    break
            finally:
                imgs[0].unlink(missing_ok=True)
        return "\f".join(parts), len(parts)


def extract_text(path: Path, kind: str, ocr: bool = True, ocr_max_pages: int = 40) -> Text:
    if kind == "pdf":
        pages = pdf_pages(path)
        text = _run(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"], 300)
        dense = len(re.sub(r"\s", "", text)) / max(pages, 1)
        t = Text(text, pages)
        if dense < 80 and ocr:  # scanned or image-only order
            onotes: list[str] = []
            otext, n = ocr_pdf(path, min(pages or ocr_max_pages, ocr_max_pages), notes=onotes)
            if len(otext.strip()) > len(text.strip()):
                t = Text(otext, pages, ocr=True, ocr_pages=n, notes=onotes)
                if pages > n:
                    t.notes.append(f"OCR stopped at page {n} of {pages}")
        return t
    if kind == "docx":
        try:
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", errors="replace")
            xml = re.sub(r"</w:p>", "\n", xml)
            return Text(re.sub(r"<[^>]+>", "", xml), 0)
        except Exception as e:
            return Text("", 0, notes=[f"docx unreadable: {e}"])
    if kind == "zip":
        return _extract_zip(path, ocr, ocr_max_pages)
    if kind == "doc":
        text = _run(["antiword", str(path)], 120) if shutil.which("antiword") else ""
        if not text.strip():
            try:
                text = word97_text(path.read_bytes())
            except (ValueError, IndexError, struct.error) as e:
                return Text("", 0, notes=[f"doc unreadable: {e}"])
        return Text(text, 0)
    return Text("", 0, notes=[f"no text extractor for {kind}"])


ZIP_MAX_MEMBERS = 25
ZIP_MAX_MEMBER_BYTES = 80 * 1024 * 1024
ZIP_MAX_TOTAL_BYTES = 250 * 1024 * 1024


def _extract_zip(path: Path, ocr: bool, ocr_max_pages: int) -> Text:
    """Text of the PDFs/Word files inside a ZIP (OERC and CSERC ship tariff filings this way).
    Members are read into memory one at a time, never extracted by name, so paths in the archive don't matter.
    The OCR page budget is shared across members."""
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as e:
        return Text("", 0, notes=[f"zip unreadable: {e}"])
    parts, pages, ocr_used, notes, total, n = [], 0, 0, [], 0, 0
    with z, tempfile.TemporaryDirectory() as td:
        for info in sorted(z.infolist(), key=lambda i: i.filename):
            if info.is_dir() or info.file_size == 0:
                continue
            if n >= ZIP_MAX_MEMBERS:
                notes.append(f"zip: stopped after {ZIP_MAX_MEMBERS} members")
                break
            if info.file_size > ZIP_MAX_MEMBER_BYTES or total + info.file_size > ZIP_MAX_TOTAL_BYTES:
                notes.append(f"zip: skipped large member {info.filename[-80:]}")
                continue
            try:
                body = z.read(info)
            except Exception as e:  # encrypted, corrupt, unsupported compression
                notes.append(f"zip: unreadable member {info.filename[-80:]} ({type(e).__name__})")
                continue
            kind = sniff_kind(body[:1024], info.filename, "")
            if kind not in ("pdf", "docx", "doc"):
                continue
            n += 1
            total += len(body)
            member = Path(td) / f"m{n}.{kind}"
            member.write_bytes(body)
            budget = max(ocr_max_pages - ocr_used, 0)
            t = extract_text(member, kind, ocr=ocr and budget > 0, ocr_max_pages=budget or 1)
            member.unlink()
            pages += t.pages
            ocr_used += t.ocr_pages
            notes += [f"{info.filename[-60:]}: {x}" for x in t.notes]
            if t.text.strip():
                parts.append(f"=== {info.filename} ===\n{t.text}")
    if not parts:
        notes.append("zip: no readable documents inside")
    return Text("\f".join(parts), pages, ocr=ocr_used > 0, ocr_pages=ocr_used, notes=notes)


def sniff_kind(body_head: bytes, url: str, content_type: str) -> str | None:
    """Judge by content, not by the server's label: gov sites serve login/error pages as application/pdf."""
    if body_head[:4] == b"PK\x03\x04":  # before the %PDF- search: a stored PDF inside a ZIP shows it too
        u = url.lower()
        if u.endswith((".xlsx", ".docx", ".zip")):
            return u.rsplit(".", 1)[1]
        # no telling extension: the first member's name (at offset 30) tells Office files from plain archives
        first = body_head[30:30 + int.from_bytes(body_head[26:28], "little")]
        if first.startswith(b"xl/"):
            return "xlsx"
        if first.startswith((b"word/", b"[Content_Types].xml", b"_rels/", b"docProps/")):
            return "docx"
        return "zip"
    if b"%PDF-" in body_head[:1024]:
        return "pdf"
    if body_head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "xls" if url.lower().endswith(".xls") else "doc"
    return None  # HTML error page, login wall, etc.


def title_from(anchor: str, context: str, text: str) -> str:
    junk = re.compile(r"^(download|view|click here|pdf|order|here|open|\d+(\.\d+)?\s*(kb|mb))$", re.I)
    if anchor and len(anchor) > 12 and not junk.match(anchor):
        return anchor[:300]
    if context:
        return context[:300]
    for line in text.splitlines():
        line = line.strip()
        if len(line) > 15:
            return re.sub(r"\s+", " ", line)[:300]
    return ""


# ------------------------------------------------------------------ legacy Word (.doc)
# Homebrew has no antiword, so old Word 97-2003 files (NERC publishes its orders and regulations this way) are
# read here: the OLE compound file gives the WordDocument and table streams, and the table stream's piece table
# says where each run of text lies (8-bit cp1252 or UTF-16).

def _ole_streams(data: bytes, wanted: set[str]) -> dict[str, bytes]:
    if data[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ValueError("not an OLE compound file")
    ssz = 1 << struct.unpack_from("<H", data, 0x1E)[0]
    mssz = 1 << struct.unpack_from("<H", data, 0x20)[0]
    dir_start, = struct.unpack_from("<I", data, 0x30)
    cutoff, mfat_start, n_mfat, dif_start, n_dif = struct.unpack_from("<IIIII", data, 0x38)
    END = 0xFFFFFFFE

    def sector(n: int) -> bytes:
        return data[(n + 1) * ssz:(n + 2) * ssz]

    fat_secs = [x for x in struct.unpack_from("<109I", data, 0x4C) if x < END]
    d, guard = dif_start, 0
    while d < END and guard < n_dif + 1:
        ents = struct.unpack(f"<{ssz // 4}I", sector(d))
        fat_secs += [x for x in ents[:-1] if x < END]
        d, guard = ents[-1], guard + 1
    fat = []
    for fs in fat_secs:
        fat += struct.unpack(f"<{ssz // 4}I", sector(fs))

    def chain(start: int, table: list[int], read) -> bytes:
        out, n, seen = [], start, 0
        while n < END and n < len(table) and seen <= len(table):
            out.append(read(n))
            n, seen = table[n], seen + 1
        return b"".join(out)

    dirs = chain(dir_start, fat, sector)
    entries = []
    for i in range(0, len(dirs) - 127, 128):
        e = dirs[i:i + 128]
        nlen = struct.unpack_from("<H", e, 0x40)[0]
        name = e[:max(nlen - 2, 0)].decode("utf-16-le", errors="replace")
        entries.append((name, e[0x42], struct.unpack_from("<I", e, 0x74)[0], struct.unpack_from("<I", e, 0x78)[0]))
    if not entries:
        raise ValueError("no OLE directory")
    root = entries[0]
    mini = chain(root[2], fat, sector)[:root[3]]
    mfat = []
    if n_mfat:
        raw = chain(mfat_start, fat, sector)
        mfat = list(struct.unpack(f"<{len(raw) // 4}I", raw))
    out = {}
    for name, typ, start, size in entries[1:]:
        if typ != 2 or name not in wanted:
            continue
        if size < cutoff:
            out[name] = chain(start, mfat, lambda n: mini[n * mssz:(n + 1) * mssz])[:size]
        else:
            out[name] = chain(start, fat, sector)[:size]
    return out


def word97_text(data: bytes) -> str:
    """Plain text of a Word 97-2003 .doc (main text and the rest of the document, fields reduced to their
    results, table cells tab-separated)."""
    st = _ole_streams(data, {"WordDocument", "0Table", "1Table"})
    wd = st.get("WordDocument") or b""
    if len(wd) < 0x200 or struct.unpack_from("<H", wd, 0)[0] != 0xA5EC:
        raise ValueError("not a Word 97-2003 document")
    table = st.get("1Table" if struct.unpack_from("<H", wd, 0x0A)[0] & 0x0200 else "0Table") or b""
    csw = struct.unpack_from("<H", wd, 0x20)[0]
    p = 0x22 + csw * 2
    cslw = struct.unpack_from("<H", wd, p)[0]
    p += 2 + cslw * 4 + 2  # past fibRgLw and cbRgFcLcb
    fc_clx, lcb_clx = struct.unpack_from("<II", wd, p + 33 * 8)
    clx = table[fc_clx:fc_clx + lcb_clx]
    i = 0
    while i < len(clx) and clx[i] == 0x01:  # Prc (formatting) entries come first
        i += 3 + struct.unpack_from("<H", clx, i + 1)[0]
    if i >= len(clx) or clx[i] != 0x02:
        raise ValueError("no piece table")
    lcb = struct.unpack_from("<I", clx, i + 1)[0]
    plc = clx[i + 5:i + 5 + lcb]
    n = (lcb - 4) // 12
    cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
    parts = []
    for k in range(n):
        fc = struct.unpack_from("<I", plc, (n + 1) * 4 + k * 8 + 2)[0]
        count = cps[k + 1] - cps[k]
        if fc & 0x40000000:
            off = (fc & ~0x40000000) // 2
            parts.append(wd[off:off + count].decode("cp1252", errors="replace"))
        else:
            parts.append(wd[fc:fc + 2 * count].decode("utf-16-le", errors="replace"))
    text = "".join(parts)
    text = re.sub("\x13[^\x13\x14\x15]*\x14", "", text)  # field instructions, keep the shown result
    text = re.sub("\x13[^\x13\x14\x15]*\x15", "", text)  # fields with no result
    text = text.replace("\x07", "\t").replace("\r", "\n").replace("\x0b", "\n").replace("\x0c", "\n")
    return re.sub("[\x00-\x08\x0e-\x1f]", "", text)
