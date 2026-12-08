"""Let users query their OWN data: an uploaded SQLite file or CSV files.

Everything downstream (schema reader, validator, self-correction) already
reads the structure of whatever database it's given, so supporting new data
only means turning uploads into a SQLite file:

  - SQLite file -> checked (real SQLite? not corrupt? has tables?) and used as is
  - CSV files   -> each file becomes one table in a new SQLite database

The resulting database is always opened READ-ONLY, like the sample.
"""

import io
import re
import sqlite3
from pathlib import Path

import pandas as pd

MAX_UPLOAD_MB = 20
MAX_TABLES = 30
SQLITE_EXTENSIONS = {".sqlite", ".sqlite3", ".db"}
SQLITE_HEADER = b"SQLite format 3\x00"


def safe_name(text: str, fallback: str = "table") -> str:
    """Make a clean SQL identifier: letters, digits and underscores only.

    Clean names matter because the LLM writes SQL with them. "Order Date (UTC)"
    becomes order_date_utc, which needs no quoting and is hard to get wrong.
    """
    name = re.sub(r"[^0-9a-zA-Z]+", "_", text).strip("_").lower()
    if not name:
        name = fallback
    if name[0].isdigit():
        name = f"{fallback}_{name}"
    return name


def _unique(names: list[str]) -> list[str]:
    seen, out = {}, []
    for n in names:
        seen[n] = seen.get(n, 0) + 1
        out.append(n if seen[n] == 1 else f"{n}_{seen[n]}")
    return out


def _read_csv(name: str, data: bytes) -> pd.DataFrame:
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            df = pd.read_csv(io.BytesIO(data), encoding=encoding, sep=None, engine="python")
            break
        except UnicodeDecodeError:
            continue
        except Exception as e:
            raise ValueError(f"Could not read {name} as CSV: {e}") from e
    else:
        raise ValueError(f"Could not read {name}: unknown text encoding.")
    if df.empty or len(df.columns) == 0:
        raise ValueError(f"{name} has no data.")
    df.columns = _unique([safe_name(str(c), "column") for c in df.columns])
    return df


def build_database(files: list[tuple[str, bytes]], folder: Path) -> Path:
    """Turn uploaded files into a SQLite database inside `folder`. Returns its path."""
    if not files:
        raise ValueError("No files uploaded.")
    total_mb = sum(len(data) for _, data in files) / 1_000_000
    if total_mb > MAX_UPLOAD_MB:
        raise ValueError(f"Uploads total {total_mb:.1f} MB; the limit is {MAX_UPLOAD_MB} MB.")

    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "user_data.sqlite"
    target.unlink(missing_ok=True)
    kinds = {"sqlite" if Path(n).suffix.lower() in SQLITE_EXTENSIONS else "csv" for n, _ in files}

    if kinds == {"sqlite"}:
        if len(files) > 1:
            raise ValueError("Upload one SQLite database at a time.")
        name, data = files[0]
        if not data.startswith(SQLITE_HEADER):
            raise ValueError(f"{name} is not a SQLite database.")
        target.write_bytes(data)
    elif kinds == {"csv"}:
        if len(files) > MAX_TABLES:
            raise ValueError(f"Upload at most {MAX_TABLES} CSV files.")
        table_names = _unique([safe_name(Path(n).stem) for n, _ in files])
        with sqlite3.connect(target) as conn:
            for (name, data), table in zip(files, table_names):
                _read_csv(name, data).to_sql(table, conn, index=False)
    else:
        raise ValueError("Upload either one SQLite database or CSV files, not both.")

    _check_database(target)
    return target


def _check_database(path: Path) -> None:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("The database file is damaged.")
            n = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchone()[0]
        finally:
            conn.close()
    except sqlite3.DatabaseError as e:
        raise ValueError(f"The file could not be opened as a database: {e}") from e
    if n == 0:
        raise ValueError("The database has no tables.")
    if n > MAX_TABLES:
        raise ValueError(f"The database has {n} tables; the limit is {MAX_TABLES}.")
