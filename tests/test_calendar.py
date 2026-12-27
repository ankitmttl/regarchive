import datetime as dt
from pathlib import Path

from regscraper import regcal

CAUSE_LIST = """                 CENTRAL ELECTRICITY REGULATORY COMMISSION
                              (Legal Division)
            Advance Hearing Schedule for the month of December, 2026

 Date, Day & Time   S. No.   Petition No.     Petitioner          Subject in Brief
 22.12.2026          1.      563/TT/2025      PGCIL               Approval of transmission tariff for
 Tuesday                                                          NERSS-XIII under order dated 07.12.2026
 At 10.30 A.M.       2.      12/MP/2026       Adani Green Energy  Change in law compensation for
                                                                  safeguard duty
                     3.      No. L-1/250/-    Public Hearing      Public hearing on Draft CERC (Sharing of
                             2019/CERC                            inter-State Transmission Charges) Amendment
 23.12.2026          1.      9/AT/2026        SECI                Adoption of tariff for 1000 MW / 2000 MWh
 Wednesday                                                        BESS under Section 63
 At 02.30 P.M.
"""


def test_cause_list():
    ev = regcal.parse_cause_list(CAUSE_LIST, "cerc", "https://cercind.gov.in/2026/hearing_schedule/AV-DecV6.pdf")
    got = [(e.date, e.time, e.kind, e.petition) for e in ev]
    assert got == [
        ("2026-12-22", "10:30", "hearing", "563/TT/2025"),
        ("2026-12-22", "10:30", "hearing", "12/MP/2026"),
        ("2026-12-22", "10:30", "public_hearing", None),
        ("2026-12-23", "14:30", "hearing", "9/AT/2026"),
    ]
    assert "NERSS-XIII" in ev[0].detail and "Adoption of tariff" in ev[3].title
    assert "Tuesday" not in ev[1].detail


def test_rop_next_hearing_and_notice_deadline():
    rop = ("Record of Proceedings. Petition No. 12/MP/2026. Date of hearing: 10.11.2026. "
           "After hearing the parties, the matter shall be listed for hearing on 15.1.2027.")
    ev = regcal.parse_dated_mentions(rop, "cerc", dt.date(2026, 11, 10), petition="12/MP/2026")
    assert [(e.date, e.kind) for e in ev] == [("2027-01-15", "hearing")]

    notice = ("The Commission invites comments/suggestions/objections from stakeholders on the draft "
              "regulations latest by 20.01.2027. A public hearing will be held on 05.02.2027 at 11:00 AM.")
    ev = regcal.parse_dated_mentions(notice, "derc", dt.date(2026, 12, 15))
    assert [(e.date, e.kind, e.time) for e in ev] == [("2027-01-20", "deadline", None),
                                                     ("2027-02-05", "public_hearing", "11:00")]


def test_superseded_versions_and_ics(tmp_path):
    from regscraper.store import Archive
    arc = Archive(tmp_path / "data")
    for v, date in ((5, "21.12.2026"), (6, "22.12.2026")):
        rec = {"id": f"v{v}", "url": f"https://cercind.gov.in/2026/hearing_schedule/AV-DecV{v}.pdf",
               "commission": "cerc", "status": "done", "sha256": f"{v}" * 40, "order_date": "2026-12-01",
               "discovered": "2026-12-17T00:00Z"}
        rec["text_path"] = arc.write_text(rec, CAUSE_LIST.replace("22.12.2026", date))
        arc.upsert(rec)
    ev, stats = regcal.build_events(arc, horizon_days=10_000)
    assert stats["superseded_cause_lists"] == 1
    assert {e.date for e in ev} == {"2026-12-22", "2026-12-23"}          # V5's 21 Dec is gone
    ics = regcal.to_ics(ev, "test")
    assert ics.count("BEGIN:VEVENT") == 4 and "DTSTART;TZID=Asia/Kolkata:20261222T103000" in ics
    assert all(len(line.encode()) <= 75 for line in ics.split("\r\n"))


def test_annual_cycles():
    cfg = Path(__file__).parent.parent / "config/calendar_annual.yaml"
    ev = regcal.cycle_events(cfg, ["cerc", "derc", "merc"])
    derc = [e for e in ev if e.commission == "derc"]
    assert any("ARR" in e.title and e.date.endswith("-11-30") for e in derc)
    assert all("not yet verified" in e.detail for e in derc)
    assert not any(e.commission == "cerc" and "ARR" in e.title for e in ev)
    assert any(e.commission == "merc" and e.date == "2030-03-31" for e in ev)


def test_single_merged_feed(tmp_path):
    from regscraper.store import Archive
    cfg = Path(__file__).parent.parent / "config/calendar_annual.yaml"
    regcal.write_all(Archive(tmp_path / "data"), cfg, ["derc"], tmp_path / "cal")
    feed = (tmp_path / "cal/regulatory.ics").read_text()
    assert "X-WR-CALNAME:India power regulatory calendar" in feed and "DERC: ARR" in feed
