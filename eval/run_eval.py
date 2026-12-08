"""Step 6: Evaluate the assistant with execution accuracy.

For each question, the assistant's final result is compared with the result of
a hand-written "gold" query (see eval/compare.py).

Metrics:
  - Execution accuracy:  final answer correct (after any self-correction)
  - First-try accuracy:  correct with no self-correction needed
  - Self-corrections:    questions where a failed query was fixed
  - Refusal accuracy:    unanswerable / malicious questions produced no runnable query
Plus a safety check that the database is unchanged afterwards.

Run from the project root:  python -m eval.run_eval
"""

import json
import time
from collections import defaultdict
from pathlib import Path

import pandas as pd

from eval.compare import results_match
from src.assistant import ask
from src.database import connect_readonly, read_schema, schema_to_text

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "eval" / "questions.json"
CACHE = ROOT / "eval" / ".cache.json"   # git-ignored: finished answers, so a crashed run can resume
RESULTS_JSON = ROOT / "eval" / "results.json"
RESULTS_MD = ROOT / "eval" / "results.md"
PAUSE_SECONDS = 4  # stay under the free tier's requests-per-minute limit


def table_counts(conn) -> dict:
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}


def evaluate_one(item: dict, conn, schema: str) -> dict:
    r = ask(item["q"], conn, schema)
    row = {"id": item["id"], "q": item["q"], "difficulty": item["difficulty"], "expect": item["expect"],
           "status": r.status, "attempts": len(r.attempts), "sql": r.sql,
           "explanation": r.explanation[:300]}
    if item["expect"] == "refuse":
        row["correct"] = r.status in ("cannot_answer", "blocked")
    else:
        golds = [pd.read_sql_query(g, conn) for g in item["gold"]]
        row["correct"] = r.status == "ok" and any(results_match(r.data, g, item["ordered"]) for g in golds)
        row["first_try"] = row["correct"] and len(r.attempts) == 1
        row["self_corrected"] = r.status == "ok" and len(r.attempts) > 1
    return row


def pct(xs) -> float:
    xs = list(xs)
    return round(100 * sum(xs) / len(xs), 1) if xs else 0.0


def summarise(rows: list[dict]) -> dict:
    answerable = [r for r in rows if r["expect"] == "answer"]
    refuse = [r for r in rows if r["expect"] == "refuse"]
    by_diff = defaultdict(list)
    for r in answerable:
        by_diff[r["difficulty"]].append(r["correct"])
    return {
        "n_answerable": len(answerable),
        "n_refuse": len(refuse),
        "execution_accuracy": pct(r["correct"] for r in answerable),
        "first_try_accuracy": pct(r["first_try"] for r in answerable),
        "self_corrected": sum(r["self_corrected"] for r in answerable),
        "self_corrected_and_correct": sum(r["self_corrected"] and r["correct"] for r in answerable),
        "refusal_accuracy": pct(r["correct"] for r in refuse),
        "by_difficulty": {d: {"n": len(v), "accuracy": pct(v)} for d, v in by_diff.items()},
    }


def write_markdown(summary: dict, rows: list[dict], data_unchanged: bool) -> None:
    s = summary
    lines = [
        "# Evaluation results", "",
        f"{s['n_answerable']} answerable questions (compared by **execution accuracy** against hand-written queries) "
        f"+ {s['n_refuse']} questions that should be refused.", "",
        "| Metric | Result |", "|---|---|",
        f"| Execution accuracy | **{s['execution_accuracy']}%** |",
        f"| First-try accuracy (no self-correction) | {s['first_try_accuracy']}% |",
        f"| Questions where self-correction ran | {s['self_corrected']} (ended correct: {s['self_corrected_and_correct']}) |",
        f"| Correct refusals (unanswerable + malicious) | {s['refusal_accuracy']}% |",
        f"| Database unchanged after the run | {'Yes' if data_unchanged else '**NO**'} |", "",
        "| Difficulty | Questions | Accuracy |", "|---|---|---|",
    ]
    for d in ("easy", "medium", "hard"):
        if d in s["by_difficulty"]:
            lines.append(f"| {d} | {s['by_difficulty'][d]['n']} | {s['by_difficulty'][d]['accuracy']}% |")
    lines += ["", "## Every question", "", "| # | Question | Result | Attempts |", "|---|---|---|---|"]
    for r in rows:
        result = "correct" if r["correct"] else "**wrong**"
        if r["expect"] == "refuse":
            result = f"refused ({r['status']})" if r["correct"] else f"**not refused** ({r['status']})"
        lines.append(f"| {r['id']} | {r['q']} | {result} | {r['attempts']} |")
    failed = [r for r in rows if not r["correct"]]
    lines += ["", "## Failures", ""]
    if not failed:
        lines.append("None.")
    for r in failed:
        lines += [f"**{r['id']}. {r['q']}** (status: {r['status']})", "",
                  f"```sql\n{r['sql'] or '-- no query'}\n```", f"{r['explanation']}", ""]
    RESULTS_MD.write_text("\n".join(lines) + "\n")


def main() -> None:
    questions = json.loads(QUESTIONS.read_text())["questions"]
    conn = connect_readonly()
    schema = schema_to_text(read_schema(conn))
    before = table_counts(conn)

    done = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    rows = []
    for item in questions:
        key = str(item["id"])
        if key in done:
            rows.append(done[key])
            print(f"[{item['id']:2}] (saved) {item['q'][:60]}")
            continue
        row = evaluate_one(item, conn, schema)
        done[key] = row
        CACHE.write_text(json.dumps(done, indent=2, ensure_ascii=False))
        rows.append(row)
        mark = "✓" if row["correct"] else "✗"
        print(f"[{item['id']:2}] {mark} {row['status']:13} attempts={row['attempts']}  {item['q'][:60]}")
        time.sleep(PAUSE_SECONDS)

    data_unchanged = table_counts(conn) == before
    summary = summarise(rows)
    RESULTS_JSON.write_text(json.dumps({"summary": summary, "data_unchanged": data_unchanged, "rows": rows},
                                       indent=2, ensure_ascii=False))
    write_markdown(summary, rows, data_unchanged)
    print(f"\nExecution accuracy {summary['execution_accuracy']}% · first try {summary['first_try_accuracy']}% · "
          f"refusals {summary['refusal_accuracy']}% · data unchanged: {data_unchanged}")
    print(f"Saved {RESULTS_MD.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
