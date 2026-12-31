"""31-Dec (slice 52965158502): a sparse cluster of strays above a narrower gap no longer sets a year's highest.

After the case-page rota filled OERC 2025 up to 139, completeness expected 189: 169, 182 and 189 (single misread
citations in June/Sept-2025 orders, e.g. C-99-2025.PDF citing "169/2025") sat 30 above the dense run 1-139, a gap
not "wide" by the 31-Dec rule. Numbers from the archive's done OERC/HPERC/CERC records of 31-Dec 13:16 UTC."""
from regscraper.completeness import year_high

OERC_2025 = [4, 5, 10, 24, 27, 33, 35, 37, 43, 51, 53, 57, 70, 77, 78, 80, 81, 82, 83, 84, 86, 88, 89, 91, 92, 93,
             94, 95, 96, 97, 98, 99, 100, 101, 102, 104, 106, 108, 109, 110, 114, 115, 118, 119, 120, 121, 122, 123,
             124, 125, 126, 127, 128, 129, 130, 131, 132, 133, 134, 135, 136, 137, 138, 139,
             169, 182, 189, 240, 261, 267]


def test_sparse_stray_cluster_above_a_dense_run_is_dropped():
    assert year_high(OERC_2025) == 139
    assert year_high(list(range(1, 252)) + [285]) == 251            # HPERC 2025: 1-251 dense, one 285
    assert year_high(list(range(1, 517)) + [554, 788, 1214]) == 516  # CERC 2019


def test_dense_or_sparse_series_keep_their_highest():
    assert year_high(list(range(1, 60)) + [75, 76]) == 76            # two close numbers just above: real
    assert year_high(list(range(1, 100)) + list(range(125, 140))) == 139  # a dense block after a gap is real
    aptel = [3, 9, 20, 59, 63, 85, 109, 110, 137, 141, 142, 143, 242, 277, 306, 333, 481, 482, 521]
    assert year_high(aptel) == 521
