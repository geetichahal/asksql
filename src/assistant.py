"""Step 4: The full pipeline with self-correction.

question -> generate SQL -> validate + run
                 ^                |
                 |   fixable error (bad column, syntax, timeout...)
                 +---- fix_sql <--+      (at most MAX_FIXES times)

Security violations are NEVER sent back for fixing: retrying would let a
malicious question keep trying variations until one slipped through.
"""

import sqlite3
from dataclasses import dataclass, field

import pandas as pd

from src.executor import QueryTimeoutError, run_query
from src.sql_generator import fix_sql, generate_sql
from src.validator import InvalidQueryError, UnsafeQueryError

MAX_FIXES = 2  # so at most 3 attempts in total


@dataclass
class Attempt:
    sql: str
    error: str | None = None  # None = this attempt succeeded


@dataclass
class AssistantResult:
    question: str
    status: str                       # "ok", "cannot_answer", "blocked" or "failed"
    sql: str | None = None            # the SQL that produced the data
    data: pd.DataFrame | None = None
    truncated: bool = False
    explanation: str = ""
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def self_corrected(self) -> bool:
        return self.status == "ok" and len(self.attempts) > 1


def is_fixable(error: Exception) -> bool:
    if isinstance(error, InvalidQueryError):
        return True   # broken but harmless (unknown table, syntax...)
    if isinstance(error, UnsafeQueryError):
        return False  # security violation: never retry
    return isinstance(error, (sqlite3.Error, QueryTimeoutError))


def ask(question: str, conn: sqlite3.Connection, schema_text: str,
        generate=generate_sql, fix=fix_sql, max_fixes: int = MAX_FIXES) -> AssistantResult:
    """Answer a question, letting the model fix its own failed queries.

    `generate` and `fix` can be replaced in tests, so the retry logic can be
    tested without calling the API.
    """
    result = AssistantResult(question=question, status="failed")
    generated = generate(question, schema_text)

    for attempt_number in range(max_fixes + 1):
        if generated.sql is None:
            result.status = "cannot_answer"
            result.explanation = generated.explanation
            return result

        try:
            output = run_query(conn, generated.sql)
        except Exception as e:
            result.attempts.append(Attempt(generated.sql, f"{type(e).__name__}: {e}"))
            if not is_fixable(e):
                result.status = "blocked" if isinstance(e, UnsafeQueryError) else "failed"
                result.explanation = str(e)
                return result
            if attempt_number == max_fixes:
                result.explanation = f"Could not produce a working query after {max_fixes + 1} attempts. Last error: {e}"
                return result
            generated = fix(question, schema_text, generated.sql, str(e))
            continue

        result.attempts.append(Attempt(output.sql))
        result.status = "ok"
        result.sql = output.sql
        result.data = output.data
        result.truncated = output.truncated
        result.explanation = generated.explanation
        return result

    return result  # not reached


if __name__ == "__main__":
    # Quick manual test:  python -m src.assistant "question 1" "question 2"
    import sys

    from src.database import connect_readonly, read_schema, schema_to_text

    conn = connect_readonly()
    schema = schema_to_text(read_schema(conn))
    for q in sys.argv[1:]:
        r = ask(q, conn, schema)
        print(f"Q: {q}\n   status: {r.status} after {len(r.attempts)} attempt(s)")
        for i, a in enumerate(r.attempts, start=1):
            print(f"   attempt {i}: {'OK' if a.error is None else a.error}")
        if r.status == "ok":
            print(r.data.head(5).to_string(index=False))
        else:
            print(f"   {r.explanation}")
        print()
