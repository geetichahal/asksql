"""Step 3b: Execute a validated query safely.

Two more protections at execution time:
  - Row cap:    fetch at most MAX_ROWS rows, so a huge result can't use up
                memory or flood the UI. We report when results were cut off.
  - Time limit: SQLite calls a "progress handler" every N steps of work.
                If the query has run longer than TIMEOUT_SECONDS, the
                handler tells SQLite to abort. This stops accidental
                runaway queries (e.g. a JOIN missing its ON condition).

Together with the read-only connection and the validator, that makes
three independent layers: if one has a bug, the others still protect.
"""

import sqlite3
import time
from dataclasses import dataclass

import pandas as pd

from src.validator import UnsafeQueryError, validate_sql

MAX_ROWS = 1000
TIMEOUT_SECONDS = 5.0


class QueryTimeoutError(RuntimeError):
    pass


@dataclass
class QueryResult:
    sql: str
    data: pd.DataFrame
    truncated: bool       # True if there were more than MAX_ROWS rows
    seconds: float


def table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
    return {r[0] for r in rows}


def run_query(conn: sqlite3.Connection, sql: str, max_rows: int = MAX_ROWS,
              timeout: float = TIMEOUT_SECONDS) -> QueryResult:
    """Validate, then execute with a time limit and a row cap.

    Raises UnsafeQueryError (rejected before running), QueryTimeoutError,
    or sqlite3.Error (e.g. a column that doesn't exist).
    """
    query = validate_sql(sql, table_names(conn))

    start = time.monotonic()
    conn.set_progress_handler(lambda: 1 if time.monotonic() - start > timeout else 0, 10_000)
    try:
        cursor = conn.execute(query.sql)
        rows = cursor.fetchmany(max_rows + 1)
    except sqlite3.OperationalError as e:
        if "interrupted" in str(e).lower():
            raise QueryTimeoutError(f"The query took longer than {timeout:g} seconds and was stopped.") from e
        raise
    finally:
        conn.set_progress_handler(None, 0)

    columns = [d[0] for d in cursor.description]
    truncated = len(rows) > max_rows
    data = pd.DataFrame(rows[:max_rows], columns=columns)
    return QueryResult(query.sql, data, truncated, time.monotonic() - start)


__all__ = ["run_query", "QueryResult", "QueryTimeoutError", "UnsafeQueryError", "MAX_ROWS"]
