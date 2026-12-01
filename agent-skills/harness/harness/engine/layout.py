import os
from pathlib import Path

from .run import RunError, valid_name


def _variable(workflow_name, suffix):
    return "{0}_{1}".format(workflow_name.upper().replace("-", "_"), suffix)


def _environ(environ):
    return os.environ if environ is None else environ


def repo_slug(repo):
    return Path(str(repo)).name


def _default_root(workflow_name):
    return Path.home() / ".{0}-runs".format(workflow_name)


def _explicit_root(workflow_name, environ):
    value = environ.get("HARNESS_RUNS_DIR") or environ.get(_variable(workflow_name, "RUNS_DIR"))
    return Path(value) if value else None


def new_run_parent(workflow_name, repo, environ=None):
    environ = _environ(environ)
    explicit = _explicit_root(workflow_name, environ)
    if explicit is not None:
        return explicit
    return _default_root(workflow_name) / repo_slug(repo)


def _repo_of(run_path):
    try:
        return (Path(run_path) / "repo").read_text(encoding="utf-8").rstrip("\n")
    except OSError:
        return None


def find_run(workflow_name, name, repo=None, environ=None):
    if not valid_name(name):
        raise RunError("bad run name: {0}".format(name))
    environ = _environ(environ)
    explicit = _explicit_root(workflow_name, environ)
    if explicit is not None:
        return explicit / name
    root = _default_root(workflow_name)
    if repo is not None:
        own = root / repo_slug(repo) / name
        if own.is_dir():
            return own
        legacy = root / name
        if legacy.is_dir() and _repo_of(legacy) == str(repo):
            return legacy
        return own
    found = [path for path in sorted(root.glob("*/" + name)) if (path / "repo").is_file()] if root.is_dir() else []
    legacy = root / name
    if legacy.is_dir() and (legacy / "repo").is_file():
        found.append(legacy)
    if len(found) > 1:
        raise RunError("more than one run is called {0} ({1}): run this inside the repository".format(
            name, ", ".join(str(path) for path in found)))
    return found[0] if found else root / name


def pending_root(workflow_name, environ=None):
    environ = _environ(environ)
    value = environ.get("HARNESS_PENDING_DIR") or environ.get(_variable(workflow_name, "PENDING_DIR"))
    return Path(value) if value else Path.home() / ".{0}-runs-pending".format(workflow_name)


def pending_dir(workflow_name, repo, name, environ=None):
    if not valid_name(name):
        raise RunError("bad run name: {0}".format(name))
    return pending_root(workflow_name, environ) / repo_slug(repo) / name


def list_pending(workflow_name, repo, environ=None):
    folder = pending_root(workflow_name, environ) / repo_slug(repo)
    if not folder.is_dir():
        return []
    return sorted(path.name for path in folder.iterdir() if path.is_dir())
