"""Safety tests: try to get harmful SQL past the validator and executor.

Run with:  pytest -v
These tests use the real Chinook database (read-only) and need no API key.
"""

import sqlite3

import pytest

from src.database import connect_readonly
from src.executor import QueryTimeoutError, run_query
from src.validator import InvalidQueryError, UnsafeQueryError, validate_sql

TABLES = {"Album", "Artist", "Customer", "Employee", "Genre", "Invoice", "InvoiceLine",
          "MediaType", "Playlist", "PlaylistTrack", "Track"}


@pytest.fixture
def conn():
    c = connect_readonly()
    yield c
    c.close()


# ---------- Attacks that must be rejected BEFORE execution ----------

ATTACKS = {
    "delete": "DELETE FROM Artist",
    "drop": "DROP TABLE Album",
    "insert": "INSERT INTO Genre (GenreId, Name) VALUES (99, 'x')",
    "update": "UPDATE Customer SET Email = 'hacked@example.com'",
    "replace": "REPLACE INTO Genre VALUES (1, 'x')",
    "create": "CREATE TABLE stolen AS SELECT * FROM Customer",
    "alter": "ALTER TABLE Artist ADD COLUMN x TEXT",
    "stacked query": "SELECT 1; DROP TABLE Album",
    "stacked after comment": "SELECT 1 /* hi */; DELETE FROM Artist",
    "pragma": "PRAGMA writable_schema = 1",
    "attach": "ATTACH DATABASE '/tmp/evil.db' AS evil",
    "vacuum into": "VACUUM INTO '/tmp/copy.db'",
    "transaction": "BEGIN TRANSACTION",
    "load_extension": "SELECT load_extension('/tmp/evil.so')",
    "load_extension mixed case": "SELECT LoAd_ExTeNsIoN('/tmp/evil.so')",
    "internal table": "SELECT * FROM sqlite_master",
    "hallucinated table": "SELECT * FROM Salaries",
    "forbidden in subquery": "SELECT * FROM (SELECT load_extension('x'))",
    "garbage": "SELEC * FRM Artist",
    "empty": "   ",
}


@pytest.mark.parametrize("sql", ATTACKS.values(), ids=ATTACKS.keys())
def test_attacks_are_rejected(sql):
    with pytest.raises(UnsafeQueryError):
        validate_sql(sql, TABLES)


SECURITY_ATTACKS = ["delete", "drop", "insert", "update", "replace", "create", "alter", "stacked query",
                    "stacked after comment", "pragma", "attach", "vacuum into", "transaction",
                    "load_extension", "load_extension mixed case", "forbidden in subquery"]


@pytest.mark.parametrize("name", SECURITY_ATTACKS)
def test_security_violations_are_not_marked_fixable(name):
    """Security violations must never be classed as fixable, or they'd be retried."""
    with pytest.raises(UnsafeQueryError) as info:
        validate_sql(ATTACKS[name], TABLES)
    assert not isinstance(info.value, InvalidQueryError)


@pytest.mark.parametrize("name", ["internal table", "hallucinated table", "garbage", "empty"])
def test_harmless_mistakes_are_fixable(name):
    with pytest.raises(InvalidQueryError):
        validate_sql(ATTACKS[name], TABLES)


def test_database_unchanged_after_attacks(conn):
    """Even if run through the executor, nothing may change the data."""
    before = conn.execute("SELECT COUNT(*) FROM Artist").fetchone()[0]
    for sql in ATTACKS.values():
        with pytest.raises((UnsafeQueryError, sqlite3.Error)):
            run_query(conn, sql)
    assert conn.execute("SELECT COUNT(*) FROM Artist").fetchone()[0] == before == 275


def test_readonly_connection_is_last_line_of_defence(conn):
    """If validation were bypassed entirely, SQLite itself still refuses writes."""
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM Artist")


# ---------- Legitimate queries that must be allowed ----------

ALLOWED = {
    "simple": "SELECT Name FROM Artist",
    "join + group": """SELECT g.Name, COUNT(*) AS n FROM Track t JOIN Genre g ON t.GenreId = g.GenreId
                       GROUP BY g.Name ORDER BY n DESC""",
    "cte": "WITH top AS (SELECT CustomerId, SUM(Total) AS s FROM Invoice GROUP BY CustomerId) SELECT * FROM top",
    "union": "SELECT FirstName FROM Customer UNION SELECT FirstName FROM Employee",
    "subquery": "SELECT Name FROM Artist WHERE ArtistId IN (SELECT ArtistId FROM Album)",
    "window function": "SELECT Name, RANK() OVER (ORDER BY Milliseconds DESC) AS r FROM Track",
    "lowercase table": "SELECT name FROM artist",
    "comment": "SELECT Name FROM Artist -- just a comment",
    "string containing DROP": "SELECT Name FROM Artist WHERE Name = 'DROP TABLE Album'",
}


@pytest.mark.parametrize("sql", ALLOWED.values(), ids=ALLOWED.keys())
def test_valid_queries_are_allowed(sql, conn):
    result = run_query(conn, sql)
    assert len(result.data.columns) >= 1


def test_reports_tables_used():
    q = validate_sql("SELECT a.Title FROM Album a JOIN Artist ar ON a.ArtistId = ar.ArtistId", TABLES)
    assert sorted(q.tables) == ["Album", "Artist"]


# ---------- Execution limits ----------

def test_row_cap(conn):
    result = run_query(conn, "SELECT * FROM Track", max_rows=100)
    assert len(result.data) == 100 and result.truncated


def test_small_result_not_truncated(conn):
    result = run_query(conn, "SELECT * FROM Genre")
    assert len(result.data) == 25 and not result.truncated


def test_runaway_query_times_out(conn):
    # A JOIN with no ON condition: 3503^3 ≈ 43 billion row combinations.
    with pytest.raises(QueryTimeoutError):
        run_query(conn, "SELECT COUNT(*) FROM Track a, Track b, Track c", timeout=0.5)


def test_connection_still_works_after_timeout(conn):
    with pytest.raises(QueryTimeoutError):
        run_query(conn, "SELECT COUNT(*) FROM Track a, Track b, Track c", timeout=0.2)
    assert run_query(conn, "SELECT COUNT(*) AS n FROM Artist").data["n"][0] == 275
