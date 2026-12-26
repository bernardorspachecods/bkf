---
name: repo-maintenance
description: Use when your change makes a repository's document false or you are about to add to one, when you are about to write down a decision or a prohibition, when organizing, restructuring or pruning a repository's documents, or when writing or revising a document that other agents will act on, with or without BKF.
---

# Repo maintenance

Agents find a document through a map: an index whose rows say what each document owns. Under BKF the maps are generated from the documents' descriptions, and `bkf validate` says how to fix what it refuses. Without BKF, use the index and checks the repository has.

To organize a repository for the first time, or again when it is outdated, open [organize.md](organize.md).

## What a document holds

The code and the documents explain a repository together: the code says how it works, the documents say what the code cannot.

1. **Only what the sources cannot say.** What the repository is for and for whom, what the user decided and why, what was refused, where it is heading, and the outside fact no script can hold, such as how production differs.
2. **Only what the user said, or an outside fact you verified.** Your own choice, a conclusion or a reading of the code is a proposal: show it to the user, and write it once they agree. Never word as theirs what they did not say.
3. **No description of code:** no flags, files, screens, fields or present behavior, even behavior the user asked for, and no pointer to where things are. The test: if the sentence and the source disagreed, would the source be the one to fix? A decision may name the thing it is about ("`x` is unused on purpose, do not drop it"). In doubt, leave it out: a missing sentence costs a search, a stale one misleads. A document that is itself the work, such as a thesis chapter, is a source.
4. **Code that misleads is fixed in the code.** Two implementations of one thing, a name that says something else, a change with a place that nothing flags when it is missed: fix it when it is in your scope, or log it as work to do. Never write a document to help agents around it.
5. **What an agent must never do is a guard, a hook or a check,** never a sentence in a document or a skill. A prohibition in prose that you meet becomes a guard, or is reported to the user; the sentence goes once the guard holds. This is about the agent's own actions: who sees what in an app is a product rule and stays in the documents.
   - Any other rule that can be checked leaves the documents once a check that can fail holds it; the failure message is its documentation. A product rule the user confirmed stays: the tests take their expected result from it.
6. **Nothing for the public by default.** A document has a reader in the work.

**One page for the repository,** short enough to be read whole. When it holds several apps and work in one does not need the others, one main page and a small one for each app that has something to say. Never one for each topic: agents open them all. A procedure that repeats and needs judgment goes in the `repo-library`, by its skill.

A session loads only what the repository is and what it is for. The rest is opened when needed, through a map row that says what the document owns.

## Changing documents

- **Correct or delete what is false.** Add a sentence only if an agent would go wrong without it.
- **One owner per fact.** Change it where the maps say it lives; elsewhere, link to it. When one change edits several files, a copy exists: remove it.
- **The authority wins.** The sources settle what is true, documents what is intended. When they, or the user's account, disagree, say so.
- **Split by use, not by length:** only when an agent on one task does not need the rest.
- **Revise, do not append.** The document reads as if written once. Check that no requirement of the old text is lost.
- **Work in progress is not a document.** Plans live where the repository keeps them; dates, measurements and history stay in git. Of a finished plan, only what rules 1 and 2 allow moves to a document.
- **Keep the feature diagram true.** Where the repository has a `features.json`, a change that adds, removes, renames or reconnects a feature corrects its lines (`bkf help diagram`), because it is the diagram the user reads.
- **Fix what is clearly wrong and say so; ask about what is not.** When maps are stale in several places or an area no longer matches its use, stop: the user starts a restructuring.

## Prune the documents

When the user asks for it, on the whole repository or one area.

1. **Measure.** Count the words of each document.
2. **One batch per area,** one commit per batch. Read its code before its documents.
3. **Confront each sentence with the code.** Delete what describes the code, what a check holds, and what is false. Keep what rule 1 holds, even when the code follows it today: only the user undoes the user's decisions. A decision with nobody named goes to the user as a list, to keep or to cut.
   - Before you call a sentence false, prove it in the code: is what a rule lists reachable at all? An exception list does not prove a rule false.
   - Call something accepted or decided only with a source that says so. An open gap stays a gap.
   - After merging sections or columns, check that no requirement is lost and no block sits in the wrong flow.
4. **Keep the reasons.** The reason of a decision that stays moves beside it. The reason of how the code is built becomes a check or a code change, or goes.
5. **Hand contradictions to the user.** Where a document and the code disagree on a rule of product, access, calculation, privacy or security, keep the sentence and report the case.
6. **Fix what pointed at deleted text:** maps, links and anchors. Run the repository's checks.
7. **Report** the words before and after for each document, and the contradictions.
