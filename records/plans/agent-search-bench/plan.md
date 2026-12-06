# Plan: agent-search-bench

## Goal

Know whether `bkf search` makes agents find the right documents better or cheaper than free search (grep, find, Read), and, if not, where it falls short: the ranking, the output, or agents not choosing it.

Done when a report gives, per corpus and per condition: accuracy (nDCG@5, recall@5 against graded judgments), cost (tokens, USD, turns, tool calls), how often the agent used `bkf search`, and a verdict with the improvements it points to. The harness stays in the repository so the benchmark can be run again after a change.

## Design

- Agents under test: `claude -p --model haiku`, read-only tools, 2 repeats per question and condition.
- Conditions: `free` (bkf search denied, not mentioned), `informed` (one line says it exists, optional), `directed` (told to start with it, then verify by reading).
- Corpora:
  - A: `~/data-science` library, 16 questions with graded qrels already at `~/data-science/scripts/library/benchmark/search/` (judged when the library had 23 records; it has 31 now, unjudged records count as grade 0, a known bias against any method that finds a newer relevant record).
  - B: this repository (bkf), about 10 new questions with graded qrels (unit `bkf-questions`).
- Tool-only baseline: `bkf search-eval --k 5` on both corpora (no agent), lexical, plus on corpus A `--path library/records --passages text`; an upper bound, since agents see passages, not whole rankings.
- Isolation: agents run on a copy of the corpus without `.git`, `.claude` and the benchmark files (`scripts/library/benchmark` in A, `bkf/tooling/search-bench` in B), with `--permission-mode dontAsk`, tools Bash and Read only, no MCP, no user settings or hooks (orientation is injected by the harness the same way in every condition). Conditions interleaved in random order.
- After the run: pool every unjudged document any run returned in its top 5, judge the pool blind to condition, rescore. This also corrects the 8 unjudged records of A and the grep bias of B's judgments.
- Report: means, paired per-question differences against `free` with bootstrap intervals, spread between repeats.

## Units

| Step | Unit | State |
| --- | --- | --- |
| 1 | harness (`bkf/tooling/search_agent_bench.py`) | passed, round 1 |
| 2 | pilot: corpus A, 4 questions, 1 repeat | done (`runs/pilot-A`) |
| 3 | corpus A full: 16 questions x 3 conditions x 2 repeats | done (`runs/full-A`) |
| 4 | desmor-questions (replaced bkf-questions, never run) | passed, coordinator review |
| 5 | corpus D (`~/desmor-hub`) full: 12 questions x 3 conditions x 2 repeats | done (`runs/full-D`) |
| 6 | the one-line `bkf search` hint at the end of `bkf orient` | done, in `bkf/tooling/orient.py` |
| - | pool judging (`runs/pool-A.tsv`, `runs/pool-D.tsv`) | not done |

Implementer: Haiku subagent (medium effort), named by the user. Reviewer: the coordinator.

## Gate lines

Run once on the base (2026-12-06): `bkf validate .` exit 0 (two pre-existing warnings), `bkf inventory --check .` up to date. The full tooling test suite has one pre-existing failure (`test_search_eval...test_vector_is_called_once_when_heading_weights_repeat`), so it is not a gate; the harness unit creates its own tests, which the reviewer runs.

## Decision log

- 2026-12-06: Item 1 (shrink `bkf orient`) dropped: measured 100–550 tokens per session at repo roots, not worth a change. User agreed ("go" on running only item 2).
- 2026-12-06: Third condition `directed` added, to tell "search ranks badly" apart from "agents do not choose search".
- 2026-12-06: Haiku as the agent under test (cheap, it is the default implementer); a run with another model is a later option.
- 2026-12-06: Brief review (fresh agent) found answer-key leaks, tool limits not enforced under the user's auto mode, error rows biasing means, unjudged documents, cost confounds. All fixed in the briefs (snapshot, dontAsk, error kinds, pooling, interleaving, bootstrap).
- 2026-12-06: Corpus A's AGENTS.md and library/retrieval.md tell agents to run `bkf search ... --mode hybrid`, which fails here (fastembed not installed; search.yaml has no embeddings section). Kept as is: it is the user's real setup, and a finding for the report. In A, `free` therefore means "told to search, denied"; denials are recorded.
- 2026-12-06: User asked to go in smaller steps and continue only on results, reporting along the way: harness first, then a pilot on corpus A, then decide.
- 2026-12-06: Harness passed review. Smoke run costs about 0.002-0.003 USD per agent run, so the full run is under 1 USD, not 5-15.
- 2026-12-06: Pilot shows a signal; next step corpus A full. Noted: qrels of A judge only library records, agents often return thesis/ synthesis docs (unjudged = 0), so pooling is needed before nDCG means anything.

