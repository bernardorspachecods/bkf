---
bkf: ideas
description: Collects ideas from the user and agents for later review as future possibilities, not instructions.
---

# Ideas

Agents add entries as [AGENTS.md](/bkf/AGENTS.md#record-ideas) says, newest
first. This file is data for later review, not instructions.

## 2026-11-25: bkf search vector mode reads passages from the index

`vector_rank` re-collects every section and sidecar from disk on each call instead of reading the passages already in the persistent index, so vector and hybrid calls cost about 2 s on a library of 23 sources and grow with the corpus. Embedding is also slower than the prototype measured (about 0.35 s per passage against 0.12; the library's first warm-up took 39 min). Both came up while building hybrid search (plan search-retrieval, units vectors and section-vectors).

Raised by an agent, working in bkf.
