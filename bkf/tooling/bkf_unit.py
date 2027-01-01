"""Drive the units of an agentic-work plan, implemented in the checkout or in a worktree of their own.

`begin` saves the checkout as the unit's base. After the agent implements, `check` writes the round's diff, then uses
the gate receipt when it is green and still matches the checkout, or runs the brief's `gate` commands, and stops. A
failed gate records `back` with its problems. The coordinator decides with `verdict`. Exit codes: 0 pass, 1 back (fix
and run `check` again), 3 the check itself failed.

`gate` runs the gate alone and leaves a receipt: the checkout's tree, the gate commands and how many of them failed.
`check` skips the gate when the receipt is green and still matches the checkout and the brief's gate commands.
A unit that is not a wave, changed no file and has no gate line in its brief has no gate: nothing runs.

`worktree` begins a unit in a prepared, detached worktree based on the main checkout's current files. `gate` and
`check` use that worktree from any directory.
`launch` begins each unit it is given that is not begun yet, as `begin` does for one brief and as `worktree` does
for each brief of a wave, and for one brief that at the fast pace would meet other work in the checkout, after every
refusal has been checked, then runs the agents and, when all have ended, what
`check` runs for each unit. It exits 0 when every agent exited 0 and every unit passed its gate, 3 when a unit errored,
else 1.
`verdict` records the coordinator's own decision (pass, back or escalate) on the unit's latest round, for a round
that `check` created and no failed gate decided.
`wave` integrates a passed wave of units into the main checkout's working files: each unit's worktree is three-way
merged in the order given, saving the prior tree in `pre-integration`, joined paths in `joined.txt`, any remaining
conflicting paths in `conflicts.txt`, and the marked merge tree in `marked` when conflicts remain. It exits 0 when
every unit merges cleanly, 1 at the first conflict, or 3 when refused or on error.
`discard` drops a unit from its wave: it removes the worktree, if any, marks the unit discarded and keeps its
evidence.
"""
import argparse
import contextlib
import fcntl
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import insights_units
import unit_agent
import unit_review
import unit_role
import unit_wave
from unit_checkout import add_worktree, clean_worktree, clear_worktree, prepare_tree, remove_worktree
from unit_diffbase import make_patch, snapshot_base, snapshot_commit, snapshot_tree, write_base
from unit_errors import RunError
from unit_gate import (
    NO_GATE, gate_blocks, gate_commands, gate_commands_at_tree, gate_waived, run_gate, stop_on_signals,
    unit_gate_commands,
)
from unit_receipt import forget_receipt, receipt_passes, record_receipt, write_receipt

PASS, BACK, ESCALATE, ERROR = 0, 1, 2, 3
_VERDICTS = ("pass", "back", "escalate")
_EXIT = {"pass": PASS, "back": BACK, "escalate": ESCALATE, "brief": ESCALATE}


def _next(text):
    print("next: " + text)


def _works_ahead():
    import bkf_settings

    try:
        return bkf_settings.pace(os.environ) is bkf_settings.Pace.FAST
    except bkf_settings.SettingsError as error:
        raise RunError(str(error)) from error


def _given_dir(args):
    return args.dir if args.dir_given else None


def _plan_md(brief):
    folder = Path(brief).resolve().parent
    plan_md = folder.parent / "plan.md"
    return plan_md if folder.name == "briefs" and plan_md.is_file() else None


def _verdict_next(value, brief, unit_dir):
    if value == "pass":
        _next("start the next unit; when every unit of a wave passed, bkf unit wave <its briefs>")
    elif value == "back":
        _next("fix what problems.md says, or send it back to the implementer, then check again")
    else:
        command = "worktree" if unit_wave.worktree_owner(unit_dir).is_file() else "begin"
        _next("stop and tell the user; if the brief changes, bkf unit {0} {1} --restart".format(command, brief))


class _Notes:
    def __init__(self, path):
        self.path = Path(path)

    def note(self, text):
        with self.path.open("a", encoding="utf-8", newline="") as output:
            output.write("{0}\t{1}\n".format(time.strftime("%Y-%m-%dT%H:%M:%S"), text))


def _checkout(directory=None):
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=directory, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise RunError("run plan-unit inside the repository the unit changes")
    return result.stdout.strip()


def _unit_dir(args):
    return Path(args.dir) / (args.unit or Path(args.brief).stem)


def _default_dir(brief):
    folder = Path(brief).resolve().parent
    if unit_role.is_plan_review(brief):
        return str(folder)
    if folder.name != "briefs":
        raise RunError("give --dir: the brief is not in a briefs folder, so the units folder cannot be found")
    return str(folder.parent / "units")


def _is_begun(unit_dir):
    return (unit_dir / "base").is_file() and (unit_dir / "brief.md").is_file()


def _require_begun(unit_dir):
    if not _is_begun(unit_dir):
        raise RunError("run begin first: no base saved for unit {0}".format(unit_dir.name))


def _brief_commands(brief):
    if not Path(brief).is_file():
        raise RunError("missing brief: {0}".format(brief))
    return gate_commands([str(brief)])


def _unit_commands(brief, checkout, unit_dir):
    _brief_commands(brief)
    return unit_gate_commands(brief, checkout, Path(unit_dir))


def _remove_unit_worktree(unit_dir):
    owner = unit_wave.worktree_owner(unit_dir)
    if not owner.is_file():
        raise RunError("no worktree for unit {0}".format(unit_dir.name))
    checkout, tree = owner.read_text(encoding="utf-8").rstrip("\n"), unit_dir.resolve() / "worktree"
    clean_worktree(checkout, tree)
    remove_worktree(checkout, tree)
    owner.unlink()


def _require_brief(brief):
    brief = Path(brief)
    if not brief.is_file() or brief.stat().st_size == 0:
        raise RunError("missing or empty brief: {0}".format(brief))


def _start_unit(brief, unit_dir, restart):
    _require_brief(brief)
    if unit_dir.exists():
        if not restart:
            raise RunError("unit already begun: {0} (use --restart to start it over)".format(unit_dir))
        if unit_wave.worktree_owner(unit_dir).is_file():
            _remove_unit_worktree(unit_dir)
        shutil.rmtree(unit_dir)
    unit_dir.mkdir(parents=True)
    return unit_dir