- 2026-12-06: User pointed out corpus A (thesis library) is not the case that matters: search clearly helps there. Corpus B (bkf) replaced by `~/desmor-hub`, a large product repository in Portuguese (12 questions, `desmor/`). Snapshot = tracked files only (`git ls-files | rsync --files-from`), made by hand and passed as `--work`, then `bkf search warmup` by hand.
- 2026-12-06: Pool judging of A dropped (corpus A no longer the question); pool of D left for later.
- 2026-12-06: Item 2 (one line telling agents about `bkf search`) shipped in `bkf orient`, the text agents see at every session start in a BKF repository.

## Results

Haiku, effort medium. Means over questions; difference = condition minus free, 95% bootstrap interval over questions. Full tables in `runs/*/report.txt`.

| Corpus | Condition | nDCG@5 | recall@5 | cost USD | tokens | used search |
| --- | --- | --- | --- | --- | --- | --- |
| A data-science library | free | 0.51 | 0.58 | 0.0076 | 111k | - |
| | informed | 0.48 | 0.64 | 0.0027 | 43k | 100% |
| | directed | 0.48 | 0.65 | 0.0029 | 41k | 100% |
| D desmor-hub | free | 0.77 | 0.88 | 0.0049 | 79k | - |
| | informed | 0.76 | 0.83 | 0.0031 | 50k | 100% |
| | directed | 0.79 | 0.88 | 0.0027 | 42k | 100% |

- Accuracy: a tie in both corpora (A: -0.03 [-0.14, +0.08]; D directed: +0.03 [-0.05, +0.11]).
- Cost: search is cheaper in both, intervals exclude 0 (A about -64%, D -37..-45%).
- Agents use `bkf search` every time they are told it exists; without being told they never do, even when the repository's AGENTS.md says to (A: 1 denied attempt in 32).
- Tool alone (`bkf search-eval --k 5`, lexical, whole question as query): A 0.53 (0.74 with `--path library/records --passages text`), D 0.34. Agents beat the tool alone on D by rewriting the question into keywords (sometimes in English) and mixing with grep.
- Weak spots: D12 (abstract question) search 0.13 vs free 0.38; D08 fails in every condition (likely a weak question: the answer is in `apps/web/AGENTS.md`).

## Where to improve `bkf search` (from this run)

- Language: `search.py` uses English stopwords (`STOPWORDS`) and the English `porter` stemmer. In a Portuguese repository, "que", "de", "base de dados" weigh in the ranking and "anónimo/anónima/anonimato" do not share a stem. A whole Portuguese question as query ranks off-topic documents first (D01: the database documents instead of `docs/core/fluxos.md`); the keywords "sugestão anónima" rank it first. Candidate: stopwords and stemmer set per bundle in `search.yaml`.
- Query shape: agents do well when they write keywords; the `--help` or the orient line could say so.
- Corpus A's `AGENTS.md` and `library/retrieval.md` (in `~/data-science`) tell agents to use `--mode hybrid`, which fails without `fastembed`.

## Run it again

From the bkf repository root, with `PY="$(uv tool dir)/bkf-tooling/bin/python3"`:

```sh
SNAP=/tmp/desmor-snap; mkdir -p $SNAP
git -C ~/desmor-hub ls-files -z | rsync -a --from0 --files-from=- ~/desmor-hub/ $SNAP/
bkf search warmup --cwd $SNAP --limit 1
Q=records/plans/agent-search-bench/desmor
PYTHONPATH=bkf/tooling $PY bkf/tooling/search_agent_bench.py run $Q/questions.tsv $Q/qrels.json \
  --repo ~/desmor-hub --work $SNAP --out /tmp/bench-D --repeats 2 --jobs 6
PYTHONPATH=bkf/tooling $PY bkf/tooling/search_agent_bench.py report /tmp/bench-D
```

Compare with `runs/full-D/report.txt`. Questions and qrels for corpus A live in `~/data-science/scripts/library/benchmark/search/` (pass `--hide scripts/library/benchmark`). Note: since this run, the `free` condition also sees the orient line about `bkf search` (it is in the injected orientation), so `free` is no longer "not told" unless the harness strips that line.

## Resume

Closed 2026-12-06. Raw agent streams were not kept (15 MB); `results.jsonl` holds every scored row.
