"""31-Dec (hosted slice 52990754312): MPERC 2025 showed 48 % (71/147) because petitions 48-113/2025 had no
document of their own. They are suo motu petitions on RPO non-compliance, disposed by one clubbed order whose
head reads "Clubbed Suo Moto Petitions No. 48 to 112 of 2025" (listing row "SMP 48 to 112/2025"): ranges were not
parsed and "Suo Moto" (not "Motu") was not a case label, so the record had no petition; SMP 113/2025 was counted
in its own series although MPERC numbers SMPs in the petition series (SMP 36/2024 beside P.No. 43/2024)."""
from pathlib import Path

from regscraper import extract as ex
from regscraper.completeness import completeness

HEAD = (Path(__file__).parent / "fixtures" / "mperc_smp_48_to_112_head.txt").read_text()
ROW = ("2 | SMP 48 to 112/2025 | 1) SUO MOTO PETITON by MPERC | | SMPs registered under section 142 of the "
       "Electricity Act, 2003 on account of noncompliance of Renewable Purchase Obligation (RPO)")


def test_clubbed_range_expands_to_every_petition():
    pets = ex.petitions_for(HEAD, ROW)
    nums = [int(p.split()[-1].split("/")[0]) for p in pets if p.endswith("/2025")]
    assert set(range(48, 113)) <= set(nums)
    assert pets[0].endswith(" 48/2025")
    assert ex.petitions("SMP 48 to 112/2025") [:2] == ["SMP 48/2025", "SMP 49/2025"]


def test_suo_moto_spelling_is_a_label():
    assert ex.petitions("Suo Moto Petition No. 113 of 2025") == ["SUOMOTUPETITION 113/2025"]
    assert ex.petitions("Suo-Moto Petition No. 7 of 2024") == ["SUO-MOTUPETITION 7/2024"]


def test_ranges_need_a_sane_span_and_order():
    assert ex.petitions("Petition No. 112 to 48 of 2025") == []
    assert ex.petitions("Petition No. 5 to 900 of 2025") == []
    assert ex.petitions("Petition Nos. 6 to 8 of 2019") == ["PETITION 6/2019", "PETITION 7/2019", "PETITION 8/2019"]
    assert len(ex.petitions("Petition No. 1 of 2020 " + " ".join(f"Petition No. {i} of 2021" for i in range(20)))) == 12


def test_mperc_smps_count_in_the_petition_series():
    recs = [{"status": "done", "order_date": "2025-06-01", "petitions": [f"PETITION {n}/2025"]} for n in range(1, 48)]
    recs += [{"status": "done", "order_date": "2025-12-01", "petitions": [f"PETITION {n}/2025"]} for n in range(114, 148)]
    recs.append({"status": "done", "order_date": "2025-10-10", "petitions": ex.petitions_for(HEAD, ROW)})
    recs.append({"status": "done", "order_date": "2026-04-30", "petitions": ["SMP 113/2025"]})
    y = completeness(recs, range(2025, 2026), alias={"SMP": "PETITION", "SUOMOTUPETITION": "PETITION"})[2025]
    assert (y["series"], y["expected"], y["with_document"]) == ("PETITION", 147, 147)
    plain = completeness(recs, range(2025, 2026))[2025]
    assert plain["with_document"] < 147  # without the alias SMPs are a series of their own
