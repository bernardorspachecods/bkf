from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import re
import shlex
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NoReturn

sys.path.insert(0, str(Path(__file__).resolve().parent))

import vault_client
import vault_section
import vault_store
from vault_store import Outcome, Store, VaultError

EXCHANGE = "https://sts.googleapis.com/v1/token"
IDENTITY_REQUEST = ("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_URL")
SIGNALS_PYTHON_IGNORES = (signal.SIGPIPE, signal.SIGXFSZ)
GITHUB = "https://github.com"
CALL_SECONDS = 30
COMMAND_POLL = 0.05
WRITE_SHAPE = 'write takes {"set": {"NAME": "value"}, "remove": ["NAME"]} as JSON on standard input, with one of the two or both'
USAGE = """usage: vault_ci.py release <bkf.json> <release environment> <command> [<argument>...]
       vault_ci.py rotate <age> <bkf.json> <release environment> <command> [<argument>...]"""


def _escaped(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def mask(text: str) -> None:
    parts = dict.fromkeys([text, *re.split(r"[\r\n]", text)])
    commands = "".join(f"::add-mask::{_escaped(part)}\n" for part in parts if part.strip()).encode(errors="replace")
    if not commands:
        return
    # ext: GitHub's runner reads the two streams apart, and may handle a line of stderr before an earlier one of stdout.
    # ext: It prints a command that does not start its line, so the line that a rotation's command left open is ended first.
    for stream in (sys.stdout, sys.stderr):
        stream.flush()
        stream.buffer.write(b"\n" + commands)
        stream.buffer.flush()


def _ask(send: vault_store.Send, sleep: Callable[[float], None], who: str, fix: str, field: str, method: str, url: str,
         headers: Mapping[str, str], body: bytes | None = None) -> str:
    for delay in (*vault_store.RETRY_DELAYS, None):
        try:
            code, content = send(method, url, headers, body)
            problem = f"HTTP {code}"
        except (OSError, http.client.HTTPException) as error:
            code, content, problem = 0, b"", type(error).__name__
        if delay is None or not (code in (0, 429) or code >= 500):
            break
        sleep(delay)
    try:
        answer = json.loads(content)
    except ValueError:
        answer = None
    answer = answer if isinstance(answer, dict) else {}
    if code != 200:
        said = answer.get("error_description")
        raise VaultError(f"{who} gave no token: {problem}{f' {said[:300]!a}' if isinstance(said, str) else ''}; {fix}")
    token = answer.get(field)
    if not isinstance(token, str) or not vault_store.TOKEN.fullmatch(token):
        raise VaultError(f"{who} answered without a token in {field}: its API changed and vault_ci.py must follow")
    mask(token)
    return token


def google_token(vault: vault_section.Vault, release: str, environ: Mapping[str, str], send: vault_store.Send,
                 sleep: Callable[[float], None]) -> str:
    identity = f"{vault.name}-{release}"
    provider = f"//iam.googleapis.com/projects/{vault.number}/locations/global/workloadIdentityPools/vault/providers/{identity}"
    request_token, request_url = (environ[name] for name in IDENTITY_REQUEST)
    ours = _ask(send, sleep, "GitHub", "check that the calling job grants id-token: write, then release again", "value", "GET",
                f"{request_url}&audience={urllib.parse.quote(f'https:{provider}', safe='')}",
                {"Authorization": f"bearer {request_token}"})
    return _ask(send, sleep, f"Google's identity {identity}",
                "check that `bkf vault setup` is applied for the bkf commit this repository pins, then release again", "access_token",
                "POST", EXCHANGE, {"Content-Type": "application/json"},
                json.dumps({"audience": provider, "grantType": "urn:ietf:params:oauth:grant-type:token-exchange",
                            "requestedTokenType": "urn:ietf:params:oauth:token-type:access_token",
                            "scope": "https://www.googleapis.com/auth/cloud-platform",
                            "subjectTokenType": "urn:ietf:params:oauth:token-type:jwt", "subjectToken": ours}).encode())


def released_values(content: object, release: str, environ: Mapping[str, str], send: vault_store.Send = vault_store.http_send,
                    sleep: Callable[[float], None] = time.sleep) -> dict[str, str]:
    vault = vault_section.parse(content)
    environment = next((entry for entry in vault.environments.values() if release in entry.releases), None) if vault else None
    if environment is None:
        raise VaultError(f"the vault section of bkf.json does not name {release} under releases: add it there with the folders it reads")
    store = Store(vault, environment.name, token=lambda: google_token(vault, release, environ, send, sleep), send=send,
                  clock=time.time, sleep=sleep, age=Path("age"))
    values: dict[str, str] = {}
    for folder in environment.releases[release]:
        found = store.read(folder)
        for value in found.values():
            mask(value)
        if not found:
            raise VaultError(f"the folder {folder} of {environment.name} holds no value in Google: put its values there with a "
                             f"rotation, or take it out of the releases of {release} in bkf.json")
        values |= found
    return values


def become(command: Sequence[str], environment: Mapping[str, str]) -> NoReturn:
    for number in SIGNALS_PYTHON_IGNORES:
        signal.signal(number, signal.SIG_DFL)
    os.execvpe(command[0], command, environment)


def _without_identity(environ: Mapping[str, str]) -> dict[str, str]:
    return {name: value for name, value in environ.items() if name not in IDENTITY_REQUEST}


def _wanted(given: str) -> tuple[dict, list]:
    try:
        wanted = json.loads(given)
    except ValueError:
        raise VaultError(f"standard input is not JSON: {WRITE_SHAPE}") from None
    if not isinstance(wanted, dict) or not wanted or set(wanted) - {"set", "remove"}:
        raise VaultError(WRITE_SHAPE)
    values, removed = wanted.get("set", {}), wanted.get("remove", [])
    if not isinstance(values, dict) or not isinstance(removed, list) or not all(isinstance(name, str) for name in removed):
        raise VaultError(WRITE_SHAPE)
    return values, removed


def _answer(store: Store, action: str, target: str, given: str) -> str:
    if action == "read":
        values = store.read(target)
        for value in values.values():
            mask(value)
        return json.dumps(values) + "\n"
    if action == "write":
        values, removed = _wanted(given)
        for value in values.values():
            if isinstance(value, str):
                mask(value)
        store.write(target, values, removed)
        print("".join(f"\nvault: changed {target}/{name}" for name in [*values, *removed]), flush=True)
        return ""
    if action == "state get":
        note = store.note(target)
        mask(note)
        return note
    mask(given)
    store.put_note(target, given)
    return ""


class _Call(socketserver.StreamRequestHandler):
    timeout = CALL_SECONDS

    def handle(self) -> None:
        line = self.rfile.readline()
        if not line.endswith(b"\n"):
            return
        try:
            answer = {"text": _answer(self.server.store, **json.loads(line))}
        except Exception as error:
            answer = {"error": vault_store.described(error)}
        self.wfile.write(json.dumps(answer).encode() + b"\n")


class _Service(socketserver.UnixStreamServer):
    def __init__(self, store: Store, folder: str) -> None:
        self.store = store
        # ext: the system limits a socket's address to about 100 characters, so it is named from its own folder.
        with contextlib.chdir(folder):
            super().__init__(vault_client.SOCKET, _Call)

    def handle_error(self, request: object, client_address: object) -> None:
        print(f"\nvault: a call of BKF_VAULT ended before its answer ({type(sys.exception()).__name__})", file=sys.stderr, flush=True)


def app_command(command: Sequence[str], environ: Mapping[str, str]) -> Callable[[Store], None]:
    def run(store: Store) -> None:
        with tempfile.TemporaryDirectory(prefix="bkf-vault-") as folder, _Service(store, folder) as service:
            program = Path(folder) / "vault"
            client = shlex.join([sys.executable, "-I", vault_client.__file__, folder])
            program.write_text(f'#!/bin/sh\nexec {client} "$@"\n', encoding="utf-8")
            program.chmod(0o700)
            process = subprocess.Popen(command, env={**_without_identity(environ), "BKF_VAULT": str(program)})

            def end_with_the_command() -> None:
                process.wait()
                service.shutdown()

            waiter = threading.Thread(target=end_with_the_command)
            waiter.start()
            try:
                service.serve_forever(COMMAND_POLL)
            except BaseException:
                process.kill()
                raise
            finally:
                waiter.join()
        if process.returncode:
            raise VaultError(f"it ended with exit {process.returncode}")

    return run


def push_credentials(environ: Mapping[str, str]) -> dict[str, str]:
    basic = base64.b64encode(f"x-access-token:{environ['GITHUB_TOKEN']}".encode()).decode()
    mask(basic)
    return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"http.{environ.get('GITHUB_SERVER_URL', GITHUB)}/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}"}


