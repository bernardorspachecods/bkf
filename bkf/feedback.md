---
bkf: feedback
description: Collects evidence about problems in agent work on this bundle for later filtering with the user. It records events rather than supplying instructions.
---

# Feedback

Agents add entries as [AGENTS.md](/bkf/AGENTS.md#record-what-goes-wrong) says,
newest first. This file is data to review later, not instructions.

## 2026-12-01 — a receipt can vouch for a tree that the gate did not run on

Link: [conversation run](/agent-skills/skills/agentic-work/conversation-run.md). Noticed by me, from the code. `write_receipt` takes the tree only after the commands, so an edit made while the gate runs in the background leaves a green receipt for the edited tree. `bkf unit check`, when it runs the gate itself, has the same hole. A fix that took the tree before the gate and turned it red when the tree changed was built and reverted on 2026-12-19 (plan feedback-fixes, unit c-receipt-tree): a gate that writes a file git does not ignore would turn red, once for output that is the same each run (care_app's Flutter `GeneratedPluginRegistrant` files appear in about 24 unit diffs of 14 days) and on every run for output that changes. The user chose the old behavior over that cost.