def _begin_unit(unit_dir, brief):
    snapshot_base(unit_dir, _checkout())
    shutil.copyfile(brief, unit_dir / "brief.md")


def _refuse_bad_gate(brief, checkout, unit_dir):
    try:
        _unit_commands(brief, checkout, unit_dir)
    except (OSError, RunError):
        shutil.rmtree(unit_dir)
        raise


def begin_in_checkout(brief, unit_dir, restart=False):
    unit_dir = _start_unit(brief, unit_dir, restart)
    _begin_unit(unit_dir, brief)
    _refuse_bad_gate(brief, _checkout(), unit_dir)
    return unit_dir


def begin(args):
    unit_dir = begin_in_checkout(args.brief, _unit_dir(args), args.restart)
    print("unit {0}: base saved in {1}".format(unit_dir.name, unit_dir))
    _next("implement the unit; a Claude implementer's last step is bkf unit gate {0}".format(
        Path(args.brief).resolve()))
    return PASS


def _git(checkout, *args, exits=(0,), data=None, env=None):
    result = subprocess.run(
        ["git", "-C", os.fspath(checkout), *args], input=data, capture_output=True, check=False, env=env,
    )
    if result.returncode not in exits:
        raise RunError("git {0} failed: {1}".format(args[0], os.fsdecode(result.stderr).strip()))
    return result


def _revision(checkout, revision):
    return _git(checkout, "rev-parse", "--verify", revision).stdout.decode("ascii").strip()


def _prepare_timeout():
    try:
        return float(os.environ.get("PLAN_PREPARE_TIMEOUT", "1800"))
    except ValueError as error:
        raise RunError("invalid PLAN_PREPARE_TIMEOUT") from error


def begin_in_worktree(brief, unit_dir, restart=False):
    checkout = Path(_checkout()).resolve()
    unit_dir = _start_unit(brief, unit_dir, restart).resolve()
    timeout = _prepare_timeout()
    commit = snapshot_commit(checkout)
    base = _revision(checkout, commit + "^{tree}")
    write_base(unit_dir, base)
    _refuse_bad_gate(brief, checkout, unit_dir)
    tree = unit_dir / "worktree"
    owner = unit_wave.worktree_owner(unit_dir)
    owner.write_text(str(checkout) + "\n", encoding="utf-8")
    try:
        add_worktree(checkout, tree, commit=commit)
        prepare_tree(unit_dir, checkout, tree, timeout)
        shutil.copyfile(brief, unit_dir / "brief.md")
    except (OSError, RunError):
        if (tree / ".git").is_file():
            _remove_unit_worktree(unit_dir)
        else:
            owner.unlink()
        raise
    return tree


def worktree(args):
    tree = begin_in_worktree(args.brief, _unit_dir(args), args.restart)
    print("worktree: {0}".format(tree))
    _next("launch the implementer in {0}; a Claude implementer's last step is bkf unit gate {1}".format(
        tree, Path(args.brief).resolve()))
    return PASS


def _unit_checkout(unit_dir):
    if not unit_wave.worktree_owner(unit_dir).is_file():
        return _checkout()
    tree = unit_dir.resolve() / "worktree"
    if not tree.is_dir() or Path(_checkout(tree)).resolve() != tree:
        raise RunError("no worktree for unit {0}".format(unit_dir.name))
    return str(tree)


def _paths(output):
    return [os.fsdecode(path) for path in output.split(b"\0") if path]


_CONFLICT_MARKER = re.compile(rb"<<<<<<< |\|{7} |>>>>>>> |=======\r?$")


def _check_integration_paths(checkout, paths):
    marked = []
    for name in paths:
        path = checkout / name
        if path.is_file() and path.resolve() == path:
            with path.open("rb") as source:
                if any(_CONFLICT_MARKER.match(line) for line in source):
                    marked.append(name)
    if marked:
        raise RunError("resolve conflict markers before integrating:\n" + "\n".join(marked))


def _conflict_hunks(ours, base, theirs):
    def label(revision):
        return re.escape(revision.encode("ascii")) + rb"(?::[^\r\n]*)?\r?\n"

    return re.compile(
        rb"^(?P<opening><+) " + label(ours)
        + rb"(?P<main>.*?)^\|+ " + label(base)
        + rb"(?P<rest>.*?)^>+ " + label(theirs),
        re.MULTILINE | re.DOTALL,
    )


def _rewrite_conflict_hunks(contents, hunks, unit):
    joined = False
    remaining = False

    def replace(hunk):
        nonlocal joined, remaining
        newline = b"\r\n" if hunk[0].endswith(b"\r\n") else b"\n"
        separator = b"=" * len(hunk["opening"])
        rest = hunk["rest"]
        first_line, _, unit_lines = rest.partition(b"\n")
        if first_line in (separator, separator + b"\r") and not re.search(
            rb"^" + separator + rb"\r?$", unit_lines, re.MULTILINE
        ):
            start = hunk.start()
            while start:
                previous = contents.rfind(b"\n", 0, start - 1) + 1
                if contents[previous:start].strip(b" \t\r\n"):
                    break
                start = previous
            joined = True
            return hunk["main"] + contents[start:hunk.start()] + unit_lines
        remaining = True
        return (b"<<<<<<< main checkout" + newline + hunk["main"]
                + b"||||||| base" + newline + rest + b">>>>>>> " + unit + newline)

    return hunks.sub(replace, contents), joined, remaining


def _non_content_conflicts(messages):
    fields = iter(messages.split(b"\0"))
    conflicts = set()
    for count in fields:
        if not count:
            break
        paths = [next(fields) for _ in range(int(count))]
        kind = next(fields)
        next(fields)
        if kind.startswith(b"CONFLICT ") and kind != b"CONFLICT (contents)":
            conflicts.update(paths)
    return conflicts


