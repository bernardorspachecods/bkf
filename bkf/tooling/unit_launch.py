from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import check_plan
import unit_cache
import unit_review
import unit_role
import unit_session
import unit_wave
from unit_agent import STALLED_EXIT, AgentRequest, Refusal, get_backend, stall_seconds
from unit_bridge import porteiro
from unit_diffbase import snapshot_tree
from unit_errors import RunError
from unit_gate import (
    UNIT_SANDBOX_VARIABLE, declared_at_base, delegated_environ, gate_waived, single_steps, unit_gate_commands,
)
from unit_inject import InjectionError, guide_text
from unit_receipt import gate_state

AUTO_ROUNDS_DEFAULT = 3
_GATE_DETAILS = {
    "red": "Its output is in `.plan-porteiro/gate.log`.",
    "stale": "You edited files after the last gate run.",
    "not run": "You did not run `.plan-porteiro/ponte gate`.",
}
_GROUP_GRACE_SECONDS = 5.0
_GROUP_POLL_SECONDS = 0.05
_SHOWN_CHARACTERS = 1200


def auto_rounds(environ=None) -> int:
    environment = os.environ if environ is None else environ
    try:
        value = int(environment.get("BKF_UNIT_AUTO_ROUNDS", AUTO_ROUNDS_DEFAULT))
    except ValueError:
        return AUTO_ROUNDS_DEFAULT
    return value if value >= 0 else AUTO_ROUNDS_DEFAULT


def _blocked(last_message_path: Path) -> bool:
    try:
        text = last_message_path.read_text(encoding="utf-8")
    except OSError:
        return False
    return any(line.strip().startswith("BLOCKED:") for line in text.splitlines())


def _watched_size(paths: list[Path]) -> int:
    total = 0
    for path in paths:
        try:
            total += os.path.getsize(path)
        except OSError:
            pass
    return total


def _group_alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal_group(group: int, number: int) -> None:
    try:
        os.killpg(group, number)
    except ProcessLookupError:
        pass


def _end_group(process: subprocess.Popen) -> None:
    group = process.pid
    _signal_group(group, signal.SIGTERM)
    deadline = time.monotonic() + _GROUP_GRACE_SECONDS
    while time.monotonic() < deadline:
        process.poll()
        if not _group_alive(group):
            break
        time.sleep(_GROUP_POLL_SECONDS)
    if _group_alive(group):
        _signal_group(group, signal.SIGKILL)
    process.wait()


def wait_for_agent(process: subprocess.Popen, watched: list[Path],
                   busy: Callable[[], bool] | None = None) -> tuple[int, bool]:
    stall = stall_seconds()
    if stall <= 0:
        return process.wait(), False
    poll = min(5.0, stall / 2)
    seen = _watched_size(watched)
    moved = time.monotonic()
    while True:
        try:
            return process.wait(timeout=poll), False
        except subprocess.TimeoutExpired:
            pass
        now = _watched_size(watched)
        if now != seen or (busy is not None and busy()):
            seen, moved = now, time.monotonic()
        elif time.monotonic() - moved >= stall:
            _end_group(process)
            return STALLED_EXIT, True


def _bridge_busy(checkout: str) -> Callable[[], bool]:
    requests = Path(checkout) / ".plan-porteiro" / "req"

    def busy() -> bool:
        try:
            return any(not path.name.startswith(".") for path in requests.iterdir())
        except OSError:
            return False

    return busy


def _launch_numbers(unit_dir: Path) -> list[int]:
    launches = unit_dir / "launches"
    if not launches.is_dir():
        return []
    return [int(path.name) for path in launches.iterdir() if path.is_dir() and path.name.isdigit()]


def latest_launch_dir(unit_dir: Path) -> Path | None:
    numbers = _launch_numbers(unit_dir)
    return unit_dir / "launches" / str(max(numbers)) if numbers else None


