"""Data contracts shared by the checks, the LLM steps, the store and the app."""
from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import BaseModel, Field

ERROR_TYPES = {
    "R1": "Date logic", "R2": "Dosing after discontinuation",
    "R3": "Discontinuation without matching event", "R4": "Visit out of window",
    "R5": "Eligibility: age", "R6": "Prohibited medication",
    "R7": "Lab abnormality without adverse event", "R8": "Duplicate record",
    "R9": "Unit mix-up", "R10": "Malformed or swapped date", "R11": "Transposed digits",
    "R12": "Missing visit page", "S1": "Site: under-reported adverse events",
    "S2": "Site: implausible vital signs", "S3": "Site: late data entry",
    "S4": "Site: query burden", "S5": "Site: late edits",
}


class Check(BaseModel):
    """A rule that code runs over the data. Only approved checks run."""

    id: str
    error_type: str
    kind: Literal["standard", "protocol", "site"]
    title: str
    rule: str                      # plain-language statement shown to the reviewer
    protocol_quote: str = ""       # exact text the rule comes from (protocol checks)
    protocol_section: str = ""
    logic: dict = Field(default_factory=dict)  # structured parameters the code executes
    open_questions: list[str] = Field(default_factory=list)
    source: Literal["builtin", "reference", "llm"] = "builtin"
    status: Literal["proposed", "approved", "rejected"] = "approved"
    quote_verified: bool | None = None  # protocol_quote found verbatim in the protocol


class Candidate(BaseModel):
    """Something a check raised. Produced by code only."""

    id: str
    check_id: str
    error_type: str
    level: Literal["record", "site"]
    usubjid: str | None = None
    siteid: str
    recids: list[str]                                   # records the finding is about
    context_recids: list[str] = Field(default_factory=list)  # extra records for judgment
    summary: str                                        # rule-written explanation (fallback)
    facts: dict = Field(default_factory=dict)           # numbers computed by code
    priority: float = 1.0


class Citation(BaseModel):
    recid: str
    field: str
    value: str


class Judgment(BaseModel):
    """Step 3 output."""

    classification: Literal["issue", "not_issue", "uncertain"]
    explanation: str
    citations: list[Citation]
    draft_query: str


class CriticVerdict(BaseModel):
    """Step 4 output."""

    verdict: Literal["keep", "downgrade", "drop"]
    reason: str
    citations: list[Citation]


class FlagAnswer(BaseModel):
    flag: str
    answer: Literal["ask", "record", "dismiss"]


class GroupJudgment(BaseModel):
    """Step 3 output for a group."""

    answers: list[FlagAnswer]
    explanation: str
    citations: list[Citation]
    draft_query: str


class FlagVerdict(BaseModel):
    flag: str
    verdict: Literal["keep", "downgrade", "drop"]
    reason: str
    citations: list[Citation]


class GroupCritique(BaseModel):
    """Step 4 output for a group."""

    verdicts: list[FlagVerdict]


class QueryDraft(BaseModel):
    """A query rewritten after flags left the group."""

    draft_query: str
    citations: list[Citation]


class Finding(BaseModel):
    """A candidate after the LLM steps; what the reviewer sees."""

    candidate: Candidate
    classification: Literal["issue", "not_issue", "uncertain"] = "issue"
    explanation: str = ""
    citations: list[Citation] = Field(default_factory=list)
    draft_query: str = ""
    explained_by: Literal["llm", "rule"] = "rule"   # "rule" = fallback or LLM not run
    manual_review: bool = False                      # citation check failed twice
    citation_errors: list[str] = Field(default_factory=list)
    critic_verdict: Literal["keep", "downgrade", "drop", "not_run", "rejected"] = "not_run"
    critic_reason: str = ""
    critic_citations: list[Citation] = Field(default_factory=list)
    status: Literal["open", "not_issue", "dropped_by_critic", "accepted", "recorded", "rejected",
                    "suppressed"] = "open"


class Group(BaseModel):
    """Flags reviewed together. What the flags share lives here: explanation, citations, query."""

    id: str
    kind: Literal["small_deviations", "patient", "odd_one_out", "separated", "site"]
    error_type: str
    usubjid: str | None = None                  # None for small deviations and site groups
    siteid: str = ""
    flag_ids: list[str]                         # highest priority first
    priority: float
    explanation: str = ""
    citations: list[Citation] = Field(default_factory=list)
    draft_query: str = ""
    query_covers: list[str] = Field(default_factory=list)  # flags the draft query is about
    explained_by: Literal["llm", "rule"] = "rule"
    manual_review: bool = False
    citation_errors: list[str] = Field(default_factory=list)
    not_reviewed: bool = False                  # left out by the overall limit


def candidate_id(error_type: str, recids: list[str]) -> str:
    """Stable ID: the same issue on the same records gets the same ID in every snapshot."""
    key = error_type + "|" + "|".join(sorted(recids))
    return f"{error_type}-{hashlib.sha1(key.encode()).hexdigest()[:10]}"
