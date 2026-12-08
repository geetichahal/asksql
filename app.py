"""Streamlit web app for the Natural Language → SQL Assistant.

Run with:  streamlit run app.py
"""

import html
import os
from pathlib import Path

import pandas as pd
import streamlit as st

from src.assistant import ask
from src.charts import choose_chart, build_chart
from src.database import connect_readonly, read_schema, schema_to_text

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

# ---------------- Data ----------------
st.session_state.setdefault("messages", [])
st.session_state.setdefault("pending", None)


@st.cache_data(show_spinner=False)
def load_schema() -> tuple[str, list[dict]]:
    with connect_readonly() as conn:
        tables = read_schema(conn)
    summary = [{"name": t.name, "rows": t.row_count,
                "columns": [(c.name, c.type, c.primary_key) for c in t.columns],
                "links": [f"{fk.column} → {fk.ref_table}" for fk in t.foreign_keys]} for t in tables]
    return schema_to_text(tables), summary


schema_text, tables = load_schema()


def run_question(question: str) -> dict:
    # A fresh read-only connection per question (SQLite connections shouldn't be shared across threads).
    conn = connect_readonly()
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
    st.markdown("### 🗄️ Database")
    st.caption("**Chinook**: a sample digital music store")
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
    cols = st.columns(3)
    for i, (icon, q) in enumerate(EXAMPLES):
        if cols[i % 3].button(f"{icon} {q}", key=f"ex_{i}", width="stretch"):
            st.session_state.pending = q
            st.rerun()
    st.markdown('<div class="footer">The last example shows what happens when someone tries to change the data.</div>',
                unsafe_allow_html=True)

typed = st.chat_input("Ask a question about the music store...")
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
