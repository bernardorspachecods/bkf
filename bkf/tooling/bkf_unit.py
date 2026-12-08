"""Check one unit of a plan that the conversation agent implements itself.

`begin` saves the checkout as the unit's base. After the agent implements, `check` runs the brief's `gate` commands
(code decides), and only if they pass starts a new reviewer process (read-only, on its own model and backend) that sees
the brief and the diff. The reviewer is never the implementer and never shared between units. The result is one verdict
and an exit code: 0 pass, 1 back (fix and run `check` again), 2 escalate or brief (stop and ask), 3 the check itself
failed.

`gate` runs the gate alone and leaves a receipt: the checkout's tree, the gate commands and how many of them failed.
`check` skips the gate when the receipt is green and still matches the checkout and the brief's gate commands.

`worktree` begins a unit in a prepared, detached worktree based on the main checkout's current files. `gate` and
`check` use that worktree from any directory. `integrate` three-way merges its changes into the main checkout's
working files, saving the prior tree in `pre-integration`, joined paths in `joined.txt`, any remaining conflicting
paths in `conflicts.txt`, and the marked merge tree in `marked` when conflicts remain. It exits 0 for a clean merge,
1 for conflicts, or 3 on error.
`discard` removes the worktree and keeps the unit's evidence.
`verdict` records the coordinator's own decision (pass, back or escalate) on the unit's latest round, for a round
that `check --gate-only` created and no reviewer or failed gate decided.
"""
import argparse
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

import unit_agent
import unit_review
from unit_cell import cell_config
from unit_checkout import add_worktree, prepare_tree, remove_worktree
from unit_diffbase import make_patch, snapshot_base, snapshot_commit, write_base
from unit_errors import RunError
from unit_gate import gate_commands
from unit_receipt import forget_receipt, receipt_gate_file, receipt_passes, run_unit_gate, write_receipt
from unit_reviewer import run_review

PASS, BACK, ESCALATE, ERROR = 0, 1, 2, 3
_EXIT = {"pass": PASS, "back": BACK, "escalate": ESCALATE, "brief": ESCALATE}
_VERDICT_BY_EXIT = {PASS: "pass", BACK: "back", ESCALATE: "escalate"}


def _next(text):
    print("next: " + text)


def _verdict_next(value, brief):
    if value == "pass":
        _next("start the next unit; when every unit of a wave passed, bkf unit wave <its briefs>")
    elif value == "back":
        _next("fix what problems.md says, or send it back to the implementer, then check again")
    else:
        _next("stop and tell the user; if the brief changes, bkf unit begin {0} --restart".format(brief))


class _Notes:
    def __init__(self, path):
        self.path = Path(path)

    def note(self, text):
        with self.path.open("a", encoding="utf-8", newline="") as output:
            output.write("{0}\t{1}\n".format(time.strftime("%Y-%m-%dT%H:%M:%S"), text))


def require_backend(name=None):
    backend_class = unit_agent.get_backend(name)
    if backend_class is None:
        raise RunError("backend not implemented: {0}".format(unit_agent.resolve_backend(name)))
    if shutil.which(backend_class.executable) is None:
        raise RunError("{0} not found".format(backend_class.executable))


def _check_reviewer(model, backend):
    if backend and not model:
        raise RunError("--review-backend needs --review-model: the run's model is for the implementer's backend")
    if backend and backend not in unit_agent.BACKENDS:
        raise RunError(
            "bad --review-backend: {0} (use one of {1})".format(backend, ", ".join(sorted(unit_agent.BACKENDS)))
        )
    if backend:
        require_backend(backend)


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
    if folder.name != "briefs":
        raise RunError("give --dir: the brief is not in a briefs folder, so the units folder cannot be found")
    return str(folder.parent / "units")


def _require_begun(unit_dir):
    if not (unit_dir / "base").is_file() or not (unit_dir / "brief.md").is_file():
        raise RunError("run begin first: no base saved for unit {0}".format(unit_dir.name))


def _brief_commands(brief):
    if not Path(brief).is_file():
        raise RunError("missing brief: {0}".format(brief))
    return gate_commands([str(brief)])


def _worktree_owner(unit_dir):
    return unit_dir / "worktree-checkout"


def _remove_unit_worktree(unit_dir):
    owner = _worktree_owner(unit_dir)
    if not owner.is_file():
        raise RunError("no worktree for unit {0}".format(unit_dir.name))
    remove_worktree(owner.read_text(encoding="utf-8").rstrip("\n"), unit_dir.resolve() / "worktree")
    owner.unlink()


