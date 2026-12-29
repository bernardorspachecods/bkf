from __future__ import annotations

import concurrent.futures
import dataclasses
import enum
import subprocess
from collections.abc import Callable, Mapping, Sequence

import release_runs
import release_section

KINDS = (release_section.RELEASE, release_section.HOTFIX, release_section.ROLLBACK)
LOOKED_AT = 10
UNFINISHED_LOOKED_AT = 50
TAG_PREFIX = "release/"

Outcome = release_runs.Succeeded | release_runs.Rejected | release_runs.Unknown
Git = Callable[..., "subprocess.CompletedProcess[str]"]


@dataclasses.dataclass(frozen=True)
class Release:
    tag: str
    commit: str


@dataclasses.dataclass(frozen=True)
class Entry:
    tag: str
    commit: str | None


UNKNOWN = Entry("?", None)


@dataclasses.dataclass(frozen=True)
class Attempt:
    tag: str
    kind: str
    commit: str | None
    outcome: Outcome
    source: Entry | None = None
    target: Entry | None = None
    reason: str | None = None


class Why(enum.Enum):
    PENDING = "the newest attempt is not finished"
    UNKNOWN = "what ran before is not known"
    NOTHING = "nothing is known to have run"
    NOTHING_OLDER = "nothing older than Live is known to have run"


@dataclasses.dataclass(frozen=True)
class Rollback:
    source: Entry
    target: Entry


@dataclasses.dataclass(frozen=True)
class NoRollback:
    why: Why
    attempt: Attempt | None = None


def hotfix_line(commit: str) -> str:
    return f"git worktree add -b hotfix/NAME PATH {commit}"


@dataclasses.dataclass(frozen=True)
class History:
    attempts: tuple[Attempt, ...] = ()
    stack: tuple[Entry, ...] = ()
    since_live: tuple[Attempt, ...] = ()
    live_by: Attempt | None = None
    left: Mapping[str, Attempt] = dataclasses.field(default_factory=dict)
    way_back: Rollback | NoRollback = NoRollback(Why.NOTHING)

    @property
    def live(self) -> Entry | None:
        return self.stack[-1] if self.stack and self.stack[-1] != UNKNOWN else None

    @property
    def serving(self) -> Entry | None:
        if not self.since_live:
            return self.live
        newest = self.since_live[-1]
        return newest.source if newest.kind == release_section.ROLLBACK else Entry(newest.tag, newest.commit)

    @property
    def below(self) -> Entry | None:
        return self.stack[-2] if len(self.stack) > 1 and self.stack[-2] != UNKNOWN else None

    @property
    def hotfix_start(self) -> str | None:
        return hotfix_line(self.live.commit) if self.live else None

    def _releases(self) -> list[Attempt]:
        return [attempt for attempt in reversed(self.attempts) if attempt.kind == release_section.RELEASE]

    @property
    def newest(self) -> Release | None:
        releases = self._releases()
        return Release(releases[0].tag, releases[0].commit) if releases else None

    def _last_release(self) -> tuple[tuple[Release, str] | None, tuple[tuple[str, str], ...], str | None]:
        rejected: list[tuple[str, str]] = []
        for attempt in self._releases():
            if isinstance(attempt.outcome, release_runs.Succeeded):
                return (Release(attempt.tag, attempt.commit), attempt.outcome.url), tuple(rejected), None
            if isinstance(attempt.outcome, release_runs.Unknown):
                return None, tuple(rejected), attempt.outcome.cause
            rejected.append((attempt.tag, attempt.outcome.reasons[0]))
        return None, tuple(rejected), None

    @property
    def success(self) -> tuple[Release, str] | None:
        return self._last_release()[0]

    @property
    def rejected(self) -> tuple[tuple[str, str], ...]:
        return self._last_release()[1]

    @property
    def unchecked(self) -> str | None:
        return self._last_release()[2]


def _unsettled(outcome: Outcome) -> bool:
    return isinstance(outcome, (release_runs.Pending, release_runs.Unknown, release_runs.Unlisted))


def _way_back(stack: Sequence[Entry], since_live: Sequence[Attempt]) -> Rollback | NoRollback:
    failed = since_live[-1] if since_live else None
    if failed is not None and _unsettled(failed.outcome):
        return NoRollback(Why.PENDING if isinstance(failed.outcome, release_runs.Pending) else Why.UNKNOWN, failed)
    if not stack:
        return NoRollback(Why.NOTHING)
    if failed is not None and failed.kind == release_section.ROLLBACK:
        return Rollback(failed.source, failed.target)
    if failed is not None and failed.commit != stack[-1].commit:
        source, target = Entry(failed.tag, failed.commit), stack[-1]
    else:
        source, target = stack[-1], stack[-2] if len(stack) > 1 else None
    if UNKNOWN in (source, target):
        return NoRollback(Why.UNKNOWN)
    return NoRollback(Why.NOTHING_OLDER) if target is None else Rollback(source, target)


