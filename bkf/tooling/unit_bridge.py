import contextlib
import errno
import json
import math
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import threading
import time

import check_ladder
import check_plan
import check_store
import verify_guard
from bkf_common import DECLARATION_NAME
from unit_errors import RunError
from unit_gate import (
    NO_GATE, command_timeout, declared_at_base, delegated_environ, gate_waived, is_bkf_test, single_steps, stop_group,
    _timeout_text,
)
from unit_receipt import forget_receipt, receipt_gate_file, receipt_path, write_receipt


_POLL_SECONDS = 0.3
_OUTPUT_LIMIT = 200000
_UNIT_TEST_FILES = 50
_UNIT_TEST_SECONDS = 15 * 60
_RAN = re.compile(r"ALLOWED exit=\S+ (\d+)s")


def porteiro_ponte_script():
    return '''#!/usr/bin/env bash
# Asks the runner to run an allowed command outside the sandbox. Usage: .plan-porteiro/ponte <command> [args...]
d=$(cd "$(dirname "$0")" && pwd)
[ "$#" -gt 0 ] || { echo "usage: .plan-porteiro/ponte <command> [args...]" >&2; exit 2; }
id=$(date +%s)-$$-$RANDOM
mkdir -p "$d/req" "$d/res"
printf '%s\\0' "$@" >"$d/req/.$id.tmp"
mv "$d/req/.$id.tmp" "$d/req/$id"
limit=${PORTEIRO_WAIT:-15000}; SECONDS=0
while [ ! -e "$d/res/$id.done" ]; do
  sleep "${PORTEIRO_POLL:-0.5}"
  [ "$SECONDS" -le "$limit" ] || { echo "ponte: no answer from the runner" >&2; exit 124; }
done
cat "$d/res/$id.out"
code=$(cat "$d/res/$id.done")
rm -f "$d/res/$id.out" "$d/res/$id.done"
exit "$code"
'''


def _gate_hint(gate_commands, argv):
    start = argv[:2]
    near = [command for command in gate_commands if command.split()[:2] == start]
    if not near:
        return ""
    return "; gate commands run only exactly as written in the brief, and this unit's are: " + " | ".join(near)


def _bkf_forms(base):
    steps = ", ".join(single_steps(base))
    tests = check_plan.test_forms(base.tests)
    return "bkf check STEP... ({0}) or {1}".format(steps, tests) if steps else tests


def _changed_since_base(current, base, steps):
    if not steps:
        return [] if current is not None and current.tests == base.tests else ["check.tests"]
    now = {} if current is None else {step.name: step for step in current.steps}
    before = single_steps(base)
    return ["check.steps." + name for name in steps if now.get(name) != before[name]]


def _changed_for_picks(current, base):
    before = single_steps(base)
    now = {} if current is None else single_steps(current)
    changed = _changed_since_base(current, base, [])
    changed += ["check.steps." + name for name in sorted(before.keys() | now.keys()) if before.get(name) != now.get(name)]
    if current is not None and current.tools != base.tools:
        changed.append("check.tools")
    return changed


def _changed_for_checks(current, base, names):
    if current is None or not names:
        return [] if current == base else ["check"]
    changed = _changed_since_base(current, base, [])
    if current.tools != base.tools:
        changed.append("check.tools")
    now = {step.name: step for step in current.steps}
    before = {step.name: step for step in base.steps}
    for name in names:
        found = check_plan.step_and_flow(current, name) or check_plan.step_and_flow(base, name)
        if found is not None and now.get(found[0].name) != before.get(found[0].name):
            changed.append("check.steps." + found[0].name)
    return changed


def _placed_allowed(checkout, base, argv, base_tree):
    root = pathlib.Path(checkout).resolve()
    where = check_ladder.Where(os.fspath(root))
    touched = check_plan.touched_by_work(root, base_tree)
    if argv[0] != "bkf":
        owners = verify_guard.owners_by_hand(argv, verify_guard.Repository(os.fspath(root), base))
        return None, check_ladder.by_hand(base, owners, argv, where, touched, in_unit=True)
    if argv[1:2] not in (["check"], ["test"]):
        return None, "This bridge runs only the gate, bkf test and bkf check: use `{0}`.".format(check_ladder.UNIT_GATE)
    refusal = check_ladder.refusal(base, argv[1:], check_store.last_results(root), where, touched, in_unit=True)
    if refusal:
        return None, refusal

    def changed(current):
        if argv[1] == "check":
            return _changed_for_checks(current, base, [word for word in argv[2:] if not word.startswith("-")])
        return _changed_since_base(current, base, []) if argv[2:] else _changed_for_picks(current, base)

    return _unchanged(checkout, argv, changed)


