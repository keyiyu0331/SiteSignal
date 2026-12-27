"""Forming groups: code only, and no flag is ever left out."""
import itertools

from sitesignal.grouping import build_groups
from sitesignal.schemas import Candidate, candidate_id

_n = itertools.count()


def flag(etype, unit, facts=None, priority=1.0, level="record"):
    recid = f"X:{unit}:{next(_n)}"
    return Candidate(id=candidate_id(etype, [recid]), check_id=etype, error_type=etype, level=level,
                     usubjid=unit if level == "record" else None, siteid="701" if level == "record" else unit,
                     recids=[recid], summary=f"{etype} on {recid}.", facts=facts or {}, priority=priority)


def r4(u, outside, dev):
    return flag("R4", u, {"days_outside_window": outside, "days_from_planned": dev}, 1 + outside / 20)


def shape(groups):
    return sorted((g.kind, len(g.flag_ids)) for g in groups)


def test_patient_with_only_small_deviations_goes_to_the_study_wide_group():
    g = build_groups([r4("A", 2, 5), r4("B", 1, 4)], set(), set())
    assert shape(g) == [("small_deviations", 2)]
    assert g[0].usubjid is None and g[0].draft_query == ""


def test_mixed_patient_keeps_small_deviations_in_the_patient_group():
    small, big = r4("A", 2, 5), r4("A", 4, 7)
    [g] = build_groups([small, big], set(), set())
    assert (g.kind, g.flag_ids, g.priority) == ("patient", [big.id, small.id], big.priority)
    assert g.query_covers == g.flag_ids and small.summary in g.draft_query and "A" in g.draft_query


def test_decided_large_deviation_still_keeps_the_small_one_out_of_bulk():
    small, big = r4("A", 2, 5), r4("A", 4, 7)
    g = build_groups([small, big], {big.id}, set())
    assert [(x.kind, x.flag_ids) for x in g] == [("patient", [small.id])]


def test_odd_one_out_stands_alone():
    # 01-705-1393: 7, 6, 8, 6, 6 days, then 27
    g = build_groups([r4("A", d - 4, d) for d in (7, 6, 8, 6, 6, 27)], set(), set())
    assert shape(g) == [("odd_one_out", 1), ("patient", 5)]


def test_exactly_ten_days_apart_or_only_two_flags_is_not_odd():
    assert len(build_groups([r4("A", 3, 7), r4("A", 3, 7), r4("A", 13, 17)], set(), set())) == 1
    assert len(build_groups([r4("A", 3, 7), r4("A", 30, 34)], set(), set())) == 1


def test_other_types_group_per_patient_and_type_and_site_flags_stand_alone():
    g = build_groups([flag("R7", "A"), flag("R7", "A"), flag("R6", "A"), flag("R7", "B"),
                      flag("S1", "701", level="site"), flag("S2", "701", level="site")], set(), set())
    assert shape(g) == [("patient", 1), ("patient", 1), ("patient", 2), ("site", 1), ("site", 1)]


def test_separated_flag_leaves_bulk_and_same_input_gives_same_ids():
    fs = [r4("A", 2, 5), r4("A", 1, 4), r4("B", 1, 4), flag("R7", "A")]
    g = build_groups(fs, set(), {fs[0].id})
    assert shape(g) == [("patient", 1), ("separated", 1), ("small_deviations", 2)]
    assert g == build_groups(fs[::-1], set(), {fs[0].id})


def test_every_undecided_flag_is_in_exactly_one_group():
    fs = [r4(u, o, o + 4) for u in "ABC" for o in (1, 2, 5, 30)] + [r4("D", 1, 4), flag("R7", "A"),
                                                                    flag("S1", "701", level="site")]
    decided = {fs[0].id, fs[-1].id}
    ids = [i for g in build_groups(fs, decided, {fs[5].id}) for i in g.flag_ids]
    assert sorted(ids) == sorted(f.id for f in fs if f.id not in decided)
