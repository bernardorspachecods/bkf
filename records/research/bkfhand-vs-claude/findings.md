# bkfhand vs claude: findings of the first day (2026-12-08)

Question: can a Freehand-style minimal harness run the BKF way of working on
the user's Claude plan, and is it worth it? The result is the `bkfhand` area
([design](/bkfhand/design.md)).

## Freehand

Freehand (github.com/microsoft/FreeHand, arXiv 2612.02442, MIT, alpha): one
`bash` tool, a prompt of about 200 words with no rules, a context the model
edits itself, and a meter of context, cost and time each turn. The paper
reports it beats each model's first-party harness in 11 settings (Opus 5.5 on
Terminal-Bench 4: 61.9% against Claude Code's 54.9%, at lower cost), and loses
to them with weaker models (Sonnet 5.5). Numbers are the authors' own.

Run under `FREEHAND_HOME` with the BKF rules, skills and project trust, it
starts with about 13K characters of context. Its `on_session_start` hook output
does not reach the model, and it has four hook events against Claude Code's
ten. It was dropped because `login anthropic` stores an API key only.

## Context sent before the first reply

Measured by pointing `ANTHROPIC_BASE_URL` at a local server that stores the
request and answers 400. Characters, not tokens (about 4 characters a token).

| Setup | Characters |
| --- | ---: |
| `claude`, Claude Code 2.1.339 | about 58K (65K in the later capture) |
| `bkfhand` first version: `--system-prompt`, Bash, Agent, SendMessage, no MCP | about 31K |
| `bkfhand` now: Bash only, git instructions and attribution off, no feature flags, skill index | about 15K |
| Freehand with the BKF rules and skills | about 13K |

`--bare` would drop more but accepts only an API key. `--disallowedTools` did
not reliably remove `EndConversation` and the `easel` tool; turning off
non-essential traffic did, because they come from feature flags.

## One real task, both setups

The user sent the same messages to two sessions in `~/capitulo-judo`: turn the
folder into a workspace for work with Miguel, then write a highlight of a book
with two quotes. Opus 5.5, effort medium. The sessions shared one folder and
two messages differed, so only the second task compares.

| From the book task on | bkfhand (first version) | claude |
| --- | ---: | ---: |
| Model calls | 27 | 38 |
| Output tokens | 23K | 35K |
| Cache read tokens | 2.37M | 3.70M |

- `bkfhand` did what was asked, asked before acting, followed BKF and
  committed; its document was a 593-word highlight.
- `claude` worked toward the goal: 1085 words of presentation notes with why
  each quote works, a talk structure, hooks for Miguel and typos found in the
  proof. It also moved the shared folder and restructured without asking.
- Miguel judged the two documents complementary.
- Likely cause: Claude Code's prompt says "working with the user toward their
  goals" and "When you have enough information to act, act"; the Freehand
  prompt says to complete "the task as efficiently and accurately as
  possible". One task does not separate this from run-to-run variance.
