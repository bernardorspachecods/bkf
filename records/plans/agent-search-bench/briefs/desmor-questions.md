## Result

A benchmark question set about the repository `~/desmor-hub` with graded relevance judgments, in the format `bkf search-eval` reads, written to `/Users/bernardopacheco/.plan-runs/bkf/agent-search-bench/desmor/` (outside the repository):

- `questions.tsv`: tab-separated, header `id	origin	question`, 12 rows `D01`…`D12`, `origin` set to the question's kind (`owner`, `howto` or `paraphrase`).
- `qrels.json`: an object mapping each id to `{"/path/to/doc.md": grade}`, paths rooted at the repository root. Grade 2: the document an agent must open to act correctly (it owns the answer). Grade 1: useful, partial, or links to the owner. Every question has at least one grade-2 document; judge every document that meets grade 1 or 2, with no cap.

The questions are what an agent working in this repository would really need to find before acting on a task the user gives it. Mix:
- 4 `owner`: where a rule, invariant or decision is owned (for example a business rule of an app, a data model invariant, a release rule).
- 4 `howto`: how to do a task the repository has a procedure for (for example a check, an import, a publication step).
- 4 `paraphrase`: phrased in the words a user would type, sharing no distinctive word with the grade-2 document's title, description or headings.

Write the questions in European Portuguese (the repository's language), one sentence each, without naming the file or its path. Spread them across the repository: at least 4 different top-level areas among `docs/`, `repo-library/`, `apps/`, `packages/`, `scripts/`, `supabase/`, `plans/`.

Stop when both files exist, every path resolves, and the set meets the mix.

## Start from

- `~/desmor-hub/MAP.md` and the maps it links: the documents and what each owns (their descriptions say it).
- The format: `~/data-science/scripts/library/benchmark/search/questions.tsv` and `qrels.json`, a finished example of the same two files for another repository. Read them; do not change them.
- Judged paths must be Markdown documents the search indexes: tracked (`git -C ~/desmor-hub ls-files`), with YAML frontmatter, or an `AGENTS.md`. Not a `MAP.md`, `feedback.md`, `ideas.md`, anything under `records/`, nor code files.

## Creates

`/Users/bernardopacheco/.plan-runs/bkf/agent-search-bench/desmor/questions.tsv`
`/Users/bernardopacheco/.plan-runs/bkf/agent-search-bench/desmor/qrels.json`

## Out of scope

Do not change anything in `~/desmor-hub` (read only). Do not use `bkf search` or `bkf search-eval` to choose questions or judge documents: the set measures that tool, and building it with it would bias the result. Find documents through the maps, `grep -r` and reading.

## Gate

None applies (the files live outside any repository); the reviewer judges.

## Criteria

- Each grade-2 document really owns the answer: reading it is enough to act; a reviewer reading the question and the document agrees.
- No obvious owner is missing: for each question, the other documents that discuss the topic are judged or clearly off-target.
- The 4 paraphrase questions share no distinctive word with their grade-2 document's title, description or headings.
- `python3 -c 'import json; json.load(open(...))'` parses the qrels; every qrels id has a question row and every path exists in `git -C ~/desmor-hub ls-files`.
