import json
import math
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

from .engine.declaration import DECLARATION_NAMES
from .engine.run import RunError
from .gate import _stop_group

CELL_HOME = "/home/agent"
CELL_WORK = "/home/agent/work"

_SNAPSHOT_IDENTITY = {
    "GIT_AUTHOR_NAME": "plan-run",
    "GIT_AUTHOR_EMAIL": "plan-run@localhost",
    "GIT_COMMITTER_NAME": "plan-run",
    "GIT_COMMITTER_EMAIL": "plan-run@localhost",
}

_ALLOWED_AGENTS = ("codex", "claude")
_GONE_MARKERS = ("not found", "no such", "does not exist", "already gone")


def _git(checkout: str, args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(checkout)] + list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            env=env,
        )
    except OSError as error:
        raise RunError(f"git failed in {checkout}: {error}") from error


def declaration_at(checkout: str, tree: str) -> dict | None:
    verify = _git(checkout, ["rev-parse", "--verify", f"{tree}^{{tree}}"])
    if verify.returncode != 0:
        raise RunError(verify.stderr.strip() or f"invalid tree {tree} in {checkout}")
    for name in DECLARATION_NAMES:
        result = _git(checkout, ["show", f"{tree}:{name}"])
        if result.returncode != 0:
            continue
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise RunError(f"{name} at {tree} is not valid JSON: {error}") from error
        if not isinstance(data, dict):
            raise RunError(f"{name} at {tree} must be a JSON object")
        return data
    return None


def _validate_agents(raw: dict) -> list[str]:
    agents = raw.get("agents", ["codex", "claude"])
    if not isinstance(agents, list) or not agents:
        raise RunError("cell.agents must be a non-empty list")
    seen: set[str] = set()
    for agent in agents:
        if not isinstance(agent, str) or agent not in _ALLOWED_AGENTS:
            raise RunError(f"cell.agents entries must be one of {_ALLOWED_AGENTS}")
        if agent in seen:
            raise RunError(f"cell.agents must not contain duplicate {agent!r}")
        seen.add(agent)
    return list(agents)


def _validate_setup(raw: dict) -> list[str]:
    setup = raw.get("setup", [])
    if not isinstance(setup, list) or any(not isinstance(item, str) for item in setup):
        raise RunError("cell.setup must be a list of strings")
    return list(setup)


def _validate_key(raw: dict) -> list[str]:
    key = raw.get("key", [])
    if not isinstance(key, list):
        raise RunError("cell.key must be a list of repository-relative paths")
    for item in key:
        if not isinstance(item, str) or not item:
            raise RunError("cell.key entries must be non-empty strings")
        if item.startswith("/") or item.startswith("\\") or os.path.isabs(item):
            raise RunError(f"cell.key path must be relative: {item}")
        if "\\" in item or ".." in PurePosixPath(item).parts:
            raise RunError(f"cell.key path must not contain '..': {item}")
    return list(key)


def cell_config(checkout: str, tree: str) -> dict | None:
    decl = declaration_at(checkout, tree)
    if decl is None or "cell" not in decl:
        return None
    raw = decl["cell"]
    if not isinstance(raw, dict):
        raise RunError("cell must be a JSON object")
    version = raw.get("version")
    if isinstance(version, bool) or version != 1:
        raise RunError("cell.version must be 1")
    cpus = raw.get("cpus", 8)
    if isinstance(cpus, bool) or not isinstance(cpus, int) or cpus < 1:
        raise RunError("cell.cpus must be an integer >= 1")
    memory = raw.get("memory", "8g")
    if not isinstance(memory, str) or not re.fullmatch(r"[0-9]+[mg]", memory):
        raise RunError("cell.memory must match ^[0-9]+[mg]$")
    return {
        "version": 1,
        "agents": _validate_agents(raw),
        "setup": _validate_setup(raw),
        "key": _validate_key(raw),
        "cpus": cpus,
        "memory": memory,
    }


