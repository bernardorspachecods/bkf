from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path

if __name__ == "__main__":
    # ext: the same as in vault_google.py, whose clean check of the clone runs after this.
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import vault_store
from vault_google import SetupError, Terminal

AGE = "https://github.com/FiloSottile/age/releases/download/v1.4.0/age-v1.4.0-linux-amd64.tar.gz"
AGE_SHA256 = "63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd"
START = "AGE-SECRET-KEY-PQ-1"
GROUP = 4
ROW = 12
SHOWS = 10
SECONDS = 120
CLEAR = "\033[H\033[2J\033[3J"
EXIT_OK = 0
EXIT_REFUSED = 2


def download() -> bytes:
    try:
        with urllib.request.urlopen(AGE, timeout=SECONDS) as answer:
            return answer.read()
    except OSError as error:
        raise SetupError(f"age could not be downloaded ({error}): run this again") from error


def keygen_from(archive: bytes, folder: Path) -> Path:
    if hashlib.sha256(archive).hexdigest() != AGE_SHA256:
        raise SetupError(f"what came from {AGE} is not the age this program knows, so it was not run: tell whoever helps you")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as opened:
        content = opened.extractfile("age/age-keygen")
        assert content is not None
        keygen = folder / "age-keygen"
        keygen.write_bytes(content.read())
    keygen.chmod(0o700)
    return keygen


def _run(keygen: Path, *arguments: str, given: str = "") -> str:
    done = subprocess.run([str(keygen), *arguments], input=given, capture_output=True, text=True, timeout=SECONDS, check=False)
    if done.returncode:
        raise SetupError("age-keygen failed, and no key was kept: run this again")
    return done.stdout


def rows(key: str) -> list[str]:
    rest = key.removeprefix(START)
    return [rest[at:at + ROW] for at in range(0, len(rest), ROW)]


def _clear() -> None:
    print(CLEAR, end="", flush=True)
    if shutil.which("tmux"):
        subprocess.run(["tmux", "clear-history"], capture_output=True, check=False)


def _show(terminal: Terminal, key: str) -> None:
    numbered = [f"{number}:  {' '.join(row[at:at + GROUP] for at in range(0, ROW, GROUP))}"
                for number, row in enumerate(rows(key), start=1)]
    terminal.say("\n".join(["Write this on paper, all of it. No photo, no copy.", "", START, *numbered, "",
                            "Every round sign is a zero: the rows have no letter O, I or B, and no digit 1.", ""]))
    terminal.ask("Once it is on paper, press Enter and the screen is cleared:")


def _typed_from_paper(terminal: Terminal, key: str) -> bool:
    terminal.say("Now type each row from the paper. Small letters are fine, and spaces do not matter.\n"
                 "Enter alone shows the key again.\n")
    for number, row in enumerate(rows(key), start=1):
        while "".join((typed := terminal.ask(f"Row {number}:")).split()).upper() != row:
            if not typed:
                return False
            terminal.say("Not the same. Look at the paper and type this row again; if the paper is wrong, press Enter alone.")
    return True


def make(target: Path, keygen: Path, terminal: Terminal, clear: Callable[[], None] = _clear) -> int:
    private = [line for line in _run(keygen).splitlines() if line.startswith(START)]
    if len(private) != 1:
        raise SetupError("age-keygen did not answer one key of the kind expected, and none was kept: tell whoever helps you")
    key = private[0]
    public = _run(keygen, "-y", "-", given=f"{key}\n").strip()
    try:
        for _ in range(SHOWS):
            _show(terminal, key)
            clear()
            if _typed_from_paper(terminal, key):
                break
            clear()
        else:
            raise SetupError("the paper was not checked, so no key was kept: throw it away and run this again")
    finally:
        clear()
    with target.open("x", encoding="utf-8") as opened:
        opened.write(f"{public}\n")
    terminal.say(f"SAME: the paper is right.\n\nWrite this on the paper too, the fingerprint: "
                 f"{vault_store.fingerprint(public.encode())}\n\n{target} holds the public half, which is not secret.")
    return EXIT_OK


def main() -> int:
    if len(sys.argv) > 1:
        print("usage: vault_key.py (no arguments): makes the recovery key, once, on the owner's device", file=sys.stderr)
        return EXIT_REFUSED
    target, terminal = Path.home() / "recovery.pub", Terminal()
    try:
        if not terminal.interactive():
            raise SetupError("the key is shown on the screen once, for paper: run this in your terminal")
        if target.exists():
            raise SetupError(f"{target} is there, so a key was already made. To make another and throw that paper away, delete the "
                             "file first")
        with tempfile.TemporaryDirectory() as folder:
            return make(target, keygen_from(download(), Path(folder)), terminal)
    except SetupError as error:
        print(f"vault_key.py: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except KeyboardInterrupt:
        _clear()
        print("vault_key.py: stopped, and no key was kept: throw the paper away and run it again", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
