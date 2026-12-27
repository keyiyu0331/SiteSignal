"""Each detector: silent on the clean study, raises on the error, silent on a near miss."""
import pandas as pd

from sitesignal.checks import protocol, standard
from sitesignal.checks.registry import builtin_checks, reference_protocol_checks, run_checks
from tests.conftest import SUBJECTS, add_row, set_value

U = SUBJECTS[0]
CHECKS = {c.error_type: c for c in builtin_checks() + reference_protocol_checks()}


def types(snap):
    return sorted(c.error_type for c in run_checks(snap, list(CHECKS.values())))


def one(snap, etype):
    found = [c for c in run_checks(snap, list(CHECKS.values())) if c.error_type == etype]
    assert len(found) == 1, found
    return found[0]


def test_clean_study_raises_nothing(snap):
    assert types(snap) == []


def test_r1_end_before_start(snap):
    set_value(snap, "AE", snap["AE"]["AESEQ"] == "1", "AEENDTC", "2013-01-30")
    c = one(snap, "R1")
    assert c.recids == ["AE:01-701-0001:1"] and c.facts["days_end_before_start"] == 2


def test_r1_ignores_partial_and_blank_dates(snap):
    add_row(snap, "CM", USUBJID=U, SITEID="701", CMTRT="X", CMSTDTC="2012", CMENDTC="2011-05")
    assert "R1" not in types(snap)


def test_r2_dosing_after_disposition(snap):
    set_value(snap, "EX", snap["EX"]["USUBJID"] == U, "EXENDTC", "2013-04-10")
    c = one(snap, "R2")
    assert c.facts["days_after_disposition"] == 7 and "DS:01-701-0001:1" in c.recids


def test_r3_discontinued_for_event_without_event(snap):
    set_value(snap, "DS", snap["DS"]["USUBJID"] == U, "DSDECOD", "ADVERSE EVENT")
    assert one(snap, "R3").recids == ["DS:01-701-0001:1"]  # headache ended 2 months earlier


def test_r3_silent_when_event_is_ongoing(snap):
    set_value(snap, "DS", snap["DS"]["USUBJID"] == U, "DSDECOD", "ADVERSE EVENT")
    set_value(snap, "AE", snap["AE"]["AESEQ"] == "1", "AEENDTC", "")
    assert "R3" not in types(snap)


def test_r4_visit_out_of_window(snap):
    m = (snap["SV"]["USUBJID"] == U) & (snap["SV"]["VISITNUM"] == "5")
    set_value(snap, "SV", m, "SVSTDTC", "2013-02-13")   # planned 2013-02-06, window 3
    c = one(snap, "R4")
    assert c.facts["days_from_planned"] == 7 and c.facts["days_outside_window"] == 4


def test_r4_silent_inside_window(snap):
    m = (snap["SV"]["USUBJID"] == U) & (snap["SV"]["VISITNUM"] == "9")
    set_value(snap, "SV", m, "SVSTDTC", "2013-04-07")   # planned 2013-04-03, window 4
    assert "R4" not in types(snap)


def test_r5_age_below_minimum(snap):
    set_value(snap, "DM", snap["DM"]["USUBJID"] == U, "AGE", "44")
    assert one(snap, "R5").recids == ["DM:01-701-0001"]


def test_r6_prohibited_medication_variants(snap):
    for i, name in enumerate(["DONEPEZIL HYDROCHLORIDE", "ARICEPT 10MG", "DONEPIZIL"]):
        add_row(snap, "CM", USUBJID=SUBJECTS[i], SITEID=SUBJECTS[i].split("-")[1], CMTRT=name,
                CMSTDTC="2012-06-01", CMENDTC="")
    assert types(snap) == ["R6", "R6", "R6"]


def test_r6_silent_when_stopped_before_lookback_or_unrelated(snap):
    add_row(snap, "CM", USUBJID=U, SITEID="701", CMTRT="ARICEPT", CMSTDTC="2011-01-01",
            CMENDTC="2012-11-30")                       # stopped 41 days before enrollment
    add_row(snap, "CM", USUBJID=U, SITEID="701", CMTRT="VITAMIN E", CMSTDTC="2011", CMENDTC="")
    assert "R6" not in types(snap)


def test_r7_lab_above_three_times_limit(snap):
    m = (snap["LB"]["USUBJID"] == U) & (snap["LB"]["VISITNUM"] == "7")
    set_value(snap, "LB", m, "LBORRES", "130")
    c = one(snap, "R7")
    assert c.facts["times_upper_limit"] == 3.8 and "AE:01-701-0001:1" in c.context_recids


def test_r7_silent_at_twice_limit(snap):
    m = (snap["LB"]["USUBJID"] == U) & (snap["LB"]["VISITNUM"] == "7")
    set_value(snap, "LB", m, "LBORRES", "68")
    assert "R7" not in types(snap)