def _next_launch_dir(unit_dir: Path) -> tuple[int, Path]:
    launches = unit_dir / "launches"
    number = max(_launch_numbers(unit_dir), default=0) + 1
    path = launches / str(number)
    path.mkdir(parents=True)
    return number, path


def _previous_problems(unit_dir: Path) -> str | None:
    rounds = unit_dir / "rounds"
    if not rounds.is_dir():
        return None
    numbers = [int(path.name) for path in rounds.iterdir() if path.is_dir() and path.name.isdigit()]
    if not numbers:
        return None
    latest = rounds / str(max(numbers))
    verdict_file = latest / "verdict"
    problems_file = latest / "problems.md"
    if not verdict_file.is_file() or verdict_file.read_text(encoding="utf-8").strip() != "back":
        return None
    if not problems_file.is_file():
        return None
    text = problems_file.read_text(encoding="utf-8")
    return text if text.strip() else None


def _earlier_launches(unit_dir: Path, number: int) -> list[Path]:
    earlier = sorted((other for other in _launch_numbers(unit_dir) if other < number), reverse=True)
    return [unit_dir / "launches" / str(other) for other in earlier]


def _resume_id(unit_dir: Path, number: int, agent: str, checkout: str,
               model: str) -> tuple[str | None, str | None]:
    if _previous_problems(unit_dir) is None:
        return None, None
    for launch in _earlier_launches(unit_dir, number):
        session = launch / "session.json"
        if not session.is_file():
            continue
        identifier = unit_session.load(session, agent, checkout)
        if identifier is None:
            return None, None
        state = get_backend(agent)().cache_state(launch / "events.jsonl")
        if state is None:
            return identifier, None
        idle = None if state.last_event is None else time.time() - state.last_event
        reason = unit_cache.fresh_reason(
            idle, state.lifetime, state.context, unit_session.asked_model(session), model)
        return (None if reason else identifier), reason
    return None, None


def _last_message(unit_dir: Path, number: int) -> Path | None:
    paths = (launch / "last-message.md" for launch in _earlier_launches(unit_dir, number))
    return next((path.resolve() for path in paths if path.is_file()), None)


def _bridge_of(checkout: str, base_file: Path) -> str | None:
    declaration = declared_at_base(checkout, base_file)
    return None if declaration is None else _bridge_section(declaration)


def _append_section(text: str, section: str) -> str:
    if text and not text.endswith("\n"):
        text += "\n"
    return text + section


def _problems_section(unit_dir: Path) -> str | None:
    problems = _previous_problems(unit_dir)
    if problems is None:
        return None
    if not problems.endswith("\n"):
        problems += "\n"
    return f"\n## Previous review problems\n\n{problems}"


def _gate_section() -> str:
    return (
        "\n## Gate receipt\n\n"
        "`.plan-porteiro/ponte gate` runs the unit's whole gate outside your sandbox and writes the receipt "
        "the reviewer uses instead of running the gate again.\n"
        "The gate decides when you are done. A red gate is the next piece of work, not the end of your turn: "
        "read its output, fix what it reports, and run the gate again.\n"
        "Run it after your final edit: an edit after it makes the receipt stale, so run it again then.\n"
        "End your turn only with a green gate on your final edit, or with a `BLOCKED:` line when the brief no longer holds.\n"
        "If you changed no file and the brief has no gate line of its own, there is no gate to run.\n"
        "The full gate output is in `.plan-porteiro/gate.log`; there is no need to redirect it.\n"
    )


def _bridge_menu(declaration: check_plan.Declaration) -> str:
    if declaration.placed:
        return (
            "`.plan-porteiro/ponte bkf check STEP...` or `STEP:FLOW...` repeats what was red the last time it ran here, "
            "and only that. The same holds for a `KIND:CASE` of a suite above the piece rung, and for a test file of one "
            "that your work did not add or change.\n"
            "A run the user has to ask for is not yours to start: if the brief cannot hold without it, end with a "
            "`BLOCKED:` line.\n"
        )
    cases = "".join(
        f"`.plan-porteiro/ponte {form}` runs named cases of a suite, in place of files; {check_plan.CASE_FORM}.\n"
        for form in check_plan.case_forms(declaration.tests)
    )
    names = ", ".join(single_steps(declaration))
    steps = (
        "`.plan-porteiro/ponte bkf check STEP...` runs single steps of the check while you work, and the gate does not "
        f"repeat what passed: {names}.\n"
    ) if names else ""
    return cases + steps


