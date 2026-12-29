import itertools
import json
import math
import os
import re
import shlex
import signal
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import check_ladder
import check_plan
import unit_role
import unit_wave
from unit_diffbase import snapshot_tree
from unit_errors import RunError


_TERM_GRACE_SECONDS = 2.0
_POLL_SECONDS = 0.05

_BKF_CHECK_CEILING = 4 * 3600.0
_QUOTED_RE = re.compile(r"'[^']*'")
_SHELL_METACHAR_RE = re.compile(r'[|&;()<>`${}!\\\'"\n\r]')


_SUITE_REASONS = ("# suite: is the result", "# suite: shows the fault")


def _gate_fences(brief_path):
    fence = None
    with open(brief_path, "r", encoding="utf-8", newline="") as source:
        for line in source:
            line = line.rstrip("\r\n")
            if re.fullmatch(r"```gate[ \t]*", line):
                fence = [] if fence is None else fence
            elif fence is not None and re.fullmatch(r"```[ \t]*", line):
                yield fence
                fence = None
            elif fence is not None:
                fence.append(line.strip())
    if fence is not None:
        yield fence


def _gate_lines(brief_path):
    for fence in _gate_fences(brief_path):
        reason = next((line for line in fence if line in _SUITE_REASONS), None)
        for line in fence:
            if line and not line.startswith("#"):
                yield line, reason


def gate_commands(brief_paths):
    return list(dict.fromkeys(command for path in brief_paths for command, _ in _gate_lines(path)))


def gate_blocks(brief_paths):
    reasons = {}
    for path in brief_paths:
        for command, reason in _gate_lines(path):
            reasons[command] = reasons.get(command) or reason
    blocks = []
    for reason, commands in itertools.groupby(reasons, key=reasons.get):
        lines = ([reason] if reason else []) + list(commands)
        blocks.append("```gate\n" + "".join(line + "\n" for line in lines) + "```\n")
    return "".join(blocks)


DECLARED_CHECK_GATE = check_ladder.PIECE


def is_bkf_check_command(command):
    if _SHELL_METACHAR_RE.search(_QUOTED_RE.sub("", command)):
        return False
    parts = command.split()
    return len(parts) >= 2 and parts[0] == "bkf" and parts[1] == "check"


def command_timeout(command, base_timeout):
    if is_bkf_check_command(command):
        return max(base_timeout, _BKF_CHECK_CEILING)
    return base_timeout


def declared_at_base(checkout, base_file):
    return declared_at_tree(checkout, Path(base_file).read_text(encoding="utf-8").strip())


def declared_at_tree(checkout, tree):
    try:
        return check_plan.declared_at(Path(checkout), tree)
    except check_plan.CheckError as error:
        raise RunError("cannot read the check declaration at the unit's base: {0}".format(error)) from None


def is_bkf_test(words):
    return words[:2] == ["bkf", "test"] and len(words) > 2 and not any(word.startswith("-") for word in words[2:])


def single_steps(declaration):
    return {step.name: step for step in declaration.steps
            if check_plan.runs_at(step, check_plan.Rung.PIECE) and not step.kind}


def _gate_argument(word, tests):
    case = check_plan.case_of(tests, word)
    return not os.path.isabs(word) if case is None else bool(check_plan.CASE_NAME.fullmatch(case[1]))


def _plain_words(line):
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        return None
    return None if any(not word.strip(lexer.punctuation_chars) for word in words) else words


def _menu_command(line, steps, tests):
    words = _plain_words(line)
    if words is None:
        return None
    named = words[2:]
    check = words[:2] == ["bkf", "check"] and (named == ["--fast"] or bool(named) and set(named) <= steps)
    test = is_bkf_test(words) and all(_gate_argument(word, tests) for word in named)
    return shlex.join(words) if check or test else None


def _whole_steps(command, steps):
    words = shlex.split(command)
    return [name for name in words[2:] if name in steps] if words[:2] == ["bkf", "check"] else []


def _not_the_last_wave(brief_path, unit_dir):
    if unit_dir is None or not unit_wave.is_wave_unit(unit_dir):
        return None
    unbegun = unit_wave.briefs_not_begun(Path(unit_dir).parent, Path(brief_path).resolve().parent)
    if not unbegun:
        return ""
    return " This is not the last wave: these briefs are not begun: {0}.".format(", ".join(unbegun))


def _refuse_whole_suite(line, steps, brief_path, unit_dir):
    waiting = _not_the_last_wave(brief_path, unit_dir)
    if waiting == "":
        return
    raise RunError(
        "gate line refused: {0}\n"
        "{1}: a whole step of a rung above piece, and whole suites run once, at the end.{2} Name the test files or cases the "
        "unit touches with bkf test FILE... (paths from the repository root). Only if the step itself is needed, add "
        "inside the same ```gate fence, on a line of its own, `{3}` (the brief's result is that the step passes) or "
        "`{4}` (only the step shows the fault being fixed). Fix the gate block of {5}.".format(
            line, ", ".join(steps), waiting or "", *_SUITE_REASONS, brief_path)
    )


