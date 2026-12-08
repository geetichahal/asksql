"""Step 3a: Validate generated SQL before it is executed.

We never trust SQL written by an LLM. Before execution, every query is
parsed into a syntax tree with sqlglot and checked against these rules:

  1. It parses, and it is exactly ONE statement (blocks "SELECT 1; DROP TABLE x").
  2. The statement is a SELECT, or a UNION/INTERSECT/EXCEPT of SELECTs.
     This is an ALLOWLIST: anything else (DELETE, DROP, PRAGMA, ATTACH,
     VACUUM, unparseable text...) is rejected, including statements we
     didn't think of.
  3. No write/DDL nodes anywhere inside the tree (defence in depth).
  4. No dangerous SQLite functions (e.g. load_extension).
  5. Every table it reads is a real table in the schema (or a CTE defined
     in the query). Blocks internal tables like sqlite_master and catches
     hallucinated table names with a clear error.

Validating the parsed tree, not the raw text, means tricks like comments,
odd spacing or mixed case don't fool it.
"""

import logging
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

# sqlglot logs a warning for statements it doesn't model (e.g. REPLACE); we reject those anyway.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

ALLOWED_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)

FORBIDDEN_NODES = (
    exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter,
    exp.Merge, exp.Command, exp.Pragma, exp.Attach, exp.Detach, exp.TruncateTable,
    exp.Transaction, exp.Commit, exp.Rollback,
)

FORBIDDEN_FUNCTIONS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer"}


class UnsafeQueryError(ValueError):
    """Raised when a query fails validation. The message says why.

    Raised directly for SECURITY violations (writes, forbidden functions).
    These are never sent back to the model for "fixing".
    """


class InvalidQueryError(UnsafeQueryError):
    """A query that is broken but harmless (syntax error, unknown table...).

    Safe to send back to the model so it can correct its mistake.
    """


@dataclass
class ValidatedQuery:
    sql: str            # normalised SQL that will be executed
    tables: list[str]   # real tables the query reads


def validate_sql(sql: str, allowed_tables: set[str]) -> ValidatedQuery:
    if not sql or not sql.strip():
        raise InvalidQueryError("The query is empty.")

    # Rule 1: parses, exactly one statement.
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
    except ParseError as e:
        raise InvalidQueryError(f"The SQL could not be parsed: {e}") from e
    # Security-check every statement first, so "SELECT 1; DROP TABLE x" counts as
    # an attack (never retried), not as a harmless "too many statements" mistake.
    for statement in statements:
        if isinstance(statement, FORBIDDEN_NODES):
            kind = str(statement.this).upper() if isinstance(statement, exp.Command) else type(statement).__name__.upper()
            raise UnsafeQueryError(f"Only SELECT queries are allowed (got {kind}).")
    if len(statements) != 1:
        raise InvalidQueryError(f"Expected exactly one SQL statement, found {len(statements)}.")
    tree = statements[0]

    # Rule 2: allowlisted statement type.
    if not isinstance(tree, ALLOWED_ROOTS):
        if isinstance(tree, exp.Command):  # statements sqlglot doesn't model, e.g. REPLACE, VACUUM
            kind = str(tree.this).upper()
        elif isinstance(tree, FORBIDDEN_NODES):
            kind = type(tree).__name__.upper()
        else:
            raise InvalidQueryError("The SQL could not be understood as a valid query.")
        raise UnsafeQueryError(f"Only SELECT queries are allowed (got {kind}).")

    # Rule 3: nothing that writes, anywhere in the tree.
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise UnsafeQueryError(f"Forbidden operation inside the query: {type(node).__name__.upper()}.")

    # Rule 4: no dangerous functions.
    for func in tree.find_all(exp.Anonymous):
        if func.name.lower() in FORBIDDEN_FUNCTIONS:
            raise UnsafeQueryError(f"Function {func.name}() is not allowed.")

    # Rule 5: only real tables (case-insensitive, like SQLite) or the query's own CTEs.
    known = {t.lower(): t for t in allowed_tables}
    cte_names = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    used = []
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        if name in cte_names:
            continue
        if name not in known:
            raise InvalidQueryError(f"Unknown table: {table.name}. Available tables: {', '.join(sorted(allowed_tables))}.")
        if known[name] not in used:
            used.append(known[name])

    # pretty=True: one clause per line, so the SQL shown to users is easy to read and edit.
    return ValidatedQuery(sql=tree.sql(dialect="sqlite", pretty=True), tables=used)