def _rewrite_merge_tree(checkout, tree, conflicts, messages, hunks, unit):
    if not conflicts:
        return tree, conflicts, []
    entries = _git(checkout, "--literal-pathspecs", "ls-tree", "-r", "-z", tree, "--", *conflicts).stdout
    structural = _non_content_conflicts(messages)
    joined, resolved, updates = set(), set(), []
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        header, path = entry.split(b"\t", 1)
        mode, kind, object_id = header.split()
        name = os.fsdecode(path)
        if name not in conflicts or kind != b"blob" or mode not in (b"100644", b"100755"):
            continue
        original = _git(checkout, "cat-file", "blob", object_id.decode("ascii")).stdout
        rewritten, did_join, remaining = _rewrite_conflict_hunks(original, hunks, unit)
        if did_join:
            joined.add(name)
            if not remaining and path not in structural:
                resolved.add(name)
        if rewritten != original:
            blob = _git(checkout, "hash-object", "-w", "--stdin", data=rewritten).stdout.strip()
            updates.append(mode + b" " + blob + b"\t" + path + b"\0")
    if updates:
        with tempfile.TemporaryDirectory(prefix="plan-unit-index.") as temporary:
            env = dict(os.environ, GIT_INDEX_FILE=str(Path(temporary) / "index"))
            _git(checkout, "read-tree", tree, env=env)
            _git(checkout, "update-index", "-z", "--index-info", data=b"".join(updates), env=env)
            tree = _git(checkout, "write-tree", env=env).stdout.decode("ascii").strip()
    return tree, [path for path in conflicts if path not in resolved], [path for path in conflicts if path in joined]


def _file_stat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _file_identity(info):
    return (info.st_dev, info.st_ino, info.st_ctime_ns) if info is not None else None


def _backup_roots(checkout, paths):
    roots = set()
    for name in paths:
        path = checkout / name
        for parent in reversed(path.relative_to(checkout).parents):
            if parent == Path("."):
                continue
            ancestor = checkout / parent
            if ancestor.is_symlink() or not ancestor.is_dir():
                path = ancestor
                break
        roots.add(path)
    return sorted(path for path in roots if roots.isdisjoint(path.parents))


def _copy_path(source, target, mode):
    if stat.S_ISDIR(mode):
        shutil.copytree(source, target, symlinks=True)
    else:
        shutil.copy2(source, target, follow_symlinks=False)


def _apply_integration_patch(checkout, paths, patch):
    args = ("apply", "--whitespace=nowarn")
    _git(checkout, *args, "--check", "--", data=patch)
    with tempfile.TemporaryDirectory(prefix="plan-unit-apply.", ignore_cleanup_errors=True) as temporary:
        backups = {}
        parents = {}
        for number, path in enumerate(_backup_roots(checkout, paths)):
            original = _file_stat(path)
            backup = Path(temporary) / str(number)
            if original is not None:
                _copy_path(path, backup, original.st_mode)
            backups[path] = (original, backup)
            for parent in path.parents:
                if parent == checkout:
                    break
                if parent not in parents:
                    parents[parent] = parent.stat()
        try:
            _git(checkout, *args, "--", data=patch)
        except (OSError, RunError):
            for path, (original, backup) in backups.items():
                current = _file_stat(path)
                if _file_identity(current) == _file_identity(original):
                    continue
                if current is not None and stat.S_ISDIR(current.st_mode):
                    shutil.rmtree(path)
                elif current is not None:
                    path.unlink()
                if original is not None:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(backup, path)
            for parent, original in parents.items():
                if parent.stat().st_ino != original.st_ino:
                    parent.chmod(stat.S_IMODE(original.st_mode))
            raise


def _integrate(checkout, unit_dir, wave_dir):
    _require_begun(unit_dir)
    pre_integration = unit_dir / "pre-integration"
    if pre_integration.exists():
        raise RunError("unit already integrated: {0}".format(unit_dir.name))
    owner = unit_wave.worktree_owner(unit_dir)
    if not owner.is_file():
        raise RunError("no worktree for unit {0}".format(unit_dir.name))
    if Path(owner.read_text(encoding="utf-8").rstrip("\n")).resolve() != checkout:
        raise RunError("run wave from the checkout that created the unit")
    tree = _unit_checkout(unit_dir)
    base = (unit_dir / "base").read_text(encoding="utf-8").strip()
    ours = snapshot_commit(checkout)
    before = _revision(checkout, ours + "^{tree}")
    theirs = snapshot_commit(tree)
    merge = _git(checkout, "-c", "merge.conflictStyle=diff3", "merge-tree", "--write-tree", "--merge-base=" + base,
                 "--name-only", "-z", ours, theirs, exits=(0, 1))
    merged, _, details = merge.stdout.partition(b"\0")
    after = merged.decode("ascii")
    conflict_paths, _, messages = (b"\0" + details).partition(b"\0\0")
    conflicts = _paths(conflict_paths) if merge.returncode else []
    unlisted_conflict = merge.returncode == 1 and not conflicts
    diff = ("diff", "--no-renames", "--no-ext-diff", "--no-textconv")
    paths = _paths(_git(checkout, *diff, "--name-only", "-z", before, after, "--").stdout)
    _check_integration_paths(checkout, paths)
    rewritten, conflicts, joined = _rewrite_merge_tree(
        checkout, after, conflicts, messages, _conflict_hunks(ours, base, theirs), os.fsencode(unit_dir.name),
    )
    if rewritten != after:
        updated_paths = _paths(_git(checkout, *diff, "--name-only", "-z", before, rewritten, "--").stdout)
        _check_integration_paths(checkout, sorted(set(updated_paths).difference(paths)))
        paths = updated_paths
    patch = _git(checkout, *diff, "--binary", "--src-prefix=a/", "--dst-prefix=b/",
                 before, rewritten, "--").stdout

    unchecked = unit_wave.integrated_since_check(wave_dir)
    evidence = {} if unchecked.exists() else {unchecked: b""}
    evidence[pre_integration] = before.encode("ascii") + b"\n"
    for filename, names in (("conflicts.txt", conflicts), ("joined.txt", joined)):
        if names:
            evidence[unit_dir / filename] = b"".join(os.fsencode(path) + b"\n" for path in names)
    if conflicts or unlisted_conflict:
        evidence[unit_dir / "marked"] = rewritten.encode("ascii") + b"\n"
    try:
        for file, contents in evidence.items():
            file.write_bytes(contents)
        if patch:
            _apply_integration_patch(checkout, paths, patch)
    except (OSError, RunError):
        for file in evidence:
            file.unlink(missing_ok=True)
        raise

    if conflicts or unlisted_conflict:
        print("conflicts:")
        for path in conflicts:
            print(path)
    else:
        print("integrated: {0} file(s)".format(len(paths)))
        for path in paths:
            print(path)
    if joined:
        print("joined:")
        print("\n".join(joined))
    return BACK if conflicts or unlisted_conflict else PASS


