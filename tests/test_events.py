import datetime as dt
from pathlib import Path

from regscraper.events import CAL_ISSUE_TITLE, EventStore, Watchlist, eid, render_views, sync_issues
from regscraper.regcal import Event

WL = Path(__file__).parent.parent / "config/watchlist.yaml"
T = dt.date(2026, 12, 18)


def hearing(date, time="10:30", seen="2026-12-10", detail="SECI Adoption of tariff for 500 MW BESS"):
    return Event(date=date, time=time, title=f"CERC hearing 9/AT/2026: {detail}", commission="cerc",
                 kind="hearing", petition="9/AT/2026", detail=detail, source="https://x/AV.pdf", seen_at=seen)


class FakeGH:
    def __init__(self):
        self.issues, self.comments, self.closed, self.n = {}, [], [], 100
    def ensure_labels(self, labels): pass
    def find_issue(self, title):
        return next((k for k, v in self.issues.items() if v["title"] == title), None)
    def create(self, title, body, labels):
        self.n += 1; self.issues[self.n] = {"title": title, "body": body, "labels": labels}; return self.n
    def edit(self, number, title=None, body=None):
        if title: self.issues[number]["title"] = title
        if body is not None: self.issues[number]["body"] = body
    def comment(self, number, body): self.comments.append((number, body))
    def close(self, number, comment): self.closed.append(number)
    def pin(self, number): pass


def test_lifecycle_reschedule_and_next_occurrence(tmp_path):
    st = EventStore(tmp_path)
    assert st.merge([hearing("2026-12-22")], T)["new"] == 1
    assert st.merge([hearing("2026-12-22")], T)["unchanged"] == 1
    assert st.merge([hearing("2027-01-05", seen="2026-12-17")], T)["rescheduled"] == 1
    r = st.recs[eid(hearing("x").ident)]
    assert r["status"] == "rescheduled" and [h["date"] for h in r["history"]] == ["2026-12-22", "2027-01-05"]
    # after the hearing happened, a later date is the next hearing, not a reschedule
    later = dt.date(2027, 1, 10)
    assert st.merge([hearing("2027-02-02", seen="2027-01-06")], later)["next_occurrence"] == 1
    assert r["status"] == "scheduled"
    st.save()
    assert len(EventStore(tmp_path).recs) == 1


def test_watchlist():
    w = Watchlist(WL)
    assert w.why({"kind": "hearing", "commission": "cerc", "title": "x", "detail": "1000 MWh BESS", "petition": "1/MP/2026"})
    assert w.why({"kind": "hearing", "commission": "cerc", "title": "x", "detail": "line bays", "petition": "4/AT/2026"}) == "petition type: AT"
    assert w.why({"kind": "hearing", "commission": "cerc", "title": "x", "detail": "Tehri true-up", "petition": "511/GT/2024"}) is None
    assert w.why({"kind": "deadline", "commission": "derc", "title": "DERC comments due", "detail": "draft supply code"})
    assert w.why({"kind": "cycle", "commission": "derc", "title": "DERC: ARR", "detail": ""}) == "tariff cycle"
    assert w.why({"kind": "cycle", "commission": "sserc", "title": "SSERC: ARR", "detail": ""}) is None


def test_issue_sync_create_reschedule_close(tmp_path):
    st, gh, w = EventStore(tmp_path), FakeGH(), Watchlist(WL)
    unwatched = Event(date="2026-12-23", time="11:00", title="CERC hearing 511/GT/2024: Tehri", commission="cerc",
                      kind="hearing", petition="511/GT/2024", detail="Tehri true-up", seen_at="2026-12-10")
    st.merge([hearing("2026-12-22"), unwatched], T)
    n = sync_issues(st, w, gh, T)
    assert n["created"] == 1                                    # only the watched BESS hearing
    cal = gh.find_issue(CAL_ISSUE_TITLE)
    assert cal and "Tehri" in gh.issues[cal]["body"]            # but everything is on the calendar issue
    st.merge([hearing("2027-01-05", seen="2026-12-17")], T)
    n = sync_issues(st, w, gh, T)
    assert n["updated"] == 1 and "→" in gh.comments[-1][1] and "05 Jan" in [v for k, v in gh.issues.items() if k != cal][0]["title"]
    assert sync_issues(st, w, gh, T)["updated"] == 0            # no repeat comments
    n = sync_issues(st, w, gh, dt.date(2027, 1, 9))
    assert n["closed"] == 1
    render_views(st, tmp_path / "cal", w)
    assert (tmp_path / "cal/UPCOMING.md").exists()
