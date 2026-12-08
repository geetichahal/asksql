"""Streamlit web app for the Natural Language → SQL Assistant.

Designed as a dark data workbench (like a SQL editor / BI tool), not a chat:
  - Explorer (left): data source + schema tree
  - Query bar: ask in plain English
  - SQL editor: the generated SQL, editable and re-runnable (still validated)
  - Status line, results (table / chart) and query history

Run with:  streamlit run app.py
"""

import hashlib
import html
import os
import tempfile
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from src.assistant import ask
from src.charts import build_chart, choose_chart
from src.database import DEFAULT_DB, connect_readonly, read_schema, schema_to_text
from src.executor import run_query
from src.sql_generator import suggest_questions
from src.user_data import MAX_UPLOAD_MB, build_database
from src.validator import UnsafeQueryError

st.set_page_config(page_title="AskSQL · Data workbench", page_icon="🗄️", layout="wide")

MAX_QUESTIONS_PER_SESSION = 20  # questions use the shared free-tier API key; running edited SQL doesn't
GITHUB_URL = "https://github.com/geetichahal/nl-to-sql"
SAMPLE_LABEL = "chinook.sqlite"
SAMPLE_EXAMPLES = ["Total sales by year", "Top 10 artists by revenue", "Tracks per genre",
                   "Top 5 customers by spending", "Average track length per genre in minutes",
                   "Delete all customers"]
GENERIC_EXAMPLES = ["How many rows are in each table?", "Show the 10 most recent records"]


# ---------------- API key (Streamlit Cloud secrets or local .env) ----------------
def key_from_secrets() -> str | None:
    try:
        secrets = dict(st.secrets)
    except Exception:
        return None
    for name in ("GEMINI_API_KEY", "gemini_api_key", "GOOGLE_API_KEY"):
        if secrets.get(name):
            return str(secrets[name]).strip()
    for section in secrets.values():
        if hasattr(section, "get"):
            for name in ("GEMINI_API_KEY", "api_key", "gemini_api_key"):
                if section.get(name):
                    return str(section[name]).strip()
    return None


if not os.environ.get("GEMINI_API_KEY") and (key := key_from_secrets()):
    os.environ["GEMINI_API_KEY"] = key
if not os.environ.get("GEMINI_API_KEY") and not Path(__file__).with_name(".env").exists():
    st.error('**Gemini API key not found.** On Streamlit Cloud: ⋮ → **Settings** → **Secrets**, add '
             '`GEMINI_API_KEY = "your-key"`, **Save**, then **Reboot app**.')

