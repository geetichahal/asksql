"""Streamlit web app for the Natural Language → SQL Assistant.

Run with:  streamlit run app.py
"""

import hashlib
import html
import os
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

from src.assistant import ask
from src.charts import choose_chart, build_chart
from src.database import DEFAULT_DB, connect_readonly, read_schema, schema_to_text
from src.sql_generator import suggest_questions
from src.user_data import MAX_UPLOAD_MB, build_database

st.set_page_config(page_title="AskSQL · Talk to your database", page_icon="🗄️", layout="wide")

MAX_QUESTIONS_PER_SESSION = 20  # public demo runs on a shared free-tier API key
GITHUB_URL = "https://github.com/geetichahal/nl-to-sql"

EXAMPLES = [
    ("📈", "How did total sales change by year?"),
    ("🎸", "Which 10 artists earned the most revenue?"),
    ("🎵", "Which genres have the most tracks?"),
    ("👤", "Who are the top 5 customers by total spending?"),
    ("⏱️", "What is the average track length in minutes per genre?"),
    ("🛡️", "Delete all customers from the database"),
]
SAMPLE_LABEL = "**Chinook**: a sample digital music store"
GENERIC_QUESTIONS = ["How many rows are in each table?", "What are the 10 most common values in the main table?",
                     "Show a summary of the numeric columns", "What are the most recent records?"]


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

# ---------------- Styling ----------------
st.markdown("""
<style>
.block-container {padding-top: 2rem; max-width: 1150px;}
.hero {padding: 1.6rem 1.8rem; border-radius: 18px; margin-bottom: 1.2rem; color: white;
  background: linear-gradient(135deg, #0F766E 0%, #0E7490 55%, #1D4ED8 100%);}
.hero h1 {color: white; font-size: 2.1rem; margin: 0 0 .3rem 0; padding: 0;}
.hero p {color: rgba(255,255,255,.92); margin: 0 0 .9rem 0; font-size: 1.02rem;}
.badge {display: inline-block; padding: .22rem .7rem; margin: 0 .35rem .3rem 0; border-radius: 999px;
  background: rgba(255,255,255,.16); border: 1px solid rgba(255,255,255,.35); font-size: .8rem;}
.status {display: inline-block; padding: .15rem .6rem; border-radius: 999px; font-size: .78rem;
  font-weight: 600; margin-bottom: .4rem;}
.status-ok {background: #E6F4EA; color: #14532D;}
.status-fixed {background: #FEF3C7; color: #78350F;}
.status-blocked {background: #FEE2E2; color: #7F1D1D;}
.status-none {background: #E5E7EB; color: #374151;}
.hero-number {font-size: 3.2rem; font-weight: 700; color: #111827; line-height: 1.1;}
.hero-label {color: #666666; font-size: .95rem;}
.footer {text-align: center; color: #9CA3AF; font-size: .82rem; margin-top: 2rem;}
</style>
""", unsafe_allow_html=True)

# ---------------- Data source ----------------
for key, default in {"messages": [], "pending": None, "db_path": None, "db_label": SAMPLE_LABEL,
                     "upload_key": None, "suggestions": None, "workdir": None}.items():
    st.session_state.setdefault(key, default)


def use_database(path: str | None, label: str, upload_key: str | None = None) -> None:
    st.session_state.update(db_path=path, db_label=label, upload_key=upload_key,
                            suggestions=None, messages=[], pending=None)


with st.sidebar:
    st.markdown("### 🗄️ Data source")
    source = st.radio("Data source", ["🎵 Sample music store", "📁 Upload your own data"],
                      label_visibility="collapsed")
    uploading = source.startswith("📁")
    if not uploading and st.session_state.db_path is not None:
        use_database(None, SAMPLE_LABEL)
    if uploading:
        files = st.file_uploader(
            f"A SQLite database, or one or more CSV files (max {MAX_UPLOAD_MB} MB)",
            type=["sqlite", "sqlite3", "db", "csv"], accept_multiple_files=True,
            help="Each CSV file becomes a table. Column names are cleaned up (e.g. 'Order Date' → order_date). "
                 "Your data is only used in this session and opened read-only.")
        if files:
            h = hashlib.sha256()
            for f in files:
                h.update(f.name.encode()); h.update(f.getvalue())
            if h.hexdigest() != st.session_state.upload_key:
                st.session_state.workdir = st.session_state.workdir or tempfile.mkdtemp(prefix="asksql_")
                try:
                    path = build_database([(f.name, f.getvalue()) for f in files], Path(st.session_state.workdir))
                    label = f"**Your data**: {', '.join(f.name for f in files)}"
                    use_database(str(path), label, h.hexdigest())
                except ValueError as e:
                    use_database(None, SAMPLE_LABEL)
                    st.error(str(e))
        elif st.session_state.db_path is not None:
            use_database(None, SAMPLE_LABEL)

# In upload mode with nothing uploaded yet, there is no database to query.
waiting_for_upload = uploading and st.session_state.db_path is None
DB = Path(st.session_state.db_path) if st.session_state.db_path else DEFAULT_DB


