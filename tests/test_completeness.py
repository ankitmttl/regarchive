from regscraper.completeness import completeness


def r(*pets):
    return {"status": "done", "petitions": list(pets)}


def test_coverage_from_numbering():
    recs = [r("PETITION 1/2025"), r("PETITION 2/2025", "PETITION 10/2025"), r("IA 3/2025", "PETITION 4/2025")]
    c = completeness(recs, range(2025, 2026))[2025]
    assert c["series"] == "PETITION" and c["expected"] == 10 and c["with_document"] == 3  # 1, 2, 4 (IA skipped)


def test_cerc_style_and_running_numbers():
    c = completeness([r("639/TL/2026"), r("12/MP/2026")], range(2026, 2027))[2026]
    assert c["expected"] == 639 and c["with_document"] == 2
    c = completeness([r("PETITION 2700/2025"), r("PETITION 2720/2025", "PETITION 2701/2025")], range(2025, 2026))[2025]
    assert c["basis"] == "cited" and c["expected"] == 3 and c["with_document"] == 2
