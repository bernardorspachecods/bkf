import json
import os
import shutil
import subprocess
from pathlib import Path

import bkf_common
import merge_git
import prepare_record
import teardown
from bkf_common import DECLARATION_NAME
from unit_errors import RunError
from unit_gate import run_gate


def _git(directory, args, **options):
    return subprocess.run(
        ["git", "-C", os.fspath(directory)] + list(args),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, check=False, **options
    )


def add_worktree(repo, tree, commit="HEAD"):
    result = _git(repo, ["worktree", "add", "--detach", os.fspath(tree), commit])
    if result.returncode != 0:
        raise RunError("cannot create the worktree at {0}: {1}".format(commit, result.stderr.strip()))


def remove_worktree(repo, tree):
    result = _git(repo, ["worktree", "remove", "--force", os.fspath(tree)])
    if result.returncode != 0:
        raise RunError("cannot remove the worktree {0}: {1}".format(tree, result.stderr.strip()))


def clean_worktree(repo, tree):
    try:
        teardown.clean(merge_git.main_checkout(repo) or repo, tree, say=lambda _line: None)
    except merge_git.GitError as error:
        raise RunError(str(error)) from None


def clear_worktree(repo, tree):
    if os.path.lexists(tree):
        clean_worktree(repo, tree)
        shutil.rmtree(tree)
    listed = _git(repo, ["worktree", "list", "--porcelain"])
    if listed.returncode != 0:
        raise RunError("cannot list the worktrees of {0}: {1}".format(repo, listed.stderr.strip()))
    for entry in listed.stdout.split("\n\n"):
        lines = entry.splitlines()
        if not lines or lines[0] != "worktree " + os.fspath(tree):
            continue
        if any(line.split(" ", 1)[0] == "locked" for line in lines):
            unlocked = _git(repo, ["worktree", "unlock", os.fspath(tree)])
            if unlocked.returncode != 0:
                raise RunError("cannot unlock the worktree {0}: {1}".format(tree, unlocked.stderr.strip()))
        remove_worktree(repo, tree)


def _declared(repo, strict=False):
    name = DECLARATION_NAME
    listed = _git(repo, ["ls-tree", "HEAD", "--", name])
    if listed.returncode != 0:
        if strict:
            raise RunError("cannot read HEAD of {0}: {1}".format(repo, listed.stderr.strip()))
        return None, [], [], False, []
    if not listed.stdout.strip():
        return None, [], [], False, []
    result = _git(repo, ["show", "HEAD:" + name])
    if result.returncode != 0:
        if strict:
            raise RunError("cannot read {0} at HEAD of {1}: {2}".format(name, repo, result.stderr.strip()))
        return None, [], [], False, []
    bad = "{0} is not valid JSON with a `worktree` object".format(name)
    try:
        content = json.loads(result.stdout)
    except ValueError:
        content = None
    if not isinstance(content, dict) or content.get("worktree", {}) is None:
        raise RunError(bad)
    try:
        section = bkf_common.section(content, "worktree")
    except ValueError as error:
        raise RunError(str(error)) from None
    if section is None:
        section = {}
    if not isinstance(section, dict):
        raise RunError(bad)
    copy, prepare = section.get("copy", []), section.get("prepare", [])
    launch = section.get("launch", True)
    inputs = section.get("inputs", [])
    if not (isinstance(copy, list) and isinstance(prepare, list)
            and all(isinstance(item, str) for item in copy + prepare)):
        raise RunError("{0}: worktree.copy and worktree.prepare must be lists of strings".format(name))
    if not isinstance(launch, bool):
        raise RunError("{0}: worktree.launch must be true or false".format(name))
    if not (isinstance(inputs, list) and all(isinstance(item, str) for item in inputs)):
        raise RunError("{0}: worktree.inputs must be a list of strings".format(name))
    if inputs and not prepare:
        raise RunError(
            "{0}: worktree.inputs needs worktree.prepare commands, which run again when an input changes".format(name)
        )
    return name, copy, prepare, launch, inputs


def launch_declared(repo):
    _name, copy, prepare, launch, _inputs = _declared(repo, strict=True)
    return launch and bool(prepare or copy)


def inputs_and_prepare(repo):
    _name, _copy, prepare, _launch, inputs = _declared(repo)
    return inputs, prepare


def run_prepare(tree, run_path, prepare, inputs, timeout, before_command=None):
    output = Path(run_path) / "prepare"
    if inputs:
        prepare_record.write(tree, prepare_record.fingerprint(tree, inputs), finished=False)
    result = run_gate(os.fspath(tree), timeout, os.fspath(output), prepare, before_command=before_command)
    if result["red"]:
        return result["red"]
    if inputs:
        prepare_record.write(tree, prepare_record.fingerprint(tree, inputs), finished=True)
    return 0


def prepare_tree(run_path, repo, tree, timeout, launch=False, before_command=None, announce=None):
    name, copy, prepare, declared_launch, inputs = _declared(repo, strict=launch)
    if launch:
        if not declared_launch:
            return []
        if copy and announce is not None:
            announce(
                "worktree.copy is applied only by bkf unit worktree, so this folder did not get: " + ", ".join(copy)
            )
        copy = []
    notes = []
    for relative in copy:
        parts = Path(relative).parts
        if os.path.isabs(relative) or ".." in parts or not parts:
            raise RunError("{0}: worktree.copy needs paths inside the repository: {1}".format(name, relative))
        source, target = Path(repo) / relative, Path(tree) / relative
        if not source.exists():
            notes.append("worktree.copy: {0} does not exist in the checkout, skipped".format(relative))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(str(source), str(target), symlinks=True, dirs_exist_ok=True)
        else:
            shutil.copy2(str(source), str(target))
        notes.append("worktree.copy: {0}".format(relative))
    if not inputs:
        prepare_record.remove(tree)
    if prepare:
        red = run_prepare(tree, run_path, prepare, inputs, timeout, before_command=before_command)
        if red:
            raise RunError("preparing the worktree failed (see {0}/gate.md)".format(Path(run_path) / "prepare"))
        notes.append("worktree.prepare: {0} command(s) passed".format(len(prepare)))
    return notes
