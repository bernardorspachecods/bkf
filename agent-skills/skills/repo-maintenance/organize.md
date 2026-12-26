# Organize a repository

For a repository with no organization for agents, or an outdated or scattered one. It is a conversation: what the repository needs comes from its readers, purposes, lifecycles and authority, and reading files does not show the user's needs. An app and a thesis end with different documents. The rules of [SKILL.md](SKILL.md) hold throughout.

**The user decides, then you execute.** Keep the proposal and each settled decision in a file the user can open, not only in the chat. Assume every area is live: ask about one only when the repository shows it may be stale (leftovers of an earlier scheme, links to areas that are gone, documents that contradict the code).

## 1. Read, changing nothing

- **Inventory** the documents, folders, maps, context files, and the files no map lists (spreadsheets, PDFs, data). List from the filesystem, not from git: ignored local files count too. Notes files at the root (`notes.md`, `notes2.md`...) are the user's, and no map lists them.
- **Baseline.** Find the repository's own checks (documentation, tests, lint, CI) and run the cheap read-only ones, so that a failure that was already there is not taken for yours.
- **Findings,** in a working note outside the documents: the same fact in several places, statements that contradict each other or the code, orphaned files, areas that look stale. In an outdated repository, also what it says it has and does not: stale maps, routes to retired areas, a retired workspace presented as current, descriptions that no longer match.

## 2. Understand, one question at a time

Choose each question from the last answer and from what you read. What the repository, its git history or BKF already answers is an assumption to list in the target, not a question. Ask with a proposal and your recommendation ("this folder looks like the active thesis and that one like an abandoned attempt; is that right?"), and openly only where you have nothing to propose.

Before step 3 you know:

- what the repository is for, and who reads it besides the user and their agents;
- the tasks that recur;
- which areas exist and which are stale;
- what must be written down because the sources do not show it;
- which unlisted files matter enough to log;
- the owner of each fact now stated in several places.

## 3. Propose the target as a whole

One untracked working note, a section per area: the documents it has, what each owns and what a close neighbor owns instead, the unlisted files to log, what to merge, move or remove, and your assumptions. The user approves the whole or marks what to change. When the user says to decide everything yourself, propose it all the same and wait for that approval.

The choices to make:

- **What every session loads:** what the repository is, what it is for, and the rules its agents need everywhere, in a short root `AGENTS.md`.
- **A map for a folder** only when it is a boundary where work starts. A task route only for a request that crosses areas or could belong to two documents.
- **The page,** or a main page and one for each app, as [SKILL.md](SKILL.md#what-a-document-holds) says.
- **A `repo-library/`** when a procedure has repeated and the user approves it, by the `repo-library` skill.
- **`feedback.md` and `ideas.md`** when the user wants them, with the rule for logging in `AGENTS.md`.

## 4. Execute, once the target is approved

Move, merge and remove, then describe every document in the maps. Where old and new must coexist for a while, the description of the old one says it is stale.

Under BKF, the repository is one bundle:

- The root `MAP.md` alone declares `bkf_version`. A folder that was a bundle of its own becomes an area: `bkf upgrade` removes its version, and you merge its root-only files into the root's.
- Each document that agents should find carries `bkf: document` and a `description` of what it owns in its frontmatter, and each map a description of its own.
- Run `bkf inventory --write`, then `bkf validate`, until it passes: its messages give the form of what is missing.

## 5. Prove it, then ask the user to confirm

1. Run the checks of step 1 against the baseline and, under BKF, `bkf validate` and `bkf inventory --check`.
2. Read the root map as if the repository were new to you. A row that does not make its area clear alone needs another description.
3. Search every file, ignored ones included, for the old names and paths, for facts still in two places and for stale areas not flagged.
4. Trace two or three real tasks the user names, from the map to the documents they need.
5. Report what you checked and what you did not. Remove the working notes and any exported transcript unless the user wants them.

The repository is organized when the user says so.
