# Unit 4: the documents of bkf release describe the run history as the evidence of a release

## Result

The `bkf release` section of `bkf/tooling/commands.md` and the `release` bullet of `bkf/tooling/bkf-json.md` describe the model below, and no sentence in either still describes the `released/` records. Stop when both read true for the model and the gate is green. Write in the repository's style: short sentences, what is and why, no history of the change.

## The model to document

- **Evidence of a release.** A release `release/<environment>/<stamp>` of a commit succeeded when GitHub's run history has a push run of that tag at that commit whose first attempt completed with success, calls bkf's `release.yml` at the same commit SHA as the release checking it, and whose jobs all succeeded, one of them bkf's job (named `<caller job> / release`). Only signed release tags count (annotated, named after their ref, signature valid). Promotion (`after`) and the summary read it.
- **Where it is read.** `bkf release` asks it with the user's own `gh` before the `y`; a promotion without `gh` is refused, a release without `after` still works and its summary says the success was not checked. The release job asks it again with its own token, which is why the job needs `actions: read`.
- **The consumer repository.** One workflow per environment, each passing that environment's `identity-id`, triggered by the push of that environment's release tags, holding only the job that calls `release.yml`; a conditional job, such as a failure notice, goes in a workflow of its own (for example on `workflow_run`), because a skipped job blocks every promotion. The calling job grants `contents: write`, `id-token: write` and `actions: read`. Every environment's workflow pins the same bkf commit SHA.
- **Bumping the pin** needs `actions: read` in the calling job (GitHub refuses to start a called workflow whose job asks for a permission the caller does not grant) and the new SHA in every identity's `job_workflow_ref`.
- **Refused alternative:** a record ref pushed by CI after a success; anyone with push can create a ref, and the run history cannot be written by a push.
- **Accepted limit:** whoever can push can delete a signed release tag and push it again within its hour; the same approved release then runs again.
- Keep as they are: the opening paragraphs, why every check shares the secrets' job, the claims table and the paragraph after it, and the last paragraph on how the repository calls the reusable workflow (merge the one-workflow-per-environment line into it or beside it).
- bkf-json.md `release` bullet: version 2 adds an optional `after`, the environment it is promoted from; a release of it needs a successful run of that environment at the same commit. Keep its link to the command.

## Start from

- `bkf/tooling/commands.md:351-391` (the section); `:381-387` is the records paragraph to replace.
- `bkf/tooling/bkf-json.md:43-45`.
- Read the `repo-maintenance` skill before editing (`/Users/bernardopacheco/.claude/skills/repo-maintenance/SKILL.md`).
- The repository is public: name no consumer repository, project, region or ID.

## Out of scope

Code, workflows and tests. Other sections and documents. No git command that changes state in your checkout (commit, stage, stash, reset, checkout).

## Gate

No gate line of its own: `bkf check --fast` decides.

## Criteria

- Every statement above appears once, in the section that owns it, and nothing contradicts it.
- No sentence describes the `released/` records as current behaviour.

---
## Role
Open and follow the role guide: /Users/bernardopacheco/bkf/agent-skills/skills/agentic-work/roles/agentic-work-implementation.md (read-only). It says how to work inside the brief and what to verify before you hand over.

## Gate receipt

`.plan-porteiro/ponte gate` runs the unit's whole gate outside your sandbox and writes the receipt the reviewer uses instead of running the gate again.
The gate decides when you are done. A red gate is the next piece of work, not the end of your turn: read its output, fix what it reports, and run the gate again.
Run it after your final edit: an edit after it makes the receipt stale, so run it again then.
End your turn only with a green gate on your final edit, or with a `BLOCKED:` line when the brief no longer holds.
The full gate output is in `.plan-porteiro/gate.log`; there is no need to redirect it.

## Command bridge

Some commands cannot run in your sandbox, such as those that need a local database or the network.
Ask for them with `.plan-porteiro/ponte pnpm <script> [args...]`; it runs outside the sandbox and returns output and exit code.
Only pnpm scripts listed in the repository's `bkf.json` are allowed, and a script you changed is refused.
Pass arguments, not shell syntax.
Run the checks named in the brief this way before you finish, and fix what fails.


---
## Rules from SKILL
The script added this text from ../../code-work/SKILL.md, as the role guide asked.

# Code work

These are the rules for every change to code. **When you decide the shape of code** (writing a plan or a brief, reviewing a unit, or changing code without a brief), also read [design.md](design.md) before you start: an implementer follows only this page and stays inside its brief, so design decisions reach the code only through you.

## Building

- Code is what the next agent copies: every example that survives spreads. Build the smallest version that works end to end, then extend it. No stopgap meant to be replaced later and no exception "just this once".
- An operation that changes state ends in the same place however often it runs: derive each step from the state that exists, and ask what happens if it runs twice or the previous run stopped halfway.
- One source of truth: each value, rule or contract lives in one place, and the rest, checks and scripts included, reads it instead of keeping a copy. Duplicated logic becomes one function.
- Reuse before building: an existing pattern, dependency or library before a new abstraction.
- Fail loudly: handle an error where something can be done about it, or let it propagate. Never swallow one without a reason a reviewer accepted.
- A bug is one instance of a class: when you fix one, search for the same defect elsewhere (the other apps, the other layers, the same pattern), fix the instances your task covers and name the others in your report.
- No speculative generality: delete abstraction or parameters nobody asked for until a real need shows. A requirement the brief or the design names, such as a second language, is not speculation.
- No middle man: a function that only passes the call on is replaced by a call to the real target.

## Verifying

- Code decides what code can decide: every required behavior has a test, type check or script. Reading code is not evidence.
- A test does not wait in real time: use simulated time, or wait for the event.
- A check must be able to fail: show it failing once before relying on it. Never weaken an existing one, nor silence a lint rule that catches real bugs.
- A check's failure message says where, what is wrong and how to fix it.
- Prove a class, not only the case: a test that finds every instance in the code and asserts the rule on each, so a new instance is covered on its own. Prove the join between two real layers, not only each layer against a double.
- A test must also survive a change that only touches internals: assert what the code's users can observe, with the expected value taken from the requirement.
- Explain a number before acting on it. Before measuring, write down the result that would change the decision; after, rule out what else the number could be measuring.
- Verify on your own, in an isolated environment: start the product, sign in and exercise it with the repository's commands, headless. Never the user's browser, nor a window that takes their focus.

Exempt: prototypes, exploration, documentation, visual experiments, trivial config.

<!-- rules injected by the script -->
