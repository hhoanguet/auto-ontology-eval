# wwi_vn200

200 Vietnamese business questions about Wide World Importers, answered by a
LangChain SQL agent on a curated `gold` schema. The benchmark measures what a
semantic layer (agreed metric definitions, synonyms and rules) adds:

| Arm | What the agent gets besides the database | Option |
| --- | --- | --- |
| Baseline | Nothing: table and column comments only | none |
| B1 | The whole semantic layer in its system prompt | `--brief` |
| B2 | The same layer behind a `semantic_search` tool | `--semantic-index` |

The agent ([langchain_sql_agent.py](../../scripts/langchain_sql_agent.py))
writes its own SQL in every arm.

## Recorded results

One run per arm, December 2026:

| Arm | Regular (196) | Out of scope (4) | Input tokens per question |
| --- | --- | --- | --- |
| Baseline | 86.2% (169) | 3/4 | 27k |
| B1 | 95.4% (187) | 4/4 | 88k |
| B2 | 94.9% (186) | 4/4 | 35k |

Expect close, not identical, scores: the agent and the judge are both language
models. Three runs of one earlier setup scored 158, 155 and 156 of 196. The gap
between B1 and B2 is one question, so one run each cannot rank them.

Out-of-scope questions (Q173, Q174, Q175, Q177) ask for data that does not
exist. They are reported apart: a correct answer says so.

## Reproduce

Run everything from the repository root. You need
[uv](https://docs.astral.sh/uv/), a Postgres 17 server with its client tools,
an [OpenRouter](https://openrouter.ai/) API key, and the gold database dump
(`gold_20261209.dump`, 31 MB). **The dump is not in this repository; ask the
repository owner for it.** The raw `wideworldimporters` database that
`scripts/seed/seed_wwi.py` loads is not a substitute: its schema is different.

### 1. Configure

Create `.env` in the repository root, one `KEY=value` per line without quotes:

```dotenv
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_USER=postgres
POSTGRES_PASSWORD=<your password>

DEFAULT_MODELS_API_KEY=<your OpenRouter key>
DEFAULT_MODELS_ENDPOINT=https://openrouter.ai/api/v1

# The agent
GYM_MODEL=deepseek/deepseek-v4.1-flash-1017
GYM_MODEL_URL=https://openrouter.ai/api/v1

# Search, B2 only
EMBED_MODEL=openai/text-embedding-3-small
RERANK_MODEL=cohere/rerank-5-fast
RERANK_ENDPOINT=https://openrouter.ai/api/v1/rerank
```

The judge is `openai/gpt-6-luna`, set in
[wwi_vn_score.py](../../scripts/wwi_vn_score.py). Keep it fixed, or scores are
not comparable.

### 2. Load the database

```bash
createdb -h localhost -U postgres wwi_gold
pg_restore -h localhost -U postgres --no-owner --no-privileges -d wwi_gold gold_20261209.dump
psql -h localhost -U postgres -d wwi_gold -v ON_ERROR_STOP=1 -q -f datasets/wwi_vn200/gold_setup.sql
```

[gold_setup.sql](./gold_setup.sql) renames the schema to `gold`, drops the
`agg_*` tables and adds the table and column comments the agent reads. Check it:

```bash
psql -h localhost -U postgres -d wwi_gold -Atc "select count(*) from information_schema.tables where table_schema = 'gold'" -c "select sum(revenue_ex_tax) from gold.fact_invoice_line where invoice_date between '2015-01-01' and '2015-12-31'"
```

It should print `32` and `53991490.45`.

### 3. Run the agent

`--top-k 1000000` matters: the default tells the agent to return at most 5 rows.
To try a few questions first, add `--only Q001 Q186 Q188` and use another output
folder: the report counts questions that were not run as wrong.

Baseline:

```bash
uv run --script scripts/langchain_sql_agent.py --dataset datasets/wwi_vn200/evaluation.json --database wwi_gold --top-k 1000000 --out output/wwi-baseline/run1.json
```

B1:

```bash
uv run --script scripts/langchain_sql_agent.py --dataset datasets/wwi_vn200/evaluation.json --database wwi_gold --top-k 1000000 --brief datasets/wwi_vn200/semantic/brief.md --out output/wwi-b1/run1.json
```

B2, which builds its search index first:

```bash
uv run --no-project --python 3.13 --with openai scripts/wwi_semantic_index.py
uv run --script scripts/langchain_sql_agent.py --dataset datasets/wwi_vn200/evaluation.json --database wwi_gold --top-k 1000000 --semantic-index output/semantic-index/wwi_b2.json --out output/wwi-b2/run1.json
```

For repeat runs, write `run2.json`, `run3.json` and so on (up to `run9.json`) in
the same folder; the report covers them all.

### 4. Score

Pass the arm's folder. This grades each answer against
[answer_key.json](./answer_key.json) and writes `summary.md` in that folder:

```bash
uv run --no-project --python 3.13 --with openai --with "psycopg[binary]" scripts/wwi_vn_aggregate.py output/wwi-b2
```

Add a second folder to compare question by question, once that one is scored:
`... scripts/wwi_vn_aggregate.py output/wwi-b2 output/wwi-b1`. Existing scores
are reused; delete `scored_run<N>.json` to grade a run again.

## Files

- `evaluation.json`, `answer_key.json`: the questions and expected answers,
  built from `source_workbook.xlsx` by `scripts/build_wwi_vn.py`.
- `gold_setup.sql`: turns the restored dump into `wwi_gold`.
- `semantic/source/`: the semantic and ontology layer as delivered.
- `semantic/catalog.json`: its metrics and calculated fields as Postgres SQL.
- `semantic/brief.md`: the layer as text, for B1, built by
  `scripts/wwi_semantic_brief.py`.
- `CHANGES.md`: what changed from the earlier question sets.
