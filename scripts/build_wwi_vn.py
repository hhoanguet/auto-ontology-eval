"""Build the Vietnamese WWI Q&A dataset from the benchmark workbook.

    .venv/bin/python -I scripts/build_wwi_vn.py <workbook.xlsx> [--out datasets/wwi_vn200]

Reads sheets «Câu hỏi» (questions, key, semantic-support columns) and
«SQL đáp án» (gold-layer answer SQL, raw-schema trap SQL) and writes:

- evaluation.json: one task per question. The answer SQL targets the gold
  layer, not the raw database the arms query, so SQL is a placeholder and
  scoring is answer-based against answer_key.json.
- answer_key.json: per question the group, level, expected answer, tolerance,
  what arm B needs to know, the raw-schema trap, both SQLs, how arm B gets the
  answer from the semantic models, and whether the question is scored
  separately (out-of-scope "don't make up a number" questions, kept out of the
  group/level rates and the B − A difference).
"""

import argparse
import collections
import json
from pathlib import Path

import openpyxl


def cell(v) -> str:
    return "" if v is None else str(v).strip()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("workbook")
    ap.add_argument("--out", default="datasets/wwi_vn200")
    args = ap.parse_args()

    wb = openpyxl.load_workbook(args.workbook, read_only=True, data_only=True)
    rows = [r for r in wb["Câu hỏi"].iter_rows(values_only=True) if r and cell(r[0]).startswith("Q")]
    sql = {cell(r[0]): r for r in wb["SQL đáp án"].iter_rows(values_only=True) if r and cell(r[0]).startswith("Q")}

    def col(r, i):
        return cell(r[i]) if len(r) > i else ""

    evaluation, key = [], {}
    for r in rows:
        qid = cell(r[0])
        evaluation.append({
            "question_id": qid, "db_id": "WIDEWORLDIMPORTERS", "question": col(r, 3), "evidence": "",
            "SQL": "select 1", "difficulty": col(r, 2), "answer_raw": col(r, 4),
        })
        key[qid] = {
            "group": col(r, 1), "level": col(r, 2), "question": col(r, 3), "answer": col(r, 4),
            "tolerance": col(r, 5), "b_needs": col(r, 6), "trap": col(r, 7),
            "gold_sql_gold_layer": cell(sql[qid][1]), "trap_sql_raw": cell(sql[qid][2]),
            "semantic_prereq": col(r, 13),   # description/semantic fixes to finish before running
            "b_source": col(r, 14),          # metric / field / gold SQL / out of scope
            "semantic_used": col(r, 15),
            "semantic_note": col(r, 16),
            "separate": col(r, 17) == "Có",  # scored apart, not in B − A
        }

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "evaluation.json").write_text(json.dumps(evaluation, ensure_ascii=False, indent=2) + "\n")
    (out / "answer_key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1) + "\n")
    print(len(evaluation), "questions ->", out)
    print("levels:", dict(collections.Counter(e["difficulty"] for e in evaluation)))
    print("separate:", [q for q, k in key.items() if k["separate"]])


if __name__ == "__main__":
    main()
