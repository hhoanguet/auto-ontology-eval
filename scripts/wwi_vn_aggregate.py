"""Score LangChain agent runs on wwi_vn200 and write a summary, optionally against a baseline.

OUT_DIR holds run<N>.json files from scripts/langchain_sql_agent.py (any
number of runs), or Auto Ontology rollouts in run<N>/treatment/*.jsonl from
main.py --run-dir OUT_DIR/run<N>, graded on the SQL the agent submitted (run
against WWI_SCORE_DB, default wideworldimporters; set it to wwi_gold for runs
on the gold schema). Each run is scored once with scripts/wwi_vn_score.py into
scored_run<N>.json; existing scores are reused. Rates by group and tier cover
the 196 regular questions; Q173, Q174, Q175 and Q177 (`separate` in the key)
are reported apart as the "don't make up a number" rate. With a baseline
(another OUT_DIR with scored_run<N>.json, and the answer key it was scored
against), the summary adds a per-question comparison. A "## Notes" section
written by hand at the end of summary.md is kept when the summary is rebuilt.

Usage (from the repo root):
  [WWI_SCORE_DB=wwi_gold] .venv/bin/python -I scripts/wwi_vn_aggregate.py OUT_DIR [BASELINE_DIR [BASELINE_KEY [BASELINE_NAME]]]
"""

import collections
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARGS = sys.argv[1:]
if not ARGS:
    sys.exit(__doc__)
OUT = ROOT / ARGS[0]
V1 = ROOT / ARGS[1] if len(ARGS) > 1 else None
KEY = ROOT / "datasets/wwi_vn200/answer_key.json"
V1KEY = ROOT / ARGS[2] if len(ARGS) > 2 else KEY
BASE = ARGS[3] if len(ARGS) > 3 else (V1.name if V1 else "")
MODEL = OUT.name
SCORER = ROOT / "scripts/wwi_vn_score.py"
RUNS = tuple(sorted(
    {int(f.stem[3:]) for f in OUT.glob("run[0-9].json")}
    | {int(f.parts[-2][3:]) for f in OUT.glob("run[0-9]/treatment")}
))
SCORE_DB = os.environ.get("WWI_SCORE_DB", "wideworldimporters")


def rollouts_file(run: int) -> Path:
    """The rollouts of an Auto Ontology run: <dataset>.jsonl, beside Gym's side files."""
    [path] = [
        f for f in (OUT / f"run{run}/treatment").glob("*.jsonl")
        if not f.stem.endswith(("_failures", "_materialized_inputs")) and f.stem != "rollout_verdicts"
    ]
    return path
BASE_RUNS = tuple(sorted(int(f.stem[10:]) for f in V1.glob("scored_run[0-9].json"))) if V1 else ()
LEVELS = ("Mạnh", "Vừa", "Đối chứng")


def score(run: int) -> list:
    scored = OUT / f"scored_run{run}.json"
    if not scored.exists():
        if (OUT / f"run{run}.json").exists():
            lc = json.loads((OUT / f"run{run}.json").read_text())
            cands = {
                f"{MODEL}_r{run}": {
                    q: {"answer": v.get("answer") or f"(agent error: {v.get('error', 'no answer')})", "queries": v.get("queries", [])}
                    for q, v in lc.items()
                }
            }
        else:
            rollouts = rollouts_file(run)
            recs = [json.loads(line) for line in rollouts.open()]
            cands = {f"{MODEL}_r{run}": {r["id"]: r.get("extracted_sql") or "" for r in recs}}
        cpath = OUT / f"cands_run{run}.json"
        cpath.write_text(json.dumps(cands, ensure_ascii=False))
        subprocess.run([sys.executable, "-I", str(SCORER), str(ROOT / ".env"), str(KEY), str(cpath), str(scored), SCORE_DB], check=True)
    return json.loads(scored.read_text())


def table(ok, groups: dict, n_runs: int) -> list:
    out = [f"| | n | pass rate | per run | {n_runs}/{n_runs} | 0/{n_runs} |", "|---|---|---|---|---|---|"]
    for name, qs in groups.items():
        per = [sum(ok[r].get(q, False) for q in qs) for r in range(n_runs)]
        t = [sum(ok[r].get(q, False) for r in range(n_runs)) for q in qs]
        out.append(
            f"| {name} | {len(qs)} | {100 * sum(per) / (len(qs) * n_runs):.1f}% | {per} | {t.count(n_runs)} | {t.count(0)} |"
        )
    return out


