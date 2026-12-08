import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess

from unit_cell import CELL_WORK, CELL_HOME, Cell, cell_config, declaration_at, runtime
from unit_errors import RunError

_MISSING_MARKER = b"<missing>"
_LOCK_ROOT = "~/.cache/bkf/cell-locks"
_BUILD_TIMEOUT = 3600
_BUILD_CLEAN_TIMEOUT = 300
_PREPARE_TIMEOUT = 1800


def _repository_slug(checkout: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    common = result.stdout.strip()
    if result.returncode != 0 or not common:
        raise RunError(result.stderr.strip() or f"not a git checkout: {checkout}")
    name = os.path.basename(os.path.dirname(os.path.normpath(common)))
    return re.sub(r"[^a-z0-9-]", "-", name.lower())


def _tree_file(checkout: str, tree: str, path: str) -> bytes | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(checkout), "show", f"{tree}:{path}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as error:
        raise RunError(f"git failed in {checkout}: {error}") from error
    if result.returncode != 0:
        return None
    return result.stdout


def template_tag(checkout: str, tree: str, config: dict, kit: str) -> str:
    digest = hashlib.sha256()
    digest.update(json.dumps(config, sort_keys=True).encode("utf-8"))
    digest.update(b"\0")
    digest.update(kit.encode("utf-8"))
    digest.update(b"\0")
    for path in config["key"]:
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        content = _tree_file(checkout, tree, path)
        if content is None:
            digest.update(_MISSING_MARKER)
        else:
            digest.update(str(len(content)).encode("ascii"))
            digest.update(b"\0")
            digest.update(content)
        digest.update(b"\0")
    return f"bkf-cell-{_repository_slug(checkout)}-{kit}:{digest.hexdigest()[:12]}"


def template_exists(tag: str) -> bool:
    return runtime().template_exists(tag)


def _lock_path(tag: str) -> str:
    folder = os.path.expanduser(_LOCK_ROOT)
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, tag.replace(":", "_").replace("/", "_") + ".lock")


def _build_template(checkout: str, tree: str, config: dict, kit: str, log_dir: str, tag: str) -> None:
    cell = Cell.create(None, kit, config["cpus"], config["memory"], prefix="bkf-build")
    try:
        cell.push(checkout, tree)
        for number, command in enumerate(config["setup"], 1):
            log = f"{log_dir}/setup-{number}.log"
            exit_code = cell.run_wait(command, log, _BUILD_TIMEOUT)
            if exit_code != 0:
                raise RunError(
                    f"cell setup command {number} failed with exit code {exit_code}: {command} (see {log})"
                )
        cleanup = f"rm -rf {CELL_WORK} {CELL_HOME}/cell.bundle"
        cell.run_wait(cleanup, f"{log_dir}/setup-clean.log", _BUILD_CLEAN_TIMEOUT)
        runtime().stop(cell.name)
        runtime().template_save(cell.name, tag)
    finally:
        cell.remove()


def ensure_template(checkout: str, tree: str, config: dict, kit: str, log_dir: str) -> str:
    os.makedirs(log_dir, exist_ok=True)
    tag = template_tag(checkout, tree, config, kit)
    if template_exists(tag):
        return tag
    fd = os.open(_lock_path(tag), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if template_exists(tag):
            return tag
        _build_template(checkout, tree, config, kit, log_dir, tag)
    finally:
        os.close(fd)
    return tag


def _prepare_commands(checkout: str, base_tree: str) -> list[str]:
    declaration = declaration_at(checkout, base_tree)
    section = (declaration or {}).get("worktree", {})
    if not isinstance(section, dict):
        raise RunError("worktree must be a JSON object")
    prepare = section.get("prepare", [])
    if not isinstance(prepare, list) or any(not isinstance(item, str) for item in prepare):
        raise RunError("worktree.prepare must be a list of strings")
    return list(prepare)


@contextlib.contextmanager
def open_cell(checkout: str, tree: str, base_tree: str, log_dir: str, kit: str | None = None,
              prefix: str = "bkf"):
    os.makedirs(log_dir, exist_ok=True)
    config = cell_config(checkout, base_tree)
    if config is None:
        raise RunError(f"bkf.json at {base_tree} has no cell section")
    if kit is None:
        kit = config["agents"][0]
    if kit not in config["agents"]:
        raise RunError(f"kit {kit!r} is not listed in cell.agents {config['agents']}")
    tag = ensure_template(checkout, base_tree, config, kit, log_dir)
    prepare = _prepare_commands(checkout, base_tree)
    cell = Cell.create(tag, kit, config["cpus"], config["memory"], prefix)
    try:
        cell.push(checkout, tree)
        for number, command in enumerate(prepare, 1):
            log = f"{log_dir}/prepare-{number}.log"
            exit_code = cell.run_wait(command, log, _PREPARE_TIMEOUT)
            if exit_code != 0:
                raise RunError(
                    f"worktree.prepare command {number} failed with exit code {exit_code}: {command} (see {log})"
                )
        yield cell, tag
    finally:
        cell.remove()
