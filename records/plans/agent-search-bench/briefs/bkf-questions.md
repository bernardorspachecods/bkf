## Result

A benchmark question set about this repository (bkf) with graded relevance judgments, in the format `bkf search-eval` reads:

- `bkf/tooling/search-bench/bkf-questions.tsv`: tab-separated, header `id	origin	question`, 10 rows `B01`…`B10`, `origin` set to `agent`.
- `bkf/tooling/search-bench/bkf-qrels.json`: an object mapping each id to `{"/path/to/doc.md": grade}`, grades 2 (owns the answer: the document an agent must open to act correctly) or 1 (useful, partial or links to the owner). Every question has at least one grade-2 document; judge every document that meets grade 1 or 2, with no cap.

The questions are what an agent working in this repository would really need to find before acting, for example: where a rule is owned, how to do a task the repository has a procedure for, why something is built a certain way. Mix:
- 4 "where is X owned / what governs X" (rules, formats, limits);
- 3 "how do I do Y" (a procedure);
- 3 phrased in words the owning document does not use (a paraphrase a user would type), so that exact-word lookup alone does not find them.

Write the questions in English, one sentence each, without naming the file or its path.

Stop when both files exist, every path resolves and the set meets the mix.

## Start from

- `/MAP.md`, `/bkf/MAP.md`, `/agent-skills/MAP.md` and the maps they link: the documents and what each owns.
- The format: `~/data-science/scripts/library/benchmark/search/questions.tsv` and `qrels.json` (a finished example of the same files for another repository; read them, do not change them).
- Judged paths must be documents the search indexes: tracked Markdown files with BKF frontmatter, or an `AGENTS.md`; not `MAP.md`, `feedback.md`, `ideas.md`, anything under `records/`, nor code files. Check each path with `git ls-files`.

These two files will be hidden from the agents under test (the harness copies the repository without them), so they may live in the repository.

## Creates

`bkf/tooling/search-bench/bkf-questions.tsv`
`bkf/tooling/search-bench/bkf-qrels.json`

## Out of scope

Do not use `bkf search` (or `bkf search-eval`) to choose questions or judge documents: the set measures that tool, and building it with it would bias the result. Find documents through the maps, `grep` and reading. Do not change any existing file except adding one row to the "Artifact references" list in `bkf/tooling/MAP.md` for the `search-bench/` folder, saying only when to open it (under 160 characters).

## Gate

```gate
bkf validate .
bkf inventory --check .
```

## Criteria

- Each grade-2 document really owns the answer: reading it is enough to act; a reviewer reading the question and the document agrees.
- No obvious owner is missing: for each question, the other documents that discuss the topic are either judged or clearly off-target.
- The 3 paraphrased questions share no distinctive word with their grade-2 document's title, description or headings.
- The questions are spread across the repository (format, tooling, skills, manual), not all from one document.
- `python3 -c` with `json.load` parses the qrels, and every id in the qrels has a question row.
