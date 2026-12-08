from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import unit_review
from bkf_common import DECLARATION_NAME
from unit_agent import STALLED_EXIT, get_backend, stall_seconds
from unit_bridge import porteiro
from unit_cell import cell_config
from unit_cell_patch import apply_patch
from unit_cell_template import open_cell
from unit_diffbase import snapshot_tree
from unit_errors import RunError
from unit_gate import gate_commands
from unit_inject import InjectionError, inject_rules
from unit_receipt import write_receipt

WAVE_ERROR = 3
_GROUP_GRACE_SECONDS = 5.0
_GROUP_POLL_SECONDS = 0.05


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


def _next_launch_dir(unit_dir: Path) -> tuple[int, Path]:
    launches = unit_dir / "launches"
    numbers = (
        [int(path.name) for path in launches.iterdir() if path.is_dir() and path.name.isdigit()]
        if launches.is_dir()
        else []
    )
    number = max(numbers, default=0) + 1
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


def _has_bridge(checkout: str, base_file: Path) -> bool:
    base_sha = base_file.read_text(encoding="utf-8").strip()
    if not base_sha:
        return False
    result = subprocess.run(
        ["git", "-C", checkout, "show", f"{base_sha}:{DECLARATION_NAME}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode != 0:
        return False
    try:
        value = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return isinstance(value, dict) and isinstance(value.get("bridge"), dict)


def _append_section(text: str, section: str) -> str:
    if text and not text.endswith("\n"):
        text += "\n"
    return text + section


def _cell_where(has_gate: bool) -> str:
    text = (
        "\n## Where you run\n\n"
        "You run inside an isolated Linux virtual machine, with the repository at /home/agent/work. "
        "Host paths in this brief do not exist here; read them as paths inside the repository. "
        "Every command of the repository works here, databases and Docker included, and the web is open. "
        "There is no `.plan-porteiro/ponte`. "
    )
    if has_gate:
        text += (
            "Run the brief's gate commands yourself before you finish and fix what fails. "
            "After you hand back, the launcher runs the gate again in a fresh machine and writes the receipt the reviewer uses. "
        )
    return text + "Do not commit, stage, stash or reset.\n"


def _cell_guide() -> str:
    text = (Path(unit_review.guides_path()) / "agentic-work-implementation.md").read_text(encoding="utf-8")
    return text if text.endswith("\n") else text + "\n"


def _build_prompt(
    brief_path: Path,
    unit_dir: Path,
    launch_dir: Path,
    has_gate: bool,
    has_bridge: bool,
    cell_guide: str | None = None,
) -> Path:
    text = brief_path.read_text(encoding="utf-8")
    if cell_guide is None:
        guides = unit_review.guides_path()
        role = (
            "\n---\n## Role\n"
            f"Open and follow the role guide: {guides}/agentic-work-implementation.md (read-only). "
            "It says how to work inside the brief and what to verify before you hand over.\n"
        )
    else:
        role = "\n---\n## Role\n" + cell_guide
    text = _append_section(text, role)
    problems = _previous_problems(unit_dir)
    if problems is not None:
        if not problems.endswith("\n"):
            problems += "\n"
        text = _append_section(text, f"\n## Previous review problems\n\n{problems}")
    if cell_guide is not None:
        text = _append_section(text, _cell_where(has_gate))
    if cell_guide is None and has_gate:
        text = _append_section(
            text,
            "\n## Gate receipt\n\n"
            "Run the unit's whole gate with `.plan-porteiro/ponte gate` as your last step, after your final edit.\n"
            "It runs outside your sandbox and writes the proof the reviewer uses instead of running the gate again.\n"
            "Any edit after it makes that proof stale, so run it again then.\n",
        )
    if cell_guide is None and has_bridge:
        text = _append_section(
            text,
            "\n## Command bridge\n\n"
            "Some commands cannot run in your sandbox, such as those that need a local database or the network.\n"
            "Ask for them with `.plan-porteiro/ponte pnpm <script> [args...]`; it runs outside the sandbox and returns output and exit code.\n"
            "Only pnpm scripts listed in the repository's `bkf.json` are allowed, and a script you changed is refused.\n"
            "Pass arguments, not shell syntax.\n"
            "Run the checks named in the brief this way before you finish, and fix what fails.\n",
        )
    prompt_path = launch_dir / "brief.md"
    prompt_path.write_text(text, encoding="utf-8")
    try:
        inject_rules(str(prompt_path))
    except (InjectionError, OSError) as error:
        raise RunError(str(error)) from error
    return prompt_path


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
) -> tuple[int, bool]:
    events_path = launch_dir / "events.jsonl"
    stderr_path = launch_dir / "stderr.log"
    last_message_path = launch_dir / "last-message.md"

    backend = get_backend(agent)()
    prompt_text = prompt_path.read_text(encoding="utf-8")
    cmd, uses_stdin = backend.launch_command(
        checkout,
        model,
        effort,
        unit_review.codex_tier(),
        last_message_path,
        prompt_text,
    )

    stdin_ctx = prompt_path.open("rb") if uses_stdin else contextlib.nullcontext(subprocess.DEVNULL)
    with (
        stdin_ctx as stdin_file,
        events_path.open("wb") as stdout_file,
        stderr_path.open("wb") as stderr_file,
    ):
        process = subprocess.Popen(
            cmd,
            cwd=checkout,
            env=env,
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
    backend.finish(events_path, last_message_path)
    return code, stalled


def run_launch(
    agent: str,
    brief: str | Path,
    unit_dir: Path,
    checkout: str,
    notes,
    model: str | None = None,
    effort: str | None = None,
) -> int:
    code, launch_dir = _launch(agent, brief, unit_dir, checkout, notes, model, effort)
    print(f"launch: {launch_dir}")
    print(f"exit: {code}")
    return code


def run_wave(agent: str, units: list[tuple[str | Path, Path, str, object]], model: str | None = None,
             effort: str | None = None) -> int:
    with ThreadPoolExecutor(max_workers=len(units)) as pool:
        futures = [
            pool.submit(_launch, agent, brief, unit_dir, checkout, notes, model, effort)
            for brief, unit_dir, checkout, notes in units
        ]
    failed = False
    errored = False
    for (_, unit_dir, _, _), future in zip(units, futures):
        try:
            code, launch_dir = future.result()
        except (OSError, RunError) as error:
            errored = True
            print(f"{unit_dir.name}: error: {error}")
            continue
        failed = failed or code != 0
        print(f"{unit_dir.name}: exit {code}, launch {launch_dir}")
    return WAVE_ERROR if errored else int(failed)


def _apply_cell_patch(checkout: str, patch: bytes, launch_dir: Path) -> str | None:
    try:
        apply_patch(checkout, patch)
    except RunError as error:
        message = str(error)
        (launch_dir / "refused.txt").write_text(message + "\n", encoding="utf-8")
        return message
    return None


def _run_cell(
    agent: str,
    backend,
    brief_path: Path,
    unit_dir: Path,
    checkout: str,
    base: str,
    notes,
    model: str,
    effort: str,
) -> tuple[int, Path]:
    if shutil.which("sbx") is None:
        raise RunError("sbx not found")
    commands = gate_commands([str(brief_path)])
    number, launch_dir = _next_launch_dir(unit_dir)
    prompt_path = _build_prompt(
        brief_path,
        unit_dir,
        launch_dir,
        has_gate=bool(commands),
        has_bridge=False,
        cell_guide=_cell_guide(),
    )
    events_path = launch_dir / "events.jsonl"
    stderr_path = launch_dir / "stderr.log"
    last_message_path = launch_dir / "last-message.md"
    command = shlex.join(backend.cell_command(model, effort, unit_review.codex_tier()))

    with open_cell(
        checkout, snapshot_tree(checkout), base, str(launch_dir / "cell"), kit=backend.kit, prefix="bkf-unit"
    ) as (cell, _):
        process = cell.run(
            command,
            str(events_path),
            str(stderr_path),
            env={"BKF_DELEGATED": "1"},
            stdin_path=str(prompt_path),
        )
        try:
            code, stalled = wait_for_agent(process, [events_path, stderr_path])
        except BaseException:
            _end_group(process)
            raise
        if backend.cell_last_message is not None:
            cell.copy_out(backend.cell_last_message, str(last_message_path))
        else:
            backend.finish(events_path, last_message_path)
        patch = cell.diff()
        (launch_dir / "cell.patch").write_bytes(patch)
        refused = _apply_cell_patch(checkout, patch, launch_dir)

    (launch_dir / "exit").write_text(f"{code}\n", encoding="utf-8")
    _write_diffstat(checkout, unit_dir / "base", launch_dir / "diffstat.txt")
    receipt = None
    if commands and code == 0 and refused is None:
        receipt = write_receipt(unit_dir, checkout, commands, unit_review.gate_timeout())
    note = f"launch {number}: {agent} {model} {effort} exit={code}"
    if stalled:
        note += " stalled"
    note += " cell"
    if receipt is not None:
        note += " receipt=pass" if receipt["red"] == 0 else " receipt=fail"
    if refused is not None:
        note += " patch refused"
    notes.note(note)
    if refused is not None:
        raise RunError(f"cell patch refused, nothing applied ({launch_dir / 'refused.txt'}):\n{refused}")
    return code, launch_dir


def _launch(
    agent: str,
    brief: str | Path,
    unit_dir: Path,
    checkout: str,
    notes,
    model: str | None,
    effort: str | None,
) -> tuple[int, Path]:
    brief_path = Path(brief)
    if not brief_path.is_file():
        raise RunError(f"missing brief: {brief}")
    backend_class = get_backend(agent)
    if backend_class is None:
        raise RunError(f"backend not implemented: {agent}")
    backend = backend_class()

    base = (unit_dir / "base").read_text(encoding="utf-8").strip()
    config = cell_config(checkout, base) if base else None
    if config is not None and backend.kit is not None and backend.kit in config["agents"]:
        return _run_cell(
            agent,
            backend,
            brief_path,
            unit_dir,
            checkout,
            base,
            notes,
            model or backend.default_model,
            effort or backend.default_effort,
        )
    if not backend.host_launch:
        if config is None:
            raise RunError(f"{agent} runs only in a cell, and {checkout} declares no cell in bkf.json")
        raise RunError(f"{agent} runs only in a cell, and cell.agents {config['agents']} does not list it")
    if shutil.which(backend.executable) is None:
        raise RunError(f"{backend.executable} not found")

    model = model or backend.default_model
    effort = effort or backend.default_effort

    commands = gate_commands([str(brief_path)])
    has_bridge = _has_bridge(checkout, unit_dir / "base")
    number, launch_dir = _next_launch_dir(unit_dir)
    prompt_path = _build_prompt(
        brief_path,
        unit_dir,
        launch_dir,
        has_gate=bool(commands),
        has_bridge=has_bridge,
    )

    env = os.environ.copy()
    env["BKF_DELEGATED"] = "1"
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)

    bridge_ctx = (
        porteiro(
            checkout,
            unit_dir.name,
            str(unit_dir / "base"),
            commands,
            str(launch_dir / "porteiro.log"),
            receipt_dir=(str(unit_dir) if commands else None),
        )
        if (commands or has_bridge)
        else contextlib.nullcontext()
    )

    busy = _bridge_busy(checkout) if (commands or has_bridge) else None
    with bridge_ctx:
        code, stalled = _run_agent(agent, model, effort, checkout, prompt_path, launch_dir, env, busy)

    (launch_dir / "exit").write_text(f"{code}\n", encoding="utf-8")
    _write_diffstat(checkout, unit_dir / "base", launch_dir / "diffstat.txt")
    note = f"launch {number}: {agent} {model} {effort} exit={code}"
    notes.note(note + (" stalled" if stalled else ""))
    return code, launch_dir