def _placed_commands(lines, declaration, brief_path, checkout):
    commands = []
    for line, _ in lines:
        words = _plain_words(line)
        names = None if words is None else words[2:]
        checks = bool(names) and words[:2] == ["bkf", "check"] and (
            names == ["--fast"] or not any(name.startswith("-") for name in names))
        tests = bool(names) and is_bkf_test(words) and all(_gate_argument(name, declaration.tests) for name in names)
        if checks or tests:
            why = check_ladder.gate_refusal(declaration, words[1:], check_ladder.Where(os.fspath(checkout)))
        else:
            why = ("Besides `{0}`, name only what the unit touches: `bkf test FILE...`, with paths from the repository "
                   "root, or a flow, `bkf check STEP:FLOW`. Quote a name with spaces or parentheses.".format(
                       DECLARED_CHECK_GATE))
        if why is not None:
            raise RunError("gate line refused: {0}\n{1} Fix the gate block of {2}.".format(line, why, brief_path))
        command = shlex.join(words)
        if command not in commands:
            commands.append(command)
    return commands


def _menu_commands(lines, declaration, brief_path, unit_dir, checkout):
    if declaration.placed:
        return _placed_commands(lines, declaration, brief_path, checkout)
    above = [step for step in declaration.steps if not check_plan.runs_at(step, check_plan.Rung.PIECE)]
    whole_steps = {step.name for step in above}
    by_rung = "; ".join(
        "{0}: {1}".format(rung.key, ", ".join(step.name for step in above if step.rung == rung) or "none")
        for rung in check_plan.Rung if rung > check_plan.Rung.PIECE)
    forms = check_plan.case_forms(declaration.tests)
    cases = "For named cases, {0}: {1}. ".format(" or ".join(forms), check_plan.CASE_FORM) if forms else ""
    commands = []
    for line, reason in lines:
        command = _menu_command(line, whole_steps, declaration.tests)
        if command is None:
            raise RunError(
                "gate line refused: {0}\n"
                "Besides {1}, name only what the unit touches: bkf test FILE... (paths from the repository root; quote "
                "a path with spaces or parentheses). {3}bkf check STEP... takes a whole step of a rung above piece "
                "({2}), only with one of the `# suite:` lines of its fence or in the last wave's brief. "
                "Fix the gate block of {4}.".format(line, DECLARED_CHECK_GATE, by_rung, cases, brief_path)
            )
        whole = _whole_steps(command, whole_steps)
        if whole and reason is None:
            _refuse_whole_suite(line, whole, brief_path, unit_dir)
        if command not in commands:
            commands.append(command)
    return commands


def _base_tree(unit_dir):
    return (Path(unit_dir) / "base").read_text(encoding="utf-8").strip()


def unit_gate_commands(brief_path, checkout, unit_dir):
    if unit_role.is_plan_review(brief_path):
        return []
    return gate_commands_at_tree(brief_path, checkout, _base_tree(unit_dir), unit_dir)


def gate_commands_at_tree(brief_path, checkout, tree, unit_dir=None):
    declaration = declared_at_tree(checkout, tree)
    if declaration is None:
        return gate_commands([str(brief_path)])
    commands = _menu_commands(_gate_lines(brief_path), declaration, brief_path, unit_dir, checkout)
    if DECLARED_CHECK_GATE not in commands:
        commands.insert(0, DECLARED_CHECK_GATE)
    return commands


NO_GATE = "there is no gate because nothing changed"