def _start_unit(args):
    brief = Path(args.brief)
    if not brief.is_file() or brief.stat().st_size == 0:
        raise RunError("missing or empty brief: {0}".format(brief))
    unit_dir = _unit_dir(args)
    if unit_dir.exists():
        if not args.restart:
            raise RunError("unit already begun: {0} (use --restart to start it over)".format(unit_dir))
        if _worktree_owner(unit_dir).is_file():
            _remove_unit_worktree(unit_dir)
        shutil.rmtree(unit_dir)
    unit_dir.mkdir(parents=True)
    return unit_dir


def _begin_unit(unit_dir, brief):
    snapshot_base(unit_dir, _checkout())
    shutil.copyfile(brief, unit_dir / "brief.md")


def _implementer_step(checkout, base, brief):
    if cell_config(checkout, base) is not None:
        return "the repository declares cell, so launch it with bkf unit launch claude|codex {0}".format(brief)
    return "a Claude implementer's last step is bkf unit gate {0}".format(brief)


def begin(args):
    unit_dir = _start_unit(args)
    _begin_unit(unit_dir, args.brief)
    print("unit {0}: base saved in {1}".format(unit_dir.name, unit_dir))
    base = (unit_dir / "base").read_text(encoding="utf-8").strip()
    _next("implement the unit; " + _implementer_step(_checkout(), base, Path(args.brief).resolve()))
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


def worktree(args):
    checkout = Path(_checkout()).resolve()
    unit_dir = _start_unit(args).resolve()
    try:
        timeout = float(os.environ.get("PLAN_PREPARE_TIMEOUT", "1800"))
    except ValueError as error:
        raise RunError("invalid PLAN_PREPARE_TIMEOUT") from error
    commit = snapshot_commit(checkout)
    base = _revision(checkout, commit + "^{tree}")
    tree = unit_dir / "worktree"
    owner = _worktree_owner(unit_dir)
    owner.write_text(str(checkout) + "\n", encoding="utf-8")
    try:
        add_worktree(checkout, tree, commit=commit)
        prepare_tree(unit_dir, checkout, tree, timeout)
        write_base(unit_dir, base)
        shutil.copyfile(args.brief, unit_dir / "brief.md")
    except (OSError, RunError):
        if (tree / ".git").is_file():
            _remove_unit_worktree(unit_dir)
        else:
            owner.unlink()
        raise
    print("worktree: {0}".format(tree))
    _next("launch the implementer in {0}; {1}".format(
        tree, _implementer_step(checkout, base, Path(args.brief).resolve())))
    return PASS


def _unit_checkout(unit_dir):
    if not _worktree_owner(unit_dir).is_file():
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


def _integrate(checkout, unit_dir):
    _require_begun(unit_dir)
    pre_integration = unit_dir / "pre-integration"
    if pre_integration.exists():
        raise RunError("unit already integrated: {0}".format(unit_dir.name))
    owner = _worktree_owner(unit_dir)
    if not owner.is_file():
        raise RunError("no worktree for unit {0}".format(unit_dir.name))
    if Path(owner.read_text(encoding="utf-8").rstrip("\n")).resolve() != checkout:
        raise RunError("run integrate from the checkout that created the unit")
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

    evidence = {pre_integration: before.encode("ascii") + b"\n"}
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


def integrate(args):
    checkout = Path(_checkout()).resolve()
    with _integration_lock(checkout):
        code = _integrate(checkout, _unit_dir(args).resolve())
    if code == PASS:
        _next("integrate the next unit, then bkf unit check <wave brief> --gate-only")
    else:
        _next("resolve the markers keeping what both briefs ask, and send the resolution diff to a reviewer "
              "who is not you")
    return code


def discard(args):
    unit_dir = _unit_dir(args)
    _remove_unit_worktree(unit_dir)
    print("discarded: {0}".format(unit_dir.name))
    _next("update the plan with bkf plan resume")
    return PASS


def _round_dir(unit_dir):
    rounds = unit_dir / "rounds"
    number = len(list(rounds.iterdir())) + 1 if rounds.is_dir() else 1
    path = rounds / str(number)
    path.mkdir(parents=True)
    return number, path


