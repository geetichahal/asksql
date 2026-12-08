"""Tests for turning uploaded files into a queryable database (no API calls)."""

import shutil

import pytest

from src.database import DEFAULT_DB, connect_readonly, read_schema
from src.executor import run_query
from src.user_data import build_database, safe_name

SALES_CSV = b"Order ID,Order Date,Region,Sales Amount ($)\n1,2024-01-05,North,120.5\n2,2024-01-09,South,80\n3,2024-02-11,North,42.25\n"
REPS_CSV = b"region;manager\nNorth;Asha\nSouth;Ravi\n"  # semicolon-separated on purpose


def test_safe_names():
    assert safe_name("Sales Amount ($)") == "sales_amount"
    assert safe_name("Order Date") == "order_date"
    assert safe_name("2024 sales") == "table_2024_sales"
    assert safe_name("***") == "table"


def test_csv_files_become_tables(tmp_path):
    db = build_database([("Monthly Sales.csv", SALES_CSV), ("reps.csv", REPS_CSV)], tmp_path)
    conn = connect_readonly(db)
    tables = {t.name: [c.name for c in t.columns] for t in read_schema(conn)}
    assert tables == {"monthly_sales": ["order_id", "order_date", "region", "sales_amount"],
                      "reps": ["region", "manager"]}
    result = run_query(conn, """SELECT r.manager, SUM(s.sales_amount) AS total FROM monthly_sales s
                                JOIN reps r ON s.region = r.region GROUP BY r.manager ORDER BY total DESC""")
    assert result.data.to_dict("records") == [{"manager": "Asha", "total": 162.75}, {"manager": "Ravi", "total": 80.0}]


def test_uploaded_database_is_read_only(tmp_path):
    conn = connect_readonly(build_database([("s.csv", SALES_CSV)], tmp_path))
    with pytest.raises(Exception, match="readonly"):
        conn.execute("DELETE FROM s")


def test_sqlite_upload(tmp_path):
    db = build_database([("music.db", DEFAULT_DB.read_bytes())], tmp_path / "x")
    assert len(read_schema(connect_readonly(db))) == 11


def test_fake_sqlite_rejected(tmp_path):
    with pytest.raises(ValueError, match="not a SQLite database"):
        build_database([("evil.db", b"this is not a database")], tmp_path)


def test_mixed_upload_rejected(tmp_path):
    with pytest.raises(ValueError, match="not both"):
        build_database([("a.csv", SALES_CSV), ("b.sqlite", DEFAULT_DB.read_bytes())], tmp_path)


def test_empty_csv_rejected(tmp_path):
    with pytest.raises(ValueError):
        build_database([("empty.csv", b"")], tmp_path)


def test_too_large_rejected(tmp_path):
    with pytest.raises(ValueError, match="limit"):
        build_database([("big.csv", b"a\n" + b"1\n" * 11_000_000)], tmp_path)


def test_duplicate_file_names_get_unique_tables(tmp_path):
    db = build_database([("data.csv", SALES_CSV), ("Data.csv", SALES_CSV)], tmp_path)
    assert {t.name for t in read_schema(connect_readonly(db))} == {"data", "data_2"}