def gate_waived(brief_path, checkout, unit_dir):
    if unit_wave.is_wave_unit(unit_dir) or gate_commands([str(brief_path)]):
        return False
    base = _base_tree(unit_dir)
    result = subprocess.run(["git", "-C", os.fspath(checkout), "rev-parse", "--verify", base + "^{tree}"],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RunError("cannot read the unit's base {0}: {1}".format(base, result.stderr.strip()))
    return snapshot_tree(checkout) == result.stdout.strip()


def _group_exists(process_group):
    try:
        os.killpg(process_group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_group(process, process_group):
    try:
        os.killpg(process_group, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass

    deadline = time.monotonic() + _TERM_GRACE_SECONDS
    while time.monotonic() < deadline:
        process.poll()
        if not _group_exists(process_group):
            break
        time.sleep(_POLL_SECONDS)

    if _group_exists(process_group):
        try:
            os.killpg(process_group, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            pass

    process.wait()
    while _group_exists(process_group):
        time.sleep(_POLL_SECONDS)


DELEGATED_VARIABLE = "BKF_DELEGATED"
UNIT_SANDBOX_VARIABLE = "BKF_UNIT_SANDBOX"


def unit_sandbox_refusal(command, why, instead):
    if not os.environ.get(UNIT_SANDBOX_VARIABLE):
        return None
    return f"{command}: refused inside a unit's sandbox, which {why}. Use `{instead}`."


def delegated_environ():
    environ = dict(os.environ)
    environ[DELEGATED_VARIABLE] = "1"
    return environ


_STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class _StopRequest:
    def __init__(self):
        self._held = False
        self._signum = None

    def receive(self, signum):
        self._signum = signum
        if not self._held:
            self._raise()

    def hold(self):
        self._held = True

    def release(self):
        self._held = False
        if self._signum is not None:
            self._raise()

    def _raise(self):
        signum, self._signum = self._signum, None
        raise SystemExit(128 + signum)


_stop_request = _StopRequest()


@contextmanager
def stop_on_signals():
    previous = {}

    def stop(signum, frame):
        del frame
        for stop_signal in _STOP_SIGNALS:
            signal.signal(stop_signal, signal.SIG_IGN)
        _stop_request.receive(signum)

    for signum in _STOP_SIGNALS:
        if signal.getsignal(signum) == signal.SIG_IGN:
            continue
        previous[signum] = signal.signal(signum, stop)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _start_in_own_group(command, cwd, log_file):
    _stop_request.hold()
    try:
        return subprocess.Popen(
            ["bash", "-c", command],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=delegated_environ(),
        )
    except BaseException:
        _stop_request.release()
        raise


def _run_command(command, cwd, timeout, log_path):
    started = time.monotonic()
    timed_out = False
    with open(log_path, "wb") as log_file:
        process = _start_in_own_group(command, cwd, log_file)
        try:
            _stop_request.release()
            try:
                exit_code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                exit_code = 124
            stop_group(process, process.pid)
        except BaseException:
            stop_group(process, process.pid)
            raise
    return {
        "command": command,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "seconds": time.monotonic() - started,
        "timeout": timeout,
        "log": os.path.basename(log_path),
    }


def tail_of(log_path, count=100):
    with open(log_path, "rb") as log_file:
        lines = log_file.read().splitlines(keepends=True)[-count:]
    return b"".join(lines).decode("utf-8", errors="replace")


def _timeout_text(timeout):
    return "{0:g}".format(timeout)


def _write_markdown(path, cwd, results, red):
    with open(path, "w", encoding="utf-8", newline="") as output:
        output.write("# Gate\n\n")
        output.write("bkf ran these commands in {0}, outside any agent.\n".format(cwd))
        if not results:
            output.write("No gate commands were given, so no checks were run. This is a gap, not a pass.\n")
            return
        output.write("\n")
        if red:
            output.write(
                "Result: RED, {0} of {1} commands failed. A reviewer cannot override a red result.\n\n".format(
                    red, len(results)
                )
            )
        else:
            output.write("Result: all green ({0} commands).\n\n".format(len(results)))
        for index, item in enumerate(results):
            if index:
                output.write("\n")
            output.write("### `{0}`\n\n".format(item["command"]))
            if item["timed_out"]:
                output.write(
                    "exit code: 124 (timed out after {0} seconds)\n\n".format(_timeout_text(item["timeout"]))
                )
            else:
                output.write("exit code: {0}\n\n".format(item["exit_code"]))
            output.write("~~~~\n")
            tail = tail_of(os.path.join(os.path.dirname(path), item["log"]))
            output.write(tail)
            if tail and not tail.endswith("\n"):
                output.write("\n")
            output.write("~~~~\n")


def run_gate(cwd, timeout, out, commands, before_command=None):
    cwd = os.path.abspath(cwd)
    timeout = float(timeout)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a finite number greater than zero")
    os.makedirs(out, exist_ok=True)
    out = os.path.abspath(out)
    results = []
    for index, command in enumerate(commands, 1):
        if before_command is not None:
            before_command(command)
        log_name = "gate-{0}.log".format(index)
        cmd_timeout = command_timeout(command, timeout)
        results.append(_run_command(command, cwd, cmd_timeout, os.path.join(out, log_name)))
    red = sum(1 for item in results if item["exit_code"] != 0)
    _write_markdown(os.path.join(out, "gate.md"), cwd, results, red)
    data = {"cwd": cwd, "timeout": timeout, "commands": results, "red": red}
    with open(os.path.join(out, "gate.json"), "w", encoding="utf-8", newline="") as output:
        json.dump(data, output, ensure_ascii=False)
        output.write("\n")
    return data