def _latest_round(unit_dir):
    rounds = unit_dir / "rounds"
    numbers = [int(path.name) for path in rounds.iterdir() if path.is_dir() and path.name.isdigit()] \
        if rounds.is_dir() else []
    if not numbers:
        raise RunError("no round to decide for unit {0}: run check first".format(unit_dir.name))
    return max(numbers)


def _gate_problems(gate_file, red, total):
    return "The gate failed: {0} of {1} command(s) did not pass. Fix the code, not the gate.\n\n{2}".format(
        red, total, gate_file.read_text(encoding="utf-8")
    )


def _finish(unit_name, number, patch, gate_text, verdict, problems):
    print("unit {0} · round {1}".format(unit_name, number))
    print("patch: {0}".format(patch))
    print("gate: {0}".format(gate_text))
    if verdict is not None:
        print("VERDICT: {0}".format(verdict))
    if problems is not None:
        print("problems: {0}".format(problems))
    return _EXIT.get(verdict, PASS)


def verdict(args):
    unit_dir = _unit_dir(args)
    _require_begun(unit_dir)
    number = _latest_round(unit_dir)
    round_dir = unit_dir / "rounds" / str(number)
    if (round_dir / "verdict").exists():
        raise RunError("round {0} of unit {1} already has a verdict: {2}".format(
            number, unit_dir.name, (round_dir / "verdict").read_text(encoding="utf-8").strip()))
    (round_dir / "verdict").write_text(args.value + "\n", encoding="utf-8")
    if args.note:
        (round_dir / "problems.md").write_text(args.note + "\n", encoding="utf-8")
    _Notes(unit_dir / "status.log").note("round {0}: verdict {1} (coordinator)".format(number, args.value))
    print("unit {0} · round {1} · verdict: {2}".format(unit_dir.name, number, args.value))
    _verdict_next(args.value, Path(args.brief).resolve())
    return PASS


def gate(args):
    unit_dir = _unit_dir(args)
    _require_begun(unit_dir)
    checkout = _unit_checkout(unit_dir)
    commands = _brief_commands(args.brief)
    brief = Path(args.brief).resolve()
    if not commands:
        forget_receipt(unit_dir)
        print("receipt: none (no gate commands)")
        _next("hand back; the reviewer runs bkf unit check {0}".format(brief))
        return PASS
    data = write_receipt(unit_dir, checkout, commands, unit_review.gate_timeout())
    if data["red"]:
        print("receipt: FAIL ({0} of {1})".format(data["red"], len(commands)))
        _next("fix the code, not the gate, then run bkf unit gate {0} again".format(brief))
        return BACK
    print("receipt: pass ({0} command(s))".format(len(commands)))
    _next("hand back; the reviewer runs bkf unit check {0}".format(brief))
    return PASS


def check(args):
    code = _check(args)
    if code == ERROR:
        return code
    brief = Path(args.brief).resolve()
    if code == PASS and args.gate_only:
        _next("review the patch under the review guide, then bkf unit verdict {0} pass|back|escalate".format(brief))
    else:
        _verdict_next(_VERDICT_BY_EXIT[code], brief)
    return code


