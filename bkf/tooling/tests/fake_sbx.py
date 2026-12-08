#!/usr/bin/env python3
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _state_dir() -> Path:
    value = os.environ.get("FAKE_SBX_STATE")
    if not value:
        print("FAKE_SBX_STATE is not set", file=sys.stderr)
        sys.exit(1)
    path = Path(value)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _record_call(state: Path, argv: list[str]) -> None:
    with open(state / "calls.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(argv) + "\n")


def _cell_dir(state: Path, name: str) -> Path:
    return state / "cells" / name


def _meta_path(state: Path, name: str) -> Path:
    return state / "meta" / f"{name}.json"


def _load_meta(state: Path, name: str) -> dict | None:
    path = _meta_path(state, name)
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _save_meta(state: Path, name: str, meta: dict) -> None:
    path = _meta_path(state, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(meta), encoding="utf-8")


def _map_home(value: str, cell_home: Path) -> str:
    return value.replace("/home/agent", str(cell_home))


def _cmd_create(state: Path, args: list[str]) -> int:
    template = None
    name = None
    cpus = None
    memory = None
    pull = None
    positionals: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in ("--no-input", "--no-progress"):
            index += 1
        elif arg == "--pull":
            pull = args[index + 1]
            index += 2
        elif arg == "-t":
            template = args[index + 1]
            index += 2
        elif arg == "--name":
            name = args[index + 1]
            index += 2
        elif arg == "--cpus":
            cpus = args[index + 1]
            index += 2
        elif arg == "--memory":
            memory = args[index + 1]
            index += 2
        else:
            positionals.append(arg)
            index += 1

    if not name or not positionals:
        print("create requires --name and kit", file=sys.stderr)
        return 1
    if _load_meta(state, name) is not None:
        print(f"sandbox already exists: {name}", file=sys.stderr)
        return 1

    cell_dir = _cell_dir(state, name)
    (cell_dir / "home" / "agent").mkdir(parents=True, exist_ok=True)
    _save_meta(
        state,
        name,
        {
            "name": name,
            "template": template,
            "pull": pull,
            "kit": positionals[0],
            "has_path": len(positionals) > 1,
            "paths": positionals[1:],
            "cpus": cpus,
            "memory": memory,
            "status": "running",
        },
    )
    return 0


def _parse_cell_spec(spec: str) -> tuple[str | None, str]:
    if ":" in spec:
        name, cell_path = spec.split(":", 1)
        if name and cell_path.startswith("/"):
            return name, cell_path
    return None, spec


def _cmd_cp(state: Path, args: list[str]) -> int:
    filtered = [arg for arg in args if arg != "--no-input"]
    if len(filtered) != 2:
        print("cp requires source and destination", file=sys.stderr)
        return 1
    src_raw, dst_raw = filtered
    src_cell, src_path = _parse_cell_spec(src_raw)
    dst_cell, dst_path = _parse_cell_spec(dst_raw)
    if (src_cell is None) == (dst_cell is None):
        print("cp requires one host path and one cell path", file=sys.stderr)
        return 1
    cell_name = src_cell or dst_cell
    assert cell_name is not None
    if _load_meta(state, cell_name) is None:
        print(f"sandbox not found: {cell_name}", file=sys.stderr)
        return 1
    cell_home = _cell_dir(state, cell_name) / "home" / "agent"
    src = Path(_map_home(src_path, cell_home)) if src_cell else Path(src_path)
    dst = Path(_map_home(dst_path, cell_home)) if dst_cell else Path(dst_path)
    if not src.exists():
        print(f"source does not exist: {src}", file=sys.stderr)
        return 1
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)
    return 0


