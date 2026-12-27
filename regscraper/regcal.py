"""Regulatory calendar: dated events pulled from archived documents, plus each commission's annual cycle.

Two feeds:
  regulatory-hearings.ics  hearings, comment deadlines, public hearings (from documents)
  regulatory-cycles.ics    recurring tariff-cycle milestones per commission (from config/calendar_annual.yaml)
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml

from . import extract as ex
from .store import DONE, Archive

PET_ANY = re.compile(f"{ex.CERC_PET.pattern}|{ex.SERC_PET.pattern}", re.I)
FILE_NO = re.compile(r"\bL-\d+/\d+/(?:-|\d{4})")  # "L-1/250/2019/CERC", often split as "L-1/250/-"
TIME = re.compile(r"\b(\d{1,2})[.:](\d{2})\s*([AP])\.?\s*M\.?", re.I)
# CERC cause lists: AV-DecV6.pdf, WK-JunV13.pdf, AV-July14.pdf
SERIES = re.compile(r"^(AV|WK)-([A-Za-z]+?)V?(\d+)\.pdf$", re.I)
NEXT_HEARING = re.compile(
    r"(?:list(?:ed)?|fix(?:ed)?|adjourn(?:ed)?|post(?:ed)?|re-?list(?:ed)?|next\s+date\s+of\s+hearing|"
    r"hearing\s+(?:is\s+)?(?:scheduled|fixed))[^.]{0,80}?(?:on|for|to|:)\s*$", re.I)
DEADLINE = re.compile(
    r"(?:comments?|suggestions?|objections?|views|responses?)[^.]{0,160}?"
    r"(?:by|on\s+or\s+before|latest\s+by|till|up\s*to|before|not\s+later\s+than)\s*$", re.I)
PUBLIC_HEARING = re.compile(r"public\s+hearing[^.]{0,120}?(?:on|dated|at)\s*$", re.I)


@dataclass
class Event:
    date: str                 # YYYY-MM-DD
    title: str
    commission: str
    kind: str                 # hearing | deadline | public_hearing
    time: str | None = None   # HH:MM (IST)
    petition: str | None = None
    detail: str = ""
    source: str = ""
    doc_id: str = ""
    seen_at: str = ""         # when the source document was published/found; newer sources win

    @property
    def key(self) -> str:
        return f"{self.commission}|{self.kind}|{self.date}|{self.petition or self.title[:60]}"

    @property
    def ident(self) -> str:
        """Stable identity across reschedules: one thread per petition hearing / per deadline subject."""
        if self.kind == "cycle":
            return f"{self.commission}|cycle|{self.title}|{self.date[:4]}"
        if self.petition:
            return f"{self.commission}|{self.kind}|{self.petition}"
        subj = re.sub(r"[^a-z0-9]+", " ", self.detail.lower() or self.title.lower())
        subj = re.sub(r"\b(\d+|on|the|of|and|by|for|to|a|an|in|at|dated?)\b", " ", subj)
        return f"{self.commission}|{self.kind}|{' '.join(subj.split()[:10])}"


def _clean(s: str, n: int = 240) -> str:
    return re.sub(r"\s+", " ", s).strip(" |-:,;")[:n]


def _time_after(text: str, pos: int, window: int = 600) -> str | None:
    m = TIME.search(text, pos, pos + window)
    if not m:
        return None
    h = int(m.group(1)) % 12 + (12 if m.group(3).upper() == "P" else 0)
    return f"{h:02d}:{m.group(2)}"


# ------------------------------------------------------------------ parsers

def parse_cause_list(text: str, commission: str, source: str = "", doc_id: str = "") -> list[Event]:
    """CERC advance/weekly cause list: a date heading, then rows of petition no. | petitioner | subject."""
    all_dates = ex.find_dates(text)
    # headings sit at the start of a line; dates inside a subject ("order dated 28.05.2026") must not split rows
    line_starts = {m.start() for m in re.finditer(r"(?m)^[ \t]{0,24}(?=\d)", text)}
    heads = [(p, d) for p, d in all_dates
             if any(ls <= p <= ls + 24 and not text[ls:p].strip() for ls in line_starts)] or all_dates
    if not heads:
        return []
    head_time = {}
    for i, (p, _) in enumerate(heads):
        stop = heads[i + 1][0] if i + 1 < len(heads) else len(text)
        head_time[p] = _time_after(text[:min(stop, p + 600)], p)
    events: list[Event] = []
    marks = [(m.start(), m.end(), m.group(0)) for m in PET_ANY.finditer(text)]
    marks += [(m.start(), m.end(), m.group(0)) for m in FILE_NO.finditer(text)]
    marks.sort()
    for i, (start, end, raw) in enumerate(marks):
        before = [(p, d) for p, d in heads if p < start]
        if not before:
            continue
        pos, day = before[-1]
        nxt = marks[i + 1][0] if i + 1 < len(marks) else min(len(text), end + 700)
        later = [p for p, _ in heads if end < p < nxt]
        stop = later[0] if later else nxt
        row = _clean(TIME.sub("", re.sub(r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b|\bAt\b", "",
                                        text[end:stop])), 400)
        row = re.sub(r"^\d{1,3}\.\s+|\s+\d{1,3}\.\s*(No\.)?$|\d{4}/CERC", "", row).strip()
        pets = ex.petitions(raw)
        pet = pets[0] if pets else raw
        public = "public hearing" in row.lower() or raw.startswith("L-")
        events.append(Event(
            date=day.isoformat(), time=head_time.get(pos),
            title=(f"CERC public hearing: {row[:120]}" if public else f"{commission.upper()} hearing {pet}: {row[:120]}"),
            commission=commission, kind="public_hearing" if public else "hearing",
            petition=None if raw.startswith("L-") else pet, detail=row, source=source, doc_id=doc_id))
    return events


def parse_dated_mentions(text: str, commission: str, after: dt.date | None, source: str = "",
                         doc_id: str = "", petition: str | None = None) -> list[Event]:
    """Next hearing dates in ROPs/orders, comment deadlines and public hearings in notices."""
    out = []
    for pos, day in ex.find_dates(text):
        if after and day <= after:
            continue
        lead = text[max(0, pos - 220):pos]
        lead_line = re.sub(r"\s+", " ", lead)
        ctx = _clean(text[max(0, pos - 160):pos + 80], 300)
        if PUBLIC_HEARING.search(lead_line):
            kind, title = "public_hearing", f"{commission.upper()} public hearing"
        elif DEADLINE.search(lead_line):
            kind, title = "deadline", f"{commission.upper()} comments due"
        elif NEXT_HEARING.search(lead_line):
            kind, title = "hearing", f"{commission.upper()} hearing{' ' + petition if petition else ''}"
        else:
            continue
        out.append(Event(date=day.isoformat(), time=_time_after(text, pos, 30), title=title, commission=commission,
                         kind=kind, petition=petition, detail=ctx, source=source, doc_id=doc_id))
    return out


# ------------------------------------------------------------------ from the archive

def _series(rec: dict) -> tuple[str, int] | None:
    name = unquote(urlsplit(rec["url"]).path.rsplit("/", 1)[-1])
    m = SERIES.match(name)
    if not m:
        return None
    year = next(iter(re.findall(r"/(20\d{2})/", rec["url"])), "")
    return f"{rec['commission']}|{year}|{m.group(1).upper()}|{m.group(2)[:3].lower()}", int(m.group(3))


def is_cause_list(rec: dict) -> bool:
    s = f"{rec['url']} {rec.get('anchor', '')} {rec.get('context', '')}".lower()
    return bool(re.search(r"hearing_schedule|cause\s*list|causelist|sched_hear|hearing schedule", s))


def build_events(arc: Archive, horizon_days: int = 120) -> tuple[list[Event], dict]:
    today = dt.date.today()
    earliest = (today - dt.timedelta(days=horizon_days)).isoformat()
    done = [r for r in arc.records.values() if r.get("status") == DONE and r.get("text_path")]
    # only the newest version of each cause-list series counts; older versions are superseded
    latest: dict[str, tuple[int, str]] = {}
    for r in done:
        s = _series(r)
        if s and (s[0] not in latest or s[1] > latest[s[0]][0]):
            latest[s[0]] = (s[1], r["id"])
    keep_ids = {v[1] for v in latest.values()}

    events: dict[str, Event] = {}
    stats = defaultdict(int)
    for r in done:
        recent = (r.get("order_date") or r.get("discovered", "")[:10] or "") >= earliest
        s = _series(r)
        if s and r["id"] not in keep_ids:
            stats["superseded_cause_lists"] += 1
            continue
        if not (recent or s):
            continue
        text = arc.read_text(r)
        if not text:
            continue
        if s or is_cause_list(r):
            evs = parse_cause_list(text, r["commission"], r["url"], r["id"])
            stats["cause_lists"] += 1
            stats["cause_list_events"] += len(evs)
            if not evs:
                stats["cause_lists_without_events"] += 1
        else:
            od = dt.date.fromisoformat(r["order_date"]) if r.get("order_date") else None
            pet = (r.get("petitions") or [None])[0]
            evs = parse_dated_mentions(text[:20000], r["commission"], od, r["url"], r["id"], pet)
            stats["docs_scanned"] += 1
            stats["doc_events"] += len(evs)
        seen = r.get("order_date") or r.get("discovered", "")[:10]
        for e in evs:
            if e.date < earliest:
                continue
            e.seen_at = seen
            prev = events.get(e.ident)
            # newest source wins (a later cause list or ROP supersedes an earlier date);
            # on a tie, a dated cause-list entry with a time beats prose
            if prev is None or (e.seen_at, bool(e.time), e.date) > (prev.seen_at, bool(prev.time), prev.date):
                events[e.ident] = e
    out = sorted(events.values(), key=lambda e: (e.date, e.time or "", e.commission))
    stats["events"] = len(out)
    stats["upcoming"] = sum(e.date >= today.isoformat() for e in out)
    return out, dict(stats)


# ------------------------------------------------------------------ annual cycles

def cycle_events(cfg_path: str | Path, codes: list[str], years: int = 3) -> list[Event]:
    cfg = yaml.safe_load(Path(cfg_path).read_text())
    defaults = cfg.get("defaults", {}).get("cycles", [])
    per = cfg.get("commissions", {}) or {}
    this = dt.date.today().year
    out = []
    for code in codes:
        c = per.get(code, {}) or {}
        verified = c.get("verified", False)
        note = c.get("note", "")
        tag = "" if verified else " (typical – not yet verified for this commission)"
        for cyc in c.get("cycles", defaults):
            for y in range(this - 1, this + years):
                try:
                    day = dt.date(y, cyc["month"], cyc["day"])
                except ValueError:
                    continue
                out.append(Event(date=day.isoformat(), title=f"{code.upper()}: {cyc['name']}", commission=code,
                                 kind="cycle", detail=f"{cyc.get('detail', '')}{tag} {note}".strip(),
                                 source=c.get("source", "")))
        for x in c.get("dates", []):
            out.append(Event(date=str(x["date"]), title=f"{code.upper()}: {x['name']}", commission=code,
                             kind="cycle", detail=f"{x.get('detail', '')} {note}".strip(),
                             source=x.get("source", c.get("source", ""))))
    return sorted(out, key=lambda e: (e.date, e.commission))


# ------------------------------------------------------------------ iCalendar

def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    b = line.encode()
    if len(b) <= 74:
        return line
    parts, cur = [], b""
    for ch in line:
        e = ch.encode()
        if len(cur) + len(e) > 73:
            parts.append(cur.decode())
            cur = b""
        cur += e
    parts.append(cur.decode())
    return "\r\n ".join(parts)


def to_ics(events: list[Event], name: str) -> str:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//regscraper//regulatory calendar//EN", "CALSCALE:GREGORIAN",
         f"X-WR-CALNAME:{name}", "X-WR-TIMEZONE:Asia/Kolkata", "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
         "BEGIN:VTIMEZONE", "TZID:Asia/Kolkata", "BEGIN:STANDARD", "DTSTART:19700101T000000",
         "TZOFFSETFROM:+0530", "TZOFFSETTO:+0530", "TZNAME:IST", "END:STANDARD", "END:VTIMEZONE"]
    for e in events:
        uid = hashlib.sha1(e.key.encode()).hexdigest()[:24] + "@regscraper"
        d = e.date.replace("-", "")
        L += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}"]
        if e.time:
            hh, mm = e.time.split(":")
            end = (dt.datetime(2000, 1, 1, int(hh), int(mm)) + dt.timedelta(hours=1)).strftime("%H%M")
            L += [f"DTSTART;TZID=Asia/Kolkata:{d}T{hh}{mm}00", f"DTEND;TZID=Asia/Kolkata:{d}T{end}00"]
        else:
            nxt = (dt.date.fromisoformat(e.date) + dt.timedelta(days=1)).strftime("%Y%m%d")
            L += [f"DTSTART;VALUE=DATE:{d}", f"DTEND;VALUE=DATE:{nxt}", "TRANSP:TRANSPARENT"]
        L += [f"SUMMARY:{_esc(e.title)}", f"CATEGORIES:{e.commission.upper()},{e.kind}",
              f"DESCRIPTION:{_esc((e.detail + chr(10) + chr(10) + e.source).strip())}"]
        if e.source.startswith("http"):
            L.append(f"URL:{e.source}")
        L.append("END:VEVENT")
    L.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in L) + "\r\n"


def write_all(arc: Archive, annual_cfg: str | Path, codes: list[str], out_dir: str | Path) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    evs, stats = build_events(arc)
    cyc = cycle_events(annual_cfg, codes)
    (out / "regulatory-hearings.ics").write_text(to_ics(evs, "Regulatory hearings & deadlines (India power)"))
    (out / "regulatory-cycles.ics").write_text(to_ics(cyc, "Regulatory tariff cycles (India power)"))
    # The one feed to subscribe to. Everything the scraper learns to extract later lands here too,
    # so the subscription never has to change.
    (out / "regulatory.ics").write_text(to_ics(sorted(evs + cyc, key=lambda e: (e.date, e.time or "")),
                                               "India power regulatory calendar"))
    (out / "events.json").write_text(json.dumps([asdict(e) for e in evs], indent=1, ensure_ascii=False))
    today = dt.date.today().isoformat()
    upcoming = [e for e in evs if e.date >= today][:60]
    md = ["# Upcoming regulatory dates", "", f"Generated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC. "
          f"{stats.get('upcoming', 0)} upcoming of {len(evs)} events.", "",
          "| Date | Time | Body | What | Source |", "|---|---|---|---|---|"]
    md += [f"| {e.date} | {e.time or ''} | {e.commission.upper()} | {e.title.replace('|', '/')[:110]} | "
           f"[doc]({e.source}) |" for e in upcoming]
    (out / "UPCOMING.md").write_text("\n".join(md) + "\n")
    stats["cycle_events"] = len(cyc)
    return stats