def _bridge_section(declaration: check_plan.Declaration) -> str:
    return (
        "\n## Command bridge\n\n"
        "The bridge runs outside your sandbox, where local databases and the network are, and returns output and "
        "exit code. It runs only these requests:\n\n"
        "`.plan-porteiro/ponte gate` runs the whole gate.\n"
        "`.plan-porteiro/ponte bkf test` runs the tests nearest to what you changed; "
        "`.plan-porteiro/ponte bkf test FILE...` the ones you name. "
        "Give paths from the repository root, and quote one with spaces or parentheses.\n"
        f"{_bridge_menu(declaration)}\n"
        "A test runner or a step's own command run by hand is refused, and nothing else in that call runs, edits "
        "included. `bkf.json` holds the command of each step.\n"
        "The bridge refuses `bkf test` once you change `check.tests` in `bkf.json`, and a step once you change that step: "
        "the gate runs the changed declaration.\n"
    )


def _append_review_sections(text: str, unit_dir: Path, has_gate: bool, bridge: str | None) -> str:
    problems = _problems_section(unit_dir)
    if problems is not None:
        text = _append_section(text, problems)
    if has_gate:
        text = _append_section(text, _gate_section())
    if bridge is not None:
        text = _append_section(text, bridge)
    return text


def _build_prompt(
    brief_path: Path,
    unit_dir: Path,
    launch_dir: Path,
    has_gate: bool,
    bridge: str | None,
    extra: str | None = None,
) -> Path:
    text = brief_path.read_text(encoding="utf-8")
    name = unit_role.guide_of(brief_path, unit_dir.name)
    guide = Path(unit_review.guides_path()) / name
    try:
        role = guide_text(str(guide))
    except InjectionError as error:
        raise RunError(str(error)) from error
    if unit_role.is_plan_review(brief_path):
        text = f"# Review of the plan in `{brief_path.resolve().parent}`\n\n{text}"
    text = _append_section(text, "\n---\n## Role\n" + role.rstrip("\n") + "\n")
    text = _append_review_sections(
        text, unit_dir, has_gate and name == unit_role.IMPLEMENTATION_GUIDE, bridge)
    if extra is not None:
        text = _append_section(text, extra)
    prompt_path = launch_dir / "brief.md"
    prompt_path.write_text(text, encoding="utf-8")
    return prompt_path


def _build_continuation(unit_dir: Path, launch_dir: Path, has_gate: bool, bridge: str | None) -> Path:
    text = (
        "The work was sent back with the notes below. The brief and the role guide still apply."
    )
    text = _append_review_sections(text, unit_dir, has_gate, bridge)
    path = launch_dir / "continuation.md"
    path.write_text(text, encoding="utf-8")
    return path


def _auto_continuation(launch_dir: Path, state: str) -> Path:
    text = (
        f"Your turn ended, but the unit is not done: its gate receipt is {state}. {_GATE_DETAILS[state]} "
        "The brief and the role guide still apply. Fix what the gate reports, run `.plan-porteiro/ponte gate` "
        "again after your final edit, and end your turn only with a green gate, or with a `BLOCKED:` line "
        "when the brief no longer holds.\n"
    )
    path = launch_dir / "continuation.md"
    path.write_text(text, encoding="utf-8")
    return path


