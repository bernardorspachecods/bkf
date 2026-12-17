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
