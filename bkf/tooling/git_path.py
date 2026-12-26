from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from pathlib import Path
from typing import MutableMapping

import bkf_store

APPLE_SHIM = "/usr/bin/git"
SELECTED_DEVELOPER_FOLDER = Path("/var/db/xcode_select_link")
DEVELOPER_FOLDERS = (Path("/Applications/Xcode.app/Contents/Developer"), Path("/Library/Developer/CommandLineTools"))
PREFIX_LINKS = ("bin/git", "libexec", "share")


def _real_prefix() -> Path | None:
    for folder in (SELECTED_DEVELOPER_FOLDER, *DEVELOPER_FOLDERS):
        if os.access(folder / "usr" / "bin" / "git", os.X_OK):
            return folder / "usr"
    return None


def _point(link: Path, target: Path) -> None:
    with contextlib.suppress(OSError):
        if os.readlink(link) == str(target):
            return
    link.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=link.parent, prefix=".") as folder:
        fresh = Path(folder) / "link"
        fresh.symlink_to(target)
        os.replace(fresh, link)


def skip_apple_shim(environ: MutableMapping[str, str]) -> None:
    path = environ.get("PATH", os.defpath)
    if environ.get("DEVELOPER_DIR") or shutil.which("git", path=path) != APPLE_SHIM:
        return
    real = _real_prefix()
    if real is None:
        return
    prefix = bkf_store.store_dir(environ) / "git"
    try:
        for name in PREFIX_LINKS:
            _point(prefix / name, real / name)
    except OSError:
        return
    environ["PATH"] = f"{prefix / 'bin'}{os.pathsep}{path}"
