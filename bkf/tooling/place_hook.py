from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

import launch_guard

RUNNERS = {
    "vitest": ("vitest", "2:6"), "node --test": ("node", "2:6"), "playwright test": ("playwright", "2:6"),
    "pnpm test": ("pnpm", "2:6"), "pnpm run test": ("pnpm", "2:6"), "npm test": ("npm", "2:6"), "npm run test": ("npm", "2:6"),
    "pnpm -r test": ("pnpm", "2:6"), "pnpm --filter test": ("pnpm", "2:6"),
    "pnpm -r typecheck": ("pnpm", "2:6"), "pnpm -r lint": ("pnpm", "2:6"),
    "next build": ("next", "2:8"), "pnpm build": ("pnpm", "2:8"), "pnpm run build": ("pnpm", "2:8"), "npm run build": ("npm", "2:8"),
    "flutter test": ("flutter", "2:6"), "flutter build": ("flutter", "2:6"), "flutter analyze": ("flutter", "2:6"), "deno test": ("deno", "2:6"),
    "xcodebuild": ("xcodebuild", "2:6"), "swift build": ("swift", "2:6"), "swift test": ("swift", "2:6"),
}


def runner(words: list[str]) -> tuple[str, str] | None:
    found = launch_guard.program(words)
    if found is None:
        return None
    name, args = found
    words = [name, *args]
    if any("--watch" in word or word == "-w" for word in words):
        return None
    if name == "pnpm" and len(args) >= 3 and args[0] == "--filter" and args[2].startswith("test"):
        return RUNNERS["pnpm --filter test"]
    if name == "pnpm" and len(args) > 1 and args[0] == "-r":
        return RUNNERS.get("pnpm -r " + args[1])
    if name in {"pnpm", "npm"} and args:
        sub = args[0] if args[0] != "run" else (args[1] if len(args) > 1 else "")
        if sub == "test" or sub.startswith("test:"):
            return RUNNERS.get(f"{name} {'run ' if args[0] == 'run' else ''}test")
    for signature, result in RUNNERS.items():
        parts = signature.split()
        if words[:len(parts)] == parts:
            return result
    return None


def rewrite(data: dict, env: dict[str, str], *, homelab: bool, machine_file: bool) -> dict | None:
    if not homelab or not machine_file or env.get("HOMELAB_LEASE"):
        return None
    inp = data.get("tool_input")
    if not isinstance(inp, dict) or not isinstance(inp.get("command"), str) or inp.get("run_in_background") is True:
        return None
    command = inp["command"]
    chosen = None
    for words, ending in launch_guard.command_segments(command):
        found = launch_guard.program(words)
        name, args = found if found else (None, [])
        if ending == "&" or any(os.path.basename(word) in {"nohup", "setsid", "disown"} for word in words[:3]):
            return None
        if not words or name == "cd" or found is None and launch_guard.ASSIGNMENT.match(words[0]):
            continue
        if name == "homelab" or name == "bkf" and args[:1] in (["check"], ["unit"]):
            return None
        match = runner(words)
        if match is None:
            return None
        chosen = chosen or match
    if chosen is None:
        return None
    cwd = data.get("cwd") or os.getcwd()
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, check=True, capture_output=True, text=True, timeout=1).stdout.strip()
    except Exception:
        root = str(cwd)
    wrapped = f'homelab run --cores {chosen[1]} --memory 0 --name {Path(root).name}/{chosen[0]} -- zsh -c {shlex.quote("export BKF_CORES=\"$HOMELAB_CORES\"; " + command)}'
    updated = dict(inp)
    updated.update(command=wrapped, timeout=600000)
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": updated}}


def handle(data: dict) -> dict | None:
    return rewrite(data, os.environ, homelab=shutil.which("homelab") is not None, machine_file=(Path.home()/".homelab/machine").exists())