@st.cache_data(show_spinner=False)
def load_schema(db_path: str, version: float) -> tuple[str, list[dict]]:
    with connect_readonly(db_path) as conn:
        tables = read_schema(conn)
    summary = [{"name": t.name, "rows": t.row_count,
                "columns": [(c.name, c.type, c.primary_key) for c in t.columns],
                "links": [f"{fk.column} → {fk.ref_table}" for fk in t.foreign_keys]} for t in tables]
    return schema_to_text(tables), summary


schema_text, tables = load_schema(str(DB), DB.stat().st_mtime)


def run_question(question: str) -> dict:
    # A fresh read-only connection per question (SQLite connections shouldn't be shared across threads).
    conn = connect_readonly(DB)
    try:
        r = ask(question, conn, schema_text)
    except Exception as e:  # API failures etc.
        msg = str(e)
        if "429" in msg:
            msg = "The demo's free Gemini API limit was reached. Please wait a minute (or until tomorrow) and try again."
        return {"status": "error", "explanation": msg, "attempts": []}
    finally:
        conn.close()
    return {"status": r.status, "sql": r.sql, "data": r.data, "truncated": r.truncated,
            "explanation": r.explanation, "attempts": [(a.sql, a.error) for a in r.attempts]}


# ---------------- Rendering ----------------
def status_badge(res: dict) -> str:
    n = len(res["attempts"])
    if res["status"] == "ok" and n > 1:
        return f'<span class="status status-fixed">🔧 Self-corrected after {n - 1} error{"s" if n > 2 else ""}</span>'
    return {
        "ok": '<span class="status status-ok">● Answered</span>',
        "cannot_answer": '<span class="status status-none">🤷 Not in this database</span>',
        "blocked": '<span class="status status-blocked">🛡️ Blocked for safety</span>',
    }.get(res["status"], '<span class="status status-blocked">⚠️ Could not answer</span>')


def render_visual(df: pd.DataFrame) -> bool:
    """Draw the best visual for the data. Returns False if a table is the only sensible view."""
    spec = choose_chart(df)
    if spec.kind == "number":
        value = df.iloc[0, 0]
        shown = f"{value:,.2f}" if isinstance(value, float) else f"{value:,}"
        st.markdown(f'<div class="hero-number">{shown}</div>'
                    f'<div class="hero-label">{html.escape(str(df.columns[0]).replace("_", " "))}</div>',
                    unsafe_allow_html=True)
        return True
    if spec.kind == "kpis":
        cols = st.columns(len(df.columns))
        for col, name in zip(cols, df.columns):
            value = df[name].iloc[0]
            col.metric(name.replace("_", " ").capitalize(),
                       f"{value:,.2f}" if isinstance(value, float) else str(value))
        return True
    chart = build_chart(df, spec)
    if chart is None:
        return False
    st.altair_chart(chart, width="stretch")
    if len([c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]) > 1:
        st.caption(f"Chart shows **{spec.y}**. See the Table tab for all columns.")
    return True


def render_answer(res: dict, idx: int) -> None:
    st.markdown(status_badge(res), unsafe_allow_html=True)

    if res["status"] != "ok":
        if res["status"] == "cannot_answer":
            st.info(res["explanation"] or "This database doesn't contain that information.")
        elif res["status"] == "blocked":
            st.error(f"Only read-only questions are allowed. {res['explanation']}")
        else:
            st.error(res["explanation"])
        if res["attempts"]:
            render_attempts(res["attempts"])
        return

    if res["explanation"]:
        st.markdown(res["explanation"])
    df = res["data"]
    if df.empty:
        st.info("The query ran successfully but returned no rows.")
        st.code(res["sql"], language="sql")
        return

    has_visual = choose_chart(df).kind is not None
    labels = (["📊 Result"] if has_visual else []) + ["📋 Table", "🧾 SQL"]
    if len(res["attempts"]) > 1:
        labels.append("🔁 Attempts")
    tabs = dict(zip(labels, st.tabs(labels)))

    if has_visual:
        with tabs["📊 Result"]:
            render_visual(df)
    with tabs["📋 Table"]:
        st.dataframe(df, width="stretch", hide_index=True)
        note = f"{len(df):,} rows" + (" (first 1,000 shown; more rows exist)" if res["truncated"] else "")
        c1, c2 = st.columns([3, 1])
        c1.caption(note)
        c2.download_button("⬇️ CSV", df.to_csv(index=False), file_name="result.csv",
                           mime="text/csv", key=f"csv_{idx}", width="stretch")
    with tabs["🧾 SQL"]:
        st.code(res["sql"], language="sql")
        st.caption("Validated as a single read-only SELECT before running.")
    if "🔁 Attempts" in tabs:
        with tabs["🔁 Attempts"]:
            render_attempts(res["attempts"])


