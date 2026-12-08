"""Execution accuracy: do two query results contain the same answer?

We compare RESULTS, not SQL text, because many different queries are
equally correct. Rules:
  - Column names don't matter ("revenue" vs "total_sales").
  - Every gold column must appear in the prediction; extra columns are OK
    (e.g. the model also returned a count next to the name).
  - Same number of rows.
  - Row order matters only when the question implies it (top N, by year).
  - Numbers are compared after rounding to 2 decimals, and numeric text
    ("2010", "01") equals the number (2010, 1).
"""

from collections import Counter
from itertools import permutations

import pandas as pd


def _norm(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 2)
    text = str(value).strip()
    try:
        return round(float(text), 2)
    except ValueError:
        return text


def _columns(df: pd.DataFrame) -> list[list]:
    return [[_norm(v) for v in df.iloc[:, i].tolist()] for i in range(df.shape[1])]


def _rows(cols: list[list]) -> list[tuple]:
    return list(zip(*cols)) if cols else []


def results_match(pred: pd.DataFrame, gold: pd.DataFrame, ordered: bool) -> bool:
    if pred is None or len(pred) != len(gold):
        return False
    if gold.shape[1] > pred.shape[1]:
        return False

    gold_cols, pred_cols = _columns(gold), _columns(pred)
    gold_rows = _rows(gold_cols)

    # Only consider prediction columns whose values match a gold column (as a multiset).
    candidates = [[j for j, pc in enumerate(pred_cols) if Counter(pc) == Counter(gc)] for gc in gold_cols]
    if any(not c for c in candidates):
        return False

    # Try each way of assigning prediction columns to gold columns; check whole rows.
    for chosen in permutations(range(len(pred_cols)), len(gold_cols)):
        if not all(chosen[i] in candidates[i] for i in range(len(gold_cols))):
            continue
        pred_rows = _rows([pred_cols[j] for j in chosen])
        if (pred_rows == gold_rows) if ordered else (Counter(pred_rows) == Counter(gold_rows)):
            return True
    return False
