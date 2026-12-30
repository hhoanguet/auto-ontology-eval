# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "langchain>=1.5",
#     "langgraph>=1.3",
#     "langchain-openai>=1.3",
#     "psycopg[binary]>=3.2",
# ]
# ///
"""LangChain SQL agent baseline: an agent with tools and data access, no ontology.

The agent is the one in LangChain's SQL agent tutorial
(https://docs.langchain.com/oss/python/langchain/sql-agent): ``create_agent``
with four tools (list tables, show schema with sample rows, run a query, check
a query with the model) and the tutorial's system prompt. The only changes are
the ones Postgres needs: tables are schema-qualified, the dialect is
PostgreSQL, and queries run read-only with a statement timeout.

It runs standalone with its own dependencies, so the project's pinned
LangChain stack (via Auto Ontology) is left alone:

    uv run --script scripts/langchain_sql_agent.py \\
        --dataset datasets/wwi_vn200/evaluation.json \\
        --database wwi_gold --top-k 1000000 --out output/wwi-baseline/run1.json

That is the benchmark's baseline without a semantic layer. Keep --top-k high:
the tutorial's default asks the agent for at most 5 rows. --brief (arm B1) or
--semantic-index (arm B2) adds the semantic layer; datasets/wwi_vn200/README.md
has the setup, the exact commands and the recorded scores.

The model and its endpoint come from ``.env`` (GYM_MODEL, GYM_MODEL_URL,
DEFAULT_MODELS_API_KEY), so this arm uses the same model as the other two.
The output maps each question id to the agent's final answer, every query it
ran, and the last query that succeeded.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import time
from pathlib import Path
from typing import Any

import psycopg
from langchain.agents import create_agent
from langchain.tools import tool
from langchain_core.callbacks import get_usage_metadata_callback
from langchain_openai import ChatOpenAI

# The tutorial's default. It suits chat answers; questions that want a full
# list (every customer, every month) need it raised with --top-k.
TOP_K = 5
DIALECT = "PostgreSQL"
QUERY_TIMEOUT = "60s"
MAX_RESULT_CHARS = 4000
SYSTEM_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")

# The tutorial's system prompt, formatted with the dialect and top_k.
SYSTEM_PROMPT_TEMPLATE = """
You are an agent designed to interact with a SQL database.
Given an input question, create a syntactically correct {dialect} query to run,
then look at the results of the query and return the answer. Unless the user
specifies a specific number of examples they wish to obtain, always limit your
query to at most {top_k} results.

You can order the results by a relevant column to return the most interesting
examples in the database. Never query for all the columns from a specific table,
only ask for the relevant columns given the question.

You MUST double check your query before executing it. If you get an error while
executing a query, rewrite the query and try again.

DO NOT make any DML statements (INSERT, UPDATE, DELETE, DROP etc.) to the
database.

To start you should ALWAYS look at the tables in the database to see what you
can query. Do NOT skip this step.

Then you should query the schema of the most relevant tables.
"""

# The tutorial's query-checker prompt.
QUERY_CHECKER = """
{query}
Double check the {dialect} query above for common mistakes, including:
- Using NOT IN with NULL values
- Using UNION when UNION ALL should have been used
- Using BETWEEN for exclusive ranges
- Data type mismatch in predicates
- Properly quoting identifiers
- Using the correct number of arguments for functions
- Casting to the correct data type
- Using the proper columns for joins

If there are any of the above mistakes, rewrite the query. If there are no mistakes,
just reproduce the original query.

