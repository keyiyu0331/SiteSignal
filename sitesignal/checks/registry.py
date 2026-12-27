"""The check catalogue and the one function that runs approved checks."""
from __future__ import annotations

from sitesignal.checks import protocol, site, standard
from sitesignal.data.snapshot import Snapshot
from sitesignal.schemas import ERROR_TYPES, Candidate, Check

_STANDARD_RULES = {
    "R1": "An end date must not be before its start date (adverse events, medications).",
    "R2": "Study drug must not be dosed after the subject's disposition date.",
    "R3": "A subject discontinued due to an adverse event must have an adverse event active near the discontinuation date.",
    "R7": "A liver or kidney value above 3 times the upper limit of normal should have a related adverse event. Needs judgment.",
    "R8": "The same adverse event should not be entered twice. Needs judgment.",
    "R9": "A value must be in the unit recorded for it (pounds/kilograms, Fahrenheit/Celsius).",
    "R10": "Every date must be a real calendar date, and a form's date must match its visit date.",
    "R11": "A vital sign far from the subject's other values that fits when its digits are reordered is a likely typing slip. Needs judgment.",
    "R12": "A clinic visit that took place must have vital signs entered.",
}
_SITE_RULES = {
    "S1": "A site's adverse-event rate per subject-month should not be far below the rate at other sites.",
    "S2": "A site's blood-pressure values should not be heavily rounded or unusually uniform.",
    "S3": "A site should not enter data far later than other sites. (Simulated operational data.)",
    "S4": "A site should not draw far more queries than other sites. (Simulated operational data.)",
    "S5": "A site should not change many values long after entry. (Simulated operational data.)",
    "S6": "Visits outside the protocol window should not cluster at one site.",
}


def builtin_checks() -> list[Check]:
    """Standard and site checks. They apply to any study and need no proposal step."""
    out = [Check(id=f"STD-{t}", error_type=t, kind="standard", title=ERROR_TYPES[t], rule=r)
           for t, r in _STANDARD_RULES.items()]
    out += [Check(id=f"SITE-{t}", error_type=t, kind="site", title=ERROR_TYPES[t], rule=r)
            for t, r in _SITE_RULES.items()]
    return out


def reference_protocol_checks() -> list[Check]:
    """Hand-written protocol checks for the pilot study (protocol H2Q-MC-LZZT).

    Used for the rules-only reference run, as the answer key when measuring how
    well step 1 proposes checks, and as a stand-in when step 1 has not been run.
    """
    return [
        Check(id="REF-R4", error_type="R4", kind="protocol", source="reference",
              title="Visit out of window",
              rule="Visits 4, 5, 7, 8 and 13 within 3 days, and visits 9-12 within 4 days, of their scheduled date counted from visit 3.",
              protocol_section="3.1",
              protocol_quote="Visits 4, 5, 7, 8, and 13 should occur within 3 days of their scheduled date. Visits 9, 10, 11, and 12 should occur within 4 days of their scheduled date.",
              logic={"type": "visit_window", "anchor_visit": 3,
                     "windows": [{"visits": [4, 5, 7, 8, 13], "days": 3},
                                 {"visits": [9, 10, 11, 12], "days": 4}]}),
        Check(id="REF-R5", error_type="R5", kind="protocol", source="reference",
              title="Eligibility: age", rule="Subjects must be at least 50 years of age.",
              protocol_section="3.4.2.1 [1]",
              protocol_quote="Males and postmenopausal females at least 50 years of age.",
              logic={"type": "value_range", "table": "DM", "field": "AGE", "min": 50}),
        Check(id="REF-R6", error_type="R6", kind="protocol", source="reference",
              title="Prohibited medication",
              rule="No investigational agent or approved Alzheimer's medication within 30 days before enrollment.",
              protocol_section="3.4.2.2 [10]",
              protocol_quote="Use of any investigational agent or approved Alzheimer's therapeutic medication within 30 days prior to enrollment into the study.",
              logic={"type": "prohibited_medication", "lookback_days": 30,
                     "terms": ["donepezil", "Aricept", "rivastigmine", "Exelon", "galantamine",
                               "Razadyne", "Reminyl", "tacrine", "Cognex", "memantine", "Namenda"]}),
    ]


def run_checks(snap: Snapshot, checks: list[Check]) -> list[Candidate]:
    """Run every approved check. Returns candidates sorted by priority, highest first."""
    site.site_statistics(snap)
    out: list[Candidate] = []
    approved = [c for c in checks if c.status == "approved"]
    for c in approved:
        if c.error_type == "S6":
            continue            # needs the visit-date flags, so it runs last
        if c.kind == "standard":
            out += standard.DETECTORS[c.error_type](snap, c)
        elif c.kind == "protocol":
            out += protocol.run(snap, c)
        else:
            out += site.run(snap, c)
    seen, unique = set(), []
    for c in sorted(out, key=lambda c: (-c.priority, c.id)):
        if c.id not in seen:
            seen.add(c.id)
            unique.append(c)
    for c in approved:
        if c.error_type == "S6":
            unique += site.visit_pattern(snap, approved, [x for x in unique if x.error_type == "R4"], c)
    return sorted(unique, key=lambda c: (-c.priority, c.id))
