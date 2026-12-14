---
name: repo-maintenance
description: Use when your change makes a repository's document false or you are about to add to one, when organizing, restructuring or pruning them, or when writing or revising a document that other agents will act on, mostly under BKF.
---

# Repo maintenance

A BKF repository is written for agents. Each document's description says what it owns; maps are generated from the descriptions and injected at session start, so you find a document by what it owns. `bkf` and its hooks check the structure.

- **Documents guide; the sources tell.** The agent will read the sources (code, types, tests, data) anyway. A document gets it to the right place with the context they cannot give, and holds only three things: orientation (what an area is, what owns what), intent (why, boundaries, the rules someone decided, what was refused and why, the gaps accepted, what is still to build), and repeatable workflows that need judgment. A fact from outside the repository that no script can hold, such as how production differs, is one line where it matters. Never restate a source: no fields, routes, screens, flags, test coverage or file-by-file lists. A document that is itself the work, such as a thesis chapter, is a source.
- **No new prose by default.** When your change makes a document false, correct or delete the sentence. Add one only if the agent would go wrong without it and, if the source disagreed with it, the source would be the one to fix. How a screen or a command behaves today is description, even when the user asked for that behavior: a change of it would correct the sentence, not the code. When in doubt, leave it out: a missing sentence costs a search, a stale one misleads. But record the intent of a decision that the sources do not show and a future agent would undo by mistake.
- **What can be checked becomes a check,** and once the check exists, and can fail, its rule leaves the documents. Its failure message is its documentation: do not describe the check anywhere else. The exception is a rule of the product's domain that the user confirmed: it stays, because the tests take their expected result from it.
- **One owner per fact.** Change a fact where the maps say it lives, and link to it elsewhere. Editing several files for one change means a copy exists: remove it.
- **The authority wins.** Documents record intent; the repository's sources of authority, whatever their form, settle what is true. When they disagree, or the user's account differs, say so instead of resolving it silently.
- **Split by use, not by length.** Split a document only when an agent that opens it for one task does not need the rest; sections that change in the same commits stay together.
- **Revise, do not append.** Leave each document you touch reading as if written once. Keep facts, paths and identifiers exact, and check what the old text required that the new one drops.
- **Work in progress and history are not documents.** Plans live where the repository keeps them; measurements, dates and how it came to be stay in git. Of a finished plan, only the intent worth recording moves to its owner.
- **Fix what is clearly wrong, ask about what is not.** Correct a clear contradiction you meet and say so. When maps are stale in several places or an area no longer matches how it is used, stop: restructuring is a conversation the user starts.

## Prune the documents

When the user asks to prune the documents of the whole repository or of one area. The criterion is the rules above; this is the order to apply them in.

1. **Measure.** Count the words of each document before you start.
2. **One batch per area,** one commit per batch. Read the code an area documents before its documents.
3. **Confront each sentence with the code.** Delete what describes the code, what a check already holds, and what is false. Keep the intent, the why, the decisions refused, the risks accepted, the rules someone decided, even when the code follows them today, the requirements still to build, the procedures, and the provenance of each decision (who decided). A decision made by the user is not undone without asking the user.
   - Before you call a sentence false, prove it in the code. For example, check whether what a rule lists is reachable from the code at all. An exception list does not prove a rule false.
   - Never label something accepted, decided or an accepted risk without a source that says so. An open gap stays a gap.
   - When you merge sections or columns, check that each requirement and each block still sits in the right place. Merging loses requirements and attaches blocks to the wrong flow.
4. **Keep the reasons.** A reason inside a description of code stays in the document, or becomes a check or a code change.
5. **Hand contradictions to the user.** Where a document and the code disagree on a rule of product, access, calculation, privacy or security, keep the sentence and report the case. Do not choose the side.
6. **Fix what pointed at deleted text:** maps, links and anchors. Run the repository's checks.
7. **Report** the words before and after for each document, and the contradictions handed over.
