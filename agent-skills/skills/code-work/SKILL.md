---
name: code-work
description: "Use whenever you write, fix, plan or review code: the rules for building and verifying it, and, for whoever decides its shape in a plan, a brief or work without a brief, the design principles."
---

# Code work

**When you decide the shape of code** (a plan, a brief, a review, or a change without a brief), also read [design.md](design.md) first. An implementer follows only this page.

## Building

- **Code is what the next agent copies.** Build the smallest version that works end to end, then extend it. No stopgap, and no exception "just this once".
- **Reuse before building,** and keep each value, rule or contract in one place that everything else reads, checks and scripts included.
- **An operation that changes state ends in the same place however often it runs,** also when the last run stopped halfway.
- **Fail loudly:** handle an error where something can be done about it, or let it propagate.
- **A bug is one of a class.** Search for the same defect elsewhere, fix the instances your task covers and name the others in your report.
- **Nothing speculative:** no parameter, abstraction or pass-through function that nobody needs yet. A requirement the brief names, such as a second language, is not speculation.

## Verifying

- **Every required behavior has a test, type check or script.** Reading code is not evidence. One test per rule, with the expected value taken from the requirement, asserting what the code's users observe.
- **Prove each thing once,** where its result can still change something: another test, or another run, needs a risk you can name that nothing else covers.
- **Tests do not pile up.** Speed is not the reason to delete one; having nothing left to catch is:
  - A test goes when what it guards can no longer break: a migration Production already has, code that is gone. A rule still in force inside it moves first to a test of the code as it is now.
  - A test of a file nobody may change, such as a published migration, can never fail: replace it with one that runs the current code.
  - Prove a rule in the cheapest place that would catch it, and add a slower test only for what the cheaper one cannot see.
- **A check must be able to fail:** break what it guards once and watch it fail. Never weaken one, nor silence a lint rule that catches real bugs. Its message says where, what is wrong and how to fix it.
- **Prove the class and the join:** a test that finds every instance in the code, so that a new one is covered, and one that runs two real layers together, not each against a double.
- **Tests stay fast,** because a slow suite makes every session on this machine wait, and every new test copies the setup it finds:
  - A fast check runs only the tests that the change can affect (`changed` in `bkf.json`), and the merge runs them all.
  - A slow suite is split into flows, each with the code it covers, so that one change runs the least.
  - No waiting in real time: simulated time, or the event.
  - Each worker has its own database, app or browser, made once and copied: never one for all, nor a new one for each file. What exists only once (a port, a lock, an account) makes a suite slow as it grows.
  - A step runs only when a file its tests read has changed, and its memory is counted with every session that runs it at the same time.
  - It also runs on Linux, unless what it proves is macOS.
  - A fix for something slow leaves a test that counts the cause (databases created, logins made), never seconds.
- **Explain a number before acting on it.** Write down first which result would change the decision.
- **Verify on your own:** start the product, sign in and use it with the repository's commands, headless, never in the user's browser or in a window that takes their focus.

## Processes and credentials

- **Stop only what you started,** by its task or by a pid your own command printed. Never remove containers by image, nor delete a shared VM.
- **To know whether a CLI is signed in,** run its own status command or ask the user.
- **A credential in a repository, or a dependency or workflow that looks unsafe, goes to the user:** tell them, without repeating the value, and go on with the work. No check looks for these.

Exempt: prototypes, exploration, documentation, trivial config.
