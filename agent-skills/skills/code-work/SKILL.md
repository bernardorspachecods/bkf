---
name: code-work
description: "Use whenever you write, fix, plan or review code: the rules for building and verifying it, and, for whoever decides its shape in a plan, a brief or work without a brief, the design principles."
---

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
- A fix for something slow leaves a test that fails if the cause comes back. It counts the cause (databases created, processes started, logins made) or compares one file with the rest of its suite, and never checks seconds: a busy machine makes any suite slow.
- When you create or change a test setup, its fast form is the default one, because every test written after it copies it, and a slow suite makes every session on this machine wait:
  - Each worker has a database, an app or a browser of its own, made once and copied: never one for all, nor a new one for each file.
  - Nothing takes turns. What exists only once (a port, a lock, a server, an account) is what makes a suite slow as it grows.
  - A step runs only when a file its tests read has changed.
  - Its memory is counted with every session that runs it at the same time, not with one.
  - It also runs on Linux, unless what it proves is macOS, so that another machine can take it.
- A check must be able to fail: break the behavior it guards once and watch it fail before relying on it. That proves the test; it does not call for a new one. Tests come from the required behaviors, one per rule, and a planted bug no test catches calls for a test only if it breaks one of those rules. Never weaken an existing one, nor silence a lint rule that catches real bugs.
- A check's failure message says where, what is wrong and how to fix it.
- Prove a class, not only the case: a test that finds every instance in the code and asserts the rule on each, so a new instance is covered on its own. Prove the join between two real layers, not only each layer against a double.
- A test must also survive a change that only touches internals: assert what the code's users can observe, with the expected value taken from the requirement.
- Explain a number before acting on it. Before measuring, write down the result that would change the decision; after, rule out what else the number could be measuring.
- Verify on your own, in an isolated environment: start the product, sign in and exercise it with the repository's commands, headless. Never the user's browser, nor a window that takes their focus.

## Processes and credentials

- Stop only what you started: by its task, or by a pid your own command printed. Never remove containers chosen by image, nor delete a shared VM: other sessions use the same ones.
- To know whether a CLI is signed in, run its own status command (`gh auth status`, `railway whoami`) or ask the user.

Exempt: prototypes, exploration, documentation, visual experiments, trivial config.
