"""Build the WWI semantic catalog (metrics and calculated fields as Postgres SQL) and check it.

    .venv/bin/python -I scripts/build_wwi_semantic.py            # build catalog.json
    .venv/bin/python -I scripts/build_wwi_semantic.py --check    # build, then check on wwi_gold

Reads the layer from datasets/wwi_vn200/semantic/source (OSSIE models), takes
labels, descriptions, units, synonyms and concepts from it, and the SQL from
scripts/wwi_semantic_sql.py. The build fails if a metric or calculated field of
the layer has no translation, or a translation has no metric.

--check runs every metric over the whole data range and every calculated field
on a few rows of wwi_gold, then recomputes answer-key values: each CHECKS entry
is a question whose answer is one metric over one period.
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import wwi_semantic_sql as T  # noqa: E402

SRC = ROOT / "datasets/wwi_vn200/semantic/source"
OUT = ROOT / "datasets/wwi_vn200/semantic/catalog.json"
KEY = ROOT / "datasets/wwi_vn200/answer_key.json"

WHOLE = {"start": "2013-01-01", "end": "2016-05-31", "as_of": "2016-05-31", "month_start": "2016-05-01"}
Y = lambda y: {"start": f"{y}-01-01", "end": f"{y}-12-31"}  # noqa: E731

# (qid, metric, params, extra condition on f, date column override)
CHECKS = [
    ("Q004", "order_count", WHOLE, "", None),
    ("Q005", "invoice_count", WHOLE, "", None),
    ("Q009", "po_count", WHOLE, "", None),
    ("Q022", "revenue", Y(2015), "", None),
    ("Q023", "revenue_inc_tax", Y(2015), "", None),
    ("Q024", "gross_profit", Y(2014), "", None),
    ("Q025", "gross_margin", WHOLE, "", None),
    ("Q026", "backordered_order_count", WHOLE, "", None),
    ("Q027", "backorder_rate", WHOLE, "", None),
    ("Q029", "original_order_count", Y(2015), "", None),
    ("Q030", "original_order_count", Y(2016), "", None),
    ("Q031", "backordered_order_count", Y(2015), "", None),
    ("Q032", "on_time_rate", {"start": "2013-01-01", "end": "2016-12-31"}, "", None),
    ("Q035", "short_pick_line_rate", WHOLE, "", None),
    ("Q036", "pick_fill_rate", WHOLE, "", None),
    ("Q037", "delivered_count", WHOLE, "", None),
    ("Q038", "tax_amount", Y(2015), "", None),
    ("Q039", "cost_of_sales", Y(2015), "", None),
    ("Q040", "aov", Y(2015), "", None),
    ("Q041", "revenue_per_invoice", Y(2015), "", None),
    ("Q042", "quantity_sold", Y(2015), "", None),
    ("Q043", "revenue_per_customer", Y(2015), "", None),
    ("Q044", "ar_payment_received", Y(2015), "", None),
    ("Q045", "expected_amount_ex_tax", Y(2014), "", None),
    ("Q046", "gross_margin", {"start": "2016-01-01", "end": "2016-05-31"}, "", None),
    ("Q047", "revenue_by_order_date", {"start": "2015-12-01", "end": "2015-12-31"}, "", None),
    ("Q049", "ar_invoiced_amount", WHOLE, "f.customer_id = 1", None),
    ("Q050", "revenue", WHOLE, "f.customer_id = 1", None),
    ("Q054", "order_count", {"start": "2016-03-01", "end": "2016-03-31"}, "", None),
    ("Q055", "revenue_by_order_date", Y(2015), "", None),
    ("Q117", "quantity_on_hand", WHOLE, "", None),
    ("Q118", "stock_value_at_cost", WHOLE, "", None),
    ("Q119", "items_below_reorder", WHOLE, "", None),
    ("Q120", "ar_open_balance", WHOLE, "", None),
    ("Q121", "po_fill_rate", WHOLE, "", None),
    ("Q122", "gross_margin", Y(2015), "", None),
    ("Q126", "on_time_rate", Y(2016), "", None),
    ("Q127", "short_pick_line_rate", Y(2015), "", None),
    ("Q128", "backorder_rate", Y(2015), "", None),
    ("Q134", "po_fill_rate", Y(2016), "", None),
    ("Q137", "revenue_yoy", Y(2015), "", None),
    ("Q138", "revenue", Y(2016), "", None),
    ("Q146", "revenue_yoy", Y(2014), "", None),
    ("Q147", "revenue_mom", {"month_start": "2016-04-01"}, "", None),
    ("Q179", "ap_open_balance", WHOLE, "", None),
    ("Q181", "ar_invoiced_amount", Y(2015), "", None),
    ("Q182", "cost_of_sales", Y(2014), "", None),
    ("Q183", "gross_margin", Y(2014), "", None),
    ("Q186", "revenue", {"start": "2016-01-01", "end": "2016-01-31"}, "", None),
    ("Q187", "backordered_order_count", Y(2016), "", None),
    ("Q188", "on_time_rate", Y(2015), "", None),
    ("Q189", "items_below_reorder", WHOLE, "", None),
    ("Q192", "aov", Y(2014), "", None),
    ("Q197", "collection_rate", Y(2015), "", None),
    ("Q198", "overdue_balance", WHOLE, "", None),
    ("Q199", "order_count", {"start": "2016-03-01", "end": "2016-03-31"}, "", "invoice_date"),
    ("Q200", "expected_amount_ex_tax", {"start": "2016-01-01", "end": "2016-01-31"}, "", "expected_delivery_date"),
    ("Q204", "below_reorder_rate", WHOLE, "", None),
    ("Q205", "invoiced_rate", WHOLE, "", None),
    ("Q206", "status_recorded_rate", WHOLE, "", None),
    ("Q208", "revenue_mom", {"month_start": "2016-02-01"}, "", None),
    ("Q211", "avg_receipt_lead_days", Y(2015), "", None),
]


def core(ext_list, vendor="DMP_CORE"):
    for x in ext_list:
        if x["vendor_name"] == vendor:
            return json.loads(x["data"])
    return {}


def split_synonyms(description):
    """Descriptions may end with a JSON list of synonyms: 'text ["a", "b"]'."""
    m = re.search(r'\s*(\[\s*"[^\]]*\])\s*$', description)
    if not m:
        return description.strip(), []
    try:
        return description[: m.start()].strip(), json.loads(m.group(1))
    except json.JSONDecodeError:
        return description.strip(), []


def build() -> dict:
    metrics, fields = {}, {}
    time_fields: dict[str, dict[str, str]] = {}  # table -> {date column: description}
    for f in sorted(SRC.glob("*.ossie.json")):
        d = json.loads(f.read_text())
        model = d["name"].replace("start_", "star_")
        for ds in d["datasets"]:
            for fl in ds["fields"]:
                if (fl.get("dimension") or {}).get("is_time"):
                    time_fields.setdefault(ds["name"], {})[fl["name"]] = " ".join((fl.get("description") or "").split())
                expr = fl["expression"]["dialects"][0]["expression"]
                if expr != fl["name"]:
                    fields[f"{ds['name']}.{fl['name']}"] = {
                        "model": model, "label": core(fl["custom_extensions"]).get("display_name"),
                        "description": fl.get("description", ""), "dmp_expr": " ".join(expr.split()),
                        "synonyms": (fl.get("ai_context") or {}).get("synonyms", []),
                    }
        for mt in d["metrics"]:
            c = core(mt["custom_extensions"])
            onto = core(mt["custom_extensions"], "DMP_ONTOLOGY").get("concepts", [])
            desc, syn = split_synonyms(mt.get("description", ""))
            metrics[mt["name"]] = {
                "model": model, "label": c.get("display_name"), "description": desc, "synonyms": syn,
                "unit": c.get("unit"), "status": c.get("status"),
                "concepts": [x["name"].strip() for x in onto],
                "dmp_expr": " ".join(c["definition"]["expr"].split()),
            }
    missing = sorted(set(metrics) - set(T.METRICS)) + sorted(set(fields) - set(T.FIELDS))
    extra = sorted(set(T.METRICS) - set(metrics)) + sorted(set(T.FIELDS) - set(fields))
    if missing or extra:
        sys.exit(f"translations out of step with the layer: missing {missing}, extra {extra}")
    for name, m in metrics.items():
        t = T.METRICS[name]
        m.update(base=f"gold.{t['base']}", date=t["date"], join=t["join"], note=t["note"])
        # The other dates the layer marks as time fields on the same table: a
        # question about another event (invoiced, delivered, due) filters by it.
        m["other_dates"] = {c: desc for c, desc in time_fields.get(t["base"], {}).items() if c != t["date"]}
        m["sql"] = t["query"] or (
            f"SELECT {t['sql']} FROM gold.{t['base']} f {t['join']} WHERE f.{t['date']} BETWEEN :start AND :end".replace("  ", " ")
            if "::" not in t["date"] else
            f"SELECT {t['sql']} FROM gold.{t['base']} f {t['join']} WHERE ({t['date'].replace('event_at', 'f.event_at')}) BETWEEN :start AND :end".replace("  ", " "))
    for name, fl in fields.items():
        expr, join = T.FIELDS[name]
        table = name.split(".")[0]
        fl.update(table=f"gold.{table}", sql=expr, join=join)
    catalog = {"source": "datasets/wwi_vn200/semantic/source", "stock_group_note": T.STOCK_GROUP_NOTE,
               "metrics": dict(sorted(metrics.items())), "calculated_fields": dict(sorted(fields.items()))}
    OUT.write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + "\n")
    print(f"{len(metrics)} metrics, {len(fields)} calculated fields -> {OUT.relative_to(ROOT)}")
    return catalog


def bind(sql: str, params: dict) -> str:
    sql = re.sub(r"<[^>]+>", "TRUE", sql)  # placeholder conditions (share metrics)
    for k in sorted(params, key=len, reverse=True):
        sql = sql.replace(f":{k}", f"'{params[k]}'")
    return sql


def vn_numbers(text: str) -> list[float]:
    out = []
    for s in re.findall(r"[-−+]?\d{1,3}(?:\.\d{3})+(?:,\d+)?|[-−+]?\d+(?:,\d+)?", text):
        out.append(float(s.replace("−", "-").replace(".", "").replace(",", ".")))
    return out


def check(catalog: dict) -> None:
    import psycopg

    env = dict(line.split("=", 1) for line in (ROOT / ".env").read_text().splitlines() if "=" in line and not line.startswith("#"))
    dsn = dict(host=env["POSTGRES_HOST"], port=int(env.get("POSTGRES_PORT", 5432)), user=env["POSTGRES_USER"],
               password=env["POSTGRES_PASSWORD"], dbname="wwi_gold")
    key = json.loads(KEY.read_text())
    bad = 0
    with psycopg.connect(**dsn, autocommit=True) as c:
        for name, m in catalog["metrics"].items():
            try:
                c.execute(bind(m["sql"], WHOLE)).fetchall()
            except Exception as e:
                bad += 1
                print(f"METRIC FAIL {name}: {str(e).splitlines()[0]}")
        for name, fl in catalog["calculated_fields"].items():
            try:
                c.execute(f"SELECT {fl['sql']} FROM {fl['table']} f {fl['join']} LIMIT 5").fetchall()
            except Exception as e:
                bad += 1
                print(f"FIELD FAIL {name}: {str(e).splitlines()[0]}")
        print(f"executed: {len(catalog['metrics'])} metrics, {len(catalog['calculated_fields'])} fields, {bad} failures")
        ok = 0
        for qid, name, params, where, date in CHECKS:
            t = T.METRICS[name]
            if t["query"]:
                sql = bind(t["query"], params)
            else:
                cond = f"f.{date or t['date']} BETWEEN :start AND :end" if "::" not in (date or t["date"]) else "TRUE"
                sql = bind(f"SELECT {t['sql']} FROM gold.{t['base']} f {t['join']} WHERE {cond}" + (f" AND {where}" if where else ""), params)
            got = c.execute(sql).fetchone()[0]
            got = float(got) if got is not None else None
            exp = vn_numbers(re.sub(r"\(.*?\)", "", key[qid]["answer"]) or key[qid]["answer"])
            exp = exp[0] if exp else None
            match = got is not None and exp is not None and abs(abs(got) - abs(exp)) <= max(0.0051, abs(exp) * 1e-9)
            ok += match
            if not match:
                print(f"MISMATCH {qid} {name}: got {got} expected {key[qid]['answer']}")
        print(f"answer-key checks: {ok}/{len(CHECKS)} match")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    cat = build()
    if args.check:
        check(cat)
