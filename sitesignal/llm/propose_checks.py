"""Step 1: the LLM reads the protocol and proposes study-specific checks.

The output is structured logic from a fixed vocabulary, never code. Each proposal is
stored with status "proposed"; nothing runs until a person approves it. Code verifies
that the quoted protocol text really appears in the protocol.
"""
from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel

from sitesignal.checks.protocol import validate_logic
from sitesignal.data.protocol_text import quote_in_protocol
from sitesignal.llm.client import LLM
from sitesignal.schemas import Check

PROMPT = "propose_checks_v2"

DATA_DICTIONARY = {
    "DM": "one row per subject: AGE (years), SEX, RACE, DMDTC (screening date), RFSTDTC (enrollment / first dose date)",
    "SV": "one row per subject visit: VISITNUM, VISIT, VISITDY (planned study day), SVSTDTC (visit date)",
    "CM": "medications: CMTRT (name as written by the site), CMDECOD (coded name, often blank), CMSTDTC, CMENDTC",
    "AE": "adverse events: AETERM, AEDECOD, AESEV, AESER, AESTDTC, AEENDTC",
    "EX": "study drug exposure periods: EXSTDTC, EXENDTC (dose is blinded)",
    "LB": "central lab results: LBTESTCD (ALT, AST, BILI, ALP, GGT, CREAT, BUN, GLUC, K, SODIUM, HGB, WBC, PLAT), LBORRES, LBORNRLO, LBORNRHI, VISITNUM, LBDTC",
    "VS": "vital signs: VSTESTCD (SYSBP, DIABP, PULSE, TEMP, WEIGHT, HEIGHT), VSORRES, VSORRESU, VISITNUM, VSDTC",
    "DS": "disposition: DSDECOD (COMPLETED, ADVERSE EVENT, ...), DSSTDTC",
    "MH": "medical history: MHDECOD (coded term), MHCAT, MHSTDTC",
    "visit numbering": "VISITNUM 1 and 2 are screening, 3 is baseline (week 0), 4 = week 2, 5 = week 4, 7 = week 6, 8 = week 8, 9 = week 12, 10 = week 16, 11 = week 20, 12 = week 24, 13 = week 26",
}


class Window(BaseModel):
    visits: list[int]
    days: int


class ProposedCheck(BaseModel):
    title: str
    rule: str
    protocol_section: str
    protocol_quote: str
    logic_type: Literal["value_range", "visit_window", "prohibited_medication", "not_executable"]
    table: str | None
    field: str | None
    min: float | None
    max: float | None
    anchor_visit: int | None
    windows: list[Window] | None
    terms: list[str] | None
    lookback_days: int | None
    open_questions: list[str]


class Proposal(BaseModel):
    checks: list[ProposedCheck]


def _error_type(p: ProposedCheck, n: int) -> str:
    """Map a proposal to the evaluation's error types where one applies."""
    if p.logic_type == "visit_window":
        return "R4"
    if p.logic_type == "prohibited_medication":
        return "R6"
    if p.logic_type == "value_range" and (p.table, p.field) == ("DM", "AGE"):
        return "R5"
    return f"P{n}"


def to_check(p: ProposedCheck, n: int, protocol: str, tables: dict | None = None) -> Check:
    logic = {"type": p.logic_type}
    if p.logic_type == "value_range":
        logic.update(table=p.table, field=p.field, min=p.min, max=p.max)
    elif p.logic_type == "visit_window":
        logic.update(anchor_visit=p.anchor_visit or 3, windows=[w.model_dump() for w in p.windows or []])
    elif p.logic_type == "prohibited_medication":
        logic.update(terms=p.terms or [], lookback_days=p.lookback_days or 30)
    questions = list(p.open_questions)
    problems = [] if p.logic_type == "not_executable" else validate_logic(logic, tables)
    if p.logic_type == "not_executable":
        questions.insert(0, "No executable logic type fits this rule; it cannot run as proposed.")
    questions += [f"Logic problem: {x}" for x in problems]
    verified = quote_in_protocol(p.protocol_quote, protocol)
    if not verified:
        questions.insert(0, "The quoted text was NOT found verbatim in the protocol. Check the source before approving.")
    return Check(id=f"LLM-{n:02d}", error_type=_error_type(p, n), kind="protocol", title=p.title,
                 rule=p.rule, protocol_quote=p.protocol_quote, protocol_section=p.protocol_section,
                 logic=logic, open_questions=questions, source="llm", status="proposed",
                 quote_verified=verified)


def propose_checks(llm: LLM, protocol: str, tables: dict | None = None) -> list[Check]:
    user = json.dumps({"data_tables": DATA_DICTIONARY}, indent=1) + "\n\n<protocol>\n" + protocol + "\n</protocol>"
    proposal = llm.call("propose_checks", PROMPT, user, Proposal, ref="protocol")
    return [to_check(p, i + 1, protocol, tables) for i, p in enumerate(proposal.checks)]


def can_approve(check: Check, tables: dict | None = None) -> bool:
    return check.logic.get("type") != "not_executable" and not validate_logic(check.logic, tables)
