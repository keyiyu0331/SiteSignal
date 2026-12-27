"""SQLite store for one study workspace: checks, findings, reviewer decisions, LLM calls."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from sitesignal.schemas import Check, Finding, Group

VERSION = 2   # 2: flags are reviewed in groups

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS checks (id TEXT PRIMARY KEY, status TEXT, body TEXT, decided_by TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS findings (id TEXT PRIMARY KEY, error_type TEXT, level TEXT, siteid TEXT,
    usubjid TEXT, status TEXT, priority REAL, body TEXT);
CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, finding_id TEXT, decision TEXT,
    reason TEXT, query_text TEXT, reviewer TEXT, decided_at TEXT, query_id TEXT DEFAULT '',
    method TEXT DEFAULT 'individual', carried INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS groups (id TEXT PRIMARY KEY, priority REAL, body TEXT);
CREATE TABLE IF NOT EXISTS results (key TEXT PRIMARY KEY, body TEXT, saved_at TEXT);
CREATE TABLE IF NOT EXISTS separated (flag_id TEXT PRIMARY KEY, reviewer TEXT, separated_at TEXT);
CREATE TABLE IF NOT EXISTS llm_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, called_at TEXT, step TEXT,
    prompt_version TEXT, model TEXT, effort TEXT, ref TEXT, system TEXT, input TEXT, output TEXT,
    input_tokens INTEGER, output_tokens INTEGER, seconds REAL, error TEXT);
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class OldRunError(RuntimeError):
    """The database was made before flags were reviewed in groups. It is left as it is."""


def is_old_run(path: Path | str) -> bool:
    """True for a database made before flags were reviewed in groups. Changes nothing."""
    if not Path(path).exists():
        return False
    db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        return (db.execute("PRAGMA user_version").fetchone()[0] < VERSION
                and db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone() is not None)
    finally:
        db.close()


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if is_old_run(path):
            raise OldRunError(f"{self.path} was made by an earlier version of SiteSignal. "
                              "It is kept unchanged; run the checks again to get results in groups.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.executescript(SCHEMA)
            self.db.execute(f"PRAGMA user_version = {VERSION}")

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
        """Remove flags and groups before a new run. Decisions, separations and saved results stay."""
        with self.lock, self.db:
            self.db.execute("DELETE FROM findings")
            self.db.execute("DELETE FROM groups")

    # -- groups ------------------------------------------------------------------
    def save_group(self, g: Group) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO groups VALUES (?, ?, ?)", (g.id, g.priority, g.model_dump_json()))

    def groups(self) -> list[Group]:
        rows = self.db.execute("SELECT body FROM groups ORDER BY priority DESC, id")
        return [Group.model_validate_json(r["body"]) for r in rows]

    def group(self, group_id: str) -> Group | None:
        r = self.db.execute("SELECT body FROM groups WHERE id=?", (group_id,)).fetchone()
        return Group.model_validate_json(r["body"]) if r else None

    def delete_group(self, group_id: str) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM groups WHERE id=?", (group_id,))

    # -- saved LLM results, so an unchanged group is not paid for twice ------------
    def save_result(self, key: str, body: dict) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO results VALUES (?, ?, ?)", (key, json.dumps(body), _now()))

    def result(self, key: str) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT body FROM results WHERE key=?", (key,)).fetchone()
        return json.loads(r["body"]) if r else None

    def result_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM results").fetchone()[0]

    # -- flags the reviewer pulled out of a bulk line --------------------------------
    def separate(self, flag_ids: list[str], reviewer: str) -> None:
        with self.lock, self.db:
            self.db.executemany("INSERT OR IGNORE INTO separated VALUES (?, ?, ?)",
                                [(i, reviewer, _now()) for i in flag_ids])

    def separated(self) -> set[str]:
        return {r["flag_id"] for r in self.db.execute("SELECT flag_id FROM separated")}

    # -- reviewer decisions ------------------------------------------------------
    def decide(self, finding_id: str, decision: str, reviewer: str, reason: str = "", query_text: str = "",
               query_id: str = "", method: str = "individual") -> None:
        """Record one flag's decision: accepted (query queued), recorded (deviation log),
        rejected (closed with a reason) or reopened."""
        if decision not in ("accepted", "recorded", "rejected", "reopened"):
            raise ValueError(f"unknown decision {decision}")
        f = self.finding(finding_id)
        if decision == "recorded" and (f is None or f.candidate.error_type != "R4"):
            raise ValueError("Only visit-date flags can be recorded as a deviation.")
        with self.lock, self.db:
            self.db.execute("INSERT INTO decisions (finding_id, decision, reason, query_text, reviewer, decided_at, "
                            "query_id, method) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (finding_id, decision, reason, query_text, reviewer, _now(), query_id, method))
        if f:
            f.status = "open" if decision == "reopened" else decision
            self.save_finding(f)

    def import_decisions(self, previous: "Store") -> None:
        """Carry an earlier run's decisions and separations into this one. A flag that already
        has a decision here, even "reopened", is left alone."""
        cols = ["finding_id", "decision", "reason", "query_text", "reviewer", "decided_at", "query_id", "method"]
        known = {d["finding_id"] for d in self.decisions()}
        rows = [[d[c] for c in cols] for i, d in previous.latest_decisions().items() if i not in known]
        with self.lock, self.db:
            self.db.executemany(f"INSERT INTO decisions ({', '.join(cols)}, carried) "
                                f"VALUES ({', '.join('?' * len(cols))}, 1)", rows)
        self.separate(sorted(previous.separated()), "carried over")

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
