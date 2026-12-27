"""SQLite store for one study workspace: checks, findings, reviewer decisions, LLM calls."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from sitesignal.schemas import Check, Finding

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS checks (id TEXT PRIMARY KEY, status TEXT, body TEXT, decided_by TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS findings (id TEXT PRIMARY KEY, error_type TEXT, level TEXT, siteid TEXT,
    usubjid TEXT, status TEXT, priority REAL, body TEXT);
CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, finding_id TEXT, decision TEXT,
    reason TEXT, query_text TEXT, reviewer TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS llm_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, called_at TEXT, step TEXT,
    prompt_version TEXT, model TEXT, effort TEXT, ref TEXT, system TEXT, input TEXT, output TEXT,
    input_tokens INTEGER, output_tokens INTEGER, seconds REAL, error TEXT);
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.executescript(SCHEMA)

    # -- meta --------------------------------------------------------------------
    def set_meta(self, **kv) -> None:
        with self.lock, self.db:
            self.db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)",
                                [(k, json.dumps(v)) for k, v in kv.items()])

    def meta(self) -> dict:
        return {r["key"]: json.loads(r["value"]) for r in self.db.execute("SELECT * FROM meta")}

    # -- checks ------------------------------------------------------------------
    def save_checks(self, checks: list[Check], replace_status: bool = False) -> None:
        """Insert checks; an existing check keeps the reviewer's status unless told otherwise."""
        with self.lock, self.db:
            for c in checks:
                row = self.db.execute("SELECT status FROM checks WHERE id=?", (c.id,)).fetchone()
                if row and not replace_status:
                    c = c.model_copy(update={"status": row["status"]})
                self.db.execute("INSERT OR REPLACE INTO checks (id, status, body) VALUES (?, ?, ?)",
                                (c.id, c.status, c.model_dump_json()))

    def checks(self) -> list[Check]:
        return [Check.model_validate_json(r["body"]) for r in self.db.execute("SELECT body FROM checks ORDER BY id")]

    def decide_check(self, check: Check, status: str, reviewer: str) -> None:
        check = check.model_copy(update={"status": status})
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO checks VALUES (?, ?, ?, ?, ?)",
                            (check.id, status, check.model_dump_json(), reviewer, _now()))

    # -- findings ----------------------------------------------------------------
    def save_finding(self, f: Finding) -> None:
        c = f.candidate
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO findings VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (c.id, c.error_type, c.level, c.siteid, c.usubjid, f.status, c.priority,
                             f.model_dump_json()))

    def findings(self) -> list[Finding]:
        rows = self.db.execute("SELECT body FROM findings ORDER BY priority DESC, id")
        return [Finding.model_validate_json(r["body"]) for r in rows]

    def finding(self, finding_id: str) -> Finding | None:
        r = self.db.execute("SELECT body FROM findings WHERE id=?", (finding_id,)).fetchone()
        return Finding.model_validate_json(r["body"]) if r else None

    def clear_findings(self) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM findings")

    # -- reviewer decisions ------------------------------------------------------
    def decide(self, finding_id: str, decision: str, reviewer: str, reason: str = "", query_text: str = "") -> None:
        """Record accept/reject. Accept queues the query for export; reject stores the reason."""
        assert decision in ("accepted", "rejected", "reopened")
        f = self.finding(finding_id)
        with self.lock, self.db:
            self.db.execute("INSERT INTO decisions (finding_id, decision, reason, query_text, reviewer, decided_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)", (finding_id, decision, reason, query_text, reviewer, _now()))
        if f:
            f.status = "open" if decision == "reopened" else decision
            if decision == "accepted" and query_text:
                f.draft_query = query_text
            self.save_finding(f)

    def decisions(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM decisions ORDER BY id")]

    def latest_decisions(self) -> dict[str, dict]:
        """Last decision per finding ID. Used to carry decisions into the next snapshot."""
        out: dict[str, dict] = {}
        for d in self.decisions():
            if d["decision"] == "reopened":
                out.pop(d["finding_id"], None)
            else:
                out[d["finding_id"]] = d
        return out

    # -- LLM call log ------------------------------------------------------------
    def log_llm_call(self, row: dict) -> None:
        cols = ["step", "prompt_version", "model", "effort", "ref", "system", "input", "output",
                "input_tokens", "output_tokens", "seconds", "error"]
        with self.lock, self.db:
            self.db.execute(f"INSERT INTO llm_calls (called_at, {', '.join(cols)}) VALUES (?{', ?' * len(cols)})",
                            [_now()] + [row.get(c, "") for c in cols])

    def llm_calls(self, ref: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM llm_calls", ()
        if ref is not None:
            q, args = q + " WHERE ref=?", (ref,)
        return [dict(r) for r in self.db.execute(q + " ORDER BY id", args)]

    def usage(self) -> dict:
        r = self.db.execute("SELECT COUNT(*) n, COALESCE(SUM(input_tokens),0) i, COALESCE(SUM(output_tokens),0) o, "
                            "COALESCE(SUM(seconds),0) s, SUM(error != '') e FROM llm_calls").fetchone()
        return {"calls": r["n"], "input_tokens": r["i"], "output_tokens": r["o"],
                "seconds": round(r["s"], 1), "failed_calls": r["e"] or 0}
