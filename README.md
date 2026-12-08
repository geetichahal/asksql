# Natural Language → SQL Assistant

Ask questions about a database in plain English ("Which 5 artists earned the most revenue?") and get back the SQL query, the results table, and a chart. Generated queries are validated so that only safe, read-only queries are ever executed.

> 🚧 Work in progress — being built step by step.

## How it works

1. **Schema** – read tables, columns, foreign keys and sample rows into a compact description for the LLM ✅
2. **Generate** – Gemini writes a SQLite query from the question + schema, or replies CANNOT_ANSWER when the data does not exist ✅
3. **Validate** – parse the SQL with `sqlglot`; allow only a single `SELECT`, enforce a row limit
4. **Execute** – run on a read-only database connection ✅ (connection is read-only)
5. **Self-correct** – if the query fails, send the error back to the LLM to fix it
6. **UI** – Streamlit app showing the SQL, results and an automatic chart

## Safety: defence in depth

| Layer | Blocks |
|---|---|
| Read-only connection (`mode=ro`) | Any write (`DELETE`, `DROP`, `INSERT`...) at the database level ✅ |
| SQL parser validation | Non-`SELECT` statements and multiple statements, before execution |
| Row limit | Huge result sets |

## Sample database

[Chinook](https://github.com/lerocha/chinook-database) (MIT license): a digital music store with 11 tables: artists, albums, tracks, genres, playlists, customers, employees, invoices.

## Tech stack

Python · Google Gemini API · SQLite · sqlglot · pandas · Streamlit

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then add your Gemini API key
```

Print the schema description the LLM will see:

```bash
python -m src.database
```

Generate and run SQL for questions (needs your API key in `.env`):

```bash
python -m src.sql_generator "Which 5 artists earned the most revenue?"
```

### Example

```
Q: Which 5 artists earned the most revenue?
SQL:
SELECT ar.Name AS artist_name,
       ROUND(SUM(il.UnitPrice * il.Quantity), 2) AS total_revenue
FROM Artist ar
JOIN Album al ON ar.ArtistId = al.ArtistId
JOIN Track t ON al.AlbumId = t.AlbumId
JOIN InvoiceLine il ON t.TrackId = il.TrackId
GROUP BY ar.ArtistId, ar.Name
ORDER BY total_revenue DESC
LIMIT 5

 artist_name  total_revenue
 Iron Maiden         138.60
          U2         105.93
   Metallica          90.09

Q: What is the average salary of employees?
   cannot answer: Salary information is not available in the employee table schema.
```