def test_r8_duplicate_event(snap):
    add_row(snap, "AE", USUBJID=U, SITEID="701", AETERM="HEAD ACHE", AEDECOD="", AESTDTC="2013-02-02")
    assert len(one(snap, "R8").recids) == 2


def test_r8_silent_for_different_coded_terms_and_distant_dates(snap):
    add_row(snap, "AE", USUBJID=U, SITEID="701", AETERM="HEADACHE", AEDECOD="MIGRAINE", AESTDTC="2013-02-01")
    add_row(snap, "AE", USUBJID=U, SITEID="701", AETERM="HEADACHE", AEDECOD="HEADACHE", AESTDTC="2013-03-15")
    assert "R8" not in types(snap)


def test_r9_kilograms_in_pound_field_and_celsius_in_fahrenheit_field(snap):
    vs = snap["VS"]
    set_value(snap, "VS", (vs["USUBJID"] == U) & (vs["VISITNUM"] == "5") & (vs["VSTESTCD"] == "WEIGHT"),
              "VSORRES", "68.5")
    set_value(snap, "VS", (vs["USUBJID"] == U) & (vs["VISITNUM"] == "7") & (vs["VSTESTCD"] == "TEMP"),
              "VSORRES", "36.8")
    assert types(snap) == ["R9", "R9"]


def test_r9_silent_for_real_weight_loss(snap):
    vs = snap["VS"]
    set_value(snap, "VS", (vs["USUBJID"] == U) & (vs["VISITNUM"] == "9") & (vs["VSTESTCD"] == "WEIGHT"),
              "VSORRES", "131")
    assert "R9" not in types(snap)


def test_r10_impossible_date(snap):
    set_value(snap, "AE", snap["AE"]["AESEQ"] == "1", "AESTDTC", "2013-17-01")
    found = [c for c in run_checks(snap, [CHECKS["R10"]])]
    assert len(found) == 1 and found[0].facts["valid_if_day_month_swapped"] == "2013-01-17"


def test_r10_form_date_disagrees_with_visit(snap):
    vs = snap["VS"]
    set_value(snap, "VS", (vs["USUBJID"] == U) & (vs["VISITNUM"] == "5"), "VSDTC", "2013-06-02")
    c = one(snap, "R10")                                 # visit is dated 2013-02-06
    assert c.facts["match_if_day_month_swapped"] is True and c.recids[0] == "SV:01-701-0001:5"


def test_r10_accepts_partial_dates(snap):
    assert "R10" not in types(snap)                      # CMSTDTC "2010", MHSTDTC "2005"


def test_r11_transposed_digits(snap):
    vs = snap["VS"]
    set_value(snap, "VS", (vs["USUBJID"] == U) & (vs["VISITNUM"] == "5") & (vs["VSTESTCD"] == "SYSBP"),
              "VSORRES", "215")                          # others 121-129
    c = one(snap, "R11")
    assert c.facts["value_if_digits_reordered"] in (125, 152) and len(c.context_recids) == 6


def test_r11_silent_for_outlier_that_no_reordering_explains(snap):
    vs = snap["VS"]
    set_value(snap, "VS", (vs["USUBJID"] == U) & (vs["VISITNUM"] == "5") & (vs["VSTESTCD"] == "SYSBP"),
              "VSORRES", "188")
    assert "R11" not in types(snap)


def test_r12_missing_visit_page(snap):
    vs = snap["VS"]
    snap.tables["VS"] = vs[~((vs["USUBJID"] == U) & (vs["VISITNUM"] == "8"))].reset_index(drop=True)
    snap.invalidate()
    assert one(snap, "R12").recids == ["SV:01-701-0001:8"]


def test_only_approved_checks_run(snap):
    set_value(snap, "DM", snap["DM"]["USUBJID"] == U, "AGE", "44")
    check = CHECKS["R5"].model_copy(update={"status": "proposed"})
    assert run_checks(snap, [check]) == []


def test_invalid_logic_is_refused():
    assert protocol.validate_logic({"type": "python", "code": "..."})
    assert protocol.validate_logic({"type": "value_range", "table": "DM", "field": "AGE"})
    assert protocol.validate_logic(CHECKS["R4"].logic) == []


def test_value_range_on_a_column_that_does_not_exist_is_refused_and_does_not_run(snap):
    # First live run: step 1 proposed VS.PULSE, but pulse is a VSTESTCD value, not a column.
    logic = {"type": "value_range", "table": "VS", "field": "PULSE", "min": 50, "max": 100}
    assert protocol.validate_logic(logic, snap.tables) == ["VS has no column 'PULSE'"]
    assert protocol.validate_logic({**logic, "table": "XX"}, snap.tables) == ["table 'XX' is not in the data"]
    assert protocol.validate_logic(CHECKS["R5"].logic, snap.tables) == []
    check = CHECKS["R5"].model_copy(update={"logic": logic})
    assert run_checks(snap, [check]) == []


