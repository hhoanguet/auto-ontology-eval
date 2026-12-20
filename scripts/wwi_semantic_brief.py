"""Render the WWI semantic layer as one text brief for an agent's system prompt (arm B1).

    .venv/bin/python -I scripts/wwi_semantic_brief.py [--out datasets/wwi_vn200/semantic/brief.md]

The brief has three parts, all taken from the layer:
- the ontology (wwi_retail.ttl): data range, business concepts with their
  definitions, synonyms and rules, and the relations between concepts;
- the metrics from catalog.json, each with label, synonyms, unit, the date it
  is counted by, and its Postgres SQL;
- the calculated fields as SQL expressions.

Deprecated concepts are left out. The agent still writes its own SQL; the
brief tells it which definitions are agreed.
"""

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEM = ROOT / "datasets/wwi_vn200/semantic"

HEADER = """\
## Lớp ngữ nghĩa WWI (đã chứng nhận)

Các định nghĩa dưới đây là định nghĩa nghiệp vụ đã thống nhất cho dữ liệu WWI trong schema gold.
Khi câu hỏi hỏi một chỉ số có trong danh sách, hãy dùng đúng công thức SQL của chỉ số đó
(chỉ thay kỳ, bộ lọc, cách nhóm).
Chọn cột ngày lọc kỳ theo sự kiện mà câu hỏi gắn với kỳ đó (đặt, xuất hóa đơn, hẹn giao, giao xong, nhận
hàng, tất toán...): lấy cột ngày của sự kiện ấy trong "Ngày khác" của chỉ số, thay cho ngày mặc định
(không lọc thêm theo ngày mặc định; cột thời điểm thì so theo ::date). Chỉ dùng ngày mặc định khi câu hỏi
không gắn kỳ với sự kiện nào khác. Khi câu hỏi dùng một từ đồng nghĩa, hiểu theo khái niệm tương ứng.
Trong SQL mẫu, :start và :end là ngày đầu và cuối kỳ (cả hai đầu), f là bảng fact của chỉ số.
"""


def parse_ttl(text: str) -> dict[str, dict[str, list[str]]]:
    """Minimal Turtle reader for this file: one subject per blank-line block."""
    nodes: dict[str, dict[str, list[str]]] = {}
    for block in text.split("\n\n"):
        lines = [ln for ln in block.strip().splitlines() if ln and not ln.startswith("@prefix")]
        if not lines:
            continue
        m = re.match(r"<([^>]+)>\s+(.*)", lines[0])
        if not m:
            continue
        subject, rest = m.groups()
        props = nodes.setdefault(subject, {})
        for stmt in [rest] + [ln.strip() for ln in lines[1:]]:
            stmt = stmt.rstrip(" ;.")
            p = re.match(r"(\S+)\s+(.*)", stmt)
            if not p:
                continue
            pred, obj = p.groups()
            if pred == "a":
                pred = "rdf:type"
            lit = re.match(r'"(.*)"(?:@\w+|\^\^\S+)?$', obj, re.S)
            props.setdefault(pred, []).append(lit.group(1) if lit else obj.strip("<>"))
    return nodes


def clean(s: str) -> str:
    return " ".join(s.split())


def scope_line(nodes) -> str:
    onto = next(v for v in nodes.values() if "owl:Ontology" in v.get("rdf:type", []))
    return f"{clean(onto['rdfs:label'][0])}: {clean(onto['dcterms:description'][0])}."


def _labels(nodes) -> dict[str, str]:
    return {k: clean(v.get("rdfs:label", [k.rsplit("/", 1)[-1]])[0]) for k, v in nodes.items()}


def _deprecated(nodes, iri) -> bool:
    return nodes.get(iri, {}).get("dmp:status", [""])[0] == "deprecated"


def concepts(nodes) -> list[tuple[str, str]]:
    """(concept label, its glossary line), deprecated concepts left out."""
    label = _labels(nodes)
    classes = {k: v for k, v in nodes.items() if "owl:Class" in v.get("rdf:type", []) and "skos:definition" in v}
    out = []
    for iri, c in sorted(classes.items(), key=lambda kv: label[kv[0]]):
        if _deprecated(nodes, iri):
            continue
        parent = c.get("rdfs:subClassOf", [None])[0]
        line = f"- **{label[iri]}**"
        if parent and parent in classes:
            line += f" (là một {label[parent]})"
        line += f": {clean(c['skos:definition'][0])}"
        if c.get("dcterms:description"):
            line += f" {clean(c['dcterms:description'][0])}"
        out.append((label[iri], line))
    return out


