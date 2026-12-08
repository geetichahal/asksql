"""Tests for automatic chart selection."""

import pandas as pd

from src.charts import build_chart, choose_chart


def test_single_number():
    assert choose_chart(pd.DataFrame({"n": [275]})).kind == "number"


def test_one_row_several_numbers_is_kpis():
    df = pd.DataFrame({"customers": [59], "invoices": [412], "revenue": [2328.6]})
    assert choose_chart(df).kind == "kpis"


def test_year_as_text_is_line():
    df = pd.DataFrame({"sales_year": ["2009", "2010", "2011", "2012"], "total": [449.5, 481.5, 469.6, 477.5]})
    spec = choose_chart(df)
    assert (spec.kind, spec.x, spec.y) == ("line", "sales_year", "total")


def test_year_as_integer_is_line():
    df = pd.DataFrame({"year": [2009, 2010, 2011], "total": [1.0, 2.0, 3.0]})
    spec = choose_chart(df)
    assert (spec.kind, spec.x, spec.y) == ("line", "year", "total")


def test_month_values_are_line():
    df = pd.DataFrame({"m": ["2009-01", "2009-02", "2009-03"], "n": [3, 5, 4]})
    assert choose_chart(df).kind == "line"


def test_category_and_number_is_bar():
    df = pd.DataFrame({"genre": ["Rock", "Latin", "Metal"], "tracks": [1297, 579, 374]})
    spec = choose_chart(df)
    assert (spec.kind, spec.x, spec.y) == ("bar", "genre", "tracks")


def test_only_first_numeric_column_is_plotted():
    df = pd.DataFrame({"artist": ["A", "B"], "revenue": [10.0, 5.0], "albums": [3, 1]})
    assert choose_chart(df).y == "revenue"


def test_too_many_categories_is_table_only():
    df = pd.DataFrame({"name": [f"c{i}" for i in range(40)], "v": range(40)})
    assert choose_chart(df).kind is None


def test_text_only_is_table_only():
    assert choose_chart(pd.DataFrame({"name": ["a", "b"], "city": ["x", "y"]})).kind is None


def test_empty_is_table_only():
    assert choose_chart(pd.DataFrame({"a": []})).kind is None


def test_charts_build():
    bar = pd.DataFrame({"genre": ["Rock", "Latin"], "tracks": [1297, 579]})
    line = pd.DataFrame({"year": ["2009", "2010", "2011"], "total": [1.0, 2.0, 3.0]})
    assert build_chart(bar, choose_chart(bar)).to_dict()
    assert build_chart(line, choose_chart(line)).to_dict()


def test_four_digit_numbers_are_not_mistaken_for_years():
    df = pd.DataFrame({"genre": ["Rock", "Latin", "Metal"], "revenue": [1234, 2345, 3456], "albums": [3, 4, 5]})
    spec = choose_chart(df)
    assert (spec.kind, spec.x, spec.y) == ("bar", "genre", "revenue")
