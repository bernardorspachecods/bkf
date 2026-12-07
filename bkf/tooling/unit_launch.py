from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for _folder in (
    _ROOT / "agent-skills" / "harness",
    _ROOT / "agent-skills" / "skills" / "agentic-work" / "scripts",
):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))

import unit_review  # noqa: E402
from harness.engine.bridge import porteiro  # noqa: E402
from harness.engine.declaration import declaration_name  # noqa: E402
from harness.engine.diffbase import snapshot_tree  # noqa: E402
from harness.engine.run import RunError  # noqa: E402
from harness.gate import gate_commands  # noqa: E402
from harness.inject import InjectionError, inject_rules  # noqa: E402

DEFAULTS = {
    "agy": ("gemini-4-hydrogen-medium", "medium"),
    "codex": ("gpt-6-luna", "high"),
}
WAVE_ERROR = 3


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

    def exists(name: str) -> bool:
        result = subprocess.run(
            ["git", "-C", checkout, "cat-file", "-e", f"{base_sha}:{name}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return result.returncode == 0

    name = declaration_name(exists)
    if name is None:
        return False
    raw = subprocess.run(
        ["git", "-C", checkout, "show", f"{base_sha}:{name}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    ).stdout
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return isinstance(value, dict) and isinstance(value.get("bridge"), dict)


def _append_section(text: str, section: str) -> str:
    if text and not text.endswith("\n"):
        text += "\n"
    return text + section


def _build_prompt(
    brief_path: Path,
    unit_dir: Path,
    launch_dir: Path,
    has_gate: bool,
    has_bridge: bool,
) -> Path:
    text = brief_path.read_text(encoding="utf-8")
    guides = unit_review.guides_path()
    text = _append_section(
        text,
        "\n---\n## Role\n"
        f"Open and follow the role guide: {guides}/agentic-work-implementation.md (read-only). "
        "It says how to work inside the brief and what to verify before you hand over.\n",
    )
    problems = _previous_problems(unit_dir)
    if problems is not None:
        if not problems.endswith("\n"):
            problems += "\n"
        text = _append_section(text, f"\n## Previous review problems\n\n{problems}")
    if has_gate:
        text = _append_section(
            text,
            "\n## Gate receipt\n\n"
            "Run the unit's whole gate with `.plan-porteiro/ponte gate` as your last step, after your final edit.\n"
            "It runs outside your sandbox and writes the proof the reviewer uses instead of running the gate again.\n"
            "Any edit after it makes that proof stale, so run it again then.\n",
        )
    if has_bridge:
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


def _extract_agy_last_message(events_path: Path, output_path: Path) -> None:
    if not events_path.is_file():
        return
    last_response: str | None = None
    for line in events_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(event, dict)
            and event.get("event") == "result"
            and isinstance(event.get("result"), dict)
            and event["result"].get("status") == "SUCCESS"
            and isinstance(event["result"].get("response"), str)
        ):
            last_response = event["result"]["response"]
    if last_response is not None:
        output_path.write_text(last_response, encoding="utf-8")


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
) -> int:
    events_path = launch_dir / "events.jsonl"
    stderr_path = launch_dir / "stderr.log"
    last_message_path = launch_dir / "last-message.md"

    if agent == "agy":
        prompt_text = prompt_path.read_text(encoding="utf-8")
        cmd = [
            "agy",
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
            "--model",
            model,
            "--effort",
            effort,
            "--sandbox",
            "--dangerously-skip-permissions",
            f"--print={prompt_text}",
        ]
        with events_path.open("wb") as stdout_file, stderr_path.open("wb") as stderr_file:
            result = subprocess.run(
                cmd,
                cwd=checkout,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                check=False,
            )
        _extract_agy_last_message(events_path, last_message_path)
        return result.returncode

    cmd = ["codex", "exec"]
    tier = unit_review.codex_tier()
    if tier:
        cmd.extend(["-c", f'service_tier="{tier}"'])
    cmd.extend([
        "--skip-git-repo-check",
        "-C",
        checkout,
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "-s",
        "workspace-write",
        "--json",
        "-o",
        str(last_message_path),
        "-",
    ])
    with (
        prompt_path.open("rb") as stdin_file,
        events_path.open("wb") as stdout_file,
        stderr_path.open("wb") as stderr_file,
    ):
        result = subprocess.run(
            cmd,
            cwd=checkout,
            env=env,
            stdin=stdin_file,
            stdout=stdout_file,
            stderr=stderr_file,
            check=False,
        )
    return result.returncode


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
    if shutil.which(agent) is None:
        raise RunError(f"{agent} not found")

    default_model, default_effort = DEFAULTS[agent]
    model = model or default_model
    effort = effort or default_effort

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

    with bridge_ctx:
        code = _run_agent(agent, model, effort, checkout, prompt_path, launch_dir, env)

    (launch_dir / "exit").write_text(f"{code}\n", encoding="utf-8")
    _write_diffstat(checkout, unit_dir / "base", launch_dir / "diffstat.txt")
    notes.note(f"launch {number}: {agent} {model} {effort} exit={code}")
    return code, launch_dir