def _check(args):
    unit_dir = _unit_dir(args)
    _require_begun(unit_dir)
    checkout = _unit_checkout(unit_dir)
    if _worktree_owner(unit_dir).is_file():
        unit_dir = unit_dir.resolve()
    brief = unit_dir / "brief.md"
    if not args.gate_only:
        if not args.review_model:
            raise RunError("--review-model is required (or --gate-only when you review the diff yourself)")
        _check_reviewer(args.review_model, args.review_backend)
        require_backend(args.review_backend)

    number, round_dir = _round_dir(unit_dir)
    notes = _Notes(unit_dir / "status.log")
    patch = round_dir / "diff.patch"
    make_patch(unit_dir, patch, checkout)

    commands = _brief_commands(args.brief)
    gate_file = ""
    gate_text = "none (only the reviewer checks this unit)"
    if commands and receipt_passes(unit_dir, checkout, commands):
        gate_file = receipt_gate_file(unit_dir)
        gate_text = "pass (receipt, {0} command(s))".format(len(commands))
    elif commands:
        data = run_unit_gate(unit_dir, checkout, unit_review.gate_timeout(), str(round_dir / "gate"), commands)
        gate_file = round_dir / "gate" / "gate.md"
        if data["red"]:
            forget_receipt(unit_dir)
            problems = round_dir / "problems.md"
            problems.write_text(_gate_problems(gate_file, data["red"], len(commands)), encoding="utf-8")
            (round_dir / "verdict").write_text("back\n", encoding="utf-8")
            notes.note("round {0}: gate failed".format(number))
            return _finish(unit_dir.name, number, patch,
                           "FAIL ({0} of {1}; see {2})".format(data["red"], len(commands), gate_file),
                           "back", problems)
        gate_text = "pass ({0} command(s))".format(len(commands))
    if args.gate_only:
        return _finish(unit_dir.name, number, patch, gate_text, None, None)

    previous = unit_dir / "rounds" / str(number - 1) / "problems.md"
    previous = str(previous) if number > 1 and previous.is_file() else ""
    guides = unit_review.guides_path()
    session = unit_dir / "session-review.json"

    def build_prompt(attempt):
        return unit_review.review_prompt(guides, str(brief), str(patch), previous, attempt, str(gate_file))

    def build_continuation(attempt):
        return unit_review.review_continuation(
            str(brief), False, str(patch), previous or None, attempt,
            str(gate_file) if gate_file else "", previous or None,
        )

    result = run_review(
        notes, unit_dir.name, checkout, str(round_dir), build_prompt, args.review_model, args.review_effort,
        unit_review.codex_tier(), unit_review.min_checked(), allow_brief=True,
        session=str(session), build_continuation=build_continuation if session.is_file() else None,
        backend=args.review_backend,
    )
    if result.verdict is None:
        print(result.reason)
        return ERROR
    return _finish(unit_dir.name, number, patch, gate_text, result.verdict, round_dir / "problems.md")


def launch(args):
    if args.unit and len(args.brief) > 1:
        raise RunError("--unit names one unit: give it with one brief")
    units = []
    for brief in args.brief:
        unit_dir = (Path(args.dir or _default_dir(brief)) / (args.unit or Path(brief).stem)).resolve()
        _require_begun(unit_dir)
        units.append((brief, unit_dir, _unit_checkout(unit_dir), _Notes(unit_dir / "status.log")))
    checkouts = [Path(checkout).resolve() for _, _, checkout, _ in units]
    if len(set(checkouts)) < len(checkouts):
        raise RunError("units launched together need their own worktrees: run bkf unit worktree for each")
    import unit_launch

    if len(units) == 1:
        brief, unit_dir, checkout, notes = units[0]
        code = unit_launch.run_launch(args.agent, brief, unit_dir, checkout, notes, model=args.model, effort=args.effort)
    else:
        code = unit_launch.run_wave(args.agent, units, model=args.model, effort=args.effort)
    _next(" ; ".join("bkf unit check {0} --gate-only".format(Path(brief).resolve()) for brief in args.brief))
    return code


def _wave_problem(checkout, unit_dir):
    if not unit_dir.is_dir():
        return "no unit folder"
    if (unit_dir / "pre-integration").exists():
        return "already integrated"
    owner = _worktree_owner(unit_dir)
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
    units = unit_dir / "units.txt"
    return units.is_file() and units.read_text(encoding="utf-8") == _names_text(names)


def _wave_finished(folder, names):
    return all(
        (folder / name / "pre-integration").exists() and not _worktree_owner(folder / name).is_file()
        for name in names
    )


def _resumable_wave(folder, names):
    if not folder.is_dir():
        return None
    found = [path.name for path in folder.iterdir() if re.fullmatch(r"wave-\d+", path.name)
             and _reusable_wave(path, names)]
    if len(found) != 1 or _wave_finished(folder, names):
        return None
    return found[0]


def _resume_name(folder, names, name):
    if name is None:
        return _resumable_wave(folder, names)
    return name if _reusable_wave(folder / name, names) else None


def _wave_conflict(args, wave_name, unit_dir):
    rerun = ["bkf unit wave"] + [shlex.quote(str(Path(brief).resolve())) for brief in args.brief]
    if args.dir_given:
        rerun.extend(["--dir", shlex.quote(args.dir)])
    rerun.extend(["--name", wave_name])
    if (unit_dir / "conflicts.txt").is_file():
        review = "git diff $(cat {0}/marked) -- $(cat {0}/conflicts.txt)".format(unit_dir)
    else:
        review = "git diff $(cat {0}/marked) (git named no conflicted file)".format(unit_dir)
    _next("resolve the markers keeping what both briefs ask, send {0} to a reviewer who is not you, then run {1}"
          .format(review, " ".join(rerun)))
    return BACK


