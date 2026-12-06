## Result

A script, `bkf/tooling/search_agent_bench.py`, that measures how well Claude agents find documents in a repository with and without `bkf search`, with unit tests that need no network. Always run it, and its tests, with the bkf tooling interpreter, because `search_eval` needs that environment's dependencies:

```
PY="$(uv tool dir)/bkf-tooling/bin/python3"
PYTHONPATH=bkf/tooling "$PY" bkf/tooling/search_agent_bench.py ...
```

Import `_read_questions`, `_read_qrels`, `ndcg` and `recall` from `search_eval` (do not copy them, do not wrap the import in try/except).

It has three subcommands.

### `run`

```
run QUESTIONS QRELS --repo REPO --work SNAPSHOT --out DIR --conditions free,informed,directed
    [--hide PATH]... [--model haiku] [--effort medium] [--repeats 2] [--jobs 4] [--seed 1]
    [--only Q01,Q02] [--timeout 600] [--max-turns 40]
```

- `QUESTIONS` is a TSV with `id` and `question` columns (extra columns allowed); `QRELS` is JSON: question id → `/`-rooted document path → grade (or `{"grade": N, ...}`), the format `bkf search-eval` reads.
- **Snapshot.** Agents never run in `REPO`. Once per invocation, if `SNAPSHOT` does not exist, copy `REPO` to it with `rsync -a --delete --exclude .git --exclude .claude` plus `--exclude <PATH>` for each `--hide` (paths relative to `REPO`, for the benchmark's own question and judgment files). If `SNAPSHOT` exists, reuse it as is. Refuse to start (exit 2) when `--out` is inside `REPO` or `SNAPSHOT`. After creating the snapshot, run `bkf search warmup --cwd SNAPSHOT --limit 1` once (any query; it builds the search index so parallel agents do not all build it).
- **Orientation.** Run `bkf orient --cwd SNAPSHOT` once and keep its stdout; it goes at the start of every condition's appended text (below), because user hooks are switched off.
- **Jobs.** Build every (qid, repeat, condition) for questions with qrels (filtered by `--only`), shuffle them with `random.Random(seed)`, and run them in that order with up to `--jobs` in parallel. Workers only run the process and return its output; the main thread alone writes files.
- **One agent.** The command is a list of arguments (no shell), with the prompt right after `-p`:
  ```
  claude -p PROMPT --model MODEL --effort EFFORT --output-format stream-json --verbose
    --max-turns N --permission-mode dontAsk --setting-sources project --strict-mcp-config
    --no-session-persistence --tools Bash,Read
    --allowedTools "Read,Bash(ls:*),Bash(find:*),Bash(grep:*),Bash(rg:*),Bash(cat:*),Bash(head:*),Bash(tail:*),Bash(wc:*)[,Bash(bkf search:*)]"
    [--disallowedTools "Bash(bkf search:*),Bash(bkf:*)"]
    --append-system-prompt TEXT
  ```
  Each list is one comma-joined argument. `Bash(bkf search:*)` is added to the allowed list for `informed` and `directed`; `--disallowedTools` is passed for `free` only. The working directory is `SNAPSHOT`. The environment is the parent's minus every variable starting with `CLAUDE_CODE_` and minus `CLAUDE_EFFORT`.
- **Prompt** (same in every condition): the question, then: "Find the documents in this repository that answer this question. Do not change any file. End your reply with one line of JSON: {\"documents\": [...]} with at most 5 paths, most relevant first, each starting with / at the repository root (for example /MAP.md)."
- **Appended text**: the orient output, a blank line, then the condition's line, kept as three constants at the top of the file, with `<query>` written literally:
  - `free`: nothing more.
  - `informed`: `This repository has bkf search "<query>", a ranked passage search over its documents (bkf search --help lists the options). Use it if it helps.`
  - `directed`: `Start with bkf search "<query>" (a ranked passage search over this repository's documents; bkf search --help lists the options), then read the documents it points to before answering.`
- **Errors.** Two kinds:
  - *Infrastructure*: the process exits with no `result` event and did not time out. Recorded with `error: "infra: <first stderr line>"`; a rerun retries these rows; excluded from means.
  - *Agent*: timeout (`error: "timeout"`, killed after `--timeout`, usage fields null), a result event whose `subtype` is not `success` (`error: <subtype>`, for example `error_max_turns`), or no parsable documents (`error: "no documents"`). Kept, scored 0, never retried, counted in every mean (their cost too, when known).
- **Parsing the stream.** The final `"type": "result"` event gives `usage.input_tokens`, `usage.output_tokens`, `usage.cache_read_input_tokens`, `usage.cache_creation_input_tokens`, `total_cost_usd`, `num_turns`, `duration_ms`, `subtype`, `result` (the reply text) and `permission_denials` (a list; keep its length). The `"type": "system", "subtype": "init"` event gives `permissionMode` and `tools`; record both. Tool calls are the `tool_use` blocks in `"type": "assistant"` events' `message.content`, deduplicated by their `id`. `search_calls` counts those of name `Bash` whose `input.command` contains `bkf search` anywhere (inside `&&`, `;`, a pipe or a subshell too). `search_denied` counts permission denials whose tool input contains `bkf search`.
- **Documents.** Take the last JSON object in the reply text that has a `documents` list (scan for every `{...}` candidate with `json.JSONDecoder.raw_decode`, not a regex). Normalize each path: strip a `#anchor` or a trailing `:<line>` suffix; resolve symlinks of both the path and `SNAPSHOT` (`/tmp` vs `/private/tmp`); an absolute path under the snapshot becomes `/`-rooted relative to it; `./x` and `x` become `/x`; drop duplicates keeping the first; keep at most 5.
- **Scoring.** `ndcg5 = ndcg(documents, qrels[qid], 5)`; `recall5 = recall(documents, qrels[qid], k=5, minimum_grade=2)` (may be null). Unjudged documents count as grade 0.
- **Output.** The raw stream of each run at `DIR/<condition>/<qid>-r<repeat>.jsonl`; one JSON line per run appended to `DIR/results.jsonl` with: `condition, qid, repeat, model, effort, documents, ndcg5, recall5, input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens, total_tokens` (the sum of the four), `cost_usd, num_turns, tool_calls, search_calls, search_denied, permission_denials, permission_mode, tools, duration_ms, error`. A rerun skips (condition, qid, repeat, model) rows that exist without an infrastructure error.

### `pool`

```
pool QRELS DIR [DIR...] --out POOL.tsv
```

Writes a TSV `qid	path	grade` of every document some run returned in its top 5 that QRELS does not judge, one line per (qid, path), with `grade` empty, for a person to fill in.

### `report`

```
report DIR [DIR...] [--qrels QRELS] [--pool POOL.tsv] [--json] [--seed 1]
```

- Reads `results.jsonl` from each DIR. With `--qrels` (and optionally a filled `--pool`, whose grades are added to the qrels), it rescores nDCG@5 and recall@5 from the stored documents instead of using the stored scores.
- Per (model, condition): runs, infrastructure errors, agent errors, mean nDCG@5, mean recall@5 (nulls excluded), mean and median `total_tokens`, mean `output_tokens`, mean and median `cost_usd`, mean `num_turns`, mean `tool_calls`, share of runs with `search_calls > 0`, share with `search_denied > 0`.
- Paired comparison against `free` per other condition: the per-question difference of mean nDCG@5 and of mean `cost_usd`, their means, and a 95% bootstrap interval of each mean difference (resample questions with replacement, 2000 resamples, `random.Random(seed)`).
- A per-question table: mean nDCG@5 per condition, and the spread (max − min) between repeats.
- `--json` prints the same numbers as JSON.

Stop when the three subcommands work, the tests pass, the smoke run is done, and the MAP row exists.

## Start from

- `bkf/tooling/search_eval.py` lines 46–140: the readers and metrics to import.
- `bkf/tooling/tests/test_search_eval.py`: how the tooling tests import modules and build temporary inputs.
- Run `claude -p "say ok" --model haiku --output-format stream-json --verbose --permission-mode dontAsk --tools Bash,Read --strict-mcp-config --setting-sources project --no-session-persistence` once to see the `init`, `assistant` and `result` events.
- Pitfall: never start real agents in the tests. Make the process launcher injectable (a function argument) and feed it fixture streams.

## Creates

`bkf/tooling/search_agent_bench.py`
`bkf/tooling/tests/test_search_agent_bench.py`

## Out of scope

Not a `bkf` command: do not touch `bkf_cli.py`, `pyproject.toml` or `commands.md`. Do not change `search.py`, `search_eval.py` or any other module. No real benchmark beyond the smoke run below. Add one row to the "Artifact references" list in `bkf/tooling/MAP.md` for the new script, saying only when to open it (under 160 characters).

## Gate

```gate
bkf validate .
bkf inventory --check .
```

The reviewer runs the new tests: `PYTHONPATH=bkf/tooling "$(uv tool dir)/bkf-tooling/bin/python3" -m unittest bkf/tooling/tests/test_search_agent_bench.py`.

## Criteria

- The conditions differ only in the tool flags and the condition line; prompt, orientation and every other flag are identical.
- In the smoke run's stream, `init` shows `permissionMode` `dontAsk` and tools only `Bash` and `Read`, and no MCP servers.
- Agents run in the snapshot; hidden paths are absent from it; `--out` inside the repo or snapshot is refused.
- Infrastructure errors are retried and excluded; agent errors are kept and scored 0.
- Tests use fixtures only and cover: command building per condition, environment filtering, stream parsing (missing result event, non-success subtype, duplicate tool_use ids, `bkf search` in a compound command, denials), document extraction and normalization (absolute, `./`, no slash, `#anchor`, `:line`, a reply with two JSON objects, a reply with none), scoring, resume, pooling, rescoring with a pool, and the bootstrap (deterministic under a seed).
- Smoke run: on this repository, with a temp question file of one question and hand-made qrels in a temp dir, `--only` that question, `--repeats 1`, `--conditions free,informed`, `--work` and `--out` in a temp dir outside the repo. Say in the handoff what `results.jsonl` holds and what `report` printed.