def _earlier_attempts(state: str | None, base_file: Path, last_message: Path | None) -> str:
    base = base_file.read_text(encoding="utf-8").strip()
    if state is None:
        ending = "had their work sent back by the review"
        wrong = "the previous review problems"
    else:
        ending = f"ended with the gate {state}"
        wrong = "what the gate reports in `.plan-porteiro/gate.log`"
    said = f" The last agent's final message is in `{last_message}`." if last_message else ""
    return (
        "\n## Earlier attempts\n\n"
        f"Earlier sessions of this unit {ending} and left their edits in this checkout: "
        f"`git status` and `git diff {base}` show them.{said} Keep what is right, fix {wrong}, "
        "and finish the unit.\n"
    )


def compaction_notice(compactions: list[int | None]) -> str | None:
    if not compactions:
        return None
    sizes = [size for size in compactions if size is not None]
    largest = f" (largest context before compaction: {max(sizes)} tokens)" if sizes else ""
    return (f"compacted {len(compactions)} time(s){largest}: the unit was too large; "
            "split the units not yet started")


def _shown(text: str) -> str:
    cut = len(text) - _SHOWN_CHARACTERS
    if cut > 0:
        tail = _SHOWN_CHARACTERS // 3
        text = f"{text[:_SHOWN_CHARACTERS - tail]}\n[... {cut} characters cut ...]\n{text[-tail:]}"
    return indented(text)


def indented(text: str) -> str:
    return "".join(f"    {line}\n" for line in text.splitlines())


def denials_report(refusals: list[Refusal]) -> str:
    parts = ["# Refused calls\n"]
    for number, refusal in enumerate(refusals, 1):
        call, after = refusal.call, refusal.next_call
        parts.append(f"\n## {number}. {call.tool if call else 'call not recorded'}\n")
        if call:
            parts.append(f"\nRefused input:\n\n{_shown(call.input)}")
        parts.append(f"\nRefusal:\n\n{_shown(refusal.reason)}")
        if after:
            parts.append(f"\nNext call ({after.tool}):\n\n{_shown(after.input)}")
        elif call:
            parts.append("\nNext call: none.\n")
        else:
            parts.append("\nRefused input and next call: not in this backend's events.\n")
    return "".join(parts)


def _report_denials(refusals: list[Refusal], launch_dir: Path) -> str | None:
    if not refusals:
        return None
    (launch_dir / "denials.md").write_text(denials_report(refusals), encoding="utf-8")
    return (
        f"refused {len(refusals)} time(s): read launches/{launch_dir.name}/denials.md before the verdict"
    )


