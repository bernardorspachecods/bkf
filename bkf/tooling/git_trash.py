from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import merge_git

PREFIX = "refs/bkf/trash/"
KEEP_SECONDS = 30 * 24 * 60 * 60
BUDGET_SECONDS = 6.0
WRITE_SECONDS = 2.0
MAX_BYTES = 200 * 1024 * 1024
STAMP = "%Y%m%dT%H%M%SZ"
PARALLEL = 8
IDENTITY = {
    "GIT_AUTHOR_NAME": "bkf",
    "GIT_AUTHOR_EMAIL": "bkf@localhost",
    "GIT_COMMITTER_NAME": "bkf",
    "GIT_COMMITTER_EMAIL": "bkf@localhost",
}


class _Git:
    def __init__(self, seconds: float | None = None) -> None:
        self.deadline = time.monotonic() + (BUDGET_SECONDS if seconds is None else seconds)

    def __call__(self, cwd: str | Path, *arguments: str, index: str | None = None, stdin: str | None = None) -> str:
        environment = {**os.environ, **IDENTITY}
        if index is not None:
            environment["GIT_INDEX_FILE"] = index
        try:
            result = subprocess.run(
                ["git", "-C", str(cwd), *arguments], capture_output=True, text=True, env=environment,
                input=stdin, timeout=max(0.0, self.deadline - time.monotonic()), check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise merge_git.GitError(f"git {arguments[0]} did not finish in {cwd}: {error}") from None
        if result.returncode != 0:
            raise merge_git.GitError(f"git {arguments[0]} failed in {cwd}: {result.stderr.strip()}")
        return result.stdout


def worktrees(repo: str | Path) -> list[tuple[Path, str | None, bool]]:
    found = []
    for block in _Git()(repo, "worktree", "list", "--porcelain").split("\n\n"):
        fields = dict(line.partition(" ")[::2] for line in block.splitlines())
        if "worktree" in fields and "bare" not in fields:
            found.append((Path(fields["worktree"]).resolve(), fields.get("HEAD"), "detached" in fields))
    return found


def _unmerged_branches(git: _Git, repo: str | Path) -> list[tuple[str, str]]:
    try:
        merged = [f"--no-merged=refs/heads/{merge_git.detect_target(repo)}"]
    except merge_git.GitError:
        merged = []
    listing = git(repo, "for-each-ref", *merged, "--format=%(objectname) %(refname:short)", "refs/heads")
    return [(sha, f"branch {name}") for sha, _, name in (line.partition(" ") for line in listing.splitlines())]


def _changed_bytes(git: _Git, tree: Path, scratch: str) -> int | None:
    entries = git(tree, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", index=scratch)
    paths = [entry[3:] for entry in entries.split("\0") if entry]
    if not paths:
        return None
    return sum(os.lstat(tree / path).st_size for path in paths if os.path.lexists(tree / path))


def _snapshot(git: _Git, tree: Path) -> str | None:
    head = git(tree, "rev-parse", "HEAD").strip()
    index = Path(tree, git(tree, "rev-parse", "--git-path", "index").strip())
    with tempfile.TemporaryDirectory() as temporary:
        scratch = os.path.join(temporary, "index")
        if index.exists():
            shutil.copy2(index, scratch)
        size = _changed_bytes(git, tree, scratch)
        if size is None:
            return None
        if size > MAX_BYTES:
            raise merge_git.GitError(f"{tree} has more uncommitted data than the guard saves")
        conflicted = bool(git(tree, "ls-files", "--unmerged", index=scratch))
        staged = None if conflicted else git(tree, "write-tree", index=scratch).strip()
        git(tree, "add", "-A", index=scratch)
        files = git(tree, "write-tree", index=scratch).strip()
    parents = ["-p", head]
    if staged is not None:
        parents += ["-p", git(tree, "commit-tree", staged, "-p", head, "-m", "index").strip()]
    return git(tree, "commit-tree", files, *parents, "-m", f"files of {tree}").strip()


def _attempt(git: _Git, tree: Path) -> tuple[str | None, str | None]:
    try:
        return _snapshot(git, tree), None
    except (merge_git.GitError, OSError) as error:
        return None, " ".join(str(error).split())


def _prune(git: _Git, repo: str | Path, now: float) -> None:
    oldest = time.strftime(STAMP, time.gmtime(now - KEEP_SECONDS))
    refs = git(repo, "for-each-ref", "--format=%(refname)", PREFIX).split()
    expired = "".join(f"delete {ref}\n" for ref in refs if ref.removeprefix(PREFIX) < oldest)
    if expired:
        git(repo, "update-ref", "--stdin", stdin=expired)


def save(repo: str | Path, trees: list[Path]) -> str | None:
    git = _Git()
    saved = _unmerged_branches(git, repo)
    saved += [(head, f"detached HEAD of {path}") for path, head, detached in worktrees(repo) if detached and head]
    present = [tree for tree in trees if tree.is_dir()]
    with ThreadPoolExecutor(PARALLEL) as pool:
        attempts = list(zip(present, pool.map(lambda tree: _attempt(git, tree), present)))
    saved += [(sha, f"uncommitted files of {tree}") for tree, (sha, _) in attempts if sha is not None]
    failed = [f"not saved: files of {tree}: {error}" for tree, (_, error) in attempts if error is not None]
    if not saved:
        if failed:
            raise merge_git.GitError("; ".join(failed))
        return None
    git = _Git(WRITE_SECONDS)
    now = time.time()
    empty = git(repo, "mktree", stdin="").strip()
    parents = [part for sha in dict.fromkeys(sha for sha, _ in saved) for part in ("-p", sha)]
    message = "saved before a git command that discards work\n\n" + "".join(f"{sha} {what}\n" for sha, what in saved)
    message += "".join(f"{line}\n" for line in failed)
    commit = git(repo, "commit-tree", empty, *parents, "-F", "-", stdin=message).strip()
    ref = f"{PREFIX}{time.strftime(STAMP, time.gmtime(now))}-{commit[:8]}"
    git(repo, "update-ref", ref, commit)
    _prune(git, repo, now)
    return ref