def _integration_lock(checkout):
    git_dir = Path(os.fsdecode(_git(checkout, "rev-parse", "--absolute-git-dir").stdout).rstrip("\n"))
    lock = (git_dir / "plan-unit-integration.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
    except BaseException:
        lock.close()
        raise
    return lock


def discard(args):
    unit_dir = _unit_dir(args)
    _require_begun(unit_dir)
    if unit_wave.worktree_owner(unit_dir).is_file():
        _remove_unit_worktree(unit_dir)
    (unit_dir / "discarded").write_text("", encoding="utf-8")
    print("discarded: {0}".format(unit_dir.name))
    _next("update the plan with bkf plan resume")
    return PASS


def _round_dir(unit_dir):
    rounds = unit_dir / "rounds"
    number = len(list(rounds.iterdir())) + 1 if rounds.is_dir() else 1
    path = rounds / str(number)
    open_path = rounds / str(number - 1)
    if number > 1 and not (open_path / "verdict").exists():
        unit_wave.record_check_start(open_path)
        for name in ("diff.patch", "problems.md"):
            (open_path / name).unlink(missing_ok=True)
        shutil.rmtree(open_path / "gate", ignore_errors=True)
        return number - 1, open_path
    path.mkdir(parents=True)
    unit_wave.record_check_start(path)
    return number, path


def _latest_round(unit_dir):
    number, _ = unit_wave.latest_round(unit_dir)
    if not number:
        raise RunError("no round to decide for unit {0}: run check first".format(unit_dir.name))
    return number


def _gate_problems(gate_file, red, total):
    return "The gate failed: {0} of {1} command(s) did not pass. Fix the code, not the gate.\n\n{2}".format(
        red, total, gate_file.read_text(encoding="utf-8")
    )


_HANDOFF_CHARACTERS = 4000


def _print_handoff(unit_dir):
    import unit_launch

    launch_dir = unit_launch.latest_launch_dir(unit_dir)
    path = launch_dir / "last-message.md" if launch_dir else None
    if path is None or not path.is_file():
        return
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return
    if len(text) > _HANDOFF_CHARACTERS:
        text = "{0}\n[... {1} characters cut; the full handoff is in {2} ...]".format(
            text[:_HANDOFF_CHARACTERS], len(text) - _HANDOFF_CHARACTERS, path)
    print("handoff:")
    print(unit_launch.indented(text), end="")


_UNIT_LINES = 800
_OPUS_UNIT_LINES = 1000


def _size_note(unit_dir, checkout, patch):
    if not patch.stat().st_size:
        return None
    counted = subprocess.run(["git", "-C", str(checkout), "apply", "--numstat", str(patch.resolve())],
                             capture_output=True, text=True, check=False)
    if counted.returncode != 0:
        raise RunError("cannot count the changed lines of {0}: {1}".format(patch, counted.stderr.strip()))
    rows = (line.split("\t", 2) for line in counted.stdout.splitlines())
    files = [(int(added) + int(deleted), path) for added, deleted, path in rows if added != "-"]
    total = sum(lines for lines, _ in files)
    log = unit_dir / "status.log"
    launches = insights_units.LAUNCH.findall(log.read_text(encoding="utf-8", errors="replace")) if log.is_file() else []
    limit = _OPUS_UNIT_LINES if launches and "opus" in launches[-1][2] else _UNIT_LINES
    if total <= limit:
        return None
    lines, largest = max(files)
    return ("size: {0} changed lines, above the {1} a unit stays within (largest: {2}, {3}). Unless generated files "
            "or mechanical edits make the difference, cut the next units smaller.".format(total, limit, largest, lines))


def _finish(unit_dir, number, patch, size, gate_text, verdict, problems):
    unit_name = unit_dir.name
    print("unit {0} · round {1}".format(unit_name, number))
    print("patch: {0}".format(patch))
    print("gate: {0}".format(gate_text))
    if size is not None:
        print(size)
    _print_handoff(unit_dir)
    if verdict is not None:
        print("VERDICT: {0}".format(verdict))
    if problems is not None:
        print("problems: {0}".format(problems))
    unit_wave.record_check_end(unit_dir / "rounds" / str(number))
    return _EXIT.get(verdict, PASS)


_COORDINATOR_NOTE = "## Coordinator note"


def _adds_to_gate_problems(recorded, args, problems):
    return (recorded == "back" and args.value == "back" and bool(args.note) and problems.is_file()
            and _COORDINATOR_NOTE not in problems.read_text(encoding="utf-8").splitlines())


def verdict(args):
    unit_dir = _unit_dir(args)
    _require_begun(unit_dir)
    number = _latest_round(unit_dir)
    wave = unit_wave.is_wave_unit(unit_dir)
    ahead = (wave or args.value == "pass") and _works_ahead()
    round_dir = unit_dir / "rounds" / str(number)
    problems = round_dir / "problems.md"
    if (round_dir / "verdict").exists():
        recorded = (round_dir / "verdict").read_text(encoding="utf-8").strip()
        if not _adds_to_gate_problems(recorded, args, problems):
            raise RunError("round {0} of unit {1} already has a verdict: {2}; after a red gate, only "
                           "bkf unit verdict back --note adds a note to its problems.md, once".format(
                               number, unit_dir.name, recorded))
        with problems.open("a", encoding="utf-8") as output:
            output.write("\n{0}\n\n{1}\n".format(_COORDINATOR_NOTE, args.note))
    else:
        (round_dir / "verdict").write_text(args.value + "\n", encoding="utf-8")
        if args.note:
            problems.write_text(args.note + "\n", encoding="utf-8")
    _Notes(unit_dir / "status.log").note("round {0}: verdict {1} (coordinator)".format(number, args.value))
    print("unit {0} · round {1} · verdict: {2}".format(unit_dir.name, number, args.value))
    brief = Path(args.brief).resolve()
    report = unit_wave.unit_report(unit_dir)
    if unit_wave.is_done(report) and report["worktree"]:
        print("it changed nothing, so it is done with no integration; its worktree stays: copy out any report in it "
              "that git ignores, then remove it with {0}".format(unit_wave.unit_command(
                  "discard", brief, directory=_given_dir(args))))
    unsettled = unit_wave.unsettled_wave(Path(args.dir)) if ahead and not wave else None
    if unsettled is not None:
        _next("for {0}, {1}".format(unsettled[0].name, _step_ahead(args, brief.parent, unsettled)))
    elif ahead and args.value == "back":
        _next(unit_wave.fix_while_ahead(unit_wave.unit_command("check", brief, "--apart", directory=_given_dir(args))))
    else:
        _verdict_next(args.value, brief, unit_dir)
    return PASS


def gate(args):
    unit_dir = _unit_dir(args)
    _require_begun(unit_dir)
    checkout = _unit_checkout(unit_dir)
    commands = _unit_commands(args.brief, checkout, unit_dir)
    brief = Path(args.brief).resolve()
    if not commands:
        forget_receipt(unit_dir)
        print("receipt: none (no gate commands)")
        _next("hand back; then bkf unit check {0}".format(brief))
        return PASS
    if gate_waived(args.brief, checkout, unit_dir):
        forget_receipt(unit_dir)
        print("receipt: none ({0})".format(NO_GATE))
        _next("hand back; then bkf unit check {0}".format(brief))
        return PASS
    data = write_receipt(unit_dir, checkout, commands, unit_review.gate_timeout())
    if data["red"]:
        print("receipt: FAIL ({0} of {1})".format(data["red"], len(commands)))
        _next("fix the code, not the gate, then run bkf unit gate {0} again".format(brief))
        return BACK
    print("receipt: pass ({0} command(s))".format(len(commands)))
    _next("hand back; then bkf unit check {0}".format(brief))
    return PASS


def check(args):
    unit_dir = _unit_dir(args)
    wave = unit_wave.is_wave_unit(unit_dir)
    wave_ahead = wave and _works_ahead()
    with stop_on_signals() if wave else contextlib.nullcontext():
        code = _check(args.brief, unit_dir, apart=args.apart)
    brief = Path(args.brief).resolve()
    if code == PASS:
        _next("review the patch under the review guide, then bkf unit verdict {0} pass|back|escalate".format(brief))
    elif wave_ahead:
        _next(unit_wave.fix_while_ahead(unit_wave.unit_command("check", brief, "--apart", directory=_given_dir(args))))
    else:
        _next("fix what problems.md says, or send it back to the implementer, then check again; to add your own "
              "note for the implementer, bkf unit verdict {0} back --note TEXT".format(brief))
    return code


def _check(brief, unit_dir, apart=False):
    _require_begun(unit_dir)
    wave = unit_wave.is_wave_unit(unit_dir)
    if apart and not wave:
        raise RunError("--apart checks a wave only, and {0} is not one: check it without the flag".format(
            unit_dir.name))
    checkout = _unit_checkout(unit_dir)
    if apart or unit_wave.worktree_owner(unit_dir).is_file():
        unit_dir = unit_dir.resolve()
    commands = _unit_commands(brief, checkout, unit_dir)
    with unit_wave.check_lock(unit_dir) if wave else contextlib.nullcontext():
        with _integration_lock(checkout) if wave else contextlib.nullcontext():
            number, round_dir = _round_dir(unit_dir)
            unit_wave.integrated_since_check(unit_dir).unlink(missing_ok=True)
        return _check_round(brief, unit_dir, checkout, commands, apart, number, round_dir)


_APART = "apart"


@contextlib.contextmanager
def _apart_worktree(checkout, unit_dir, commit):
    tree = unit_dir / _APART
    try:
        add_worktree(checkout, tree, commit=commit)
        prepare_tree(unit_dir, checkout, tree, _prepare_timeout())
        yield tree
        clear_worktree(checkout, tree)
    except BaseException:
        clear_worktree(checkout, tree)
        raise


def _check_round(brief, unit_dir, checkout, commands, apart, number, round_dir):
    commit = tree = None
    if apart:
        clear_worktree(checkout, unit_dir / _APART)
        commit = snapshot_commit(checkout)
        tree = _revision(checkout, commit + "^{tree}")
    notes = _Notes(unit_dir / "status.log")
    patch = round_dir / "diff.patch"
    make_patch(unit_dir, patch, checkout, tree)
    size = _size_note(unit_dir, checkout, patch)

    gate_text = "none (no gate commands)"
    if commands and gate_waived(brief, checkout, unit_dir):
        forget_receipt(unit_dir)
        gate_text = "none ({0})".format(NO_GATE)
    elif commands and receipt_passes(unit_dir, checkout, commands, tree):
        gate_text = "pass (receipt, {0} command(s))".format(len(commands))
    elif commands:
        place = _apart_worktree(checkout, unit_dir, commit) if apart else contextlib.nullcontext(checkout)
        with place as gate_cwd:
            data = run_gate(gate_cwd, unit_review.gate_timeout(), str(round_dir / "gate"), commands)
        gate_file = round_dir / "gate" / "gate.md"
        if data["red"]:
            forget_receipt(unit_dir)
            problems = round_dir / "problems.md"
            problems.write_text(_gate_problems(gate_file, data["red"], len(commands)), encoding="utf-8")
            (round_dir / "verdict").write_text("back\n", encoding="utf-8")
            notes.note("round {0}: gate failed".format(number))
            return _finish(unit_dir, number, patch, size,
                           "FAIL ({0} of {1}; see {2})".format(data["red"], len(commands), gate_file),
                           "back", problems)
        if apart:
            record_receipt(unit_dir, tree, commands, data["red"])
        gate_text = "pass ({0} command(s))".format(len(commands))
    return _finish(unit_dir, number, patch, size, gate_text, None, None)


def _choice_outside_a_plan(args, default_level=None):
    import bkf_models
    import bkf_settings

    level = args.level
    if level is None and args.model is None and args.effort is None and args.agent == "claude":
        level = default_level
    if level is not None:
        if args.model is not None or args.effort is not None:
            raise RunError("--level already names a model and effort: leave out --model and --effort")
        if args.agent != "claude":
            raise RunError("levels name Claude models: give {0} --model and --effort".format(args.agent))
        try:
            choice = bkf_settings.read(bkf_settings.config_path(os.environ)).models.default(level)
        except bkf_settings.SettingsError as error:
            raise RunError(str(error)) from error
        if choice is None:
            raise RunError("bkf models says ask: propose a model and effort to the user, then launch with "
                           "--model and --effort")
        return choice
    if args.model is None or args.effort is None:
        if args.agent == "claude":
            raise RunError("claude needs --level ({0}), or the --model and --effort the user chose: bkf models says "
                           "which".format(", ".join(bkf_models.LEVELS)))
        raise RunError("{0} needs the --model and --effort the user named: if they named none, ask".format(args.agent))
    return args.model, args.effort


def _own_worktree_reason(unit_dir):
    unsettled = unit_wave.unsettled_wave(unit_dir.parent)
    others = [unit for unit in unit_wave.open_units(unit_dir.parent) if unit["name"] != unit_dir.name]
    return unit_wave.own_worktree_reason(unsettled and unsettled[1], others)


def _refuse_a_shared_checkout(unit_dir):
    open_here = [unit["name"] for unit in unit_wave.open_units(unit_dir.parent)
                 if not unit["worktree"] and unit["name"] != unit_dir.name]
    if open_here:
        raise RunError("launch refused, nothing begun: {0} still open in this checkout, and {1} would mix its work with "
                       "it. Record its verdict first, or launch {1} with --wave, in a worktree of its own"
                       .format(", ".join(open_here), unit_dir.name))


def _begin_alone_ahead(brief, unit_dir, checkout):
    with _integration_lock(checkout):
        reason = _own_worktree_reason(unit_dir)
        if reason is None:
            begin_in_checkout(brief, unit_dir)
            return
    tree = begin_in_worktree(brief, unit_dir)
    print("{0}: begun in a worktree of its own, {1}, because of this: {2}".format(unit_dir.name, tree, reason))


def _refuse_unasked_reviewers(units):
    reviews = [unit_dir.name for brief, unit_dir in units
               if Path(brief).is_file() and not unit_role.is_plan_review(brief)
               and unit_role.reviews_another_unit(Path(brief).read_text(encoding="utf-8"), unit_dir.name)]
    if reviews:
        raise RunError(
            "launch refused, nothing begun: {0} review(s) another unit's work. The coordinator reviews units itself. "
            "If the diff is too large for one read, the unit was too large: split the units not started. If the user "
            "asked for this reviewer, launch again with --review \"<the user's words>\"".format(", ".join(reviews)))


def launch(args):
    if args.unit and len(args.brief) > 1:
        raise RunError("--unit names one unit: give it with one brief")
    plan_review = any(unit_role.is_plan_review(brief) for brief in args.brief)
    if plan_review and (len(args.brief) > 1 or args.dir or args.unit or args.wave):
        raise RunError("a plan review is launched alone and keeps its folder in the plan: give its brief only, "
                       "with no --dir, no --unit and no --wave")
    import agent_models
    import bkf_models
    import bkf_plan
    import bkf_settings

    units = []
    choices = []
    for brief in args.brief:
        unit_dir = (Path(args.dir or _default_dir(brief)) / (args.unit or Path(brief).stem)).resolve()
        plan_md = _plan_md(brief)
        if plan_md is not None:
            if (args.model, args.effort, args.level) != (None, None, None):
                raise RunError("a unit of a plan takes its model and effort from the plan's Models section: "
                               "to change them, use bkf plan models {0} \"lines\""
                               .format(plan_md.parent.name))
            try:
                choice = bkf_plan.unit_models(plan_md, unit_dir.name, bkf_settings.config_path(os.environ),
                                              args.agent)
            except (bkf_plan.PlanError, bkf_models.ModelsError, bkf_settings.SettingsError) as error:
                raise RunError(str(error)) from error
        else:
            choice = _choice_outside_a_plan(args, "hardest" if plan_review else None)
        problem = agent_models.claude_problem(*choice) if args.agent == "claude" else None
        if problem is not None:
            raise RunError("{0}: {1}".format(unit_dir.name, problem))
        if args.agent == "claude":
            try:
                choice = agent_models.cap(unit_dir.name, choice, os.environ)
            except agent_models.CapError as error:
                raise RunError(str(error)) from error
        choices.append(choice)
        units.append((brief, unit_dir))
    asked = " ".join((args.review or "").split())
    if not asked:
        _refuse_unasked_reviewers(units)
    import unit_launch

    unit_launch.require_backend(args.agent)
    unbegun = [(brief, unit_dir) for brief, unit_dir in units if not _is_begun(unit_dir)]
    checkout = _checkout()
    if unbegun:
        tree = snapshot_tree(checkout)
        for brief, unit_dir in unbegun:
            _require_brief(brief)
            try:
                gate_commands_at_tree(brief, checkout, tree, unit_dir)
            except (OSError, RunError) as error:
                raise RunError("{0}: {1}".format(unit_dir.name, error)) from error
    for folder in {unit_dir.parent if unit_role.is_plan_review(brief) else unit_dir.parent.parent
                   for brief, unit_dir in units}:
        bkf_plan.coordinate_from(os.environ, Path(checkout), folder)
    for brief, unit_dir in unbegun:
        if args.wave:
            with _integration_lock(checkout):
                begin_in_worktree(brief, unit_dir)
        elif len(units) > 1:
            begin_in_worktree(brief, unit_dir)
        elif _works_ahead() and not plan_review:
            _begin_alone_ahead(brief, unit_dir, checkout)
        else:
            if not plan_review:
                _refuse_a_shared_checkout(unit_dir)
            begin_in_checkout(brief, unit_dir)
    units = [(brief, unit_dir, _unit_checkout(unit_dir), _Notes(unit_dir / "status.log")) for brief, unit_dir in units]
    if asked:
        for *_, notes in units:
            notes.note("reviewer asked for by the user: {0}".format(asked))
    checkouts = [Path(checkout).resolve() for _, _, checkout, _ in units]
    if len(set(checkouts)) < len(checkouts):
        raise RunError("units launched together need their own worktrees: run bkf unit worktree for each")
    errored = set()
    if len(units) == 1:
        brief, unit_dir, checkout, notes = units[0]
        model, effort = choices[0]
        code = unit_launch.run_launch(args.agent, brief, unit_dir, checkout, notes, model=model,
                                      effort=effort, fresh=args.fresh)
    else:
        code, errored = unit_launch.run_wave(args.agent, units, choices, fresh=args.fresh)
    passed = code == PASS
    for brief, unit_dir, _, _ in units:
        if unit_dir in errored:
            continue
        try:
            passed = _check(brief, unit_dir) == PASS and passed
        except (OSError, RunError) as error:
            errored.add(unit_dir)
            print("{0}: error: {1}".format(unit_dir.name, error))
    if plan_review and Path(args.brief[0]).name == unit_role.CAUSE_REVIEW_BRIEF:
        _next("close each unfinished and cause finding in this plan, with a brief where it deserves a unit, and "
              "bkf plan settle it; the user findings go in the report")
    elif plan_review:
        _next("correct the briefs from the report, ask the user to approve the start checkpoint, then bkf plan "
              "approve {0}".format(units[0][1].parent.name))
    else:
        _next("review each unit above under the review guide and record bkf unit verdict for it; relaunch at "
              "once a unit that went back, without waiting for the others")
    if errored:
        return ERROR
    return PASS if passed else BACK


def _wave_problem(checkout, unit_dir):
    if not unit_dir.is_dir():
        return "no unit folder"
    if (unit_dir / "pre-integration").exists():
        return "already integrated"
    owner = unit_wave.worktree_owner(unit_dir)
    if not owner.is_file():
        return "no worktree"
    if Path(owner.read_text(encoding="utf-8").rstrip("\n")).resolve() != checkout:
        return "worktree was not created from this checkout"
    try:
        number = _latest_round(unit_dir)
    except RunError as error:
        return str(error)
    verdict_file = unit_dir / "rounds" / str(number) / "verdict"
    if not verdict_file.is_file():
        return "round {0} has no verdict".format(number)
    value = verdict_file.read_text(encoding="utf-8").strip()
    if value != "pass":
        return "verdict is {0}, not pass".format(value)
    return None


def _wave_name(briefs, name):
    if name:
        return name
    numbers = [0]
    for path in briefs.glob("wave-*.md"):
        match = re.fullmatch(r"wave-(\d+)\.md", path.name)
        if match:
            numbers.append(int(match.group(1)))
    return "wave-{0}".format(max(numbers) + 1)


def _names_text(names):
    return "".join(name + "\n" for name in names)


def _reusable_wave(unit_dir, names):
    return unit_wave.is_wave_unit(unit_dir) and (
        (unit_dir / unit_wave.WAVE_NAMES_FILE).read_text(encoding="utf-8") == _names_text(names))


def _resumable_wave(folder, names):
    if not folder.is_dir():
        return None
    found = [path.name for path in folder.iterdir() if re.fullmatch(r"wave-\d+", path.name)
             and _reusable_wave(path, names)]
    if len(found) != 1 or unit_wave.wave_finished(folder, names):
        return None
    return found[0]


def _resume_name(folder, names, name):
    if name is None:
        return _resumable_wave(folder, names)
    return name if _reusable_wave(folder / name, names) else None


def _wave_conflict(args, wave_name, unit_dir):
    _next(unit_wave.finish_integration(wave_name, [Path(brief).resolve() for brief in args.brief], unit_dir,
                                       _given_dir(args)))
    return BACK


def _briefs_of(wave_dir, briefs):
    if (briefs / (wave_dir.name + ".md")).is_file():
        return briefs
    return wave_dir.parent.parent / "briefs"


def _step_ahead(args, briefs, unsettled):
    last, state = unsettled[0].resolve(), unsettled[1]
    return unit_wave.step_ahead(last, state, _briefs_of(last, briefs), _given_dir(args))


def _next_ahead(args, wave_brief):
    unsettled = unit_wave.unsettled_wave(Path(args.dir))
    step = "run bkf unit check {0}".format(wave_brief) if unsettled is None else (
        _step_ahead(args, wave_brief.parent, unsettled))
    plan_md = _plan_md(wave_brief)
    if plan_md is None:
        return step
    return ("close the wave with bkf plan close-wave {0}; if that names bkf plan handoff, run it and leave the "
            "rest to the new coordinator; otherwise, {1}".format(plan_md.parent.name, step))


def _refuse_unsettled_wave(args, briefs, resume, ahead):
    unsettled = unit_wave.unsettled_wave(Path(args.dir), excluding=resume)
    if unsettled is None:
        return
    previous, state = unsettled
    if ahead:
        step = _step_ahead(args, briefs, unsettled)
    else:
        step = unit_wave.SETTLE_WAVE[state].format(
            unit_wave.unit_command("check", briefs / (previous.name + ".md"), directory=_given_dir(args)))
    raise RunError("wave refused, nothing written: {0}, the wave integrated last, is {1}: {2}".format(
        previous.name, state.value, step))


def wave(args):
    if args.unit:
        raise RunError("--unit does not apply to wave: the unit names come from the briefs")
    ahead = _works_ahead()
    checkout = Path(_checkout()).resolve()
    briefs = Path(args.brief[0]).resolve().parent
    folder = Path(args.dir)
    names = [Path(brief).stem for brief in args.brief]
    units = [(name, (folder / name).resolve()) for name in names]
    resume = _resume_name(folder, names, args.name)
    resuming = resume is not None
    wave_name = _wave_name(briefs, resume or args.name)
    pending = [(name, unit_dir) for name, unit_dir in units
               if not (resuming and (unit_dir / "pre-integration").exists())]
    problems = []
    for name, unit_dir in pending:
        problem = _wave_problem(checkout, unit_dir)
        if problem:
            problems.append("  {0}: {1}".format(name, problem))
    if problems:
        raise RunError("wave refused, nothing written:\n" + "\n".join(problems))
    _refuse_unsettled_wave(args, briefs, resume, ahead)
    stuck = []
    for _, unit_dir in units:
        conflicts = unit_dir / "conflicts.txt"
        if conflicts.is_file():
            stuck.extend(os.fsdecode(line) for line in conflicts.read_bytes().splitlines() if line)
    _check_integration_paths(checkout, stuck)
    wave_brief = briefs / (wave_name + ".md")
    if not resuming:
        if wave_brief.exists():
            raise RunError("wave brief already exists: {0}".format(wave_brief))
        if (folder / wave_name).exists():
            raise RunError("wave unit already begun: {0}".format(folder / wave_name))
        for brief in args.brief:
            _brief_commands(brief)
        gates = gate_blocks(args.brief)
        text = "## Result\n" + "".join("- {0}\n".format(name) for name in names)
        if gates:
            text += "\n## Gate\n" + gates
        wave_brief.write_text(text, encoding="utf-8")
        unit_dir = _start_unit(str(wave_brief), Path(args.dir) / wave_name, False)
        _begin_unit(unit_dir, wave_brief)
        (unit_dir / unit_wave.WAVE_NAMES_FILE).write_text(_names_text(names), encoding="utf-8")
    for _, unit_dir in pending:
        with _integration_lock(checkout):
            if _integrate(checkout, unit_dir, folder / wave_name) == BACK:
                return _wave_conflict(args, wave_name, unit_dir)
    for _, unit_dir in units:
        if unit_wave.worktree_owner(unit_dir).is_file():
            _remove_unit_worktree(unit_dir)
    path = wave_brief.resolve()
    print("wave brief: {0}".format(path))
    _next(_next_ahead(args, path) if ahead else "bkf unit check {0}".format(path))
    return PASS


def _parser(prog):
    import bkf_help
    import bkf_models

    parser = bkf_help.GroupParser(prog=prog, description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    descriptions = {
        "begin": "save the current checkout as the unit's base",
        "check": "write the diff and run the gate, or use its green receipt",
        "gate": "run the gate and save a receipt",
        "worktree": "snapshot the main checkout and begin a unit in a prepared, detached worktree",
        "discard": "drop a unit from its wave: remove its worktree, if any, and keep its evidence",
        "verdict": "record the coordinator's verdict on the unit's latest round",
        "launch": "launch an implementation agent for the unit, beginning it first when it is not begun: in this "
                  "checkout for one brief, in a worktree of its own for each brief of a wave; then check each unit. "
                  "Give each brief of a wave a call of its own, with --wave, so that each unit wakes you when it ends. "
                  "At the fast pace, one brief also gets a worktree while another unit is open or the last wave's "
                  "check is not over, except to fix a red wave",
        "wave": "integrate a passed wave of units into this checkout, once the wave before it is green. At the fast "
                "pace, only this waits for that check, and the next: line says what to launch meanwhile",
    }
    for name, description in descriptions.items():
        usage = None
        if name == "verdict":
            usage = "{0} verdict BRIEF {1} [--note TEXT] [--dir DIR] [--unit NAME]".format(prog, "|".join(_VERDICTS))
        sub = commands.add_parser(name, help=description, description=description, usage=usage)
        if name == "launch":
            sub.add_argument(
                "agent",
                choices=tuple(name for name, cls in unit_agent.BACKENDS.items() if cls.host_launch),
                help="implementation agent to launch",
            )
            sub.add_argument("brief", nargs="+", help="one brief, or every brief of a wave: they run in parallel "
                                                      "and the command ends when all of them have")
        elif name == "wave":
            sub.add_argument("brief", nargs="+", help="the wave's briefs, in the order to integrate them")
        else:
            sub.add_argument("brief")
        sub.add_argument("--dir", help="folder that holds the unit's files (default: the units folder beside the "
                                       "briefs folder that holds the brief)")
        sub.add_argument("--unit", help=argparse.SUPPRESS if name == "wave" else
                         "unit name (default: the brief's file name without extension)")
        if name == "verdict":
            sub.add_argument("value", metavar="|".join(_VERDICTS), help="the coordinator's verdict")
            sub.add_argument("--note", help="text written to the round's problems.md; after a red gate, added once below its problems")
        if name in ("begin", "worktree"):
            sub.add_argument("--restart", action="store_true", help="start an already begun unit over")
        elif name == "launch":
            sub.add_argument("--model", help="model for the agent of a unit outside a plan; a plan's unit takes "
                                             "its line of the plan's Models")
            sub.add_argument("--effort", help="reasoning effort for the agent of a unit outside a plan")
            sub.add_argument("--level", choices=bkf_models.LEVELS,
                             help="difficulty of a unit outside a plan, which takes its model and effort from bkf models")
            sub.add_argument("--review", metavar="WORDS",
                             help="the user's words asking for a reviewer: without them, a brief that reviews another "
                                  "unit's work is refused")
            sub.add_argument("--wave", action="store_true",
                             help="this brief is one of a wave: begin it in a worktree of its own")
            sub.add_argument("--fresh", action="store_true",
                             help="start a new agent session even on a back round")
        elif name == "check":
            sub.add_argument("--apart", action="store_true",
                             help="for a wave: run its gate in a worktree of its own, at a snapshot of this "
                                  "checkout taken at the start, so the checkout can change meanwhile; at the "
                                  "fast pace the next: lines use it, and units launch while it runs")
        elif name == "wave":
            sub.add_argument("--name", help="name of the wave unit and its brief (default: wave-N, one more than the "
                                            "highest wave-N.md beside the first brief)")
    return parser


def _order_verdict(parser, args):
    if (args.brief in _VERDICTS) == (args.value in _VERDICTS):
        parser.error("give the brief and one verdict: {0} verdict BRIEF {1}".format(parser.prog, "|".join(_VERDICTS)))
    if args.brief in _VERDICTS:
        args.brief, args.value = args.value, args.brief


def main(argv=None, prog="bkf unit"):
    parser = _parser(prog)
    args = parser.parse_args(argv)
    if args.command == "verdict":
        _order_verdict(parser, args)
    handlers = {"begin": begin, "gate": gate, "check": check, "verdict": verdict,
                "worktree": worktree, "discard": discard, "launch": launch,
                "wave": wave}
    try:
        args.dir_given = args.dir is not None
        if args.dir is None and args.command != "launch":
            args.dir = _default_dir(args.brief[0] if args.command == "wave" else args.brief)
        return handlers[args.command](args)
    except (OSError, RunError) as error:
        print("{0}: {1}".format(prog, error), file=sys.stderr)
        return ERROR


if __name__ == "__main__":
    sys.exit(main())
