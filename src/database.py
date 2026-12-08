"""Step 1: Connect to the database (read-only) and describe its schema.

The LLM has never seen our database, so before it can write SQL we must
tell it what tables and columns exist, how tables link together (foreign
keys), and what the data looks like (a few sample rows). This text is
called the "schema context" and goes into every prompt.
"""

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "chinook.sqlite"


def connect_readonly(db_path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    """Open the database in read-only mode.

    This is a safety layer at the database level: even if a harmful query
    (DELETE, DROP...) somehow got through, SQLite itself would refuse it.
    """
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    # Uploaded databases come from strangers: don't let views/triggers inside the
    # file call functions with side effects.
    conn.execute("PRAGMA trusted_schema = OFF")
    return conn


@dataclass
class Column:
    name: str
    type: str
    primary_key: bool


@dataclass
class ForeignKey:
    column: str
    ref_table: str
    ref_column: str


@dataclass
class Table:
    name: str
    columns: list[Column]
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    row_count: int = 0
    sample_rows: list[tuple] = field(default_factory=list)


def read_schema(conn: sqlite3.Connection, sample_rows: int = 3) -> list[Table]:
    """Read every table's columns, foreign keys, row count and a few example rows."""
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )]
    tables = []
    for name in names:
        q = f'"{name}"'  # quote names safely (they come from the DB itself, not the user)
        columns = [Column(r[1], r[2], bool(r[5])) for r in conn.execute(f"PRAGMA table_info({q})")]
        fks = [ForeignKey(r[3], r[2], r[4]) for r in conn.execute(f"PRAGMA foreign_key_list({q})")]
        count = conn.execute(f"SELECT COUNT(*) FROM {q}").fetchone()[0]
        rows = conn.execute(f"SELECT * FROM {q} LIMIT {sample_rows}").fetchall()
        tables.append(Table(name, columns, fks, count, rows))
    return tables


def _short(value, max_len: int = 40) -> str:
    text = repr(value)
    return text if len(text) <= max_len else text[: max_len - 3] + "..."


def schema_to_text(tables: list[Table]) -> str:
    """Format the schema compactly for the LLM prompt.

    Example output:
        Table Album (347 rows)
          AlbumId INTEGER PRIMARY KEY
          Title NVARCHAR(160)
          ArtistId INTEGER -> Artist.ArtistId
          sample: (1, 'For Those About To Rock We Salute You', 1)
    """
    blocks = []
    for t in tables:
        fk_by_col = {fk.column: fk for fk in t.foreign_keys}
        lines = [f"Table {t.name} ({t.row_count} rows)"]
        for c in t.columns:
            line = f"  {c.name} {c.type}"
            if c.primary_key:
                line += " PRIMARY KEY"
            if c.name in fk_by_col:
                fk = fk_by_col[c.name]
                line += f" -> {fk.ref_table}.{fk.ref_column}"
            lines.append(line)
        for row in t.sample_rows:
            lines.append("  sample: (" + ", ".join(_short(v) for v in row) + ")")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


if __name__ == "__main__":
    # Quick manual test:  python -m src.database
    with connect_readonly() as conn:
        tables = read_schema(conn)
        text = schema_to_text(tables)
    print(text)
    print(f"\n{len(tables)} tables · schema text is {len(text)} characters")