def _run_sbx(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["sbx"] + args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
    except OSError as error:
        raise RunError(f"failed to run sbx: {error}") from error


def _sbx_error(verb: str, result: subprocess.CompletedProcess[str]) -> RunError:
    message = result.stderr.strip() or f"sbx {verb} failed with exit code {result.returncode}"
    return RunError(message)


def _match_template(entry: dict, want: str) -> bool:
    repo = entry.get("repository", "")
    tag = entry.get("tag", "")
    if ":" in want:
        want_repo, want_tag = want.split(":", 1)
    else:
        want_repo, want_tag = want, "latest"
    if tag == want_tag and repo in (want_repo, f"docker.io/library/{want_repo}"):
        return True
    return tag == want and ":" not in want


class SbxRuntime:
    def create(self, name: str, template: str | None, kit: str, cpus: int, memory: str) -> None:
        args = ["create", "--no-input", "--no-progress"]
        if template is not None:
            args.extend(["--pull", "never", "-t", str(template)])
        args.extend(["--name", str(name), "--cpus", str(cpus), "--memory", str(memory), str(kit)])
        result = _run_sbx(args)
        if result.returncode != 0:
            raise _sbx_error("create", result)

    def copy_in(self, name: str, host_path: str, cell_path: str) -> None:
        result = _run_sbx(["cp", "--no-input", str(host_path), f"{name}:{cell_path}"])
        if result.returncode != 0:
            raise _sbx_error("cp", result)

    def copy_out(self, name: str, cell_path: str, host_path: str) -> None:
        result = _run_sbx(["cp", "--no-input", f"{name}:{cell_path}", str(host_path)])
        if result.returncode != 0:
            raise _sbx_error("cp", result)

    def exec(
        self,
        name: str,
        argv: list[str],
        stdout,
        stderr,
        stdin=None,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
    ) -> subprocess.Popen:
        args = ["sbx", "exec", "--no-input"]
        interactive = stdin is not None and stdin != subprocess.DEVNULL
        if interactive:
            args.append("-i")
        if workdir is not None:
            args.extend(["-w", str(workdir)])
        if env:
            for key, value in env.items():
                args.extend(["-e", f"{key}={value}"])
        args.append(str(name))
        args.extend(argv)
        try:
            return subprocess.Popen(
                args,
                stdin=stdin if interactive else subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
            )
        except OSError as error:
            raise RunError(f"failed to run sbx exec: {error}") from error

    def stop(self, name: str) -> None:
        result = _run_sbx(["stop", "--no-input", str(name)])
        if result.returncode != 0:
            raise _sbx_error("stop", result)

    def remove(self, name: str) -> None:
        result = _run_sbx(["rm", "--no-input", "-f", str(name)])
        if result.returncode != 0:
            lowered = result.stderr.lower()
            if any(marker in lowered for marker in _GONE_MARKERS):
                return
            raise _sbx_error("rm", result)

    def template_exists(self, tag: str) -> bool:
        result = _run_sbx(["template", "ls", "--no-input", "--json"])
        if result.returncode != 0:
            raise _sbx_error("template ls", result)
        try:
            data = json.loads(result.stdout or "[]")
        except json.JSONDecodeError as error:
            raise RunError(f"sbx template ls returned invalid JSON: {error}") from error
        entries = data.get("templates", []) if isinstance(data, dict) else data
        if not isinstance(entries, list):
            return False
        return any(isinstance(entry, dict) and _match_template(entry, tag) for entry in entries)

    def template_save(self, name: str, tag: str) -> None:
        result = _run_sbx(["template", "save", "--no-input", str(name), str(tag)])
        if result.returncode != 0:
            raise _sbx_error("template save", result)


def runtime() -> SbxRuntime:
    selected = os.environ.get("BKF_CELL_RUNTIME", "sbx")
    if selected != "sbx":
        raise RunError(f"unknown cell runtime: {selected}")
    return SbxRuntime()


class Cell:
    name: str
    commit: str | None

    def __init__(self, name: str) -> None:
        self.name = name
        self.commit = None

    @classmethod
    def create(
        cls,
        template: str | None,
        kit: str,
        cpus: int,
        memory: str,
        prefix: str = "bkf",
    ) -> "Cell":
        name = f"{prefix}-{secrets.token_hex(4)}"
        runtime().create(name, template, kit, cpus, memory)
        return cls(name)

    def push(self, checkout: str, tree: str) -> None:
        env = os.environ.copy()
        env.update(_SNAPSHOT_IDENTITY)
        commit_result = _git(checkout, ["commit-tree", f"{tree}^{{tree}}", "-m", "bkf cell"], env=env)
        commit = commit_result.stdout.strip()
        if commit_result.returncode != 0 or not commit:
            raise RunError(commit_result.stderr.strip() or f"git commit-tree failed for {tree}")

        ref = f"refs/heads/bkf-cell/{self.name}"
        with tempfile.TemporaryDirectory(prefix="bkf-cell-push-") as tmpdir:
            bundle_path = os.path.join(tmpdir, "cell.bundle")
            log_path = os.path.join(tmpdir, "clone.log")
            update = _git(checkout, ["update-ref", ref, commit])
            if update.returncode != 0:
                raise RunError(update.stderr.strip() or f"git update-ref failed for {ref}")
            try:
                bundle = _git(checkout, ["bundle", "create", bundle_path, ref])
                if bundle.returncode != 0:
                    raise RunError(bundle.stderr.strip() or "git bundle create failed")
            finally:
                _git(checkout, ["update-ref", "-d", ref])
            runtime().copy_in(self.name, bundle_path, f"{CELL_HOME}/cell.bundle")
            cmd = (
                f"git clone --no-checkout {CELL_HOME}/cell.bundle {CELL_WORK} && "
                f"git -C {CELL_WORK} checkout --detach {shlex.quote(commit)}"
            )
            exit_code = self.run_wait(cmd, log_path, timeout=120, workdir=CELL_HOME)
            if exit_code != 0:
                log_text = Path(log_path).read_text(encoding="utf-8", errors="replace").strip()
                raise RunError(log_text or f"cell git clone failed with exit code {exit_code}")
        self.commit = commit

    def run(
        self,
        command: str,
        stdout_path: str,
        stderr_path: str,
        env: dict[str, str] | None = None,
        stdin_path: str | None = None,
        workdir: str = CELL_WORK,
    ) -> subprocess.Popen:
        out_f = open(stdout_path, "wb")
        try:
            err_f = open(stderr_path, "wb")
        except BaseException:
            out_f.close()
            raise
        in_f = None
        try:
            if stdin_path is not None:
                in_f = open(stdin_path, "rb")
            return runtime().exec(
                self.name,
                ["bash", "-lc", command],
                stdout=out_f,
                stderr=err_f,
                stdin=in_f,
                workdir=workdir,
                env=env,
            )
        finally:
            out_f.close()
            err_f.close()
            if in_f is not None:
                in_f.close()

    def run_wait(
        self,
        command: str,
        log_path: str,
        timeout: float,
        env: dict[str, str] | None = None,
        workdir: str = CELL_WORK,
    ) -> int:
        seconds = max(1, int(math.ceil(timeout)))
        with open(log_path, "wb") as log_file:
            process = runtime().exec(
                self.name,
                ["timeout", "-k", "10", str(seconds), "bash", "-lc", command],
                stdout=log_file,
                stderr=subprocess.STDOUT,
                workdir=workdir,
                env=env,
            )
            try:
                try:
                    exit_code = process.wait(timeout=timeout + 30)
                except subprocess.TimeoutExpired:
                    exit_code = 124
                _stop_group(process, process.pid)
            except BaseException:
                _stop_group(process, process.pid)
                raise
        return exit_code

    def copy_out(self, cell_path: str, host_path: str) -> bool:
        process = runtime().exec(
            self.name,
            ["test", "-f", cell_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            workdir=CELL_HOME,
        )
        if process.wait(timeout=30) != 0:
            return False
        runtime().copy_out(self.name, cell_path, host_path)
        return True

    def diff(self) -> bytes:
        if self.commit is None:
            raise RunError("cell has no pushed commit")
        cmd = f"git add -A && git diff --cached --binary {shlex.quote(self.commit)}"
        process = runtime().exec(
            self.name,
            ["bash", "-lc", cmd],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            workdir=CELL_WORK,
        )
        stdout, stderr = process.communicate()
        if process.returncode != 0:
            message = stderr.decode("utf-8", errors="replace").strip()
            raise RunError(message or f"cell git diff failed with exit code {process.returncode}")
        return stdout

    def remove(self) -> None:
        if os.environ.get("BKF_CELL_KEEP") == "1":
            print(f"cell kept: {self.name}", file=sys.stderr)
            return
        runtime().remove(self.name)

    def __enter__(self) -> "Cell":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.remove()