Output the final SQL query only.
"""


def read_env(path: Path) -> dict[str, str]:
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


class SemanticIndex:
    """Business-definition chunks to search (scripts/wwi_semantic_index.py).

    Retrieval follows Auto Ontology's: ``search`` embeds the query with the
    index's model, takes the ``pool`` chunks whose keys are closest by cosine
    similarity, reranks them against the query with the index's rerank model,
    and returns the best ``k``. The WWI index has 130 chunks, so the default
    pool reranks all of them: text-embedding-3-small ranks Vietnamese queries
    poorly ("OTD năm 2015" puts on_time_rate 50th), and the reranker does not.
    """

    def __init__(self, path: Path, env: dict[str, str], k: int = 6, pool: int = 200) -> None:
        from openai import OpenAI

        doc = json.loads(path.read_text())
        self.prompt: str = doc["prompt"]
        self.model: str = doc["embed_model"]
        self.rerank_model: str = doc["rerank_model"]
        self.rerank_url: str = doc["rerank_endpoint"]
        self.api_key = env["DEFAULT_MODELS_API_KEY"]
        self.chunks: list[dict] = [
            {**c, "vector": _unit(c["vector"])} for c in doc["chunks"]
        ]
        self.k, self.pool = k, pool
        self.client = OpenAI(base_url=env["DEFAULT_MODELS_ENDPOINT"], api_key=self.api_key)

    def search(self, query: str) -> list[dict]:
        import httpx

        q = _unit(self.client.embeddings.create(model=self.model, input=[query]).data[0].embedding)
        pool = sorted(
            self.chunks,
            key=lambda c: -sum(a * b for a, b in zip(q, c["vector"])),
        )[: self.pool]
        for attempt in range(4):
            try:
                r = httpx.post(
                    self.rerank_url,
                    json={
                        "model": self.rerank_model,
                        "query": query,
                        "documents": [c["key"] for c in pool],
                        "top_n": self.k,
                    },
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    timeout=30,
                )
                r.raise_for_status()
                return [pool[int(x["index"])] for x in r.json()["results"]][: self.k]
            except (httpx.HTTPError, KeyError, ValueError):
                if attempt == 3:
                    raise
                time.sleep(2 * (attempt + 1))
        return pool[: self.k]


def _unit(v: list[float]) -> list[float]:
    n = sum(x * x for x in v) ** 0.5 or 1.0
    return [x / n for x in v]


def build_agent(
    dsn: dict[str, Any],
    model: ChatOpenAI,
    log: list[dict],
    top_k: int = TOP_K,
    brief: str = "",
    index: SemanticIndex | None = None,
    searches: list[dict] | None = None,
):
    """The tutorial's agent over one Postgres database; ``log`` records each query.

    ``brief`` (business definitions, e.g. a semantic layer rendered as text) is
    appended to the system prompt when given. With ``index``, the agent also
    gets a ``semantic_search`` tool over it, the index's prompt is appended to
    the system prompt, and ``searches`` records each search and the chunk ids
    it returned.
    """

    def connect():
        return psycopg.connect(**dsn, autocommit=False)

    @tool
    def sql_db_list_tables() -> str:
        """Input is an empty string, output is a comma-separated list of tables in the database."""
        with connect() as c:
            rows = c.execute(
                "select table_schema || '.' || table_name, "
                "obj_description(format('%%I.%%I', table_schema, table_name)::regclass, 'pg_class') "
                "from information_schema.tables "
                "where table_type = 'BASE TABLE' and table_schema <> all(%s) order by 1",
                (list(SYSTEM_SCHEMAS),),
            ).fetchall()
        # Without table comments this is the tutorial's comma-separated list; with
        # them, one table per line followed by its comment (COMMENT ON TABLE).
        if not any(d for _, d in rows):
            return ", ".join(t for t, _ in rows)
        return "\n".join(f"{t}: {' '.join(d.split())}" if d else t for t, d in rows)

    @tool
    def sql_db_schema(table_names: str) -> str:
        """Input to this tool is a comma-separated list of tables, output is the schema and sample rows for those tables. Be sure that the tables actually exist by calling sql_db_list_tables first! Example Input: table1, table2, table3"""
        out = []
        with connect() as c:
            for name in [t.strip() for t in table_names.split(",") if t.strip()]:
                schema, _, table = name.rpartition(".")
                # Column and table comments (COMMENT ON) are shown as SQL
                # comments; a table without any renders exactly as before.
                cols = c.execute(
                    "select c.column_name, c.data_type, c.is_nullable, "
                    "col_description(a.attrelid, a.attnum), "
                    "obj_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass, 'pg_class') "
                    "from information_schema.columns c "
                    "left join pg_attribute a on a.attrelid = format('%%I.%%I', c.table_schema, c.table_name)::regclass "
                    "and a.attname = c.column_name "
                    "where c.table_name = %s and (%s = '' or c.table_schema = %s) "
                    "and c.table_schema <> all(%s) order by c.ordinal_position",
                    (table, schema, schema, list(SYSTEM_SCHEMAS)),
                ).fetchall()
                if not cols:
                    out.append(f"Error: table_names {{'{name}'}} not found in database")
                    continue
                ddl = "\n".join(
                    f"\t{n} {t}{'' if nul == 'YES' else ' NOT NULL'}"
                    f"{',' if i < len(cols) - 1 else ''}"
                    f"{' -- ' + ' '.join(cm.split()) if cm else ''}"
                    for i, (n, t, nul, cm, _) in enumerate(cols)
                )
                table_comment = cols[0][4]
                block = (f"-- {' '.join(table_comment.split())}\n" if table_comment else "") + (
                    f"CREATE TABLE {name} (\n{ddl}\n)"
                )
                try:
                    qualified = ".".join(f'"{p}"' for p in name.split("."))
                    cur = c.execute(f"select * from {qualified} limit 3")
                    header = "\t".join(d.name for d in cur.description)
                    sample = "\n".join(
                        "\t".join(str(v) for v in r) for r in cur.fetchall()
                    )
                    block += (
                        f"\n\n/*\n3 rows from {name} table:\n{header}\n{sample}\n*/"
                    )
                except Exception as e:
                    c.rollback()
                    block += (
                        f"\n\n/* sample rows unavailable: {str(e).splitlines()[0]} */"
                    )
                out.append(block)
        return "\n\n".join(out)

    @tool
    def sql_db_query(query: str) -> str:
        """Input to this tool is a detailed and correct SQL query, output is a result from the database. If the query is not correct, an error message will be returned. If an error is returned, rewrite the query, check the query, and try again."""
        entry: dict[str, Any] = {"sql": query}
        try:
            with connect() as c:
                c.execute("set transaction read only")
                c.execute(f"set local statement_timeout = '{QUERY_TIMEOUT}'")
                cur = c.execute(query)
                rows = cur.fetchall() if cur.description else []
                c.rollback()
            entry["ok"] = True
            text = str([tuple(r) for r in rows])
            if len(text) > MAX_RESULT_CHARS:
                text = text[:MAX_RESULT_CHARS] + f"... (truncated, {len(rows)} rows)"
            return text
        except Exception as e:
            entry["ok"] = False
            entry["error"] = str(e).splitlines()[0]
            return f"Error: {e}"
        finally:
            log.append(entry)

    @tool
    def sql_db_query_checker(query: str) -> str:
        """Use this tool to double check if your query is correct before executing it. Always use this tool before executing a query with sql_db_query!"""
        response = model.invoke(QUERY_CHECKER.format(query=query, dialect=DIALECT))
        return response.text.strip()

    @tool
    def semantic_search(query: str) -> str:
        """Search the certified semantic layer: business concepts (definitions, synonyms, rules), relations, metrics with their SQL and date columns, and calculated fields. Input is search text in business words, e.g. a metric name, a concept, or words from the question."""
        hits = index.search(query)
        if searches is not None:
            searches.append({"query": query, "ids": [h["id"] for h in hits]})
        return "\n\n".join(h["text"] for h in hits)

    tools = [sql_db_list_tables, sql_db_schema, sql_db_query, sql_db_query_checker]
    system_prompt = SYSTEM_PROMPT_TEMPLATE.format(dialect=DIALECT, top_k=top_k)
    if brief:
        system_prompt += "\n\n" + brief
    if index is not None:
        tools.append(semantic_search)
        system_prompt += "\n\n" + index.prompt
    return create_agent(model, tools, system_prompt=system_prompt)


def answer(
    item: dict,
    dsn: dict,
    model: ChatOpenAI,
    recursion_limit: int,
    top_k: int,
    brief: str = "",
    index: SemanticIndex | None = None,
) -> dict:
    log: list[dict] = []
    searches: list[dict] = []
    agent = build_agent(dsn, model, log, top_k, brief, index, searches)
    question = item["question"]
    if item.get("evidence"):
        question += f"\n\nHint: {item['evidence']}"
    started = time.monotonic()
    result: dict[str, Any] = {"question": item["question"]}
    # Token usage of every model call in the episode, query checker included.
    with get_usage_metadata_callback() as usage:
        try:
            state = agent.invoke(
                {"messages": [{"role": "user", "content": question}]},
                {"recursion_limit": recursion_limit},
            )
            messages = state["messages"]
            result["answer"] = messages[-1].text
            result["tool_calls"] = [
                tc["name"]
                for m in messages
                for tc in (getattr(m, "tool_calls", None) or [])
            ]
        except Exception as e:
            result["answer"] = None
            result["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    result["usage"] = usage.usage_metadata
    ok = [q["sql"] for q in log if q.get("ok")]
    result["queries"] = log
    if index is not None:
        result["searches"] = searches
    result["last_sql"] = ok[-1] if ok else None
    result["seconds"] = round(time.monotonic() - started, 1)
    return result


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--dataset", required=True, type=Path, help="evaluation.json")
    p.add_argument("--database", required=True, help="source database name")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--env", default=Path(".env"), type=Path)
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--recursion-limit", type=int, default=50)
    p.add_argument(
        "--top-k",
        type=int,
        default=TOP_K,
        help="row cap the system prompt asks for when a question names none "
        f"(tutorial default {TOP_K})",
    )
    p.add_argument("--only", nargs="*", help="question ids to run")
    p.add_argument(
        "--brief",
        type=Path,
        help="text file appended to the system prompt (e.g. a semantic layer brief)",
    )
    p.add_argument(
        "--semantic-index",
        type=Path,
        help="index JSON from scripts/wwi_semantic_index.py: adds a semantic_search tool",
    )
    p.add_argument("--search-k", type=int, default=6, help="chunks per semantic_search")
    p.add_argument(
        "--search-pool",
        type=int,
        default=200,
        help="closest chunks by embedding that the reranker scores",
    )
    args = p.parse_args()
    brief = args.brief.read_text() if args.brief else ""

    env = read_env(args.env)
    dsn = dict(
        host=env["POSTGRES_HOST"],
        port=int(env.get("POSTGRES_PORT", 5432)),
        user=env["POSTGRES_USER"],
        password=env["POSTGRES_PASSWORD"],
        dbname=args.database,
    )
    index = (
        SemanticIndex(args.semantic_index, env, args.search_k, args.search_pool)
        if args.semantic_index
        else None
    )
    model = ChatOpenAI(
        model=env["GYM_MODEL"],
        base_url=env["GYM_MODEL_URL"],
        api_key=env["DEFAULT_MODELS_API_KEY"],
        max_retries=5,
        timeout=180,
    )

    items = json.loads(args.dataset.read_text())
    if args.only:
        items = [i for i in items if str(i["question_id"]) in set(args.only)]
    results: dict[str, dict] = {}
    with cf.ThreadPoolExecutor(args.workers) as ex:
        futures = {
            ex.submit(
                answer, i, dsn, model, args.recursion_limit, args.top_k, brief, index
            ): str(
                i["question_id"]
            )
            for i in items
        }
        for n, f in enumerate(cf.as_completed(futures), start=1):
            qid = futures[f]
            results[qid] = f.result()
            r = results[qid]
            print(
                f"[{n}/{len(items)}] {qid}: {len(r['queries'])} queries, "
                f"{r['seconds']}s{' ERROR ' + r['error'] if r.get('error') else ''}",
                flush=True,
            )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    ordered = {str(i["question_id"]): results[str(i["question_id"])] for i in items}
    args.out.write_text(json.dumps(ordered, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