def main() -> None:
    key = json.loads(KEY.read_text())
    v1key = json.loads(V1KEY.read_text())
    ok = [{} for _ in RUNS]
    errors = []
    for i, run in enumerate(RUNS):
        for r in score(run):
            ok[i][r["qid"]] = bool(r["judge"].get("correct"))
        if (OUT / f"run{run}.json").exists():
            errors += [f"r{run} {q}" for q, v in json.loads((OUT / f"run{run}.json").read_text()).items() if not v.get("answer")]
        else:
            rollouts = rollouts_file(run)
            errors += [f"r{run} {r['id']}" for r in map(json.loads, rollouts.open()) if not r.get("extracted_sql")]
    v1 = [{} for _ in BASE_RUNS]
    for i, run in enumerate(BASE_RUNS):
        for r in json.loads((V1 / f"scored_run{run}.json").read_text()):
            v1[i][r["qid"]] = bool(r["judge"].get("correct"))

    def times(o, q):
        return sum(x.get(q, False) for x in o)

    def rate(o, qs):
        return 100 * sum(times(o, q) for q in qs) / (len(qs) * len(o))

    regular = [q for q in key if not key[q]["separate"]]
    separate = [q for q in key if key[q]["separate"]]
    by = lambda field, qs: {v: [q for q in qs if key[q][field] == v] for v in dict.fromkeys(key[q][field] for q in qs)}

    lines = [
        f"# WWI v2 (wwi_vn200): {'LangChain' if (OUT / f'run{RUNS[0]}.json').exists() else 'Auto Ontology'} on gold schema, "
        f"{len(RUNS)} run(s) ({MODEL}; judge openai/gpt-6-luna, blind)",
        "",
        f"Agent errors (counted wrong): {errors or 'none'}",
        "",
        "## Tier (regular 196)",
        "",
        *table(ok, {**{lv: [q for q in regular if key[q]["level"] == lv] for lv in LEVELS}, "All regular": regular}, len(RUNS)),
        "",
        "## Separate: don't make up a number",
        "",
        *table(ok, {"Out of scope (Q173, Q174, Q175, Q177)": separate}, len(RUNS)),
        "",
        "## Group (regular)",
        "",
        *table(ok, by("group", regular), len(RUNS)),
        "",
        "## How arm B would get the answer (regular)",
        "",
        *table(ok, by("b_source", regular), len(RUNS)),
    ]

    if V1:  # comparison with the baseline runs
        shared = [q for q in key if q in v1key]
        changed = [
            q for q in shared
            if any(key[q][f] != v1key[q][f] for f in ("question", "answer", "tolerance", "level"))
        ]
        unchanged = [q for q in shared if q not in changed]
        new = [q for q in key if q not in v1key]
        lines += ["", f"## {BASE} vs this run (gold schema, {len(BASE_RUNS)} vs {len(RUNS)} runs)", "", f"| Questions | n | {BASE} | this run |", "|---|---|---|---|"]
        for name, qs in (("Shared, unchanged", unchanged), ("Shared, changed", changed), ("All shared", shared)):
            if not qs:
                continue
            a, b = rate(v1, qs), rate(ok, qs)
            lines.append(f"| {name} | {len(qs)} | {a:.1f}% | {b:.1f}% |")
        if new:
            lines.append(f"| New in v2 (Q196–Q211) | {len(new)} | – | {rate(ok, new):.1f}% |")
        up = [f"{q} {times(v1, q)}→{times(ok, q)}" for q in shared if rate(ok, [q]) - rate(v1, [q]) >= 66]
        down = [f"{q} {times(v1, q)}→{times(ok, q)}" for q in shared if rate(v1, [q]) - rate(ok, [q]) >= 66]
        lines += ["", f"- Shared questions reliably better than {BASE} (≥ 2/3 higher correct share): {len(up)}: {', '.join(up)}",
                  f"- Shared questions reliably worse than {BASE}: {len(down)}: {', '.join(down)}"]

    lines += ["", "## Times correct per question", "", f"| qid | level | group | b_source | {BASE} | this run |", "|---|---|---|---|---|---|"]
    for q in key:
        lines.append(f"| {q} | {key[q]['level']} | {key[q]['group']} | {key[q]['b_source']} | "
                     f"{times(v1, q) if V1 and q in v1key else '–'} | {times(ok, q)} |")
    summary = OUT / "summary.md"
    old = summary.read_text() if summary.exists() else ""
    notes = old[old.index("\n## Notes"):] if "\n## Notes" in old else ""  # hand-written notes survive reruns
    summary.write_text("\n".join(lines) + "\n" + notes)
    print("\n".join(lines[: lines.index("## Times correct per question")]))


if __name__ == "__main__":
    main()