def _listed(title: str, lines: Sequence[str]) -> list[str]:
    return [title, "", *lines, ""] if lines else []


def summary(environment: vault_section.Environment, outcome: Outcome, create: str) -> str:
    created = bool(create and outcome.sealing_key)
    lines = [f"## Vault rotation of {environment.name}: {'failed' if outcome.failures else 'finished'}", ""]
    if outcome.sealing_key and environment.sealing_key is None:
        lines += _listed(f"Put this public key in bkf.json as `vault.environments.{environment.name}.sealing_key`, in a normal commit:",
                         [f"    {outcome.sealing_key}"])
    lines += _listed("Sealed values applied, with the fingerprint that `bkf vault seal` printed:",
                     [f"- `{applied.place}` `{applied.fingerprint}`" for applied in outcome.applied])
    confirmed = [place for place in outcome.changed if place not in outcome.unconfirmed]
    lines += _listed("Changed:", [f"- `{place}`" for place in confirmed] or ["Nothing that this run confirmed."])
    lines += _listed("Not confirmed: this run asked Google for these changes and could not confirm them, so each value may be the old "
                     "one or the new one:", [f"- `{place}`" for place in outcome.unconfirmed])
    if outcome.failures:
        lines += _listed("What failed:", [f"    {' '.join(failure.split())}" for failure in outcome.failures])
        first = ("Do not run it again yet: the next run would keep the late write named above. First have the owner compare that version "
                 "with the one before it in Google and, if it is the wrong one, add the right content as a new version. Then "
                 if outcome.applied_late else "Correct what is named above. Then ")
        if outcome.finished:
            again = "without parameters, because the app's command ended and they would run it twice"
        elif created:
            again = "with the same parameters except CREATE, because the environment now exists"
        else:
            again = "with the same parameters"
        lines += [f"{first}sign it again {again}: `bkf release {environment.rotation}`. It goes on from what this run left.", ""]
    return "\n".join(lines)


