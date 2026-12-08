"""Step 5a: Pick the right visual for a query result automatically.

The shape of the result decides the form:
  1 row, 1 number                     -> big headline number
  1 row, several numbers              -> a row of stat tiles
  a time column (year/month/date) + a number, 3+ rows -> line chart
  a text column + a number, 2-25 rows -> horizontal bar chart (keeps the SQL's order)
  anything else                       -> no chart; the table is the right view

Only ONE numeric column is ever plotted (never two y-axes); the table shows the rest.
"""

import re
from dataclasses import dataclass

import altair as alt
import pandas as pd

# Validated categorical slot 1 (single series, so one hue), with its dark-mode step.
THEMES = {
    "light": {"series": "#257de0", "text": "#666666", "grid": "#E5E7EB"},
    "dark": {"series": "#338ced", "text": "#9c9c9c", "grid": "#2A313A"},
}
MAX_BARS = 25

_TIME_NAME = re.compile(r"(year|month|date|day|quarter|week|period)", re.I)
_TIME_VALUE = re.compile(r"^\d{4}(-\d{2})?(-\d{2})?( \d{2}:\d{2}(:\d{2})?)?$")


@dataclass
class ChartSpec:
    kind: str | None          # "number", "kpis", "line", "bar" or None
    x: str | None = None      # category/time column
    y: str | None = None      # the numeric column plotted


def _numeric_columns(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])]


def _is_time_column(df: pd.DataFrame, col: str) -> bool:
    if pd.api.types.is_datetime64_any_dtype(df[col]):
        return True
    if pd.api.types.is_numeric_dtype(df[col]):
        # Numbers like 1234 look like years but are usually amounts, so only
        # trust the column name here (e.g. "year" from strftime cast to int).
        return bool(_TIME_NAME.search(col)) and pd.api.types.is_integer_dtype(df[col])
    values = df[col].dropna().astype(str)
    if values.empty:
        return False
    return values.map(lambda v: bool(_TIME_VALUE.match(v))).all() or bool(_TIME_NAME.search(col))


def choose_chart(df: pd.DataFrame) -> ChartSpec:
    if df is None or df.empty:
        return ChartSpec(None)
    numeric = _numeric_columns(df)
    others = [c for c in df.columns if c not in numeric]

    if len(df) == 1:
        if len(numeric) == 1 and len(df.columns) == 1:
            return ChartSpec("number", y=numeric[0])
        if numeric and len(numeric) <= 4:
            return ChartSpec("kpis")
        return ChartSpec(None)

    # Time series: a time-like column plus a number. A numeric year column counts as time too.
    time_cols = [c for c in df.columns if _is_time_column(df, c)]
    if time_cols and len(df) >= 3:
        x = time_cols[0]
        values = [c for c in numeric if c != x]
        if values:
            return ChartSpec("line", x=x, y=values[0])

    if others and numeric and 2 <= len(df) <= MAX_BARS:
        return ChartSpec("bar", x=others[0], y=numeric[0])
    return ChartSpec(None)


def _label(col: str) -> str:
    return col.replace("_", " ").strip().capitalize()


def build_chart(df: pd.DataFrame, spec: ChartSpec, theme: str = "light") -> alt.Chart | None:
    """Build an Altair chart for 'line' or 'bar' specs (numbers/KPIs are rendered as tiles)."""
    if spec.kind not in ("line", "bar"):
        return None
    colors = THEMES[theme]
    SERIES_COLOR, TEXT_SECONDARY, GRID = colors["series"], colors["text"], colors["grid"]
    tooltip = [alt.Tooltip(c, title=_label(c), format=",.2f" if pd.api.types.is_float_dtype(df[c]) else "")
               if pd.api.types.is_numeric_dtype(df[c]) else alt.Tooltip(c, title=_label(c))
               for c in df.columns[:6]]
    axis = dict(labelColor=TEXT_SECONDARY, titleColor=TEXT_SECONDARY, domain=False, ticks=False,
                gridColor=GRID, labelLimit=220)

    if spec.kind == "bar":
        chart = alt.Chart(df).mark_bar(color=SERIES_COLOR, cornerRadiusEnd=4, height={"band": 0.7}).encode(
            y=alt.Y(f"{spec.x}:N", sort=None, title=None, axis=alt.Axis(grid=False, **{k: v for k, v in axis.items() if k != "gridColor"})),
            x=alt.X(f"{spec.y}:Q", title=_label(spec.y), axis=alt.Axis(**axis)),
            tooltip=tooltip,
        ).properties(height=max(120, 28 * len(df)))
    else:
        x_type = "O" if not pd.api.types.is_datetime64_any_dtype(df[spec.x]) else "T"
        base = alt.Chart(df).encode(
            x=alt.X(f"{spec.x}:{x_type}", title=_label(spec.x), axis=alt.Axis(grid=False, labelAngle=0, **{k: v for k, v in axis.items() if k != "gridColor"})),
            y=alt.Y(f"{spec.y}:Q", title=_label(spec.y), axis=alt.Axis(**axis), scale=alt.Scale(zero=False)),
            tooltip=tooltip,
        )
        chart = (base.mark_line(color=SERIES_COLOR, strokeWidth=2)
                 + base.mark_point(color=SERIES_COLOR, filled=True, size=64)).properties(height=300)
    chart = chart.configure_view(stroke=None)
    if theme == "dark":
        chart = chart.configure(background="transparent")
    return chart
