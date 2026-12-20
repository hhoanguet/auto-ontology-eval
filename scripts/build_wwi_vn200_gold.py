"""Build the wwi_vn200_gold benchmark: wwi_vn200's questions over the wwi_gold database.

    .venv/bin/python -I scripts/build_wwi_vn200_gold.py

main.py routes each question to the connector its db_id names, and ingest
reads a database's metadata.json by benchmark and database name. This writes:

- datasets/wwi_vn200_gold/evaluation.json: wwi_vn200's questions with
  db_id "wwi_gold";
- datasets/wwi_vn200_gold/wwi_gold/metadata.json: the table and column
  descriptions stored as comments in wwi_gold (datasets/wwi_vn200/gold_setup.sql).
  Auto Ontology's ingest does not read Postgres comments, so without this file
  its catalog would lack the descriptions the LangChain arms see.

Answers and scoring stay with datasets/wwi_vn200/answer_key.json.
"""

import json
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "datasets/wwi_vn200/evaluation.json"
OUT = ROOT / "datasets/wwi_vn200_gold"
DATABASE = "wwi_gold"
SCHEMA = "gold"

COMMENTS = """
SELECT c.relname, obj_description(c.oid, 'pg_class'), a.attname, col_description(c.oid, a.attnum)
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE n.nspname = %s AND c.relkind IN ('r', 'v', 'm')
ORDER BY c.relname, a.attnum
"""


def main() -> None:
    env = dict(
        line.split("=", 1)
        for line in (ROOT / ".env").read_text().splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    items = json.loads(SRC.read_text())
    for item in items:
        item["db_id"] = DATABASE
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "evaluation.json").write_text(json.dumps(items, ensure_ascii=False, indent=1) + "\n")

    dsn = dict(host=env["POSTGRES_HOST"].strip(), port=int(env.get("POSTGRES_PORT", "5432")), user=env["POSTGRES_USER"].strip(),
               password=env["POSTGRES_PASSWORD"].strip(), dbname=DATABASE)
    meta: dict[str, dict] = {}
    with psycopg.connect(**dsn) as c:
        for table, table_desc, column, column_desc in c.execute(COMMENTS, (SCHEMA,)):
            entry = meta.setdefault(table, {"description": table_desc or "", "columns": []})
            if column_desc:
                entry["columns"].append({"name": column, "description": column_desc})
    (OUT / DATABASE).mkdir(exist_ok=True)
    (OUT / DATABASE / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n")
    print(f"{len(items)} questions; metadata for {len(meta)} tables, "
          f"{sum(1 for t in meta.values() if t['description'])} table and "
          f"{sum(len(t['columns']) for t in meta.values())} column descriptions -> {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
