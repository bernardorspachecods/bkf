---
name: software-factory
description: "Apply the software factory library to the current repository: see what it lacks for agents to work and verify on their own, agree where to start, clean an area, prune its documents, and report what the library missed. Use only when the user invokes it."
disable-model-invocation: true
---

# Software factory

The library at `~/software-factory` holds the knowledge; this skill holds the path from it to this repository. Read it there and do not copy it here: a rule of the library reaches this repository as a check, a command or code.

## Orient

Read the principles and the core in `principios.md`. Read the section of `tecnicas.md` for the moment you are in, and `ferramentas.md` before choosing a tool. If the user named a narrow task, read only what serves it.

## See the repository

For each core capability the task touches, find what does that job today and run it. A document that says it exists is not evidence. Read a command before running it, and do not run one that could reach production or shared data. Tell the user what works, what is partial and what is missing, each with the file or the command output.

## Agree

Recommend one place to start: where bad code is most likely to be copied. Judge it from the code, by two things together:

- **How bad it is.** Read real files of each area, not only counts: the same thing done in several ways, rules bypassed, logic in the wrong layer, copied blocks, oversized files and functions, dead code, suppressed checks, behavior no test would catch. Show examples with file and line.
- **How much it spreads.** How often the area changes (git history) and how much other code follows or depends on it.

Corrections in review and feedback are one more signal, never the only one: they show only what someone noticed. The goal is a number and its target, counted after reading what it counts.

## Clean an area

In this order:

1. **Inventory.** List the ways the same thing is done and what is done by hand.
2. **Canonical.** Choose one form and impose it as principle 3 says.
3. **Check and ratchet.** Reject what does not use the canonical form. Keep a baseline only for what needs judgment (principle 5).
4. **Migrate.** If a mechanical, equivalent fix exists, fix all the legacy at once, with no baseline. Migrate the rest until the baseline is zero.
5. **Verify.** Compare before and after, with no new problem.
6. **Minimal document.** Prune the documents of the area as [Prune the documents](#prune-the-documents) says.

## Prune the documents

For the whole repository, or one area at the end of a cleanup. The criterion is principle 2 and the rules of `repo-maintenance`; this is the order to apply them in.

1. **Measure.** Count the words of each document before you start.
2. **One batch per area,** one commit per batch. Read the code an area documents before its documents.
3. **Confront each sentence with the code.** Delete what the code, a check or a test already says, and what is false. Keep the intent, the why, the decisions refused, the risks accepted, the rules with no proof in the code, the requirements still to build, the procedures, and the provenance of each decision (who decided). A decision made by the user is not undone without asking the user.
   - Before you call a sentence false, prove it in the code. For example, check whether what a rule lists is reachable from the code at all. An exception list does not prove a rule false.
   - Never label something accepted, decided or an accepted risk without a source that says so. An open gap stays a gap.
   - When you merge sections or columns, check that each requirement and each block still sits in the right place. Merging loses requirements and attaches blocks to the wrong flow.
4. **Keep the reasons.** A reason inside a description of code stays in the document, or becomes a check or a code change, as principle 3 says.
5. **Hand contradictions to the user.** Where a document and the code disagree on a rule of product, access, calculation, privacy or security, keep the sentence and report the case. Do not choose the side.
6. **Fix what pointed at deleted text:** maps, links and anchors. Run the repository's checks.
7. **Report** the words before and after for each document, and the contradictions handed over.

## Give back

When you adopt, reject or discover something that meets the entry criterion in `organizar.md`, or when the library fell short, write an entry in `~/software-factory/inbox/`, as it happens:

- One file per topic, `YYYY-MM-DD-<repo>-<topic>.md`, in Portuguese. Update it while it is there.
- A technique: the problem, what the repository chose and why, the alternatives, and the state (adopted and where, trying, proposed, rejected).
- A shortfall: what you were trying to do, what you read, and what was missing or misled you.
- What you do not know is marked as unconfirmed, never invented.
- Write only in `inbox/`, without committing.
