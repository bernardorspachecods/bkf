from __future__ import annotations

import dataclasses
import hashlib
import http.client
import io
import os
import platform
import tarfile
import tempfile
import urllib.request
from pathlib import Path

import bkf_store
from security_rules import SecurityError

DOWNLOAD_TIMEOUT = 120


@dataclasses.dataclass(frozen=True)
class Tool:
    version: str
    url: str
    files: dict[str, tuple[str, str]]


TOOLS = {
    "gitleaks": Tool("8.30.1", "https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/", {
        "darwin-arm64": ("gitleaks_8.30.1_darwin_arm64.tar.gz", "b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5"),
        "darwin-x86_64": ("gitleaks_8.30.1_darwin_x64.tar.gz", "dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709"),
        "linux-arm64": ("gitleaks_8.30.1_linux_arm64.tar.gz", "e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080"),
        "linux-x86_64": ("gitleaks_8.30.1_linux_x64.tar.gz", "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"),
    }),
    "osv-scanner": Tool("2.7.1", "https://github.com/google/osv-scanner/releases/download/v2.7.1/", {
        "darwin-arm64": ("osv-scanner_darwin_arm64", "b22c02877a811c8f78956e8643efa554932b7378f590d13f8e97d4e9448a29f3"),
        "darwin-x86_64": ("osv-scanner_darwin_amd64", "b8420d5485ba792626315f1bf9a5a2046e971d38eea75bf9090c38852dbc3b1b"),
        "linux-arm64": ("osv-scanner_linux_arm64", "983d22fbad9724514e3fcc6acc83b5fa64c5ffa6b0d9f510028f22c1b223ff81"),
        "linux-x86_64": ("osv-scanner_linux_amd64", "fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8"),
    }),
    "zizmor": Tool("1.33.1", "https://github.com/zizmorcore/zizmor/releases/download/v1.33.1/", {
        "darwin-arm64": ("zizmor-aarch64-apple-darwin.tar.gz", "68516d45723aac36e9c87c47d56e8418009fcb919c6ceb44514d85b9d0c1c011"),
        "darwin-x86_64": ("zizmor-x86_64-apple-darwin.tar.gz", "8b609d38243c6dd6ddd29bf93d02d886eb507383fe4735b1cde73e66e4de4f29"),
        "linux-arm64": ("zizmor-aarch64-unknown-linux-gnu.tar.gz", "aa487c792a7cbbe86e4f8dccd3b66de33b3b51813c090aaa0842d7ea08a3fc35"),
        "linux-x86_64": ("zizmor-x86_64-unknown-linux-gnu.tar.gz", "3e6a301c7a820a2501915f5a9de8c0486da82bdec7965f068477538a98743d43"),
    }),
}


def this_platform() -> str:
    machine = {"aarch64": "arm64", "amd64": "x86_64"}.get(platform.machine().lower(), platform.machine().lower())
    return f"{platform.system().lower()}-{machine}"


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT) as answer:
        return answer.read()


def _binary(name: str, file: str, content: bytes) -> bytes:
    if not file.endswith(".tar.gz"):
        return content
    with tarfile.open(fileobj=io.BytesIO(content)) as archive:
        for member in archive:
            if member.isfile() and Path(member.name).name == name:
                found = archive.extractfile(member)
                if found is not None:
                    return found.read()
    raise SecurityError(f"{file} holds no {name}")


def program(name: str) -> str:
    tool = TOOLS[name]
    path = Path(bkf_store.store_dir()) / "tools" / f"{name}-{tool.version}"
    if path.is_file():
        return str(path)
    if this_platform() not in tool.files:
        raise SecurityError(f"bkf has no {name} for {this_platform()}")
    file, expected = tool.files[this_platform()]
    try:
        content = _fetch(tool.url + file)
    except (OSError, http.client.HTTPException) as error:
        raise SecurityError(f"{name} {tool.version} is not here yet and cannot be downloaded ({error}): run bkf security "
                            "once with network access") from None
    found = hashlib.sha256(content).hexdigest()
    if found != expected:
        raise SecurityError(f"{tool.url}{file} is not the file bkf expects (sha256 {found}): it was not installed")
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent)
        with os.fdopen(descriptor, "wb") as output:
            output.write(_binary(name, file, content))
        os.chmod(temporary, 0o755)
        os.replace(temporary, path)
        temporary = None
    except OSError as error:
        raise SecurityError(f"{name} cannot be installed in {path.parent} ({error}): make that folder writable, or set "
                            "BKF_STATE_DIR to one that is") from None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
    return str(path)
