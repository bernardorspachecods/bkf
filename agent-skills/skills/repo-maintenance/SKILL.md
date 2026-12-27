---
name: repo-maintenance
description: Use before you plan or make a change to a repository's documents, write down a decision or a prohibition, or write anything other agents will act on, and when pruning or organizing the documents, with or without BKF.
---

# Repo maintenance

The code says how the repository works, and agents read it. A document says only what the code cannot.

**When you prune, be aggressive:** hold every sentence to the rules below, and delete what does not clearly pass. Never move it elsewhere.

## Rules

- **What belongs:** what the repository is for and for whom, what the user decided or refused and why, where it is heading, and outside facts you verified, such as how production differs.
- **Nothing the code says:** no flags, files, screens, fields or behavior, even behavior the user asked for, and no pointer to where things are. The test: if the two disagreed and you would correct the sentence, not the code, delete it. In doubt, leave it out: a missing sentence costs a search, a stale one misleads. A document that is itself the work, such as a thesis chapter, is exempt.
- **One place.** Agents read every document anyway, so put it all on one page, each fact once. Rewrite, do not append.
- **Code that misleads is fixed in the code,** or logged as work to do, never explained in a document.
- **What a check can hold is a check,** and its failure message is the documentation. What an agent must never do is a guard, not a sentence: build it or report it to the user. A product rule the user confirmed stays, because the tests take their expected result from it.
- **Only the user undoes what the user decided.** When a document and the code disagree on a rule of product, access, calculation, privacy or security, keep the sentence and tell the user.
- **`features.json`,** where there is one, follows a change to the features it draws (`bkf help diagram`).
