from __future__ import annotations

import json
import os
import socket
import sys
from collections.abc import Sequence

SOCKET = "socket"
USAGE = """usage: "$BKF_VAULT" read FOLDER       prints the folder as a JSON object of names and values
       "$BKF_VAULT" write FOLDER      takes {"set": {"NAME": "value"}, "remove": ["NAME"]} on standard input
       "$BKF_VAULT" state get KEY     prints the note, or nothing when there is none
       "$BKF_VAULT" state put KEY     takes the note on standard input; an empty one removes it"""


def _fail(problem: str, code: int = 1) -> int:
    print(f"BKF_VAULT: {problem}", file=sys.stderr)
    return code


def ask(folder: str, request: dict[str, str]) -> bytes:
    # ext: the system limits a socket's address to about 100 characters, so it is named from its own folder.
    os.chdir(folder)
    with socket.socket(socket.AF_UNIX) as connection:
        connection.connect(SOCKET)
        connection.sendall(json.dumps(request).encode() + b"\n")
        with connection.makefile("rb") as answer:
            return answer.readline()


def main(argv: Sequence[str]) -> int:
    folder, *asked = argv
    action = " ".join(asked[:-1])
    if action not in ("read", "write", "state get", "state put"):
        return _fail(USAGE, 2)
    try:
        given = sys.stdin.buffer.read().decode() if action in ("write", "state put") else ""
    except UnicodeDecodeError:
        return _fail("standard input is not UTF-8 text: nothing was changed")
    try:
        line = ask(folder, {"action": action, "target": asked[-1], "given": given})
    except (FileNotFoundError, ConnectionRefusedError):
        return _fail("the rotation that gave this program has ended: call it only while the release command runs")
    except OSError as error:
        return _fail(f"the rotation stopped before it answered ({error.strerror}): sign it again")
    if not line.endswith(b"\n"):
        return _fail("the rotation stopped before it answered: sign it again")
    answer = json.loads(line)
    if "error" in answer:
        return _fail(answer["error"])
    sys.stdout.buffer.write(answer["text"].encode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