def _bkf_allowed(checkout, base, argv, base_tree):
    if base.placed:
        return _placed_allowed(checkout, base, argv, base_tree)
    steps = argv[2:] if argv[:2] == ["bkf", "check"] and set(argv[2:]) <= single_steps(base).keys() else []
    picks = argv == ["bkf", "test"]
    if not (steps or picks or is_bkf_test(argv)):
        return None, "not allowed: this bridge runs only gate and " + _bkf_forms(base)
    return _unchanged(checkout, argv, lambda current: (
        _changed_for_picks(current, base) if picks else _changed_since_base(current, base, steps)))


def _unchanged(checkout, argv, changed_in):
    command = " ".join(argv[:2])
    try:
        current = check_plan.declared(pathlib.Path(checkout))
    except (OSError, check_plan.CheckError) as error:
        return None, "{0} cannot run: {1}".format(command, error)
    changed = changed_in(current)
    if changed:
        return None, "{0} cannot run: {1} in {2} differs from the unit's base; `{3}` runs the changed declaration".format(
            command, ", ".join(changed), DECLARATION_NAME, check_ladder.UNIT_GATE)
    return "argv", ""


def porteiro_allowed(checkout, gate_commands, argv, receipt_dir=None, base=None, base_tree=None):
    argv = list(argv)
    if not argv:
        return None, "empty request"
    if argv == ["gate"]:
        if receipt_dir is None:
            return None, "gate is not available: this bridge has no receipt folder"
        if not gate_commands:
            return None, "gate is not available: the brief has no gate commands"
        return "gate", ""
    if base is not None:
        return _bkf_allowed(checkout, base, argv, base_tree)
    if " ".join(argv) in gate_commands:
        return "shell", ""
    return None, "not allowed: only the gate commands of the brief" + _gate_hint(gate_commands, argv)


def _timeout_value():
    value = os.environ.get("PLAN_PORTEIRO_TIMEOUT", "900")
    try:
        timeout = float(value)
    except ValueError:
        timeout = 900.0
        value = "900"
    return timeout, value


def _tail(path, limit=_OUTPUT_LIMIT):
    with open(path, "rb") as output:
        output.seek(0, os.SEEK_END)
        size = output.tell()
        output.seek(max(0, size - limit), os.SEEK_SET)
        return output.read()


def _log(log_path, unit, status, argv):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    with open(log_path, "a", encoding="utf-8", newline="") as output:
        output.write("{0}\t{1}\t{2}\t{3}\n".format(stamp, unit, status, " ".join(argv)))


def _unit_logs(log_path):
    log_path = pathlib.Path(log_path)
    launches = log_path.parent.parent
    return sorted(launches.glob("*/" + log_path.name)) if launches.name == "launches" else [log_path]


def _tests_run(log_path):
    names, seconds = set(), 0
    for log in _unit_logs(log_path):
        if not log.is_file():
            continue
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            _, _, status, command = (line.split("\t", 3) + [""] * 4)[:4]
            ran = _RAN.fullmatch(status)
            words = command.split()
            if ran and is_bkf_test(words):
                names.update(words[2:])
                seconds += int(ran[1])
    return names, seconds


