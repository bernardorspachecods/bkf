---
name: repo-maintenance
description: Use when your change makes a repository's document false or you are about to add to one, when organizing or restructuring them, or when writing or revising a document that other agents will act on, mostly under BKF.
---

# Repo maintenance

A BKF repository is written for agents. Each document's description says what it owns; maps are generated from the descriptions and injected at session start, so you find a document by what it owns. `bkf` and its hooks check the structure.

- **Documents guide; the sources tell.** The agent will read the sources (code, types, tests, data) anyway. A document gets it to the right place with the context they cannot give, and holds only three things: orientation (what an area is, what owns what), intent (why, boundaries, what was refused and why), and repeatable workflows that need judgment. Never restate a source: no fields, routes, screens, flags or file-by-file lists. A document that is itself the work, such as a thesis chapter, is a source.
- **No new prose by default.** When your change makes a document false, correct or delete the sentence. Add one only if it stays true when the source changes but the intent does not, and the agent would go wrong without it. When in doubt, leave it out: a missing sentence costs a search, a stale one misleads. But record the intent of a decision that the sources do not show and a future agent would undo by mistake.
- **What can be checked becomes a check,** and once the check exists, and can fail, its rule leaves the documents. Its failure message is its documentation: do not describe the check anywhere else.
- **One owner per fact.** Change a fact where the maps say it lives, and link to it elsewhere. Editing several files for one change means a copy exists: remove it.
- **The authority wins.** Documents record intent; the repository's sources of authority, whatever their form, settle what is true. When they disagree, or the user's account differs, say so instead of resolving it silently.
- **Revise, do not append.** Leave each document you touch reading as if written once. Keep facts, paths and identifiers exact, and check what the old text required that the new one drops.
- **Work in progress and history are not documents.** Plans live where the repository keeps them; measurements, dates and how it came to be stay in git. Of a finished plan, only the intent worth recording moves to its owner.
- **Fix what is clearly wrong, ask about what is not.** Correct a clear contradiction you meet and say so. When maps are stale in several places or an area no longer matches how it is used, stop: restructuring is a conversation the user starts.