def test_candidate_id_is_stable_across_runs(snap):
    set_value(snap, "DM", snap["DM"]["USUBJID"] == U, "AGE", "44")
    assert one(snap, "R5").id == one(snap, "R5").id


# ---------------------------------------------------------------- S6: site visit pattern
def _visit_pattern(snap, patients_per_site, late_at_701):
    """Two sites with 9 clinic visits per patient; `late_at_701` patients of site 701 are always 10 days late."""
    base, rows = pd.Timestamp("2013-01-10"), []
    for site in ("701", "702"):
        for n in range(patients_per_site):
            u = f"01-{site}-1{n:03d}"
            late = 10 if site == "701" and n < late_at_701 else 0
            for vn, day in [(3, 1), (4, 14), (5, 28), (7, 42), (8, 56), (9, 84), (10, 112), (11, 140), (12, 168), (13, 182)]:
                date = base + pd.Timedelta(days=day - 1 + (late if vn > 3 else 0))
                rows.append(dict(USUBJID=u, SITEID=site, VISITNUM=str(vn), VISIT=f"V{vn}", VISITDY=str(day),
                                 SVSTDTC=f"{date:%Y-%m-%d}", SVENDTC=f"{date:%Y-%m-%d}", RECID=f"SV:{u}:{vn}"))
    snap.tables["SV"] = pd.DataFrame(rows).astype(str)
    snap.invalidate()
    checks = [c for c in builtin_checks() + reference_protocol_checks() if c.error_type in ("R4", "S6")]
    return [c for c in run_checks(snap, checks) if c.error_type == "S6"]


def test_site_visit_pattern_thresholds(snap):
    [c] = _visit_pattern(snap, 10, 5)
    assert (c.siteid, c.level, c.recids) == ("701", "site", ["SITE:701"])
    rec = snap.record("SITE:701")
    assert (rec["VISITS_CHECKED"], rec["VISITS_OUT_OF_WINDOW"], rec["SUBJECTS_OUT_OF_WINDOW"]) == ("90", "45", "5")
    assert rec["VISITS_OUT_OF_WINDOW_SHARE"] == "0.50" and "5 subjects" in c.summary


def test_site_visit_pattern_needs_five_patients(snap):
    assert _visit_pattern(snap, 10, 4) == []


def test_site_visit_pattern_without_visit_flags_or_checks(snap):
    assert _visit_pattern(snap, 10, 0) == []
    s6 = [c for c in builtin_checks() if c.error_type == "S6"]
    assert len(s6) == 1 and run_checks(snap, s6) == []


def _med_check(*terms):
    return CHECKS["R6"].model_copy(update={"logic": {"type": "prohibited_medication", "lookback_days": 14,
                                                     "terms": list(terms)}})


def _meds(snap, *rows):
    for name, route in rows:
        add_row(snap, "CM", USUBJID=U, SITEID="701", CMTRT=name, CMROUTE=route, CMSTDTC="2012-06-01", CMENDTC="")
    return snap


def test_r6_silent_for_names_that_only_look_alike(snap):
    _meds(snap, ("VITAMIN E", "ORAL"), ("CALCIUM", "ORAL"), ("ADVIL", "ORAL"), ("NORVASC", "ORAL"),
          ("DONEPIZIL", "ORAL"), ("MEMANTIN HCL", "ORAL"))
    check = _med_check("Ritalin", "Valium", "Elavil", "nimodipine", "donepezil", "memantine")
    found = protocol.prohibited_medication(snap, check)
    assert sorted(c.facts["closest_prohibited_term"] for c in found) == ["DONEPEZIL", "MEMANTINE"]


def test_r6_skips_medication_applied_to_the_skin(snap):
    _meds(snap, ("CORTISONE", "TOPICAL"), ("CORTISONE", "ORAL"), ("CORTISONE", "TRANSDERMAL"), ("CORTISONE", ""))
    found = protocol.prohibited_medication(snap, _med_check("cortisone"))
    assert len(found) == 3


def test_r6_says_the_rule_also_holds_during_the_study(snap):
    add_row(snap, "CM", USUBJID=U, SITEID="701", CMTRT="ARICEPT", CMSTDTC="2013-02-01", CMENDTC="")
    add_row(snap, "CM", USUBJID=SUBJECTS[1], SITEID="701", CMTRT="ARICEPT", CMSTDTC="2012-06-01", CMENDTC="")
    late, early = sorted(protocol.prohibited_medication(snap, CHECKS["R6"]), key=lambda c: c.usubjid)
    assert "before enrollment and during the study" in late.summary
    assert (late.facts["started_on_or_after_enrollment"], early.facts["started_on_or_after_enrollment"]) == (True, False)
