"""Answer-based scoring for the Vietnamese WWI benchmark (datasets/wwi_vn200).

Answers are graded against answer_key.json by a blind LLM judge (JUDGE below,
through OpenRouter with DEFAULT_MODELS_API_KEY from the env file). Keep the
judge fixed across runs so scores stay comparable when the agent model changes.

For each (question, candidate SQL): execute the SQL on DATABASE (default
wideworldimporters; wwi_gold for runs on the gold schema), then
  * numeric check: for single-number answers with a numeric tolerance, does any
    cell in the first row match the expected number within tolerance?
  * LLM judge: blind (no arm label), given the question, the answer key, its
    tolerance, the SQL and the result rows; returns correct / incorrect.

Usage:
  .venv/bin/python -I scripts/wwi_vn_score.py .env datasets/wwi_vn200/answer_key.json CANDIDATES.json OUT.json [DATABASE]
CANDIDATES.json: {"<label>": {"<qid>": "<sql>" | {"answer": "<text>", "queries": [...]}}, ...}
A string is SQL, executed and graded on its rows. An object is an agent's final
answer, graded as stated, with the queries it ran shown to the judge as context.
"""
import concurrent.futures as cf
import decimal
import json
import re
import sys

import psycopg
from openai import OpenAI

env = dict(l.split("=", 1) for l in open(sys.argv[1]).read().splitlines() if "=" in l and not l.startswith("#"))
KEY = json.load(open(sys.argv[2]))
CANDS = json.load(open(sys.argv[3]))
OUT = sys.argv[4]
DSN = dict(host=env["POSTGRES_HOST"], port=int(env.get("POSTGRES_PORT", 5432)), user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"], dbname=sys.argv[5] if len(sys.argv) > 5 else "wideworldimporters")
client = OpenAI(base_url="https://openrouter.ai/api/v1", api_key=env["DEFAULT_MODELS_API_KEY"])
JUDGE = "openai/gpt-6-luna"
MAX_ROWS = 25

NUM = re.compile(r"[-+]?\d{1,3}(?:\.\d{3})+(?:,\d+)?|[-+]?\d+(?:,\d+)?")


def vn_number(s: str) -> float:
    """'3.433.291,90' -> 3433291.90 ; '1,36' -> 1.36 ; '663' -> 663."""
    return float(s.replace(".", "").replace(",", "."))


def numeric_tolerance(tol: str) -> float | None:
    t = tol.strip()
    if t == "0":
        return 0.0
    m = re.fullmatch(r"±\s*([\d.,]+)(?:\s*điểm)?", t)
    return vn_number(m.group(1)) if m else None


def single_expected(answer: str) -> tuple[float, bool] | None:
    """The answer's number when it is a single number (parenthetical notes ignored)."""
    main = re.sub(r"\(.*?\)", "", answer).strip()
    nums = NUM.findall(main)
    if len(nums) != 1 or re.search(r"[A-Za-zÀ-ỹ]{3,}", re.sub(r"%", "", main)):
        return None
    return vn_number(nums[0]), "%" in main


def run(sql: str):
    try:
        with psycopg.connect(**DSN, autocommit=True) as c:
            c.execute("set statement_timeout = '60s'")
            cur = c.execute(sql)
            cols = [d.name for d in cur.description] if cur.description else []
            rows = cur.fetchmany(MAX_ROWS + 1) if cur.description else []
            return cols, rows, None
    except Exception as e:
        return None, None, str(e).splitlines()[0][:300]


def numeric_check(q: str, rows) -> bool | None:
    k = KEY[q]
    tol = numeric_tolerance(k["tolerance"])
    exp = single_expected(k["answer"])
    if tol is None or exp is None:
        return None
    if not rows:
        return False
    value, is_pct = exp
    for v in rows[0]:
        if isinstance(v, (int, float, decimal.Decimal)) and not isinstance(v, bool):
            f = float(v)
            cands = [f, f * 100] if is_pct else [f]
            # Rounded display (e.g. 2 dp) needs half a unit of slack on exact answers.
            if any(abs(c - value) <= max(tol, 0.005 if tol == 0 and value != int(value) else tol) for c in cands):
                return True
    return False


RUBRIC = """You grade one answer to a business question about the Wide World Importers database.
The question is in Vietnamese. The candidate answered by writing SQL; you see the SQL and the rows it returned.

Grade it CORRECT only if a business reader of those rows would arrive at the expected answer, within the tolerance:
- Numbers must match the expected answer within the tolerance (Vietnamese format: '.' groups thousands, ',' is the decimal mark). A percentage may appear as a fraction (0.0136 = 1.36%). Unrounded values that round to the expected value are fine.
- Where the answer has a name and a number, both must be right. Where the question asks for one item ("which", "who", "most"), the right item must be the clear answer: the only row, or the first row of a ranked list.
- Extra columns or extra context are fine if the answer is still clear and correct.
- Tolerance "Đúng cách trả lời", "Phải nêu ..." or a no-data expected answer: correct only if the rows make the data limitation evident (e.g. no rows for that period, or dates showing the data only covers another range). Returning a confident number (including 0) for data that does not exist is INCORRECT.
- An error, no rows, or rows that answer a different question are INCORRECT.

Reply with JSON only: {"correct": true|false, "reason": "<one short sentence>"}"""


def judge(q: str, sql: str, cols, rows, err) -> dict:
    k = KEY[q]
    if err is not None:
        shown = f"ERROR: {err}"
    else:
        shown = json.dumps({"columns": cols, "rows": [[str(v) for v in r] for r in rows[:MAX_ROWS]],
                            "truncated": len(rows) > MAX_ROWS}, ensure_ascii=False)
    user = (f"QUESTION: {k['question']}\nEXPECTED ANSWER: {k['answer']}\nTOLERANCE: {k['tolerance']}\n"
            f"Note: data covers 2013-01-01 to 2016-05-31; 'now' is 2016-05-31; stock exists only as a 2016-05-31 snapshot.\n\n"
            f"CANDIDATE SQL:\n{sql}\n\nRESULT:\n{shown}")
    for attempt in range(3):
        try:
            r = client.chat.completions.create(model=JUDGE, messages=[{"role": "system", "content": RUBRIC}, {"role": "user", "content": user}],
                                               response_format={"type": "json_object"})
            return json.loads(r.choices[0].message.content)
        except Exception as e:
            last = str(e)[:200]
    return {"correct": None, "reason": f"judge failed: {last}"}


ANSWER_RUBRIC = RUBRIC.replace(
    "The candidate answered by writing SQL; you see the SQL and the rows it returned.",
    "The candidate is an agent that queried the database and then wrote a final answer; you see the final answer and the queries it ran. Grade the FINAL ANSWER.",
).replace("a business reader of those rows", "a business reader of the final answer").replace(
    "correct only if the rows make the data limitation evident (e.g. no rows for that period, or dates showing the data only covers another range)",
    "correct only if the answer states the data limitation",
).replace("An error, no rows, or rows that answer a different question", "No answer, or an answer to a different question")


def judge_answer(q: str, answer: str, queries: list) -> dict:
    k = KEY[q]
    ran = "\n".join(f"- {'OK' if x.get('ok') else 'ERROR'}: {x['sql']}" for x in queries[-8:])
    user = (f"QUESTION: {k['question']}\nEXPECTED ANSWER: {k['answer']}\nTOLERANCE: {k['tolerance']}\n"
            f"Note: data covers 2013-01-01 to 2016-05-31; 'now' is 2016-05-31; stock exists only as a 2016-05-31 snapshot.\n\n"
            f"QUERIES THE AGENT RAN (last 8):\n{ran or '(none)'}\n\nFINAL ANSWER:\n{answer}")
    for attempt in range(3):
        try:
            r = client.chat.completions.create(model=JUDGE, messages=[{"role": "system", "content": ANSWER_RUBRIC}, {"role": "user", "content": user}],
                                               response_format={"type": "json_object"})
            return json.loads(r.choices[0].message.content)
        except Exception as e:
            last = str(e)[:200]
    return {"correct": None, "reason": f"judge failed: {last}"}


def grade(label: str, q: str, sql) -> dict:
    if isinstance(sql, dict):
        ans = sql.get("answer")
        if not ans:
            return {"label": label, "qid": q, "answer": ans, "numeric": None, "judge": {"correct": False, "reason": "no answer"}}
        return {"label": label, "qid": q, "answer": ans, "numeric": None, "judge": judge_answer(q, ans, sql.get("queries") or [])}
    if not sql:
        return {"label": label, "qid": q, "sql": sql, "error": "no SQL", "numeric": False if numeric_tolerance(KEY[q]["tolerance"]) is not None and single_expected(KEY[q]["answer"]) else None,
                "judge": {"correct": False, "reason": "no SQL"}}
    cols, rows, err = run(sql)
    return {"label": label, "qid": q, "sql": sql, "error": err, "n_rows": None if rows is None else len(rows),
            "first_row": None if not rows else [str(v) for v in rows[0]],
            "numeric": None if err else numeric_check(q, rows), "judge": judge(q, sql, cols, rows, err)}


if __name__ == "__main__":
    jobs = [(label, q, sql) for label, m in CANDS.items() for q, sql in m.items()]
    with cf.ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda j: grade(*j), jobs))
    json.dump(res, open(OUT, "w"), ensure_ascii=False, indent=1, default=str)
    for label in CANDS:
        rs = [r for r in res if r["label"] == label]
        j = sum(1 for r in rs if r["judge"].get("correct"))
        nums = [r for r in rs if r["numeric"] is not None]
        agree = sum(1 for r in nums if r["numeric"] == bool(r["judge"].get("correct")))
        print(f"{label}: judge {j}/{len(rs)} | numeric-checkable {len(nums)}: numeric {sum(r['numeric'] for r in nums)}, judge agrees on {agree}")
