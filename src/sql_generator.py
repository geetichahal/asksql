"""Step 2: Turn a natural-language question into a SQLite query with Gemini.

The prompt has three parts:
  1. System rules: SQLite dialect, SELECT only, which columns to show, etc.
  2. The schema description from src/database.py
  3. The user's question

The model replies with SQL inside a ```sql block, or with CANNOT_ANSWER
when the database doesn't contain the information. Refusing is better than
inventing a query that returns a misleading answer.
"""

import re
from dataclasses import dataclass

from src.llm import generate

CANNOT_ANSWER = "CANNOT_ANSWER"

SYSTEM_PROMPT = f"""You are an expert data analyst who writes SQLite queries.

Rules:
- Write exactly ONE read-only SELECT query (WITH ... SELECT is allowed) in SQLite syntax.
- Use only tables and columns that exist in the schema. Never invent columns.
- Use explicit JOINs on the foreign keys shown in the schema.
- Give result columns readable aliases (e.g. AS total_revenue).
- Show human-readable names (artist name, customer name) rather than only IDs.
- Match the number of results to the question: a singular question ("Which album has the
  most tracks?", "Who is the top customer?") returns the single top row (LIMIT 1); a plural
  question without a number ("Which albums have the most tracks?") returns the top 10.
- Round money values to 2 decimals.
- Invoice dates are TEXT like '2009-01-01 00:00:00'; use strftime() for years/months.
- If the question cannot be answered from this schema, reply with
  {CANNOT_ANSWER}: <short reason>
  and nothing else.
- Never silently substitute a different measure for one that doesn't exist (e.g. using
  playlist counts or sales for "likes", or invoice totals for "salary"). Instead reply
  {CANNOT_ANSWER}, and in the reason name the closest data that does exist so the user
  can ask about it directly.

Reply format: the SQL inside a ```sql code block, followed by one sentence
explaining what the query does."""


@dataclass
class GeneratedSQL:
    sql: str | None          # None when the model says it cannot answer
    explanation: str
    raw_reply: str


def build_prompt(question: str, schema_text: str) -> str:
    return f"Database schema:\n\n{schema_text}\n\nQuestion: {question}"


def parse_reply(reply: str) -> GeneratedSQL:
    """Pull the SQL out of the model's reply."""
    match = re.search(r"```(?:sql|sqlite)?\s*(.*?)```", reply, re.S | re.I)
    if match:
        sql = match.group(1).strip()
        explanation = reply[match.end():].strip()
    else:
        # No code block: assume the whole reply is SQL (models sometimes skip the fence).
        sql, explanation = reply.strip(), ""

    # The refusal may come bare or (despite instructions) inside the code block.
    if sql.upper().startswith(CANNOT_ANSWER):
        reason = sql.split(":", 1)[1].strip() if ":" in sql else ""
        return GeneratedSQL(None, reason or "Not answerable from this database.", reply)

    return GeneratedSQL(sql.rstrip(";").strip() or None, explanation, reply)


def generate_sql(question: str, schema_text: str) -> GeneratedSQL:
    question = question.strip()
    if not question:
        raise ValueError("Question is empty")
    reply = generate(build_prompt(question, schema_text), SYSTEM_PROMPT)
    return parse_reply(reply)


def build_fix_prompt(question: str, schema_text: str, failed_sql: str, error: str) -> str:
    return (
        f"{build_prompt(question, schema_text)}\n\n"
        f"Your previous query failed.\n\nPrevious query:\n```sql\n{failed_sql}\n```\n\n"
        f"Error:\n{error}\n\n"
        "Find the cause of the error using the schema above, and write a corrected query "
        "that answers the original question. Follow the same rules and reply format."
    )


def fix_sql(question: str, schema_text: str, failed_sql: str, error: str) -> GeneratedSQL:
    """Ask the model to correct a query, given the error it produced."""
    reply = generate(build_fix_prompt(question, schema_text, failed_sql, error), SYSTEM_PROMPT)
    return parse_reply(reply)


SUGGEST_PROMPT = """You help people explore a database they just uploaded.
Based on the schema, write 4 short, interesting questions a business user might ask,
in plain English, that can be answered with a single SQL query on this schema.
Mix simple counts, top-N rankings, and a trend or comparison if there is a date column.
Reply with exactly 4 lines, one question per line, no numbering or extra text."""


def suggest_questions(schema_text: str) -> list[str]:
    """Ask the model for example questions that fit an uploaded database."""
    reply = generate(f"Database schema:\n\n{schema_text}", SUGGEST_PROMPT, temperature=0.4)
    lines = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip() for line in reply.splitlines()]
    return [line for line in lines if len(line) > 8][:4]


if __name__ == "__main__":
    # Quick manual test:  python -m src.sql_generator "question 1" "question 2"
    # Every query goes through the safety layer (validator + limits) before running.
    import sys

    from src.database import connect_readonly, read_schema, schema_to_text
    from src.executor import run_query

    conn = connect_readonly()
    schema = schema_to_text(read_schema(conn))
    for q in sys.argv[1:]:
        result = generate_sql(q, schema)
        print(f"Q: {q}")
        if result.sql is None:
            print(f"   cannot answer: {result.explanation}\n")
            continue
        print(f"SQL:\n{result.sql}")
        try:
            out = run_query(conn, result.sql)
            print(out.data.head(5).to_string(index=False))
            print(f"   ({len(out.data)} rows{', truncated' if out.truncated else ''}, {out.seconds:.3f}s)\n")
        except Exception as e:
            print(f"   BLOCKED/FAILED: {type(e).__name__}: {e}\n")
