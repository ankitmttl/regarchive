"""31-Dec (slice 52946297199): a year's highest case number ignores a short tail of strays above a wide gap.

OERC's 2025 cases run 1-139 (case page 118/2025 was filed 28-Nov-25), but single citations of 182, 189, 240 and
261 (misread numbers in 2026 orders) made completeness expect 261 cases and sent the case-page rota to 155-182,
pages with no case. Numbers from the archive's done OERC/KSERC/APTEL records of 31-Dec."""
import datetime as dt

from regscraper.completeness import year_high
from regscraper.store import Archive, doc_id

OERC_2025 = [1, 2, 4, 5, 9, 12, 15, 20, 23, 27, 30, 33, 41, 44, 49, 55, 60, 64, 70, 76, 80, 88, 94, 99, 104, 110,
             118, 121, 122, 123, 124, 125, 126, 127, 128, 129, 130, 131, 132, 133, 134, 135, 136, 137, 138, 139,
             182, 189, 240, 261]
APTEL_2024 = [3, 9, 20, 59, 63, 85, 109, 110, 137, 141, 142, 143, 242, 277, 306, 333, 481, 482, 521]


def test_stray_tail_above_a_wide_gap_is_dropped():
    assert year_high(OERC_2025) == 139
    assert year_high(list(range(1, 54)) + [81]) == 53  # KSERC OP 2024: 1-53 cited densely, one 81


def test_sparse_citations_keep_their_highest():
    assert year_high(APTEL_2024) == 521      # appeals are cited sparsely: no gap is "wide" there
    assert year_high([3, 7, 12]) == 12
    assert year_high(list(range(1, 60)) + [75, 76]) == 76  # a gap of 15 is within the rest's reach
    assert year_high(list(range(1, 40)) + [9000]) == 36    # a huge stray (diary number): 90th percentile, as before
    assert year_high([]) == 0


def test_case_rota_starts_at_the_real_highest(tmp_path):
    from regscraper.config import Commission
    from regscraper.pipeline import case_seeds
    tpl = "https://www.orierc.org/Info_With_CaseNo.aspx?caseno={n}/{year}"
    c = Commission(code="oerc", name="O", hosts=frozenset({"www.orierc.org"}), seeds=[], since_year=2025,
                   case_pages=tpl, case_per_slice=3)
    arc = Archive(tmp_path)
    for n in OERC_2025:
        u = f"https://x/{n}-2025.pdf"
        arc.upsert({"id": doc_id(u), "url": u, "commission": "oerc", "status": "done", "petitions": [f"CASE {n}/2025"]})
    st = {"cases": {f"{n}/2026": {"seen": "2026-12-30", "order": True} for n in range(1, 140)}}
    s = case_seeds(c, arc, st, dt.date(2026, 12, 31))
    assert [x.url for x in s] == [tpl.format(n=n, year=2025) for n in (139, 138, 137)]
