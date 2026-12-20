"""Build the search index for arm B2: the WWI semantic layer as retrievable chunks.

    .venv/bin/python -I scripts/wwi_semantic_index.py [--out output/semantic-index/wwi_b2.json]

B2 gives the agent the same content as the B1 brief, but through a
``semantic_search`` tool instead of the whole brief in its system prompt. Only
the usage rules and the data range stay in the prompt. One chunk per:
- concept: its glossary line and the relations it takes part in;
- metric: the same lines as in the brief, plus the date columns of its table
  with their descriptions (the brief lists those once, in a separate section);
- calculated field;
- the stock-group filtering note.

Retrieval follows Auto Ontology's: embed, then rerank. Each chunk has a short
``key`` (name, label, synonyms, description; no SQL or date notes), embedded
with EMBED_MODEL from .env. A search takes the closest keys and reranks them
with RERANK_MODEL, returning the full chunk text. The output holds the prompt
text, the models and the chunks with their keys and vectors; the LangChain
agent reads it with --semantic-index.
"""

import argparse
import json
import sys
from pathlib import Path

from openai import OpenAI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import wwi_semantic_brief as B  # noqa: E402

PROMPT = """\
## Lớp ngữ nghĩa WWI (đã chứng nhận)

Dữ liệu WWI trong schema gold có một lớp ngữ nghĩa đã chứng nhận: khái niệm nghiệp vụ (định nghĩa, từ đồng
nghĩa, quy tắc), quan hệ, chỉ số kèm công thức SQL và cột ngày, trường tính toán. Tra nó bằng công cụ
semantic_search trước khi viết SQL, với lời tìm bằng từ nghiệp vụ (tên chỉ số, khái niệm, từ trong câu hỏi);
tra lại khi kết quả còn thiếu.
Khi câu hỏi hỏi một chỉ số tìm thấy, hãy dùng đúng công thức SQL của chỉ số đó (chỉ thay kỳ, bộ lọc, cách nhóm).
Chọn cột ngày lọc kỳ theo sự kiện mà câu hỏi gắn với kỳ đó (đặt, xuất hóa đơn, hẹn giao, giao xong, nhận
hàng, tất toán...): lấy cột ngày của sự kiện ấy trong "Ngày khác" của chỉ số, thay cho ngày mặc định
(không lọc thêm theo ngày mặc định; cột thời điểm thì so theo ::date). Chỉ dùng ngày mặc định khi câu hỏi
không gắn kỳ với sự kiện nào khác. Khi câu hỏi dùng một từ đồng nghĩa, hiểu theo khái niệm tương ứng.
Trong SQL mẫu, :start và :end là ngày đầu và cuối kỳ (cả hai đầu), f là bảng fact của chỉ số.

### Phạm vi
{scope}
"""


def chunks(nodes: dict, cat: dict) -> list[dict]:
    out = []
    rels = B.relations(nodes)
    for label, line in B.concepts(nodes):
        mine = [r for d, r, g in rels if label in (d, g)]
        text = "Khái niệm\n" + line + ("\nQuan hệ:\n" + "\n".join(mine) if mine else "")
        out.append({"id": f"concept:{label}", "key": line.replace("**", "").lstrip("- "), "text": text})
    dates = B.table_dates(cat)
    for name, m in cat["metrics"].items():
        lines = [f"Chỉ số ({m['model']})"] + B.metric_lines(name, m)
        cols = {m["date"]: ""} | dates.get(m["base"], {}) if "::" not in m["date"] else dates.get(m["base"], {})
        if any(cols.values()):
            lines.append(f"  - Cột ngày của {m['base']}:")
            lines += [f"    - {c}: {d}" for c, d in cols.items() if d]
        key = " ".join(x.strip().lstrip("- ") for x in B.metric_lines(name, m)[:2] if not x.strip().startswith("- Kỳ"))
        out.append({"id": f"metric:{name}", "key": key.replace("`", ""), "text": "\n".join(lines)})
    for name, f in cat["calculated_fields"].items():
        key = f"{name} — {B.clean(f['label'] or '')}: {B.clean(f.get('description') or '')}"
        out.append({"id": f"field:{name}", "key": key, "text": "Trường tính toán (biểu thức trên bảng f)\n" + B.field_line(name, f)})
    note = "Lọc theo nhóm hàng (stock group, ngành hàng, danh mục hàng)"
    out.append({"id": "note:stock_group", "key": note, "text": note + "\n" + cat["stock_group_note"]})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "output/semantic-index/wwi_b2.json")
    ap.add_argument("--env", type=Path, default=ROOT / ".env")
    args = ap.parse_args()
    env = dict(
        line.split("=", 1)
        for line in args.env.read_text().splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    nodes, cat = B.load()
    items = chunks(nodes, cat)
    client = OpenAI(base_url=env["DEFAULT_MODELS_ENDPOINT"].strip(), api_key=env["DEFAULT_MODELS_API_KEY"].strip())
    model = env["EMBED_MODEL"].strip()
    resp = client.embeddings.create(model=model, input=[c["key"] for c in items])
    for c, e in zip(items, resp.data):
        c["vector"] = e.embedding
    args.out.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "prompt": PROMPT.format(scope=B.scope_line(nodes)),
        "embed_model": model,
        "rerank_model": env["RERANK_MODEL"].strip(),
        "rerank_endpoint": env["RERANK_ENDPOINT"].strip(),
        "chunks": items,
    }
    args.out.write_text(json.dumps(doc, ensure_ascii=False))
    sizes = [len(c["text"]) for c in items]
    print(f"{len(items)} chunks ({min(sizes)}–{max(sizes)} chars, {len(items[0]['vector'])}-d, {model}) -> {args.out}")


if __name__ == "__main__":
    main()
