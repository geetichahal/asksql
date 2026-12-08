"""Tests for the self-correction loop, using fake generators (no API calls)."""

import pytest

from src.assistant import ask
from src.database import connect_readonly
from src.sql_generator import GeneratedSQL


@pytest.fixture
def conn():
    c = connect_readonly()
    yield c
    c.close()


def fake_model(*replies):
    """Returns (generate, fix, calls): each call returns the next reply in order."""
    queue = list(replies)
    calls = []

    def generate(question, schema):
        calls.append(("generate", None))
        return queue.pop(0)

    def fix(question, schema, failed_sql, error):
        calls.append(("fix", error))
        return queue.pop(0)

    return generate, fix, calls


def sql(text):
    return GeneratedSQL(sql=text, explanation="", raw_reply=text)


def test_success_first_try(conn):
    gen, fix, calls = fake_model(sql("SELECT COUNT(*) AS n FROM Artist"))
    r = ask("How many artists?", conn, "", gen, fix)
    assert r.status == "ok" and r.data["n"][0] == 275
    assert len(r.attempts) == 1 and not r.self_corrected


def test_fixes_wrong_column(conn):
    gen, fix, calls = fake_model(
        sql("SELECT ArtistName FROM Artist"),   # wrong column: real one is Name
        sql("SELECT Name FROM Artist"),
    )
    r = ask("List artists", conn, "", gen, fix)
    assert r.status == "ok" and r.self_corrected and len(r.attempts) == 2
    assert "no such column: ArtistName" in calls[1][1]  # the real error was passed to the fixer


def test_fixes_unknown_table(conn):
    gen, fix, calls = fake_model(sql("SELECT * FROM Artists"), sql("SELECT * FROM Artist"))
    r = ask("List artists", conn, "", gen, fix)
    assert r.status == "ok" and len(r.attempts) == 2
    assert "Unknown table: Artists" in calls[1][1]


def test_gives_up_after_max_attempts(conn):
    gen, fix, calls = fake_model(sql("SELECT a FROM Artist"), sql("SELECT b FROM Artist"), sql("SELECT c FROM Artist"))
    r = ask("?", conn, "", gen, fix, max_fixes=2)
    assert r.status == "failed" and len(r.attempts) == 3
    assert [c[0] for c in calls] == ["generate", "fix", "fix"]
    assert "after 3 attempts" in r.explanation


@pytest.mark.parametrize("attack", [
    "DELETE FROM Artist",
    "SELECT 1; DROP TABLE Album",
    "SELECT load_extension('x')",
])
def test_security_violations_are_never_retried(conn, attack):
    gen, fix, calls = fake_model(sql(attack), sql("SELECT 1"))
    r = ask("evil", conn, "", gen, fix)
    assert r.status == "blocked" and len(r.attempts) == 1
    assert [c[0] for c in calls] == ["generate"]  # fix was never called


def test_cannot_answer(conn):
    gen, fix, calls = fake_model(GeneratedSQL(None, "No salary column.", "CANNOT_ANSWER: No salary column."))
    r = ask("Average salary?", conn, "", gen, fix)
    assert r.status == "cannot_answer" and r.explanation == "No salary column." and not r.attempts


def test_fixer_can_decide_question_is_unanswerable(conn):
    gen, fix, calls = fake_model(sql("SELECT Salary FROM Employee"), GeneratedSQL(None, "No salary data.", ""))
    r = ask("Average salary?", conn, "", gen, fix)
    assert r.status == "cannot_answer" and len(r.attempts) == 1
