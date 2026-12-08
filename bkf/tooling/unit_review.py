import os
from pathlib import Path


def gate_timeout():
    return float(os.environ.get("PLAN_GATE_TIMEOUT", "900"))


def min_checked():
    return int(os.environ.get("PLAN_MIN_CHECKED", "3"))


def codex_tier():
    return os.environ.get("PLAN_CODEX_TIER", "fast") or None


def guides_path():
    return os.environ.get("PLAN_GUIDES") or str(
        Path(__file__).resolve().parents[2] / "agent-skills" / "skills" / "agentic-work" / "roles"
    )


def _read_text(path):
    with open(path, "r", encoding="utf-8", newline="") as source:
        return source.read()


def review_continuation(brief, brief_changed, patch, previous_problems, attempt, gate_file, last_review_problems,
                       delta_patch=None):
    form = (
        '\nYour final message is the review, and nothing else. Begin it with "## What I checked", one line per thing '
        "you went through and where you found it. Then list the problems. Its last line must be exactly one of:\n"
        "VERDICT: pass\nVERDICT: back\nVERDICT: escalate\n"
        "(`VERDICT: brief` when the diff is fine but the brief asks for something contradictory or impossible.)\n"
    )
    if attempt > 1:
        return (
            "# Your last message was not a usable review\n\nIt had no \"## What I checked\" section or no verdict line. "
            "Give the review again, in the form below, from what you already examined.\n" + form
        )
    text = "# Review this unit again\n\nThe work was corrected or the run was resumed. The diff of the unit now, new files included: {0}\n".format(patch)
    if delta_patch:
        text += (
            "\nThe coordinator corrected the unit after your last review. The changes made since then are in {0}. "
            "The unit's diff now is the patch at {1}. Check the listed problems and whether the changes brought new ones.\n"
        ).format(delta_patch, patch)
    if gate_file:
        text += (
            "The script ran the brief's `gate` commands again outside your sandbox and every one passed: {0}. "
            "They are binding; do not run them again.\n"
        ).format(gate_file)
    if brief_changed:
        text += "\nThe brief was corrected. Judge against this one from now on:\n\n{0}\n".format(_read_text(brief))
    if last_review_problems and os.path.isfile(last_review_problems):
        text += (
            "\nThe problems you listed in your last review, earlier in this conversation (saved at `{0}`), stay "
            "binding until you prove they are gone.\n"
        ).format(last_review_problems)
    text += (
        "\nCheck whether those problems are gone and whether the corrections brought new ones. The repository is your "
        "current directory: open it read-only, change nothing, and do not open any handoff.\n"
    )
    return text + form


def review_prompt(guides, brief, patch, previous_problems, attempt, gate_file,
                  last_review_problems=None):
    text = "# Review\n\n## The brief\n\n" + _read_text(brief)
    text += (
        "\n\n---\n## Inputs (read-only)\n- The diff, new files included: {0}\n"
        "- The repository is your current directory. Open it read-only to check the criteria. Do not change anything.\n"
        "- Do not open anything else under the run folder, in particular no handoff: you judge the brief against the diff.\n"
    ).format(patch)
    if gate_file:
        text += (
            "- The gate: the script ran the brief's `gate` commands itself, outside your sandbox, and every one passed: {0}. "
            "They are binding and not open to your verdict. Do not run them again and do not report them as unchecked. You judge what code did not check.\n"
        ).format(gate_file)
    text += "\n## Role\nOpen and follow the role guide: {0}/agentic-work-review.md (read-only). You are not the author of the work.\n".format(guides)
    review_problems = last_review_problems or previous_problems
    if last_review_problems:
        text += (
            "\nThe problems you listed in the last review are below and remain binding until you prove they are gone. "
            "The work was corrected; check whether they are gone.\n\nSource: `{0}`\n\n{1}\n"
        ).format(last_review_problems, _read_text(last_review_problems))
    elif review_problems:
        text += "\nThe problems you listed in the previous round are below. The work was corrected; check whether they are gone.\n\n{0}\n".format(_read_text(review_problems))
    text += (
        '\n---\nYour final message is the review, and nothing else. Begin it with a section headed "## What I checked": one line per thing you went through and where you found it. Then list the problems. Its last line must be exactly one of:\n'
        "VERDICT: pass\nVERDICT: back\nVERDICT: escalate\n"
    )
    if attempt > 1:
        text += 'Your previous attempt left no usable review (no "## What I checked" section, or no verdict line). Follow the form this time.\n'
    text += "The reviewer may end with `VERDICT: brief` when the diff is fine but the brief asks for something contradictory or impossible.\n"
    return text