def relations(nodes) -> list[tuple[str, str, str]]:
    """(domain label, relation line, range label) between concepts in use."""
    label = _labels(nodes)
    out = []
    for iri, p in sorted(nodes.items(), key=lambda kv: label[kv[0]]):
        if "owl:ObjectProperty" in p.get("rdf:type", []) and p.get("rdfs:domain") and p.get("rdfs:range"):
            d, r = p["rdfs:domain"][0], p["rdfs:range"][0]
            if _deprecated(nodes, d) or _deprecated(nodes, r):
                continue
            out.append((label.get(d, d), f"- {label.get(d, d)} — {label[iri]} → {label.get(r, r)}", label.get(r, r)))
    return out


def ontology_part(nodes) -> list[str]:
    out = [f"### Phạm vi\n{scope_line(nodes)}\n", "### Khái niệm"]
    out += [line for _, line in concepts(nodes)]
    out.append("\n### Quan hệ")
    out += [line for _, line, _ in relations(nodes)]
    return out


def table_dates(cat) -> dict[str, dict[str, str]]:
    """Each fact table's date columns, with their descriptions from the layer."""
    dates: dict[str, dict[str, str]] = {}
    for m in cat["metrics"].values():
        dates.setdefault(m["base"], {}).update(m.get("other_dates", {}))
    return dates


def date_line(table: str, cols: dict[str, str]) -> str:
    return f"- {table}: " + "; ".join(f"{c} ({d})" if d else c for c, d in cols.items())


def metric_lines(name: str, m: dict) -> list[str]:
    head = f"- `{name}` — {clean(m['label'] or name)}"
    if m.get("unit"):
        head += f" ({m['unit']})"
    if m["synonyms"]:
        head += f"; còn gọi: {', '.join(m['synonyms'])}"
    out = [head]
    if m["description"]:
        out.append(f"  - {clean(m['description'])}")
    if "BETWEEN :start" in m["sql"] and m["sql"].startswith("SELECT"):
        out.append(f"  - Kỳ tính theo (mặc định): {m['base']}.{m['date']}")
        if m.get("other_dates"):
            out.append(f"  - Ngày khác: {', '.join(m['other_dates'])}")
    out.append(f"  - SQL: `{m['sql']}`")
    if m["note"]:
        out.append(f"  - Lưu ý: {m['note']}")
    return out


def field_line(name: str, f: dict) -> str:
    line = f"- `{name}` — {clean(f['label'] or '')}: `{f['sql']}`"
    if f["join"]:
        line += f" (cần `{f['join']}`)"
    return line


def catalog_part(cat) -> list[str]:
    out = ["\n### Cột ngày của các bảng fact"]
    out += [date_line(t, cols) for t, cols in sorted(table_dates(cat).items()) if cols]
    out += ["\n### Chỉ số", cat["stock_group_note"]]
    by_model: dict[str, list] = {}
    for name, m in cat["metrics"].items():
        by_model.setdefault(m["model"], []).append((name, m))
    for model, items in sorted(by_model.items()):
        out.append(f"\n#### {model}")
        for name, m in items:
            out += metric_lines(name, m)
    out.append("\n### Trường tính toán (biểu thức trên bảng f)")
    out += [field_line(name, f) for name, f in cat["calculated_fields"].items()]
    return out


def load() -> tuple[dict, dict]:
    nodes = parse_ttl((SEM / "source/wwi_retail.ttl").read_text())
    cat = json.loads((SEM / "catalog.json").read_text())
    return nodes, cat


def build() -> str:
    nodes, cat = load()
    return HEADER + "\n" + "\n".join(ontology_part(nodes) + catalog_part(cat)) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=SEM / "brief.md")
    args = ap.parse_args()
    text = build()
    args.out.write_text(text)
    print(f"{len(text):,} characters -> {args.out}")
