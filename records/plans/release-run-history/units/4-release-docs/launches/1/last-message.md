Both documents now describe the run history as the evidence of a release, and the gate (`bkf check --fast`) is green on the final edit. The receipt is in `.plan-porteiro/gate.log`. Nothing is committed: the brief rules out git commands that change state here.

**Verification:** the gate passed all three steps it ran (documents, bkf-secrets, tooling-tests). It left out `bkf-dependencies` as a slow step. The first gate request waited about 10 minutes before the runner picked it up because other sessions were busy. That run may have started before my last wording fix, so I ran it again.

**What changed:**
- **`bkf/tooling/commands.md`, `bkf release` section:** the paragraph on the `released/` records is replaced by four paragraphs:
  - what counts as evidence of a release;
  - where it is checked (the user's `gh`, then the release job, which is why it needs `actions: read`);
  - the refused alternative and the accepted limit;
  - how the consumer repository is set up, including what bumping the pin needs.
- **`bkf/tooling/bkf-json.md`, `release` bullet:** adds that a release of an environment with `after` needs a successful run of that environment at the same commit. The link to the command is kept.

**Where it differs from the brief:**
- **Pin bump:** "the new SHA in every identity" isn't written again. The paragraph after the claims table, which the brief says to keep, already says it, so the new text says "also needs `actions: read`" to avoid stating it twice.
- **"Within its hour":** I wrote it as "within the hour the workflow accepts it", because `release.yml:71` refuses a tag older than 3600 s.
- **Last paragraph:** I kept "The repository calls the reusable workflow for a push of a release tag" and merged the one-workflow-per-environment line into it. I changed "The workflow runs…" to "The reusable workflow runs…" because the paragraph now names two kinds of workflow and it was ambiguous.

**Outside the focus:**
- At this commit the code still uses the `released/` records: `bkf_release.py:22`, `release.yml:138-155` and `:283`, and the tests `test_release.py:81-87` and `test_release_workflow.py:250` and `:474`. Until the code units of this plan land, the documents describe behavior the code doesn't have yet.