def _suite_refusal(log_path, argv):
    if not is_bkf_test(argv):
        return ""
    names, seconds = _tests_run(log_path)
    new = [name for name in argv[2:] if name not in names]
    if not new or len(names) < _UNIT_TEST_FILES or seconds < _UNIT_TEST_SECONDS:
        return ""
    return ("this unit has run {0} different test files in {1} minutes of bkf test, which is a suite in batches, and "
            "suites run once, at the merge. It can still run the files it already ran. Not run: {2}. If your change "
            "needs them, finish and say so in the handoff".format(len(names), seconds // 60, " ".join(new)))


def _request_argv(path):
    data = pathlib.Path(path).read_bytes().split(b"\0")
    if data and data[-1] == b"":
        data.pop()
    return [item.decode("utf-8", errors="surrogateescape") for item in data]


def _gate_timeout_value():
    try:
        timeout = float(os.environ.get("PLAN_GATE_TIMEOUT", "900"))
    except ValueError:
        timeout = 900.0
    return timeout if math.isfinite(timeout) and timeout > 0 else 900.0


def _write_gate_log(checkout, receipt_dir, commands):
    gate_log = pathlib.Path(checkout) / ".plan-porteiro" / "gate.log"
    receipt_file = receipt_gate_file(receipt_dir)
    gate_output_dir = receipt_file.parent
    shutil.copyfile(str(receipt_file), str(gate_log))
    with gate_log.open("ab") as output:
        for item in commands:
            output.write(("\nFull output for: {0}\n".format(item["command"])).encode("utf-8"))
            log_file = gate_output_dir / item["log"]
            with log_file.open("rb") as source:
                shutil.copyfileobj(source, output)


def _restore_gate_log(checkout, receipt_dir):
    if not receipt_path(receipt_dir).is_file():
        return
    try:
        data = json.loads((receipt_gate_file(receipt_dir).parent / "gate.json").read_text(encoding="utf-8"))
        _write_gate_log(checkout, receipt_dir, data["commands"])
    except (OSError, ValueError, KeyError, TypeError):
        pass


def _run_gate_request(checkout, receipt_dir, gate_commands, response_path, brief_path):
    try:
        if brief_path is not None and gate_waived(brief_path, checkout, receipt_dir):
            forget_receipt(receipt_dir)
            response_path.write_text("Result: {0}.\n".format(NO_GATE), encoding="utf-8")
            return 0
        data = write_receipt(receipt_dir, checkout, gate_commands, _gate_timeout_value())
    except (OSError, RunError, ValueError) as error:
        response_path.write_text("ponte: the gate could not run: {0}\n".format(error), encoding="utf-8")
        return 1
    _write_gate_log(checkout, receipt_dir, data["commands"])
    lines = ["Result: {0}".format("RED" if data["red"] else "all green")]
    remaining = 40
    for item in data["commands"]:
        if item["exit_code"] == 0:
            continue
        lines.append("Failed: {0} (exit code {1})".format(item["command"], item["exit_code"]))
        remaining -= 1
        log_file = receipt_gate_file(receipt_dir).parent / item["log"]
        output = _tail(log_file, limit=12000).decode("utf-8", errors="replace").splitlines()
        tail = output[-max(0, remaining):] if remaining else []
        lines.extend(tail)
        remaining -= len(tail)
        if remaining <= 0:
            break
    lines.append("Full gate output: .plan-porteiro/gate.log")
    response_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if data["red"] else 0


def porteiro_handle(checkout, unit, gate_commands, request_file, log_path, receipt_dir=None,
                    base=None, brief_path=None, base_tree=None):
    checkout = pathlib.Path(checkout)
    request_file = pathlib.Path(request_file)
    response_dir = checkout / ".plan-porteiro" / "res"
    identifier = request_file.name
    argv = _request_argv(request_file)
    mode, reason = porteiro_allowed(checkout, gate_commands, argv, receipt_dir, base, base_tree)
    if mode == "argv":
        reason = _suite_refusal(log_path, argv)
        mode = None if reason else mode
    output_path = response_dir / (identifier + ".run")
    response_path = response_dir / (identifier + ".out")
    done_path = response_dir / (identifier + ".done")
    exit_code = 126
    if mode is None:
        allowed = (
            "gate and the commands of the brief's gate, exactly as written"
            if base is None else "gate and " + _bkf_forms(base)
        )
        refusal = "ponte: refused ({0}).\nAllowed: {1}.\n".format(reason, allowed)
        if base is not None and base.placed:
            refusal = "ponte: refused. {0}\n".format(reason)
        response_path.write_text(refusal, encoding="utf-8")
        _log(log_path, unit, "REFUSED ({0})".format(reason), argv)
    elif mode == "gate":
        started = time.time()
        exit_code = _run_gate_request(checkout, receipt_dir, gate_commands, response_path, brief_path)
        elapsed = int(time.time() - started)
        _log(log_path, unit, "ALLOWED exit={0} {1}s".format(exit_code, elapsed), argv)
    else:
        base_timeout, _ = _timeout_value()
        command_line = " ".join(argv)
        effective_timeout = command_timeout(command_line if mode == "shell" else shlex.join(argv), base_timeout)
        started = time.time()
        command = ["bash", "-c", command_line] if mode == "shell" else argv
        with output_path.open("wb") as output:
            try:
                process = subprocess.Popen(
                    command,
                    cwd=os.fspath(checkout),
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env=delegated_environ(),
                )
            except OSError as error:
                exit_code = 127 if error.errno == errno.ENOENT else 126
                diagnostic = "{0}: {1}\n".format(command[0], error)
                output.write(diagnostic.encode("utf-8", errors="replace"))
            else:
                try:
                    exit_code = process.wait(timeout=effective_timeout)
                except subprocess.TimeoutExpired:
                    stop_group(process, process.pid)
                    exit_code = 142
                    with output_path.open("ab") as output:
                        output.write(
                            "ponte: timed out after {0}s\n".format(_timeout_text(effective_timeout)).encode("utf-8")
                        )
                else:
                    stop_group(process, process.pid)
        elapsed = int(time.time() - started)
        response_path.write_bytes(_tail(output_path))
        output_path.unlink()
        _log(log_path, unit, "ALLOWED exit={0} {1}s".format(exit_code, elapsed), argv)
    done_tmp = response_dir / (identifier + ".done.tmp")
    done_tmp.write_text(str(exit_code) + "\n", encoding="ascii")
    os.replace(str(done_tmp), str(done_path))


def _add_exclude(checkout):
    exclude_path = subprocess.check_output(
        ["git", "-C", os.fspath(checkout), "rev-parse", "--git-path", "info/exclude"],
        stderr=subprocess.DEVNULL,
    ).decode("utf-8").strip()
    exclude = pathlib.Path(exclude_path)
    if not exclude.is_absolute():
        exclude = pathlib.Path(checkout) / exclude
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if ".plan-porteiro/" not in existing.splitlines():
        with exclude.open("a", encoding="utf-8", newline="") as output:
            if existing and not existing.endswith("\n"):
                output.write("\n")
            output.write(".plan-porteiro/\n")


@contextlib.contextmanager
def porteiro(checkout, unit, base_file, gate_commands, log_path, receipt_dir=None, brief_path=None):
    checkout = pathlib.Path(checkout).resolve()
    if receipt_dir is not None:
        receipt_dir = pathlib.Path(receipt_dir).resolve()
    base = declared_at_base(checkout, base_file)
    base_tree = pathlib.Path(base_file).read_text(encoding="utf-8").strip()
    bridge_dir = checkout / ".plan-porteiro"
    shutil.rmtree(str(bridge_dir), ignore_errors=True)
    (bridge_dir / "req").mkdir(parents=True)
    (bridge_dir / "res").mkdir()
    script = bridge_dir / "ponte"
    script.write_bytes(porteiro_ponte_script().encode("utf-8"))
    script.chmod(0o755)
    _add_exclude(checkout)
    if receipt_dir is not None:
        _restore_gate_log(checkout, receipt_dir)
    pathlib.Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            requests = sorted((bridge_dir / "req").iterdir())
            for request_file in requests:
                if stop.is_set():
                    break
                if request_file.name.startswith(".") or not request_file.is_file():
                    continue
                porteiro_handle(
                    checkout, unit, gate_commands, request_file, log_path, receipt_dir, base, brief_path, base_tree
                )
                try:
                    request_file.unlink()
                except FileNotFoundError:
                    pass
            stop.wait(_POLL_SECONDS)

    thread = threading.Thread(target=serve, name="plan-porteiro-{0}".format(unit), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
        shutil.rmtree(str(bridge_dir), ignore_errors=True)