# ---------------- Styling: dark workbench ----------------
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;700&family=Inter:wght@400;500;600&display=swap');
:root {--bg:#0E1116; --panel:#161B22; --line:#262D36; --text:#E6EDF3; --muted:#8B949E; --accent:#38BDF8;
  --ok:#3FB950; --bad:#F85149; --warn:#D29922;}
html, body, [class*="css"] {font-family: 'Inter', system-ui, sans-serif;}
.block-container {padding-top: 3.6rem; max-width: 1280px;}  /* clear Streamlit's own header */
code, pre, .mono, textarea {font-family: 'JetBrains Mono', ui-monospace, monospace !important;}
[data-testid="stSidebar"] {border-right: 1px solid var(--line);}
/* Sidebar explorer: slim file-tree rows instead of boxed expanders */
[data-testid="stSidebar"] [data-testid="stExpander"] {margin: 0 !important;}
[data-testid="stSidebar"] [data-testid="stExpander"] details {border: none !important; background: transparent !important;}
[data-testid="stSidebar"] [data-testid="stExpander"] summary {padding: .12rem .35rem !important; min-height: 0 !important;
  font-family: 'JetBrains Mono', monospace !important; font-size: .8rem !important; border-radius: 4px;}
[data-testid="stSidebar"] [data-testid="stExpander"] summary:hover {background: #1F2630;}
[data-testid="stSidebar"] [data-testid="stExpander"] summary p {font-family: 'JetBrains Mono', monospace !important; font-size: .8rem !important;}
[data-testid="stSidebar"] [data-testid="stExpanderDetails"] {padding: .1rem .4rem .5rem 1.4rem !important;}
[data-testid="stSidebar"] [data-testid="stElementContainer"]:has([data-testid="stExpander"]) {margin-bottom: -.85rem;}
.topbar {display: flex; align-items: center; justify-content: space-between; padding-bottom: .8rem;
  border-bottom: 1px solid var(--line); margin-bottom: 1rem;}
.brand {font-family: 'JetBrains Mono', monospace; font-weight: 700; font-size: 1.15rem; color: var(--text);}
.brand span {color: var(--accent);}
.crumb {font-family: 'JetBrains Mono', monospace; font-size: .8rem; color: var(--muted);}
.crumb b {color: var(--text); font-weight: 500;}
.label {font-family: 'JetBrains Mono', monospace; font-size: .7rem; letter-spacing: .08em; text-transform: uppercase;
  color: var(--muted); margin: .3rem 0 .35rem 0;}
.tree {font-family: 'JetBrains Mono', monospace; font-size: .8rem; line-height: 1.55;}
.tree .db {color: var(--text); margin-bottom: .4rem;}
.tree .col {color: var(--muted); padding-left: .3rem;}
.tree .col i {color: #6E7681; font-style: normal;}
.tree .pk {color: var(--warn);} .tree .fk {color: var(--accent);}
.status {font-family: 'JetBrains Mono', monospace; font-size: .8rem; background: var(--panel); border: 1px solid var(--line);
  border-radius: 6px; padding: .55rem .8rem; margin: .4rem 0 .9rem 0; line-height: 1.6;}
.status .ok {color: var(--ok);} .status .bad {color: var(--bad);} .status .warn {color: var(--warn);}
.status .dim {color: var(--muted);}
.explain {color: var(--muted); font-size: .9rem; margin: -.2rem 0 .6rem 0;}
.bignum {font-family: 'JetBrains Mono', monospace; font-size: 3rem; font-weight: 700; color: var(--text); line-height: 1.1;}
.bignum-label {font-family: 'JetBrains Mono', monospace; color: var(--muted); font-size: .85rem;}
.empty {border: 1px dashed var(--line); border-radius: 8px; padding: 2.2rem; text-align: center; color: var(--muted);
  font-family: 'JetBrains Mono', monospace; font-size: .85rem; line-height: 1.7;}
.hist {font-family: 'JetBrains Mono', monospace; font-size: .78rem; color: var(--muted);}
</style>
""", unsafe_allow_html=True)

esc = html.escape
for key, default in {"history": [], "current": None, "db_path": None, "db_label": SAMPLE_LABEL,
                     "upload_key": None, "suggestions": None, "workdir": None, "sql_editor": "",
                     "next_sql": None, "questions_asked": 0}.items():
    st.session_state.setdefault(key, default)


def reset_workspace(path: str | None, label: str, upload_key: str | None = None) -> None:
    st.session_state.update(db_path=path, db_label=label, upload_key=upload_key, suggestions=None,
                            history=[], current=None, next_sql="")


# ---------------- Explorer (sidebar): data source ----------------
with st.sidebar:
    st.markdown('<div class="label">Data source</div>', unsafe_allow_html=True)
    source = st.segmented_control("Data source", ["Sample", "Upload"], default="Sample",
                                  label_visibility="collapsed", key="source")
    uploading = source == "Upload"
    if not uploading and st.session_state.db_path is not None:
        reset_workspace(None, SAMPLE_LABEL)
    if uploading:
        files = st.file_uploader(f"SQLite database or CSV files (max {MAX_UPLOAD_MB} MB)",
                                 type=["sqlite", "sqlite3", "db", "csv"], accept_multiple_files=True,
                                 help="Each CSV becomes a table. Opened read-only, only for this session.")
        if files:
            h = hashlib.sha256()
            for f in files:
                h.update(f.name.encode())
                h.update(f.getvalue())
            if h.hexdigest() != st.session_state.upload_key:
                st.session_state.workdir = st.session_state.workdir or tempfile.mkdtemp(prefix="asksql_")
                try:
                    path = build_database([(f.name, f.getvalue()) for f in files], Path(st.session_state.workdir))
                    reset_workspace(str(path), ", ".join(f.name for f in files), h.hexdigest())
                except ValueError as e:
                    reset_workspace(None, SAMPLE_LABEL)
                    st.error(str(e))
        elif st.session_state.db_path is not None:
            reset_workspace(None, SAMPLE_LABEL)

waiting_for_upload = uploading and st.session_state.db_path is None
DB = Path(st.session_state.db_path) if st.session_state.db_path else DEFAULT_DB


@st.cache_data(show_spinner=False)
def load_schema(db_path: str, version: float):
    with connect_readonly(db_path) as conn:
        tables = read_schema(conn)
    summary = [{"name": t.name, "rows": t.row_count,
                "columns": [(c.name, c.type, c.primary_key) for c in t.columns],
                "fks": {fk.column: f"{fk.ref_table}.{fk.ref_column}" for fk in t.foreign_keys}} for t in tables]
    return schema_to_text(tables), summary


schema_text, tables = load_schema(str(DB), DB.stat().st_mtime)

# ---------------- Explorer (sidebar): schema tree ----------------
with st.sidebar:
    if not waiting_for_upload:
        st.markdown('<div class="label" style="margin-top:1rem">Explorer</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="tree"><div class="db">▾ 🗄 {esc(st.session_state.db_label)}</div></div>',
                    unsafe_allow_html=True)
        for t in tables:
            with st.expander(f"{t['name']}  ·  {t['rows']:,}"):
                rows = []
                for name, typ, pk in t["columns"]:
                    tag = ' <span class="pk">PK</span>' if pk else ""
                    if name in t["fks"]:
                        tag += f' <span class="fk">→ {esc(t["fks"][name])}</span>'
                    rows.append(f'<div class="col">{esc(name)} <i>{esc((typ or "").lower())}</i>{tag}</div>')
                st.markdown(f'<div class="tree">{"".join(rows)}</div>', unsafe_allow_html=True)
    st.markdown(f'<div class="hist" style="margin-top:1.5rem"><a href="{GITHUB_URL}" style="color:#8B949E">'
                f'source on github ↗</a></div>', unsafe_allow_html=True)

# ---------------- Top bar ----------------
total_rows = sum(t["rows"] for t in tables)
connected = "waiting for upload" if waiting_for_upload else (
    f'connected to <b>{esc(st.session_state.db_label)}</b> · {len(tables)} tables · {total_rows:,} rows · '
    f'<span style="color:#3FB950">● read-only</span>')
st.markdown(f'<div class="topbar"><div class="brand">ask<span>sql</span>_</div><div class="crumb">{connected}</div></div>',
            unsafe_allow_html=True)

if waiting_for_upload:
    st.markdown('<div class="empty">⇠ upload a <b>.sqlite / .db</b> file or one or more <b>.csv</b> files in the '
                'explorer<br>each CSV becomes a table · opened read-only · only used in this session</div>',
                unsafe_allow_html=True)
    st.stop()


# ---------------- Actions ----------------
def set_editor(sql: str) -> None:
    """Streamlit doesn't allow changing a widget's value after it is drawn in the same run,
    so stage the new SQL and apply it at the start of the next run (see below)."""
    st.session_state.next_sql = sql


def record(entry: dict) -> None:
    st.session_state.history.append(entry)
    st.session_state.current = len(st.session_state.history) - 1
    set_editor(entry.get("sql") or "")


def run_question(question: str) -> None:
    conn = connect_readonly(DB)
    try:
        r = ask(question, conn, schema_text)
        entry = {"question": question, "status": r.status, "sql": r.sql, "data": r.data,
                 "truncated": r.truncated, "explanation": r.explanation,
                 "attempts": [(a.sql, a.error) for a in r.attempts], "edited": False}
    except Exception as e:
        msg = "free Gemini API limit reached; try again in a minute" if "429" in str(e) else str(e)[:200]
        entry = {"question": question, "status": "error", "sql": None, "data": None, "truncated": False,
                 "explanation": msg, "attempts": [], "edited": False}
    finally:
        conn.close()
    entry["time"] = datetime.now().strftime("%H:%M:%S")
    st.session_state.questions_asked += 1
    record(entry)


def run_edited_sql(sql: str) -> None:
    """Run SQL typed or edited by the user. It goes through the same validator and limits."""
    base = st.session_state.history[st.session_state.current] if st.session_state.current is not None else {}
    entry = {"question": base.get("question", "(your SQL)"), "sql": sql, "edited": True, "attempts": [],
             "explanation": "", "time": datetime.now().strftime("%H:%M:%S")}
    conn = connect_readonly(DB)
    try:
        out = run_query(conn, sql)
        entry.update(status="ok", sql=out.sql, data=out.data, truncated=out.truncated)
    except UnsafeQueryError as e:
        entry.update(status="blocked", data=None, truncated=False, explanation=str(e))
    except Exception as e:  # SQL errors, timeouts
        entry.update(status="error", data=None, truncated=False, explanation=str(e)[:200])
    finally:
        conn.close()
    record(entry)


# ---------------- Query bar ----------------
limit_reached = st.session_state.questions_asked >= MAX_QUESTIONS_PER_SESSION
st.markdown('<div class="label">Ask in plain English</div>', unsafe_allow_html=True)
with st.form("query", border=False):
    c1, c2 = st.columns([6, 1])
    question = c1.text_input("Question", placeholder="e.g. which 5 countries generate the most revenue?",
                             label_visibility="collapsed", disabled=limit_reached)
    asked = c2.form_submit_button("Run ↵", type="primary", width="stretch", disabled=limit_reached)

if st.session_state.db_path is None:
    examples = SAMPLE_EXAMPLES
else:
    if st.session_state.suggestions is None:
        try:
            st.session_state.suggestions = suggest_questions(schema_text) or GENERIC_EXAMPLES
        except Exception:
            st.session_state.suggestions = GENERIC_EXAMPLES
    examples = st.session_state.suggestions + ["Delete all rows"]
pick = st.pills("Examples", examples, selection_mode="single", key="example_pick",
                label_visibility="collapsed", disabled=limit_reached)
if limit_reached:
    st.caption(f"This demo allows {MAX_QUESTIONS_PER_SESSION} questions per session. You can still edit and run SQL.")

todo = question.strip() if asked and question.strip() else (pick if pick else None)
if todo and not limit_reached:
    with st.spinner("writing and validating SQL..."):
        run_question(todo)
    _ = st.session_state.pop("example_pick", None)  # assigned so Streamlit "magic" doesn't display it
    st.rerun()

current = st.session_state.history[st.session_state.current] if st.session_state.current is not None else None

# ---------------- SQL editor ----------------
st.markdown('<div class="label" style="margin-top:.6rem">SQL · editable, re-validated on every run</div>',
            unsafe_allow_html=True)
if st.session_state.next_sql is not None:
    st.session_state.sql_editor = st.session_state.next_sql
    st.session_state.next_sql = None
st.text_area("SQL", key="sql_editor", height=250, label_visibility="collapsed",
             placeholder="-- generated SQL appears here. You can also write your own SELECT query.")
e1, e2, _ = st.columns([1.2, 1.2, 5])
if e1.button("▶ Run SQL", width="stretch", disabled=not st.session_state.sql_editor.strip()):
    run_edited_sql(st.session_state.sql_editor)
    st.rerun()
if e2.button("Clear", width="stretch", type="tertiary"):
    set_editor("")
    st.session_state.current = None
    st.rerun()


# ---------------- Status line ----------------
def status_html(entry: dict) -> str:
    lines = ['<span class="dim">$ run edited SQL</span>' if entry["edited"]
             else f'<span class="dim">$ ask</span> "{esc(entry["question"])}"']
    for i, (_, err) in enumerate(entry["attempts"], start=1):
        if err:
            lines.append(f'<span class="warn">attempt {i} ✗</span> <span class="dim">{esc(err[:150])}</span>')
    status = entry["status"]
    if status == "ok":
        fixed = len(entry["attempts"]) > 1
        note = f' · <span class="warn">self-corrected after {len(entry["attempts"]) - 1} error(s)</span>' if fixed else ""
        more = " (more exist, first 1,000 shown)" if entry["truncated"] else ""
        lines.append(f'<span class="ok">✓ {len(entry["data"]):,} rows{more}</span>'
                     f' <span class="dim">· read-only SELECT · validated</span>{note}')
    elif status == "cannot_answer":
        lines.append(f'<span class="warn">∅ not in this database</span> <span class="dim">{esc(entry["explanation"])}</span>')
    elif status == "blocked":
        lines.append(f'<span class="bad">⛔ blocked</span> <span class="dim">{esc(entry["explanation"])}</span>')
    else:
        lines.append(f'<span class="bad">✗ error</span> <span class="dim">{esc(entry["explanation"])}</span>')
    return '<div class="status">' + "<br>".join(lines) + "</div>"


if current is None:
    st.markdown('<div class="empty">ask a question above, or write a SELECT query and press ▶ Run SQL<br>'
                'every query is validated as a single read-only SELECT before it runs</div>',
                unsafe_allow_html=True)
else:
    st.markdown(status_html(current), unsafe_allow_html=True)
    if current["status"] == "ok" and current.get("explanation") and not current["edited"]:
        st.markdown(f'<div class="explain">{esc(current["explanation"])}</div>', unsafe_allow_html=True)

    # ---------------- Results ----------------
    df = current.get("data")
    if current["status"] == "ok" and df is not None:
        spec = choose_chart(df)
        views = (["Chart"] if spec.kind else []) + ["Table"]
        r1, r2 = st.columns([3, 1])
        with r1:
            view = st.segmented_control("View", views, default=views[0], key=f"view_{st.session_state.current}",
                                        label_visibility="collapsed") or views[0]
        with r2:
            st.download_button("⬇ CSV", df.to_csv(index=False), file_name="result.csv", mime="text/csv",
                               width="stretch", key=f"csv_{st.session_state.current}")
        if df.empty:
            st.markdown('<div class="empty">query ran successfully · 0 rows</div>', unsafe_allow_html=True)
        elif view == "Chart" and spec.kind == "number":
            value = df.iloc[0, 0]
            shown = f"{value:,.2f}" if isinstance(value, float) else f"{value:,}"
            st.markdown(f'<div class="bignum">{shown}</div><div class="bignum-label">{esc(str(df.columns[0]))}</div>',
                        unsafe_allow_html=True)
        elif view == "Chart" and spec.kind == "kpis":
            cols = st.columns(len(df.columns))
            for col, name in zip(cols, df.columns):
                v = df[name].iloc[0]
                col.metric(name, f"{v:,.2f}" if isinstance(v, float) else str(v))
        elif view == "Chart":
            st.altair_chart(build_chart(df, spec, theme="dark"), width="stretch")
            if sum(pd.api.types.is_numeric_dtype(df[c]) for c in df.columns) > 1:
                st.caption(f"chart shows {spec.y} · switch to Table for all columns")
        else:
            st.dataframe(df, width="stretch", hide_index=True)

# ---------------- History ----------------
if st.session_state.history:
    st.markdown('<div class="label" style="margin-top:1.6rem">History</div>', unsafe_allow_html=True)
    icons = {"ok": "✓", "cannot_answer": "∅", "blocked": "⛔", "error": "✗"}
    for i in reversed(range(len(st.session_state.history))):
        h = st.session_state.history[i]
        rows = f" · {len(h['data']):,} rows" if h.get("data") is not None else ""
        label = f"{h['time']}  {icons.get(h['status'], '?')}  {'✎ ' if h['edited'] else ''}{h['question'][:70]}{rows}"
        if st.button(label, key=f"hist_{i}", type="tertiary", disabled=i == st.session_state.current):
            st.session_state.current = i
            set_editor(h.get("sql") or "")
            st.rerun()
