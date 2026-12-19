import json
import math
import os
import re
import shlex
import signal
import subprocess
import time
from pathlib import Path

import check_plan
from unit_errors import RunError


_TERM_GRACE_SECONDS = 2.0
_POLL_SECONDS = 0.05

_BKF_CHECK_CEILING = 4 * 3600.0
_SHELL_METACHAR_RE = re.compile(r'[|&;()<>`${}!\\\'"\n\r]')


def gate_commands(brief_paths):
    commands = []
    seen = set()
    for brief_path in brief_paths:
        active = False
        with open(brief_path, "r", encoding="utf-8", newline="") as source:
            for line in source:
                line = line.rstrip("\r\n")
                if re.fullmatch(r"```gate[ \t]*", line):
                    active = True
                    continue
                if active and re.fullmatch(r"```[ \t]*", line):
                    active = False
                    continue
                if active:
                    command = line.strip()
                    if command and not command.startswith("#") and command not in seen:
                        seen.add(command)
                        commands.append(command)
    return commands


DECLARED_CHECK_GATE = "bkf check --fast"


def is_bkf_check_command(command):
    if _SHELL_METACHAR_RE.search(command):
        return False
    parts = command.split()
    return len(parts) >= 2 and parts[0] == "bkf" and parts[1] == "check"


def command_timeout(command, base_timeout):
    if is_bkf_check_command(command):
        return max(base_timeout, _BKF_CHECK_CEILING)
    return base_timeout


def declared_at_base(checkout, base_file):
    try:
        return check_plan.declared_at(Path(checkout), Path(base_file).read_text(encoding="utf-8").strip())
    except check_plan.CheckError as error:
        raise RunError("cannot read the check declaration at the unit's base: {0}".format(error)) from None


def is_bkf_test(words):
    return words[:2] == ["bkf", "test"] and len(words) > 2 and not any(word.startswith("-") for word in words[2:])


def _menu_command(line, steps):
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        return None
    if any(not word.strip(lexer.punctuation_chars) for word in words):
        return None
    named = words[2:]
    check = words[:2] == ["bkf", "check"] and (named == ["--fast"] or bool(named) and set(named) <= steps)
    test = is_bkf_test(words) and not any(os.path.isabs(path) for path in named)
    return shlex.join(words) if check or test else None


def _menu_commands(lines, declaration, brief_path):
    slow = [step.name for step in declaration.steps if step.slow]
    ci = [step.name for step in declaration.steps if step.ci]
    commands = []
    for line in lines:
        command = _menu_command(line, {*slow, *ci})
        if command is None:
            raise RunError(
                "gate line refused: {0}\n"
                "The repository declares check version 2, so a unit's gate takes only {1}, bkf check STEP... naming "
                "slow or ci steps (slow: {2}; ci: {3}) and bkf test FILE... (paths from the repository root; quote a "
                "path with spaces or parentheses). Fix the gate block of {4}.".format(
                    line, DECLARED_CHECK_GATE, ", ".join(slow) or "none", ", ".join(ci) or "none", brief_path)
            )
        if command not in commands:
            commands.append(command)
    return commands


def unit_gate_commands(brief_path, checkout, unit_dir):
    commands = gate_commands([str(brief_path)])
    declaration = declared_at_base(checkout, unit_dir / "base")
    if declaration is None:
        return commands
    if declaration.version == 2:
        commands = _menu_commands(commands, declaration, brief_path)
    if DECLARED_CHECK_GATE not in commands:
        commands.insert(0, DECLARED_CHECK_GATE)
    return commands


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


def _run_command(command, cwd, timeout, log_path):
    started = time.monotonic()
    timed_out = False
    with open(log_path, "wb") as log_file:
        process = subprocess.Popen(
            ["bash", "-c", command],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=delegated_environ(),
        )
        try:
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


def _write_markdown(path, cwd, results, red, problem):
    with open(path, "w", encoding="utf-8", newline="") as output:
        output.write("# Gate\n\n")
        output.write("bkf ran these commands in {0}, outside any agent.\n".format(cwd))
        if not results:
            output.write("No gate commands were given, so no checks were run. This is a gap, not a pass.\n")
            return
        output.write("\n")
        if problem:
            output.write("Result: RED. {0}\n\n".format(problem))
        elif red:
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


def run_gate(cwd, timeout, out, commands, before_command=None, after_commands=None):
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
    problem = after_commands() if after_commands is not None else None
    if problem:
        red = max(red, 1)
    _write_markdown(os.path.join(out, "gate.md"), cwd, results, red, problem)
    data = {"cwd": cwd, "timeout": timeout, "commands": results, "red": red}
    if problem:
        data["problem"] = problem
    with open(os.path.join(out, "gate.json"), "w", encoding="utf-8", newline="") as output:
        json.dump(data, output, ensure_ascii=False)
        output.write("\n")
    return data
