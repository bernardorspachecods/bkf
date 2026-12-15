from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

from security_rules import Finding, Settings, git, run
from security_tools import program

ENV_NAME = re.compile(r"(\.env(\..+)?|.+\.env|\.envrc|\.dev\.vars(\..+)?)")
KEY_NAME = re.compile(r".+\.(pem|key|p8)")
KEY_STORE_NAME = re.compile(r".+\.(p12|pfx|jks|keystore)")
HARMLESS_KEY_STORE = "debug.keystore"
PRUNED = {".git", "node_modules", "Pods", ".venv", "venv", ".dart_tool", ".pnpm-store", "DerivedData"}
ASSIGNMENT = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.]*)\s*=(.*)")
PUBLIC_PREFIX = re.compile(r"(NEXT_PUBLIC|VITE|EXPO_PUBLIC|REACT_APP|PUBLIC|NUXT_PUBLIC|GATSBY)_.+")
SENSITIVE_NAME = re.compile(r"secret|token|passw|pwd|passphrase|credential|private|api_?key|_key$|^key$|otp|_pin$|salt|dsn",
                            re.IGNORECASE)
CLEARLY_SECRET_NAME = re.compile(r"secret|passw|service_role|private_key", re.IGNORECASE)
PLAIN_VALUE = re.compile(r"[a-z][a-z_-]{0,23}|[A-Z][A-Z_]{0,23}|[0-9]{1,8}|[0-9]{1,3}(\.[0-9]+){1,3}|true|false", re.ASCII)
RELATIVE_FILE = re.compile(r"[\w.-]+(/[\w.-]+)+\.[a-z]{2,6}", re.ASCII)
URL = re.compile(r"[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
JWT = re.compile(r"eyJ[\w-]+\.(eyJ[\w-]+)\.[\w-]*")
LOCAL_HOSTS = {"localhost", "host.docker.internal", "10.0.2.2", "0.0.0.0", "::1"}
SHORTEST_PROOF = 12
LARGEST_KEY = 100_000
RULES_PUBLIC_KEYS_MATCH = {"jwt", "jwt-base64", "generic-api-key", "gcp-api-key"}

KEEP_OUT = ("keep it in the vault and have the command that needs it read it from there, or use a local service whose "
            "credentials are worth nothing")


def _files(root: Path) -> Iterator[Path]:
    for folder, folders, names in os.walk(root):
        here = Path(folder)
        folders[:] = sorted(name for name in folders if name not in PRUNED and not (here / name / ".git").exists())
        yield from (here / name for name in sorted(names))


def assignments(text: str) -> Iterator[tuple[int, str, str]]:
    lines = text.splitlines()
    number = 0
    while number < len(lines):
        start = number
        match = ASSIGNMENT.fullmatch(lines[number])
        number += 1
        if not match:
            continue
        name, value = match[1], match[2].strip()
        quote = value[:1]
        if quote in ("'", '"', "`"):
            while value.count(quote) < 2 and number < len(lines):
                value += "\n" + lines[number]
                number += 1
            end = value.find(quote, 1)
            value = value[1:end] if end > 0 else value[1:]
        else:
            value = re.split(r"(?:^|\s)#", value, maxsplit=1)[0].strip()
        yield start + 1, name, value


def is_local_host(host: str | None) -> bool:
    if not host:
        return False
    if host in LOCAL_HOSTS or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _hosts(value: str) -> list[str | None]:
    found: list[str | None] = []
    for url in URL.findall(value):
        try:
            found.append(urlsplit(url.rstrip("\"',")).hostname)
        except ValueError:
            found.append(None)
    return found


def _is_origin(value: str) -> bool:
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme in ("http", "https", "ws", "wss") and "@" not in parts.netloc and parts.path in ("", "/") \
        and not parts.query and not parts.fragment


def _claims(value: str) -> dict[str, object]:
    match = JWT.fullmatch(value)
    if not match:
        return {}
    body = match[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, binascii.Error):
        return {}
    return claims if isinstance(claims, dict) else {}


def proves_itself_harmless(name: str, value: str) -> bool:
    if not value:
        return True
    if _claims(value).get("iss") == "supabase-demo":
        return True
    hosts = _hosts(value)
    if hosts:
        return all(is_local_host(host) for host in hosts) or _is_origin(value)
    if SENSITIVE_NAME.search(name):
        return False
    if PLAIN_VALUE.fullmatch(value) or is_local_host(value.rsplit(":", 1)[0]):
        return True
    if RELATIVE_FILE.fullmatch(value):
        return True
    return value.startswith(("/", "./", "../", "~/")) and Path(value).expanduser().exists()


def _is_in_git(root: Path, value: str) -> bool:
    if len(value) < SHORTEST_PROOF or "\n" in value:
        return False
    return bool(git(root, "grep", "-lIFw", "-f", "-", ok=(0, 1), text=value + "\n").strip())


def _template_values(root: Path, tracked: set[str]) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for name in tracked:
        path = root / name
        if ENV_NAME.fullmatch(path.name) and path.is_file():
            found |= {(variable, value) for _, variable, value in assignments(_text(path))}
    return found


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _scan_shapes(root: Path, lines: list[str]) -> set[int]:
    if not lines:
        return set()
    report = run([program("gitleaks"), "stdin", "--no-banner", "--log-level", "error", "--redact", "--report-format", "json",
                  "--report-path", "-", "--exit-code", "0"], root, text="\n".join(lines) + "\n")
    return {entry["StartLine"] for entry in json.loads(report or "[]") if entry["RuleID"] not in RULES_PUBLIC_KEYS_MATCH}


def _judge(root: Path, settings: Settings, name: str, value: str, templates: set[tuple[str, str]],
           tracked: bool) -> str | None:
    claims = _claims(value)
    public = name in settings.public or bool(PUBLIC_PREFIX.fullmatch(name))
    if public and (CLEARLY_SECRET_NAME.search(name) or claims.get("role") == "service_role"):
        return "public-secret"
    if public or proves_itself_harmless(name, value):
        return None
    if tracked:
        return "committed-credential" if _has_remote_login(value) or claims.get("role") == "service_role" else None
    if name in settings.local:
        return "local-points-outside" if any(not is_local_host(host) for host in _hosts(value)) else None
    if (name, value) in templates or _is_in_git(root, value):
        return None
    return "secret-on-disk"


def _has_remote_login(value: str) -> bool:
    for url in URL.findall(value):
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        if parts.password and "." in (parts.hostname or "") and not is_local_host(parts.hostname):
            return True
    return False


ENV_MESSAGES = {
    "secret-on-disk": (
        "holds a value that nothing proves worthless",
        f"if it is a credential, {KEEP_OUT}; if it is worthless, commit it as the default in the env example file, or "
        "declare the variable in security.local or security.public of bkf.json",
    ),
    "local-points-outside": (
        "is declared local and points at another machine",
        f"point it at localhost; if it must reach that machine, {KEEP_OUT}",
    ),
    "public-secret": (
        "is a secret under a name that is built into what the browser or the app receives",
        "rename it without the public prefix, read it only on the server, and replace the secret, which may already be out",
    ),
    "committed-credential": (
        "is committed with a credential for another machine",
        "replace the credential, then leave the value empty in the committed file",
    ),
}


def on_disk(root: Path, settings: Settings) -> list[Finding]:
    tracked = set(git(root, "ls-files", "-z").split("\0")) - {""}
    templates = _template_values(root, tracked)
    findings: list[Finding] = []
    to_scan: list[tuple[str, str, str]] = []
    for path in _files(root):
        where = path.relative_to(root).as_posix()
        if ENV_NAME.fullmatch(path.name):
            for _, name, value in assignments(_text(path)):
                rule = _judge(root, settings, name, value, templates, where in tracked)
                if rule:
                    message, fix = ENV_MESSAGES[rule]
                    findings.append(Finding(rule, where, name, f"{name} {message}", fix))
                elif where not in tracked and value and "\n" not in value and not _is_in_git(root, value):
                    to_scan.append((where, name, value))
        elif _is_key(path):
            findings.append(Finding("key-on-disk", where, path.name, "is a private key kept in the repository folder",
                                    f"{KEEP_OUT}, then delete this file"))
    for line in _scan_shapes(root, [f"{name}={value}" for _, name, value in to_scan]):
        where, name, _ = to_scan[line - 1]
        findings.append(Finding("credential-shape", where, name, f"{name} has the shape of a real credential",
                                f"replace it at its provider, then {KEEP_OUT}"))
    return findings


def _is_key(path: Path) -> bool:
    if KEY_STORE_NAME.fullmatch(path.name):
        return path.name != HARMLESS_KEY_STORE
    if not KEY_NAME.fullmatch(path.name) or path.stat().st_size > LARGEST_KEY:
        return False
    return "PRIVATE KEY-----" in _text(path)


def in_commits(root: Path, base: str | None) -> list[Finding]:
    if not git(root, "rev-parse", "-q", "--verify", "HEAD", ok=(0, 1)).strip():
        return []
    command = [program("gitleaks"), "git", "--no-banner", "--log-level", "error", "--redact", "--report-format", "json",
               "--report-path", "-", "--exit-code", "0"]
    command += ["--log-opts", f"{base}..HEAD" if base else "HEAD"]
    report = run([*command, "."], root)
    return [
        Finding("credential-in-commit", entry["File"], f"{entry['RuleID']}:{entry['StartLine']}",
                f"line {entry['StartLine']} of commit {entry['Commit'][:12]} has the shape of a credential ({entry['RuleID']})",
                "if it is real, replace it at its provider: deleting the line leaves it in the history; if it is not, add its "
                f"fingerprint to .gitleaksignore: {entry['Fingerprint']}")
        for entry in json.loads(report or "[]")
    ]
