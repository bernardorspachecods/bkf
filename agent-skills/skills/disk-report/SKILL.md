---
name: disk-report
description: Measure what takes disk space on the user's Mac and present it as a table with a risk per item (Claude and Codex sessions, caches, Xcode, VMs, app data). Use when the user wants to free disk space or asks what is filling the disk. It is read-only and never deletes anything; do not use to clean up git branches or worktrees (use `bkf prune`).
---

# Disk report

Run [scripts/disk-report.sh](scripts/disk-report.sh) once, in the background under `timeout 600`: it takes about two minutes on a full disk. It holds the risk of each item: when the user settles one, or an app moves its data, correct it there.

Show its table first and the unclassified detail after it, then add:

- the total that the "Nenhum" and "Baixo" rows would free, as an estimate;
- what you did not check that matters to a "Médio" row, such as whether Codex needs its history to resume sessions;
- for the items without a risk, what you do not know about them, instead of a guess.

Then ask what to remove, and stop. **Delete nothing before the user names the items,** not even what is marked safe, nor when they say "limpa tudo". Then delete exactly those, and report the free space before and after and what could not be removed.
