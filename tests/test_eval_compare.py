"""Tests for the execution-accuracy comparison used by the evaluation."""

import pandas as pd

from eval.compare import results_match

GOLD = pd.DataFrame({"name": ["Rock", "Latin", "Metal"], "n": [1297, 579, 374]})


def test_identical():
    assert results_match(GOLD.copy(), GOLD, ordered=True)


def test_column_names_do_not_matter():
    assert results_match(GOLD.set_axis(["genre", "track_count"], axis=1), GOLD, ordered=True)


def test_column_order_does_not_matter():
    assert results_match(GOLD[["n", "name"]], GOLD, ordered=True)


def test_extra_columns_allowed():
    pred = GOLD.assign(avg_minutes=[4.1, 3.9, 5.2])
    assert results_match(pred, GOLD, ordered=True)


def test_missing_column_fails():
    assert not results_match(GOLD[["name"]], GOLD, ordered=True)


def test_row_order_ignored_when_unordered():
    assert results_match(GOLD.iloc[::-1], GOLD, ordered=False)


def test_row_order_matters_when_ordered():
    assert not results_match(GOLD.iloc[::-1], GOLD, ordered=True)


def test_wrong_value_fails():
    pred = GOLD.copy()
    pred.loc[2, "n"] = 375
    assert not results_match(pred, GOLD, ordered=False)


def test_extra_or_missing_rows_fail():
    assert not results_match(GOLD.iloc[:2], GOLD, ordered=False)
    assert not results_match(pd.concat([GOLD, GOLD.iloc[:1]]), GOLD, ordered=False)


def test_rounding_tolerance():
    gold = pd.DataFrame({"m": [48.53]})
    assert results_match(pd.DataFrame({"x": [48.5286]}), gold, ordered=False)
    assert not results_match(pd.DataFrame({"x": [48.6]}), gold, ordered=False)


def test_numeric_text_equals_number():
    gold = pd.DataFrame({"y": ["2009", "2010"], "t": [449.46, 481.45]})
    assert results_match(pd.DataFrame({"year": [2009, 2010], "total": [449.46, 481.45]}), gold, ordered=True)


def test_rows_must_stay_aligned():
    """Each column matches as a set, but pairs are swapped: must FAIL."""
    pred = pd.DataFrame({"name": ["Rock", "Latin", "Metal"], "n": [579, 1297, 374]})
    assert not results_match(pred, GOLD, ordered=False)


def test_empty_results_match():
    assert results_match(pd.DataFrame({"a": []}), pd.DataFrame({"b": []}), ordered=False)
