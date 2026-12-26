from __future__ import annotations

import re
from typing import NamedTuple

from insights_area import clip

USER_REJECTED = "user-rejected"
FAILED = "is_error AND denial_kind IS NULL"
REFUSED = f"denial_kind <> '{USER_REJECTED}'"
OVERSIZED = "starts_with(result_head, '<persisted-output>')"
PLACEHOLDER = "…"
OTHER_FORM = "(a refusal in another form)"


class Cause(NamedTuple):
    name: str
    pattern: re.Pattern[str]


def _cause(name: str, *forms: str) -> Cause:
    return Cause(name, re.compile("|".join(forms), re.MULTILINE))


def _reported(error: str) -> str:
    return (rf"^[^\s:]+:(?:[^\n]*:)? ?(?:\[Errno \d+\] )?(?i:{error})"
            r"(?: \(os error \d+\))?(?:$|[:,])")


_TOOL_ERROR = r"^(?:<tool_use_error>)?(?:Error: )?"
_SHELL = r"^\(eval\):\d+: "

CAUSES = (
    _cause("the folder of the session is gone", rf'{_TOOL_ERROR}Working directory "[^\n]*" no longer exists'),
    _cause("a wait by sleep", rf"{_TOOL_ERROR}Blocked: sleep\b"),
    _cause("cd to a folder that is not there", r"^\(eval\):cd:\d+: no such file or directory"),
    _cause("a glob without a match", rf"{_SHELL}no matches found"),
    _cause("shell syntax",
           rf"{_SHELL}(?:parse error|bad |unmatched|invalid subscript|event not found|read-only variable)"),
    _cause("a command that is not installed",
           r"^[^\s:]+:(?:\d+:)? (?:line \d+: )?(?:[^\s:]+: )?[Cc]ommand not found(?:$|: )"),
    _cause("blocked by the sandbox",
           _reported("operation not permitted"),
           r"^\w*Error: (?:\w+ )?EPERM: operation not permitted",
           r"^<sandbox_violations>",
           r"^[^\s:]+: [^\n]*CONNECT tunnel failed"),
    _cause("a path that does not exist",
           _reported("no such file or directory"),
           rf"{_TOOL_ERROR}File does not exist\.",
           r"^FileNotFoundError\b",
           r"^[ \t]*\[?(?:Uncaught )?\w*[Ee]rror: (?:[^\n]* )?ENOENT\b",
           r"^[ \t]*(?:ENOENT[ \t]+)?ENOENT: no such file or directory",
           r"^p?npm (?:error|ERR!) (?:code |errno )?ENOENT\b",
           r"^(?:error|fatal): pathspec '[^\n]*' did not match"),
    _cause("a tool or a parameter that does not exist",
           rf"{_TOOL_ERROR}(?:No such tool available|InputValidationError)\b"),
    _cause("a script that crashed",
           # ext: unittest prints this line of dashes before the traceback of a red test, which is no crash
           rf"(?<!{'-' * 70}\n)^Traceback \(most recent call last\)",
           r"^(?:Uncaught )?(?:\w+\.)*(?!AssertionError)[A-Z]\w+Error(?: \[\w+\])?: "),
    _cause("a wrong option",
           r"^[Uu]sage:",
           r"^(?:[^:\n]+: ){0,2}(?i:unrecognized arguments|illegal line count|(?:invalid|illegal|unknown|unrecognized) option)\b"),
    _cause("a time limit", r"^Exit code:? 124$"),
)

_HARNESS_FORM = re.compile(r"(?:<tool_use_error>)?(?:PreToolUse:\S+ hook error:|(?=Permission (?:to use|for this (?:action|command))\b))")
_WITH_COMMAND = re.compile(r"(Permission to use \S+ with command)\s.*", re.DOTALL)
_QUOTED = re.compile(r"""(?<!\w)(["'`]).*?(?:\1(?!\w)|\Z)|“.*?(?:”|\Z)""", re.DOTALL)
_PATH = re.compile(r"(?<![^\s(),;…])[^\s(),;…]*(?:/|\.(?=\w))(?:[^\s(),;]*[^\s(),;:.!?])?")
_FIRST_SENTENCE = re.compile(r"[^\n]*?[.!?](?=\s|$)|[^\n]*")


def cause_of(head: str | None, tail: str | None) -> str | None:
    for text in (head, tail):
        for cause in CAUSES if text else ():
            if cause.pattern.search(text):
                return cause.name
    return None


def rule_of(refusal: str | None) -> str:
    text = (refusal or "").strip()
    form = _HARNESS_FORM.match(text)
    if form is None:
        return OTHER_FORM
    text = text[form.end():].strip()
    text = _WITH_COMMAND.sub(rf"\1 {PLACEHOLDER}", text)
    text = _PATH.sub(PLACEHOLDER, _QUOTED.sub(PLACEHOLDER, text))
    return clip(_FIRST_SENTENCE.match(text).group()) or OTHER_FORM