def _write_diffstat(checkout: str, base_file: Path, diffstat_path: Path) -> None:
    try:
        base_sha = base_file.read_text(encoding="utf-8").strip()
        current_tree = snapshot_tree(checkout)
        result = subprocess.run(
            ["git", "-C", checkout, "diff", "--stat", base_sha, current_tree],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            diffstat_path.write_text(result.stdout, encoding="utf-8")
    except (RunError, OSError, subprocess.SubprocessError):
        pass


def _run_agent(
    agent: str,
    model: str,
    effort: str,
    checkout: str,
    prompt_path: Path,
    launch_dir: Path,
    env: dict[str, str],
    busy: Callable[[], bool] | None = None,
    resume_id: str | None = None,
) -> tuple[int, bool]:
    events_path = launch_dir / "events.jsonl"
    stderr_path = launch_dir / "stderr.log"
    last_message_path = launch_dir / "last-message.md"

    backend = get_backend(agent)()
    private_tmp = tempfile.mkdtemp(prefix="bkf-unit-tmp-")
    agent_env = dict(env)
    if agent == "claude":
        agent_env["CLAUDE_CODE_TMPDIR"] = private_tmp
    else:
        agent_env["TMPDIR"] = private_tmp
    prompt_text = prompt_path.read_text(encoding="utf-8")
    cmd, uses_stdin = backend.command(AgentRequest(
        directory=checkout,
        model=model,
        effort=effort,
        sandbox="workspace-write",
        tier=unit_review.codex_tier(),
        last_message=str(last_message_path),
        prompt_text=prompt_text,
        resume_id=resume_id,
    ))

    stdin_ctx = prompt_path.open("rb") if uses_stdin else contextlib.nullcontext(subprocess.DEVNULL)
    with (
        stdin_ctx as stdin_file,
        events_path.open("wb") as stdout_file,
        stderr_path.open("wb") as stderr_file,
    ):
        process = subprocess.Popen(
            cmd,
            cwd=checkout,
            env=agent_env,
            stdin=stdin_file,
            stdout=stdout_file,
            stderr=stderr_file,
            start_new_session=True,
        )
        try:
            code, stalled = wait_for_agent(process, [events_path, stderr_path], busy)
        except BaseException:
            _end_group(process)
            raise
        finally:
            shutil.rmtree(private_tmp, ignore_errors=True)
    backend.finish(events_path, last_message_path)
    return code, stalled


def run_launch(
    agent: str,
    brief: str | Path,
    unit_dir: Path,
    checkout: str,
    notes,
    model: str,
    effort: str,
    fresh: bool = False,
) -> int:
    code, launch_dir, notice, lines = _launch(agent, brief, unit_dir, checkout, notes, model, effort, fresh)
    print(f"launch: {launch_dir}")
    print(f"exit: {code}")
    if notice:
        print(notice)
    for line in lines:
        print(line)
    return code


def run_wave(agent: str, units: list[tuple[str | Path, Path, str, object]], choices: list[tuple[str, str]],
             fresh: bool = False) -> tuple[int, set[Path]]:
    with ThreadPoolExecutor(max_workers=len(units)) as pool:
        futures = [
            pool.submit(_launch, agent, brief, unit_dir, checkout, notes, unit_model, unit_effort, fresh)
            for (brief, unit_dir, checkout, notes), (unit_model, unit_effort) in zip(units, choices)
        ]
    failed = False
    errored = set()
    for (_, unit_dir, _, _), future in zip(units, futures):
        try:
            code, launch_dir, notice, lines = future.result()
        except (OSError, RunError) as error:
            errored.add(unit_dir)
            print(f"{unit_dir.name}: error: {error}")
            continue
        failed = failed or code != 0
        print(f"{unit_dir.name}: exit {code}, launch {launch_dir}" + (f", {notice}" if notice else ""))
        for line in lines:
            print(f"{unit_dir.name}: {line}")
    return int(failed), errored


def require_backend(agent: str):
    backend_class = get_backend(agent)
    if backend_class is None or not backend_class.host_launch:
        raise RunError(f"backend not implemented: {agent}")
    if shutil.which(backend_class().executable) is None:
        raise RunError(f"{backend_class().executable} not found")
    return backend_class


def _launch(
    agent: str,
    brief: str | Path,
    unit_dir: Path,
    checkout: str,
    notes,
    model: str,
    effort: str,
    fresh: bool = False,
) -> tuple[int, Path, str | None, list[str]]:
    brief_path = Path(brief)
    if not brief_path.is_file():
        raise RunError(f"missing brief: {brief}")
    backend_class = require_backend(agent)
    backend = backend_class()

    commands = unit_gate_commands(brief_path, checkout, unit_dir)
    bridge = _bridge_of(checkout, unit_dir / "base")

    env = delegated_environ()
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)
    env[UNIT_SANDBOX_VARIABLE] = "1"
    env = backend.environment(env)

    def once(auto: tuple[str, str | None] | None) -> tuple[int, Path, list[str], str | None]:
        return _launch_once(
            agent, backend_class, brief_path, unit_dir, checkout, notes, model, effort,
            commands, bridge, env, fresh, auto,
        )

    with unit_wave.launch_lock(unit_dir, checkout):
        code, launch_dir, notices, restarted = once(None)
        rounds = auto_rounds() if commands else 0
        used = 0
        while used < rounds and code == 0 and not _blocked(launch_dir / "last-message.md"):
            if gate_waived(brief_path, checkout, unit_dir):
                break
            state = gate_state(unit_dir, checkout, commands)
            if state == "green":
                break
            used += 1
            resume = None if used == rounds else unit_session.load(launch_dir / "session.json", agent, checkout)
            code, launch_dir, found, _ = once((state, resume))
            notices.extend(notice for notice in found if notice not in notices)
        if used and used == rounds and not gate_waived(brief_path, checkout, unit_dir):
            state = gate_state(unit_dir, checkout, commands)
            if state != "green":
                notes.note(f"launch {launch_dir.name}: gate still {state} after {used} automatic round(s)")
    lines = [restarted, unit_cache.agent_line(backend.cache_state(launch_dir / "events.jsonl"))]
    return code, launch_dir, "; ".join(notices) or None, [line for line in lines if line]