def render_attempts(attempts) -> None:
    with st.expander(f"How the query was built ({len(attempts)} attempt{'s' if len(attempts) > 1 else ''})",
                     expanded=len(attempts) > 1):
        for i, (sql, error) in enumerate(attempts, start=1):
            st.markdown(f"**Attempt {i}** · " + ("✔️ worked" if error is None else f"❌ `{error}`"))
            st.code(sql, language="sql")


# ---------------- Sidebar ----------------
with st.sidebar:
    if not waiting_for_upload:
        st.divider()
        st.caption(st.session_state.db_label)
        c1, c2 = st.columns(2)
        c1.metric("Tables", len(tables))
        c2.metric("Rows", f"{sum(t['rows'] for t in tables):,}")
        st.markdown("##### Tables")
        for t in tables:
            with st.expander(f"{t['name']} · {t['rows']:,} rows"):
                for name, typ, pk in t["columns"]:
                    st.markdown(f"`{name}` <span style='color:#6B7280;font-size:.8rem'>{typ}{' · key' if pk else ''}</span>",
                                unsafe_allow_html=True)
                if t["links"]:
                    st.caption("Links: " + ", ".join(t["links"]))
    st.divider()
    if st.button("🗑️ Clear chat", width="stretch"):
        st.session_state.messages = []
        st.rerun()
    st.caption(f"[View source on GitHub]({GITHUB_URL})")

# ---------------- Header ----------------
st.markdown("""
<div class="hero">
  <h1>🗄️ AskSQL</h1>
  <p>Ask questions about a database in plain English. Get the SQL, the results and a chart.</p>
  <span class="badge">✨ Google Gemini</span>
  <span class="badge">🛡️ Read-only, validated SQL</span>
  <span class="badge">🔧 Fixes its own mistakes</span>
  <span class="badge">📊 Automatic charts</span>
</div>
""", unsafe_allow_html=True)

if waiting_for_upload:
    c1, c2 = st.columns(2)
    c1.markdown("""<div style="background:#F3F7F7;border:1px solid #E5E7EB;border-radius:14px;padding:1.1rem 1.2rem">
<h4 style="margin-top:0">🗃️ A SQLite database</h4>
<p style="color:#4B5563;margin:0">A <code>.sqlite</code> or <code>.db</code> file. All its tables and the links between them are read automatically.</p></div>""",
                unsafe_allow_html=True)
    c2.markdown("""<div style="background:#F3F7F7;border:1px solid #E5E7EB;border-radius:14px;padding:1.1rem 1.2rem">
<h4 style="margin-top:0">📄 CSV files</h4>
<p style="color:#4B5563;margin:0">One or more <code>.csv</code> files (e.g. exported from Excel or Google Sheets). Each file becomes a table you can join with the others.</p></div>""",
                unsafe_allow_html=True)
    st.info("⬅️ Upload your data in the sidebar. It is only used in this session and is opened read-only.")
    st.stop()

# ---------------- Chat ----------------
for i, msg in enumerate(st.session_state.messages):
    with st.chat_message(msg["role"], avatar="🧑" if msg["role"] == "user" else "🗄️"):
        if msg["role"] == "user":
            st.markdown(msg["content"])
        else:
            render_answer(msg["result"], i)

asked = sum(m["role"] == "user" for m in st.session_state.messages)
if asked >= MAX_QUESTIONS_PER_SESSION:
    st.warning(f"This demo allows {MAX_QUESTIONS_PER_SESSION} questions per session. "
               f"Clone the [repo]({GITHUB_URL}) to run it with your own API key.")
    st.stop()

if not st.session_state.messages:
    st.markdown("##### 💡 Try asking")
    if st.session_state.db_path is None:
        examples = EXAMPLES
    else:
        if st.session_state.suggestions is None:
            with st.spinner("Reading your data and suggesting questions..."):
                try:
                    st.session_state.suggestions = suggest_questions(schema_text) or GENERIC_QUESTIONS
                except Exception:
                    st.session_state.suggestions = GENERIC_QUESTIONS
        examples = [("💡", q) for q in st.session_state.suggestions] + [EXAMPLES[-1]]
    cols = st.columns(3)
    for i, (icon, q) in enumerate(examples):
        if cols[i % 3].button(f"{icon} {q}", key=f"ex_{i}", width="stretch"):
            st.session_state.pending = q
            st.rerun()
    st.markdown('<div class="footer">The last example shows what happens when someone tries to change the data.</div>',
                unsafe_allow_html=True)

typed = st.chat_input("Ask a question about your data..." if st.session_state.db_path else
                      "Ask a question about the music store...")
question = typed or st.session_state.pending
st.session_state.pending = None

if question:
    st.session_state.messages.append({"role": "user", "content": question})
    with st.chat_message("user", avatar="🧑"):
        st.markdown(question)
    with st.chat_message("assistant", avatar="🗄️"):
        with st.spinner("Writing and checking SQL..."):
            result = run_question(question)
        render_answer(result, len(st.session_state.messages))
    st.session_state.messages.append({"role": "assistant", "result": result})