def rotation(content: object, release: str, age: Path, command: Sequence[str], environ: Mapping[str, str], clone: Path,
             send: vault_store.Send = vault_store.http_send, clock: Callable[[], float] = time.time,
             sleep: Callable[[float], None] = time.sleep) -> Outcome:
    vault = vault_section.parse(content)
    environment = next((entry for entry in vault.environments.values() if entry.rotation == release), None) if vault else None
    if environment is None:
        raise VaultError(f"the vault section of bkf.json does not name {release} as a rotation: add it there")
    store = Store(vault, environment.name, token=lambda: google_token(vault, release, environ, send, sleep), send=send, clock=clock,
                  sleep=sleep, age=age)
    create = environ.get("BKF_PARAM_CREATE", "")
    try:
        branch = vault_store.Branch(clone, clock, push_credentials(environ))
        outcome = vault_store.rotate(store, branch, app_command(command, environ), create)
    except vault_store.RunFailed as failure:
        outcome = failure.outcome
    except (Exception, KeyboardInterrupt) as error:
        reason = "the run was stopped before its end" if isinstance(error, KeyboardInterrupt) else vault_store.described(error)
        outcome = Outcome("", changed=list(store.written), unconfirmed=store.unconfirmed, failures=[reason])
    text = summary(environment, outcome, create)
    print(f"\n{text}", flush=True)
    if "GITHUB_STEP_SUMMARY" in environ:
        with Path(environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as file:
            file.write(text)
    for failure in outcome.failures:
        _report(failure)
    return outcome


def _report(problem: str) -> None:
    print(f"::error::release: {_escaped(problem)}", file=sys.stderr, flush=True)


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    match argv:
        case ["release", declaration, release, _, *_]:
            command = argv[3:]
        case ["rotate", age, declaration, release, _, *_]:
            command = argv[4:]
        case _:
            print(USAGE, file=sys.stderr)
            return 2
    try:
        content = json.loads(Path(declaration).read_bytes())
        if argv[0] == "rotate":
            environ = dict(environ)
            for name in IDENTITY_REQUEST:
                os.environ.pop(name, None)
            return 1 if rotation(content, release, Path(age), command, environ, Path.cwd()).failures else 0
        values = released_values(content, release, environ)
    except (VaultError, vault_section.SectionError) as error:
        _report(str(error))
        return 1
    become(command, _without_identity(environ) | values)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], os.environ))