def _launch_once(
    agent: str,
    backend_class,
    brief_path: Path,
    unit_dir: Path,
    checkout: str,
    notes,
    model: str,
    effort: str,
    commands: list,
    bridge: str | None,
    env: dict[str, str],
    fresh: bool,
    auto: tuple[str, str | None] | None,
) -> tuple[int, Path, list[str], str | None]:
    backend = backend_class()
    number, launch_dir = _next_launch_dir(unit_dir)
    restarted = None
    if auto is None:
        label = ""
        extra = (
            None if _previous_problems(unit_dir) is None
            else _earlier_attempts(None, unit_dir / "base", _last_message(unit_dir, number))
        )
        prompt_path = _build_prompt(
            brief_path, unit_dir, launch_dir, has_gate=bool(commands), bridge=bridge, extra=extra)
        identifier, restarted = (
            (None, None) if fresh else _resume_id(unit_dir, number, agent, checkout, model)
        )
        continuation_path = (
            _build_continuation(unit_dir, launch_dir, has_gate=bool(commands), bridge=bridge)
            if identifier
            else None
        )
    else:
        state, identifier = auto
        label = f" auto ({state})" if identifier else f" auto fresh ({state})"
        prompt_path = _build_prompt(
            brief_path, unit_dir, launch_dir, has_gate=bool(commands), bridge=bridge,
            extra=_earlier_attempts(state, unit_dir / "base", _last_message(unit_dir, number)),
        )
        continuation_path = _auto_continuation(launch_dir, state) if identifier else None

    bridge_ctx = (
        porteiro(
            checkout,
            unit_dir.name,
            str(unit_dir / "base"),
            commands,
            str(launch_dir / "porteiro.log"),
            receipt_dir=(str(unit_dir) if commands else None),
            brief_path=brief_path.resolve(),
        )
        if (commands or bridge)
        else contextlib.nullcontext()
    )

    busy = _bridge_busy(checkout) if (commands or bridge) else None
    events_path = launch_dir / "events.jsonl"
    outcome = {"stalled": False}

    def run(resume_id: str | None) -> int:
        code, outcome["stalled"] = _run_agent(
            agent, model, effort, checkout,
            continuation_path if resume_id else prompt_path,
            launch_dir, env, busy, resume_id,
        )
        return code

    with bridge_ctx:
        code, resumed = unit_session.resume_or_start(
            run, identifier, backend_class, events_path, notes.note, f"launch {number}",
        )

    unit_session.save(
        launch_dir / "session.json", agent, checkout,
        backend.session_id(events_path) or (identifier if resumed else None),
        model,
    )
    (launch_dir / "exit").write_text(f"{code}\n", encoding="utf-8")
    _write_diffstat(checkout, unit_dir / "base", launch_dir / "diffstat.txt")
    note = f"launch {number}: {agent} {model} {effort} exit={code}{label}"
    if resumed:
        note += f" resumed {identifier}"
    notes.note(note + (" stalled" if outcome["stalled"] else ""))
    if restarted:
        notes.note(f"launch {number}: {restarted}")
    found = (
        compaction_notice(backend.compactions(events_path)),
        _report_denials(backend.denials(events_path, launch_dir / "stderr.log"), launch_dir),
    )
    notices = [notice for notice in found if notice]
    for notice in notices:
        notes.note(f"launch {number}: {notice}")
    return code, launch_dir, notices, restarted