def decide(oldest_first: Sequence[Attempt], has_older_tags: bool,
           descends_from: Callable[[str, str], bool]) -> History:
    stack: list[Entry] = [UNKNOWN] if has_older_tags else []
    since_live: list[Attempt] = []
    live_by: Attempt | None = None
    left: dict[str, Attempt] = {}
    for attempt in oldest_first:
        outcome = attempt.outcome
        if isinstance(outcome, release_runs.Untouched):
            continue
        if isinstance(outcome, (release_runs.Unknown, release_runs.Unlisted)):
            stack, since_live, live_by = [UNKNOWN], [attempt], None
            continue
        succeeded = isinstance(outcome, release_runs.Succeeded)
        if attempt.kind == release_section.ROLLBACK and isinstance(outcome, (release_runs.Succeeded, release_runs.Changed)):
            commits = [entry.commit for entry in stack]
            target = attempt.target
            stack = stack[:commits.index(target.commit) + 1] if target.commit in commits else [*stack, target]
            live_by = attempt
            if not descends_from(target.commit, attempt.source.commit):
                left[attempt.source.commit] = attempt
        elif succeeded:
            stack = [*(entry for entry in stack if entry.commit != attempt.commit), Entry(attempt.tag, attempt.commit)]
            live_by = attempt
            left = {commit: by for commit, by in left.items() if not descends_from(attempt.commit, commit)}
        since_live = [] if succeeded else [*since_live, attempt]
    return History(tuple(oldest_first), tuple(stack), tuple(since_live), live_by, left, _way_back(stack, since_live))


def _facts(git: Git, tag: str) -> dict[str, str]:
    body = git("cat-file", "tag", f"refs/tags/{tag}").stdout.partition("\n\n")[2]
    return dict(line.split("=", 1) for line in body.split("\n") if line.startswith("bkf.") and "=" in line)


def _entry(git: Git, tag: str | None) -> Entry | None:
    if tag is None:
        return None
    found = git("rev-parse", "--verify", "-q", f"refs/tags/{tag}^{{commit}}")
    return Entry(tag, found.stdout.strip()) if found.returncode == 0 else None


def _attempt(git: Git, release: Release, kind: str, outcome: Outcome) -> Attempt:
    facts = {} if kind == release_section.RELEASE else _facts(git, release.tag)
    if kind != release_section.ROLLBACK:
        return Attempt(release.tag, kind, release.commit, outcome, reason=facts.get("bkf.reason"))
    source, target = _entry(git, facts.get("bkf.from")), _entry(git, facts.get("bkf.to"))
    if source is None or target is None:
        outcome = release_runs.Unknown(f"the rollback {release.tag} does not name, in bkf.from and bkf.to, two tags of this "
                                       "repository: fetch the release tags from origin")
    return Attempt(release.tag, kind, target.commit if target else None, outcome, source, target, facts.get("bkf.reason"))


def read(git: Git, newest_first: Sequence[tuple[Release, str]],
         prepare_question: Callable[[Release], Callable[[], Outcome]]) -> History:
    looked_at = newest_first[:LOOKED_AT]
    questions = [prepare_question(release) for release, _ in looked_at]
    with concurrent.futures.ThreadPoolExecutor(max_workers=LOOKED_AT) as pool:
        outcomes = list(pool.map(lambda ask: ask(), questions))
    attempts = [_attempt(git, release, kind, outcome) for (release, kind), outcome in zip(looked_at, outcomes)]

    def descends_from(commit: str, ancestor: str) -> bool:
        return git("merge-base", "--is-ancestor", ancestor, commit).returncode == 0

    return decide(attempts[::-1], len(newest_first) > LOOKED_AT, descends_from)


@dataclasses.dataclass(frozen=True)
class Unfinished:
    tag: str
    url: str
    cancel: str


def unfinished(fetch: release_runs.Fetch, repository: str) -> tuple[Unfinished, ...]:
    path = f"repos/{repository}/actions/runs?event=push&per_page={UNFINISHED_LOOKED_AT}"
    answer = fetch(path)
    try:
        return tuple(
            Unfinished(run["head_branch"], run["html_url"], f"gh run cancel {int(run['id'])} --repo {repository}")
            for run in answer["workflow_runs"]
            if str(run["head_branch"]).startswith(TAG_PREFIX) and run["status"] != "completed"
        )
    except (KeyError, TypeError, ValueError):
        raise release_runs.FetchError(f"GitHub's answer to {path} is not the expected shape: GitHub's API changed and "
                                      "release_history.py must follow it") from None
