# executor.py
# Runs a query against a real SQLite database, strictly read-only, time-limited and
# policy-aware, so the UI can show what a (repaired or generated) query actually returns.
#
# The access policy is enforced here, not only in the diagnosis: a query the analyzer labels
# PERMISSION_DENIED must not return the restricted rows either. The SQLite authorizer is the
# enforcement point, so it covers SELECT *, aliases, views and joins, and it fails closed.

import base64
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

# Authorizer actions a read-only SELECT may need. Everything else (writes, ATTACH, PRAGMA, ...)
# is denied before the statement runs.
_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    _ALLOWED_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)


class ExecutionError(Exception):
    """The query could not be run (SQLite error, not read-only, denied by policy, or too slow)."""


class ExecutionPolicy:
    """Tables and columns a query may not read. An empty policy allows every read."""

    def __init__(self, policy: Optional[Dict[str, Any]] = None):
        policy = policy or {}
        self.tables: Set[str] = {str(t).lower() for t in (policy.get("restricted_tables") or [])}
        self.columns: Set[str] = {str(c).lower() for c in (policy.get("restricted_columns") or [])}

    @property
    def empty(self) -> bool:
        return not self.tables and not self.columns

    def denial(self, table: Optional[str], column: Optional[str]) -> Optional[str]:
        """Why this table/column may not be read, or None when it may be read."""
        if self.empty:
            return None
        t = (table or "").lower()
        if t and t in self.tables:
            return f"Access to table '{table}' is denied by the access policy."
        if t and column and f"{t}.{str(column).lower()}" in self.columns:
            return f"Access to column '{table}.{column}' is denied by the access policy."
        return None


def _cell(value: Any) -> Any:
    if isinstance(value, bytes):
        return f"<blob {len(value)} bytes: {base64.b16encode(value[:16]).decode().lower()}{'…' if len(value) > 16 else ''}>"
    if isinstance(value, float) and value != value:  # NaN is not valid JSON
        return None
    return value


def _make_authorizer(policy: ExecutionPolicy, denial: Dict[str, Optional[str]]):
    """Read-only authorizer that also refuses reads the access policy forbids."""

    def authorizer(action, arg1, arg2, db_name, trigger_name):
        if action not in _ALLOWED_ACTIONS:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_READ:
            reason = policy.denial(arg1, arg2)
            if reason:
                denial["reason"] = reason
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return authorizer


def execute_readonly(
    db_path: Path,
    query: str,
    max_rows: int = 200,
    timeout_s: float = 5.0,
    access_policy: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    sql = query.strip().rstrip(";").strip()
    if not sql:
        raise ExecutionError("Empty query.")
    policy = ExecutionPolicy(access_policy)
    denial: Dict[str, Optional[str]] = {"reason": None}
    conn = sqlite3.connect(f"file:{Path(db_path).resolve()}?mode=ro", uri=True, check_same_thread=False)
    try:
        conn.set_authorizer(_make_authorizer(policy, denial))
        deadline = time.monotonic() + timeout_s
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        # Spider databases contain some text that is not valid UTF-8
        conn.text_factory = lambda b: b.decode("utf-8", errors="replace")
        start = time.perf_counter()
        try:
            cur = conn.execute(sql)
            rows: List[tuple] = cur.fetchmany(max_rows + 1)
        except sqlite3.DatabaseError as e:
            msg = str(e)
            if denial["reason"]:
                msg = denial["reason"]
            elif msg == "interrupted":
                msg = f"The query took longer than {timeout_s:g} s and was stopped."
            elif "not authorized" in msg:
                msg = "Only read-only SELECT queries can be run."
            elif "one statement at a time" in msg:
                msg = "Run one statement at a time."
            raise ExecutionError(msg) from None
        except sqlite3.Warning as e:
            raise ExecutionError(str(e)) from None
        if cur.description is None:
            raise ExecutionError("The statement returned no result set.")
        elapsed = (time.perf_counter() - start) * 1000
        truncated = len(rows) > max_rows
        rows = rows[:max_rows]
        return {
            "columns": [d[0] for d in cur.description],
            "rows": [[_cell(v) for v in r] for r in rows],
            "row_count": len(rows),
            "truncated": truncated,
            "elapsed_ms": round(elapsed, 2),
        }
    finally:
        conn.close()
