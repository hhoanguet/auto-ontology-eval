"""Load the WWI semantic layer into an Auto Ontology catalog as certified SQL definitions (arm B3).

    POSTGRES_DATABASE=<catalog> CONNECTION_STRINGS=<.../wwi_gold> \\
        uv run python scripts/load_wwi_semantic_ao.py [--dry-run]

Run after the catalog has ingested and compiled wwi_gold (main.py
--database-name wwi_vn200_gold --skip-eval). Each of the 87 metrics and 21
calculated fields in datasets/wwi_vn200/semantic/catalog.json becomes a
SqlAttribute ("definition") on the Term of its base table, created through
Auto Ontology's own service and then certified, so the agent sees it marked
[certified] and is told to compute that measure the way its SQL does.

Auto Ontology's catalog has no place for the layer's concepts, relations or
data range that the agent would see in full (a table or term description is
shown cut to 160 characters), so B3 carries the metrics and calculated fields
only. The definitions are written to fit what the agent is shown:
- the SQL (shown up to 500 characters) is runnable: a metric's period filter is
  kept on its date column with an example period, and the table's other date
  columns are named in a leading comment;
- the description (shown up to 160 characters) starts with the label, unit and
  synonyms, then the layer's description and note.

--dry-run builds the definitions and runs each SQL on wwi_gold, writing
nothing to the catalog.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "datasets/wwi_vn200/semantic/catalog.json"
EXAMPLE = {"start": "2015-01-01", "end": "2015-12-31", "month_start": "2016-04-01", "as_of": "2016-05-31"}


def clean(s: str | None) -> str:
    return " ".join((s or "").split())


def bind_example(sql: str) -> str:
    for k in sorted(EXAMPLE, key=len, reverse=True):
        sql = sql.replace(f":{k}", f"'{EXAMPLE[k]}'")
    return sql


def metric_definition(name: str, m: dict) -> dict:
    """Name, description and runnable SQL for one metric."""
    sql = m["sql"]
    lines = []
    if f"FROM {m['base']} f" in sql and "BETWEEN :start" in sql:
        lines.append(f"-- Kỳ: lọc theo f.{m['date']} (ví dụ năm 2015; thay theo kỳ câu hỏi)")
        if m.get("other_dates"):
            lines.append(f"-- Ngày khác của bảng, dùng khi câu hỏi gắn kỳ với sự kiện đó: {', '.join(m['other_dates'])}")
    elif ":" in re.sub(r"::\w+", "", sql):
        lines.append("-- Ví dụ với kỳ cụ thể; thay ngày theo câu hỏi")
    sql = bind_example(sql)
    if name == "revenue_bill_to":
        # Same aggregate as revenue; what differs is the customer it is grouped by.
        sql = sql.replace("SELECT SUM(", "SELECT f.bill_to_customer_id, SUM(", 1) + " GROUP BY f.bill_to_customer_id"
    sql = re.sub(r"<điều kiện [^>]+>", "TRUE", sql)
    head = clean(m["label"] or name) + (f" ({m['unit']})" if m.get("unit") else "")
    if m["synonyms"]:
        head += f"; còn gọi: {', '.join(m['synonyms'])}"
    desc = ". ".join(x.rstrip(".") for x in (head, clean(m["description"]), clean(m["note"])) if x)
    return {"kind": "metric", "name": name, "table": m["base"].split(".")[1], "description": desc,
            "sql": "\n".join(lines + [sql])}


def field_definition(name: str, f: dict) -> dict:
    table, column = name.split(".")
    sql = f"SELECT {f['sql']} AS {column} FROM gold.{table} f {f['join']}".strip()
    desc = ". ".join(x.rstrip(".") for x in (clean(f["label"]), clean(f.get("description"))) if x)
    return {"kind": "field", "name": column, "table": table, "description": desc, "sql": sql}


def definitions() -> list[dict]:
    cat = json.loads(CATALOG.read_text())
    out = [metric_definition(n, m) for n, m in cat["metrics"].items()]
    out += [field_definition(n, f) for n, f in cat["calculated_fields"].items()]
    return out


def dry_run(defs: list[dict]) -> None:
    import psycopg

    env = dict(
        line.split("=", 1)
        for line in (ROOT / ".env").read_text().splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    dsn = dict(host=env["POSTGRES_HOST"].strip(), port=int(env.get("POSTGRES_PORT", "5432")),
               user=env["POSTGRES_USER"].strip(), password=env["POSTGRES_PASSWORD"].strip(), dbname="wwi_gold")
    bad = 0
    with psycopg.connect(**dsn, autocommit=True) as c:
        for d in defs:
            try:
                c.execute(f"SELECT * FROM ({d['sql'].split(chr(10))[-1]}) q LIMIT 1").fetchall()
            except Exception as e:
                bad += 1
                print(f"FAIL {d['kind']} {d['name']}: {str(e).splitlines()[0]}")
    seen: dict[tuple, str] = {}
    for d in defs:
        k = (d["table"], re.sub(r"\s+", " ", d["sql"].split("\n")[-1]).lower())
        if k in seen:
            print(f"DUPLICATE SQL on {d['table']}: {seen[k]} and {d['name']}")
        seen[k] = d["name"]
    names = [d["name"] for d in defs]
    for n in {n for n in names if names.count(n) > 1}:
        print(f"DUPLICATE NAME {n}")
    longest = max(defs, key=lambda d: len(d["sql"]))
    print(f"{len(defs)} definitions, {bad} failed to run; longest SQL {len(longest['sql'])} chars ({longest['name']})")


def load(defs: list[dict]) -> None:
    from auto_ontology_eval.env import load_env

    load_env()
    import psycopg
    from auto_ontology.dal.terms import get_term_record_for_table
    from auto_ontology.server.sql_attributes.service import (
        SqlAttributeNameConflict,
        create_sql_attribute,
        update_sql_attribute,
    )

    dsn = dict(host=os.environ["POSTGRES_HOST"], port=int(os.environ.get("POSTGRES_PORT", "5432")),
               user=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"],
               dbname=os.environ["POSTGRES_DATABASE"])
    with psycopg.connect(**dsn) as c:
        table_ids = dict(c.execute(
            "SELECT t.name, t.id FROM catalog_table t JOIN catalog_schema s ON s.id = t.schema_id"
            " JOIN catalog_database d ON d.id = s.database_id WHERE d.name = 'wwi_gold' AND s.name = 'gold'"
        ).fetchall())
    created = certified = 0
    for d in defs:
        term = get_term_record_for_table(table_ids[d["table"]])
        if term is None:
            sys.exit(f"no Term represents gold.{d['table']}; compile the catalog first")
        name = d["name"]
        try:
            row = create_sql_attribute(name=name, description=d["description"], expression=d["sql"], term_id=term["id"])
        except SqlAttributeNameConflict:
            name = f"{d['name']} ({d['table']})"
            row = create_sql_attribute(name=name, description=d["description"], expression=d["sql"], term_id=term["id"])
        created += 1
        if update_sql_attribute(attr_id=row["id"], certified=True) is not None:
            certified += 1
        print(f"{d['kind']:6} {name:40} -> {term['name']}")
    print(f"created {created}, certified {certified} of {len(defs)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    defs = definitions()
    dry_run(defs) if args.dry_run else load(defs)