def _cmd_exec(state: Path, args: list[str]) -> int:
    interactive = False
    workdir = None
    env_vars: dict[str, str] = {}
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--no-input":
            index += 1
        elif arg == "-i":
            interactive = True
            index += 1
        elif arg == "-w":
            workdir = args[index + 1]
            index += 2
        elif arg == "-e":
            key, _, val = args[index + 1].partition("=")
            env_vars[key] = val
            index += 2
        else:
            break

    if index >= len(args):
        print("exec requires sandbox name and command", file=sys.stderr)
        return 125
    name = args[index]
    argv = args[index + 1 :]
    if not argv:
        print("exec requires command", file=sys.stderr)
        return 125

    meta = _load_meta(state, name)
    if meta is None:
        print(f"sandbox not found: {name}", file=sys.stderr)
        return 125
    if meta.get("status") == "stopped":
        meta["status"] = "running"
        _save_meta(state, name, meta)

    cell_root = _cell_dir(state, name)
    cell_home = cell_root / "home" / "agent"
    mapped_argv = [_map_home(part, cell_home) for part in argv]
    mapped_workdir = Path(_map_home(workdir, cell_home)) if workdir else cell_home
    if not mapped_workdir.is_dir():
        print(f"workdir does not exist: {mapped_workdir}", file=sys.stderr)
        return 125

    child_env = os.environ.copy()
    child_env["HOME"] = str(cell_home)
    child_env["CELL_ROOT"] = str(cell_root)
    for key, value in env_vars.items():
        child_env[key] = _map_home(value, cell_home)

    result = subprocess.run(
        mapped_argv,
        cwd=str(mapped_workdir),
        env=child_env,
        stdin=sys.stdin if interactive else subprocess.DEVNULL,
        stdout=sys.stdout,
        stderr=sys.stderr,
        check=False,
    )
    return result.returncode


def _cmd_rm(state: Path, args: list[str]) -> int:
    filtered = [arg for arg in args if arg not in ("--no-input", "-f")]
    if not filtered:
        print("rm requires sandbox name", file=sys.stderr)
        return 1
    name = filtered[0]
    meta_file = _meta_path(state, name)
    if not meta_file.is_file():
        print(f"sandbox not found: {name}", file=sys.stderr)
        return 1
    shutil.rmtree(_cell_dir(state, name), ignore_errors=True)
    meta_file.unlink(missing_ok=True)
    return 0


def _cmd_stop(state: Path, args: list[str]) -> int:
    filtered = [arg for arg in args if arg != "--no-input"]
    if not filtered:
        print("stop requires sandbox name", file=sys.stderr)
        return 1
    name = filtered[0]
    meta = _load_meta(state, name)
    if meta is None:
        print(f"sandbox not found: {name}", file=sys.stderr)
        return 1
    meta["status"] = "stopped"
    _save_meta(state, name, meta)
    return 0


def _cmd_ls(state: Path, _args: list[str]) -> int:
    meta_dir = state / "meta"
    entries = []
    if meta_dir.is_dir():
        for path in sorted(meta_dir.glob("*.json")):
            entries.append(json.loads(path.read_text(encoding="utf-8")))
    print(json.dumps(entries))
    return 0


def _templates_path(state: Path) -> Path:
    return state / "templates.json"


def _cmd_template(state: Path, args: list[str]) -> int:
    if not args:
        print("template requires subcommand", file=sys.stderr)
        return 1
    sub = args[0]
    rest = [arg for arg in args[1:] if arg != "--no-input"]
    tpath = _templates_path(state)
    if sub == "ls":
        entries = json.loads(tpath.read_text(encoding="utf-8")) if tpath.is_file() else []
        print(json.dumps(entries))
        return 0
    if sub == "save":
        if len(rest) != 2:
            print("template save requires NAME TAG", file=sys.stderr)
            return 1
        name, tag = rest
        meta = _load_meta(state, name)
        if meta is None:
            print(f"sandbox not found: {name}", file=sys.stderr)
            return 1
        if meta.get("status") != "stopped":
            print(f"cannot save template from running sandbox: {name}", file=sys.stderr)
            return 1
        if ":" in tag:
            repo_name, tag_part = tag.split(":", 1)
        else:
            repo_name, tag_part = tag, "latest"
        entries = json.loads(tpath.read_text(encoding="utf-8")) if tpath.is_file() else []
        entries.append({"repository": f"docker.io/library/{repo_name}", "tag": tag_part})
        tpath.write_text(json.dumps(entries), encoding="utf-8")
        return 0
    print(f"unknown template subcommand: {sub}", file=sys.stderr)
    return 1


def main(argv: list[str]) -> int:
    state = _state_dir()
    _record_call(state, argv)
    if not argv:
        print("missing sbx subcommand", file=sys.stderr)
        return 1
    cmd = argv[0]
    rest = argv[1:]
    if cmd == "create":
        return _cmd_create(state, rest)
    if cmd == "cp":
        return _cmd_cp(state, rest)
    if cmd == "exec":
        return _cmd_exec(state, rest)
    if cmd == "rm":
        return _cmd_rm(state, rest)
    if cmd == "stop":
        return _cmd_stop(state, rest)
    if cmd == "ls":
        return _cmd_ls(state, rest)
    if cmd == "template":
        return _cmd_template(state, rest)
    print(f"unknown sbx subcommand: {cmd}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