def wave(args):
    if args.unit:
        raise RunError("--unit does not apply to wave: the unit names come from the briefs")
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
        gate_lines = []
        for brief in args.brief:
            gate_lines.extend(_brief_commands(brief))
        text = "## Result\n" + "".join("- {0}\n".format(name) for name in names)
        if gate_lines:
            text += "\n## Gate\n```gate\n" + "".join(line + "\n" for line in dict.fromkeys(gate_lines)) + "```\n"
        wave_brief.write_text(text, encoding="utf-8")
        unit_dir = _start_unit(argparse.Namespace(brief=str(wave_brief), dir=args.dir, unit=wave_name, restart=False))
        (unit_dir / "units.txt").write_text(_names_text(names), encoding="utf-8")
        _begin_unit(unit_dir, wave_brief)
    for _, unit_dir in pending:
        with _integration_lock(checkout):
            if _integrate(checkout, unit_dir) == BACK:
                return _wave_conflict(args, wave_name, unit_dir)
    for _, unit_dir in units:
        if _worktree_owner(unit_dir).is_file():
            _remove_unit_worktree(unit_dir)
    path = wave_brief.resolve()
    print("wave brief: {0}".format(path))
    print("next: bkf unit check {0} --gate-only".format(path))
    return PASS


def _parser(prog):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    descriptions = {
        "begin": "save the current checkout as the unit's base",
        "check": "write the diff, run the gate and start a reviewer",
        "gate": "run the gate and save a receipt",
        "worktree": "snapshot the main checkout and begin a unit in a prepared, detached worktree",
        "integrate": "three-way merge a unit's worktree into the main checkout's working files",
        "discard": "remove a unit's worktree and keep its evidence",
        "verdict": "record the coordinator's verdict on the unit's latest round",
        "launch": "launch an agy, codex or claude implementation agent for the unit",
        "wave": "integrate a passed wave of units into this checkout",
    }
    for name, description in descriptions.items():
        sub = commands.add_parser(name, help=description, description=description)
        if name == "integrate":
            sub.epilog = ("Saves the main checkout's prior tree in pre-integration. "
                          "Saves the marked merge tree in marked when conflicts remain. "
                          "Lists joined insertions in joined.txt. "
                          "Exits 0 for a clean merge, 1 with paths in conflicts.txt for conflicts, "
                          "or 3 on error. Run from the checkout that created the unit.")
        if name == "launch":
            sub.add_argument("agent", choices=tuple(unit_agent.BACKENDS), help="implementation agent to launch")
            sub.add_argument("brief", nargs="+", help="one brief, or every brief of a wave: they run in parallel "
                                                      "and the command ends when all of them have")
        elif name == "wave":
            sub.add_argument("brief", nargs="+", help="the wave's briefs, in the order to integrate them")
        else:
            sub.add_argument("brief")
        sub.add_argument("--dir", help="folder that holds the unit's files (default: the units folder beside the "
                                       "briefs folder that holds the brief)")
        sub.add_argument("--unit", help="unit name (default: the brief's file name without extension)")
        if name == "verdict":
            sub.add_argument("value", choices=("pass", "back", "escalate"), help="the coordinator's verdict")
            sub.add_argument("--note", help="text written to the round's problems.md")
        if name in ("begin", "worktree"):
            sub.add_argument("--restart", action="store_true", help="start an already begun unit over")
        elif name == "check":
            sub.add_argument("--review-model", help="the reviewer's model")
            sub.add_argument("--review-backend", choices=("codex", "claude"),
                             help="the reviewer's backend (default: BKF_UNIT_BACKEND, else codex)")
            sub.add_argument("-r", "--review-effort", default="high")
            sub.add_argument("--gate-only", action="store_true",
                             help="run the gate and write the diff only; you review the diff yourself")
        elif name == "launch":
            sub.add_argument("--model", help="model for the implementation agent")
            sub.add_argument("--effort", help="reasoning effort for the implementation agent")
        elif name == "wave":
            sub.add_argument("--name", help="name of the wave unit and its brief (default: wave-N, one more than the "
                                            "highest wave-N.md beside the first brief)")
    return parser


def main(argv=None, prog="bkf unit"):
    args = _parser(prog).parse_args(argv)
    handlers = {"begin": begin, "gate": gate, "check": check, "verdict": verdict,
                "worktree": worktree, "integrate": integrate, "discard": discard, "launch": launch,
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
