from __future__ import annotations

import base64
import binascii
import dataclasses
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import bkf_store
from security_rules import Finding, SecurityError, Settings, git, run
from security_tools import program

GITLEAKS_ERRORS = re.compile(r"\bERR\b|fatal:")
CONFIG = "[extend]\nuseDefault = true\n"
ALLOWLIST_KEYS = ("description", "paths", "regexes", "commits", "stopwords", "regexTarget", "condition")


def gitleaks_config(root: Path) -> str:
    try:
        repository = tomllib.loads((root / ".gitleaks.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return CONFIG
    except (OSError, ValueError) as error:
        raise SecurityError(f".gitleaks.toml cannot be read ({error}): fix it or delete it") from None
    lists = repository.get("allowlists", [])
    lists = [*(lists if isinstance(lists, list) else []), *([repository["allowlist"]] if isinstance(repository.get("allowlist"), dict) else [])]
    text = CONFIG
    for entry in lists:
        if not isinstance(entry, dict):
            continue
        text += "\n[[allowlists]]\n" + "".join(f"{key} = {json.dumps(entry[key])}\n" for key in ALLOWLIST_KEYS if key in entry)
    return text

ENV_NAME = re.compile(r"\.env([.-][\w. -]+)?|env\.local|[\w.-]+\.env|\.envrc|\.env_[\w.-]+|\.dev\.vars([.-][\w.-]+)?")
CODE_NAME = re.compile(r".*\.(js|mjs|cjs|ts|mts|tsx|jsx|py|json|ya?ml|toml|md|go|rb|swift|dart|kt|java|php|lock)")
SHELL_SUFFIX = ".sh"
TEMPLATE_NAME = re.compile(r".*[.-](example|sample|template|dist|defaults?)([.-].*)?")
SHELL_NAME = ".envrc"
SECRET_FILE_NAME = re.compile(r"([\w.-]+[.-])?(secrets?|credentials?)\.(json|ya?ml|toml|ini|txt)|[\w.-]+\.tfvars(\.json)?")
KEY_STORE_NAME = re.compile(r".+\.(p12|pfx|jks|keystore)")
HARMLESS_KEY_STORE = "debug.keystore"
PRUNED = {".git", "node_modules", "Pods", ".venv", "venv", ".dart_tool", ".pnpm-store", "DerivedData"}
NOT_MIRRORED = {".next", ".turbo", ".cache", "coverage", ".gradle", "build", "dist", "out", "target"}
NAME = r"[A-Za-z_][A-Za-z0-9_.-]*"
ASSIGNMENT = re.compile(rf"(?:export\s+)?({NAME})\s*(=|:\s)(.*)")
COMMENTED = re.compile(rf"#\s*(?:export\s+)?({NAME})=(.*)")
SHELL_EXPORT = re.compile(rf"(?:^|[\s;&|(])(?:(?:export|declare\s+-x|readonly|local)\s+)?({NAME})=(\"[^\"]*\"|'[^']*'|[^\s;&|)]*)")
BARE_NAME = re.compile(NAME)
ONE_TOKEN = re.compile(r"[^\s|()]+")
SHOWN_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
PUBLIC_PREFIX = re.compile(r"(NEXT_PUBLIC|VITE|EXPO_PUBLIC|REACT_APP|PUBLIC|NUXT_PUBLIC|GATSBY)_.+")
SENSITIVE_NAME = re.compile(
    r"secret|token|pass|pwd|credential|private|api_?key|key$|^key|_key_|otp|pin$|^pin|salt|dsn|auth|seed|cookie|"
    r"session|senha|cert|pat$|signing|webhook|(^|_)pw(_|$)", re.IGNORECASE)
SECRET_NAME = re.compile(
    r"secret|token|pass|pwd|credential|private|api_?key|key$|^key|_key_|otp|pin$|^pin|salt|dsn|seed|senha|pat$|(^|_)pw(_|$)",
    re.IGNORECASE)
CLEARLY_SECRET_NAME = re.compile(r"secret|passw|service_role|private_key|token|credential", re.IGNORECASE)
PLAIN_VALUE = re.compile(r"[a-z][a-z_-]{0,23}|[A-Z][A-Z_]{0,23}|[0-9]{1,8}|[0-9]{1,3}(\.[0-9]+){1,3}|true|false", re.ASCII)
WORDS = re.compile(r"(?:[a-z]+|[A-Z][a-z]*|[A-Z]+)(?:[A-Z][a-z]+)*(?:[_/.-](?:[a-z0-9]{1,12}|[A-Z][a-z]+|[A-Z0-9]{1,6})){0,3}",
                   re.ASCII)
PATH_OF_REFERENCES = re.compile(r"(?:\$\{?\w+\}?|/[\w.@-]*|:)+", re.ASCII)
PLACEHOLDER = re.compile(r"<[^>]*>|\[[^\]]*\]|\{[^}]*\}|your[_-]?\w*|x+|\*+|password|pass|secret|changeme", re.IGNORECASE)
TRIVIAL_VALUE = re.compile(r"[0-9]{1,8}|true|false", re.ASCII)
RELATIVE_FILE = re.compile(r"[\w.-]+(/[\w.-]+)+\.[a-z]{2,6}", re.ASCII)
URL = re.compile(r"[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+(:\d{1,5})?", re.IGNORECASE)
JWT = re.compile(r"eyJ[\w-]+\.(eyJ[\w-]+)\.[\w-]*")
NPM_TOKEN = re.compile(r"_auth(Token)?\s*=\s*(?![\"']?\$\{)\S+")
WEB_SCHEMES = {"http", "https", "ws", "wss"}
REFERENCE = re.compile(r"\$\{?\w+\}?|\$\(.*\)")
REFERENCE_INSIDE = re.compile(r"\$\{[^}]*\}|\$\([^)]*\)|\$\w+")
VAULT_REFERENCE = re.compile(r"(op|vault|infisical|doppler|sm|secretsmanager|ssm|akv|gcpsm)://", re.IGNORECASE)
CODE_NAME_PART = re.compile(r"(^|_)(pin|otp|code)(_|$)|passw|pwd", re.IGNORECASE)
LOCAL_HOSTS = {"localhost", "host.docker.internal", "10.0.2.2", "0.0.0.0", "::1"}
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
SHORTEST_PROOF = 12
LONGEST_PATH = 1024
LARGEST_MIRRORED = 256_000
LARGEST_READ = 1_000_000
SHOWN_SKIPPED = 3
CACHE_VERSION = 1
PRIVATE_KEY = b"PRIVATE KEY-----"
PUBLIC_BY_DESIGN = {"jwt", "jwt-base64", "gcp-api-key"}
RULES_PUBLIC_KEYS_MATCH = {*PUBLIC_BY_DESIGN, "generic-api-key"}

KEEP_OUT = ("keep it in the vault and have the command that needs it read it from there, or use a local service whose "
            "credentials are worth nothing")


@dataclasses.dataclass(frozen=True)
class Assignment:
    line: int
    name: str
    value: str


@dataclasses.dataclass(frozen=True)
class Unreadable:
    line: int


def _files(root: Path) -> Iterator[Path]:
    for folder, folders, names in os.walk(root):
        here = Path(folder)
        folders[:] = sorted(name for name in folders if name not in PRUNED and not (here / name / ".git").exists())
        for name in sorted(names):
            path = here / name
            if not path.is_symlink() or is_env_file(path) and path.is_file():
                yield path


def is_shell(name: str) -> bool:
    return name == SHELL_NAME or name.endswith(SHELL_SUFFIX)


def is_env_file(path: Path) -> bool:
    return bool(ENV_NAME.fullmatch(path.name)) and not CODE_NAME.fullmatch(path.name)


def _quoted(lines: list[str], start: int, first: str) -> tuple[str, int] | None:
    quote, text, index = first[0], first[1:], start
    while True:
        position, escaped = 0, False
        while position < len(text):
            character = text[position]
            if escaped:
                escaped = False
            elif character == "\\" and quote == '"':
                escaped = True
            elif character == quote:
                return text[:position], index
            position += 1
        index += 1
        if index >= len(lines):
            return None
        text += "\n" + lines[index]


def assignments(text: str, shell: bool = False) -> Iterator[Assignment | Unreadable]:
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        start = index
        index += 1
        if shell:
            code = line.split(" #", 1)[0] if not line.startswith("#") else line.lstrip("# ")
            for name, value in SHELL_EXPORT.findall(code):
                if not line.startswith("#") or ONE_TOKEN.fullmatch(value):
                    yield Assignment(start + 1, name, value.strip("\"'"))
            continue
        if not line or BARE_NAME.fullmatch(line):
            continue
        commented = COMMENTED.fullmatch(line)
        if commented:
            if ONE_TOKEN.fullmatch(commented[2].strip()) and commented[2].strip()[:1] not in ("'", '"', "`"):
                yield Assignment(start + 1, commented[1], commented[2].strip())
            continue
        if line.startswith("#"):
            continue
        match = ASSIGNMENT.fullmatch(line)
        if not match:
            yield Unreadable(start + 1)
            continue
        name, value = match[1], match[match.lastindex].strip()
        if value[:1] in ("'", '"', "`"):
            found = _quoted(lines, start, value)
            if found is None:
                yield Unreadable(start + 1)
                continue
            value, last = found
            index = last + 1
        elif value.startswith("-----BEGIN"):
            while "-----END" not in value.split("\n")[-1][5:] and index < len(lines):
                value += "\n" + lines[index]
                index += 1
            if "-----END" not in value.split("\n")[-1][5:]:
                yield Unreadable(start + 1)
                continue
        else:
            value = re.split(r"\s#", value, maxsplit=1)[0].strip()
        yield Assignment(start + 1, name, value)


def is_local_host(host: str | None) -> bool:
    if not host:
        return False
    if host in LOCAL_HOSTS or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private and not address.is_link_local


def _url(value: str) -> tuple[str | None, bool] | None:
    if not URL.fullmatch(value) or any(mark in value for mark in (";", ",", "{", "}", "\"", "'")):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        login = parts.password is not None
    except ValueError:
        return None
    origin = not login and "@" not in parts.netloc and parts.path in ("", "/") and not parts.query and not parts.fragment
    return host, origin


def _hosts(value: str) -> list[str | None]:
    found: list[str | None] = []
    for url in URL.findall(value):
        try:
            found.append(urlsplit(url.rstrip("\"',;")).hostname)
        except ValueError:
            found.append(None)
    if HOST.fullmatch(value):
        found.append(value.split(":")[0])
    return found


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


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host in LOCAL_HOSTS or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _remote_login(value: str) -> bool:
    for url in URL.findall(value):
        try:
            parts = urlsplit(url)
            password, host = parts.password, parts.hostname
        except ValueError:
            continue
        if password and not REFERENCE.fullmatch(password) and not PLACEHOLDER.fullmatch(password) and host and ("." in host or ":" in host) and not is_loopback(host):
            return True
    return False


def _key_material(value: str) -> bool:
    claims = _claims(value)
    service = claims.get("role") == "service_role" and claims.get("iss") != "supabase-demo"
    return "PRIVATE KEY-----" in value or value.startswith("sb_secret_") or service


def always_secret(value: str) -> bool:
    return _key_material(value) or _remote_login(value)


def _harmless_url(value: str) -> bool | None:
    url = _url(value)
    if url is None:
        return None
    host, origin = url
    if is_loopback(host):
        return True
    scheme = value.split(":", 1)[0].lower()
    return origin and scheme in WEB_SCHEMES and bool(host) and ("." in host or is_local_host(host))


def _existing_path(value: str) -> bool:
    if len(value) > LONGEST_PATH or not value.startswith(("/", "./", "../", "~/")):
        return False
    try:
        return Path(value).expanduser().exists()
    except (OSError, ValueError):
        return False


def _without_references(value: str) -> str:
    return REFERENCE_INSIDE.sub("", value)


def proves_itself_harmless(name: str, value: str) -> bool:
    if VAULT_REFERENCE.match(value) or value.startswith("$") and PATH_OF_REFERENCES.fullmatch(value) and \
            not SENSITIVE_NAME.search(name) or value and not _without_references(value).strip(":@/.-_ "):
        return True
    if "$" in value and not _remote_login(value):
        value = REFERENCE_INSIDE.sub("x", value)
    if "," in value and "\n" not in value:
        return all(proves_itself_harmless(name, part.strip()) for part in value.split(","))
    if not value or _claims(value).get("iss") == "supabase-demo":
        return True
    if TRIVIAL_VALUE.fullmatch(value) and not CODE_NAME_PART.search(name):
        return True
    harmless = _harmless_url(value)
    if harmless is not None:
        return harmless
    if "\n" in value:
        return False
    if SENSITIVE_NAME.search(name):
        return not SECRET_NAME.search(name) and bool(PLAIN_VALUE.fullmatch(value))
    if PLAIN_VALUE.fullmatch(value) or RELATIVE_FILE.fullmatch(value) or len(value) <= 40 and WORDS.fullmatch(value):
        return True
    host = value.rsplit(":", 1)[0]
    return is_local_host(host) or _existing_path(value)


def _committed(root: Path, tree: str, value: str) -> bool:
    if len(value) < SHORTEST_PROOF or "\n" in value:
        return False
    found = git(root, "grep", "-zlIFw", "-f", "-", tree, "--", ".", ok=(0, 1), text=value + "\n").split("\0")
    names = [Path(item.split(":", 1)[1]) for item in found if ":" in item]
    return any(not is_env_file(name) or TEMPLATE_NAME.fullmatch(name.name) for name in names)


def _template_values(root: Path, tree: str) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for name in git(root, "ls-tree", "-r", "-z", "--name-only", tree).split("\0"):
        if name and is_env_file(Path(name)) and TEMPLATE_NAME.fullmatch(Path(name).name):
            text = git(root, "show", f"{tree}:{name}")
            found |= {(item.name, item.value) for item in assignments(text, is_shell(Path(name).name))
                      if isinstance(item, Assignment)}
    return found


def judge(settings: Settings, name: str, value: str, template: bool) -> str | None:
    if template:
        return "committed-credential" if always_secret(value) else None
    if name in settings.public:
        return "public-secret" if always_secret(value) else None
    if PUBLIC_PREFIX.fullmatch(name):
        clearly = CLEARLY_SECRET_NAME.search(name) and not proves_itself_harmless(name, value)
        return "public-secret" if always_secret(value) or clearly else None
    if name in settings.local:
        if _key_material(value):
            return "secret-on-disk"
        return "local-points-outside" if any(not is_local_host(host) for host in _hosts(value)) or _remote_login(value) else None
    if always_secret(value):
        return "secret-on-disk"
    return None if proves_itself_harmless(name, value) else "unproven"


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
        "is committed with a credential for another machine or a private key",
        "replace the credential, then leave the value empty in the committed file",
    ),
}


def _shown(settings: Settings, item: Assignment) -> str:
    named = SHOWN_NAME.fullmatch(item.name) or item.name in settings.local | settings.public
    return item.name if named else f"line {item.line}"


def _read(path: Path) -> str | None:
    try:
        content = path.read_bytes()
    except OSError:
        return None
    for encoding in ("utf-8-sig", "utf-16") if content[:2] not in (b"\xff\xfe", b"\xfe\xff") else ("utf-16",):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def _env_findings(root: Path, settings: Settings, where: str, path: Path, tree: str, tracked: bool,
                  templates: set[tuple[str, str]]) -> tuple[list[Finding], dict[int, Assignment | None]]:
    text = _read(path)
    if text is None:
        return [Finding("unreadable-file", where, path.name, "cannot be read as text",
                        "make it readable, or delete it if nothing uses it")], {}
    findings: list[Finding] = []
    lines: dict[int, Assignment | None] = {}
    template = bool(TEMPLATE_NAME.fullmatch(path.name)) and tracked
    for item in assignments(text, is_shell(path.name)):
        if isinstance(item, Unreadable):
            findings.append(Finding("unreadable-line", where, f"line {item.line}",
                                    f"line {item.line} is not NAME=value, so nothing can say what it holds",
                                    "write it as NAME=value, with a closed quote, or delete it"))
            continue
        rule = judge(settings, item.name, item.value, template)
        if rule == "unproven":
            known = (item.name, item.value) in templates or _committed(root, tree, item.value)
            rule = None if known else "secret-on-disk"
        shown = _shown(settings, item)
        for line in range(item.line, item.line + item.value.count("\n") + 1):
            lines[line] = None if rule else item
        if rule:
            message, fix = ENV_MESSAGES[rule]
            findings.append(Finding(rule, where, shown, f"{shown} {message}", fix))
    return findings, lines


def _gitleaks_report(root: Path, command: list[str], text: str | None = None) -> list[dict[str, object]]:
    with tempfile.NamedTemporaryFile("w", suffix=".toml", prefix="bkf-gitleaks.") as config:
        config.write(gitleaks_config(root))
        config.flush()
        report = run([program("gitleaks"), *command, "--config", config.name, "--gitleaks-ignore-path", str(root), "--ignore-gitleaks-allow",
                      "--no-banner", "--log-level", "error", "--redact", "--report-format", "json", "--report-path", "-",
                      "--exit-code", "0"], root, text=text, errors=GITLEAKS_ERRORS)
    try:
        found = json.loads(report or "[]")
    except ValueError:
        raise SecurityError("gitleaks gave a report that is not JSON") from None
    return found if isinstance(found, list) else []


def _cache_file(root: Path) -> Path:
    return Path(bkf_store.store_dir()) / "secrets" / f"{hashlib.sha256(str(root).encode()).hexdigest()[:16]}.json"


def _cache_key(root: Path) -> str:
    try:
        ignored = (root / ".gitleaksignore").read_bytes()
    except OSError:
        ignored = b""
    return hashlib.sha256(f"{CACHE_VERSION}\n{gitleaks_config(root)}\n".encode() + ignored).hexdigest()


def _load_cache(root: Path, key: str) -> dict[str, list[object]]:
    try:
        cache = json.loads(_cache_file(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cache.get("files", {}) if isinstance(cache, dict) and cache.get("key") == key else {}


def _save_cache(root: Path, key: str, files: dict[str, list[object]]) -> None:
    path = _cache_file(root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump({"key": key, "files": files}, output)
        os.replace(temporary, path)
    except OSError:
        pass


def _stamp(path: Path) -> list[int] | None:
    try:
        status = path.stat()
    except OSError:
        return None
    return [status.st_size, status.st_mtime_ns, status.st_ino]


def _shape_finding(where: str, entry: dict[str, object]) -> Finding:
    if not entry["StartLine"]:
        return Finding("key-on-disk", where, Path(where).name, "holds a private key",
                       f"{KEEP_OUT}, then delete this file; if the key is in use, replace it")
    return Finding("credential-in-file", where, f"{entry['RuleID']}:{entry['StartLine']}",
                   f"line {entry['StartLine']} has the shape of a credential ({entry['RuleID']})",
                   f"{KEEP_OUT}, then delete it from this file; if it is real, replace it at its provider")


def _scan_files(root: Path, files: list[tuple[str, Path]]) -> dict[str, list[dict[str, object]]]:
    found: dict[str, list[dict[str, object]]] = {where: [] for where, _ in files}
    if not files:
        return found
    with tempfile.TemporaryDirectory(prefix="bkf-secrets.") as directory:
        mirror = Path(directory).resolve()
        for where, path in files:
            target = mirror / where
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(path.resolve())
        for entry in _gitleaks_report(root, ["dir", str(mirror), "--follow-symlinks",
                                             "--max-target-megabytes", str(LARGEST_READ // 1_000_000)]):
            linked = Path(str(entry.get("SymlinkFile") or entry["File"]))
            try:
                where = linked.relative_to(mirror).as_posix()
            except ValueError:
                continue
            if where in found:
                found[where].append({key: entry[key] for key in ("RuleID", "StartLine")})
    return found


def _private_key(path: Path) -> bool:
    try:
        with open(path, "rb") as file:
            return PRIVATE_KEY in file.read(LARGEST_READ)
    except OSError:
        return False


def _kept(where: str, entry: dict[str, object]) -> bool:
    if entry["RuleID"] in PUBLIC_BY_DESIGN:
        return False
    return entry["RuleID"] not in RULES_PUBLIC_KEYS_MATCH or bool(SECRET_FILE_NAME.fullmatch(Path(where).name))


def on_disk(root: Path, settings: Settings, base: str | None, notes: list[str] | None = None) -> list[Finding]:
    tracked = set(git(root, "ls-files", "-z").split("\0")) - {""}
    tree = base or ("HEAD" if git(root, "rev-parse", "-q", "--verify", "HEAD", ok=(0, 1)).strip() else None)
    templates = _template_values(root, tree) if tree else set()
    key = _cache_key(root)
    cache = _load_cache(root, key)
    kept: dict[str, list[object]] = {}
    findings: list[Finding] = []
    env_lines: dict[str, dict[int, Assignment | None]] = {}
    to_scan: list[tuple[str, Path]] = []
    too_large: list[str] = []
    for path in _files(root):
        where = path.relative_to(root).as_posix()
        if is_env_file(path) and path.exists():
            found, env_lines[where] = _env_findings(root, settings, where, path, tree or "HEAD", where in tracked, templates)
            findings += found
            if not any(finding.rule == "unreadable-file" for finding in found):
                to_scan.append((where, path))
        elif KEY_STORE_NAME.fullmatch(path.name) and path.name != HARMLESS_KEY_STORE:
            findings.append(Finding("key-on-disk", where, path.name, "is a key store kept in the repository folder",
                                    f"{KEEP_OUT}, then delete this file"))
        elif path.name == ".npmrc" and NPM_TOKEN.search(_read(path) or ""):
            findings.append(Finding("credential-in-file", where, "_authToken", "holds a registry token written out",
                                    "write _authToken=${NPM_TOKEN} and keep the token in the vault"))
        elif where not in tracked:
            stamp = _stamp(path)
            if stamp is None:
                continue
            if stamp[0] > LARGEST_READ:
                too_large.append(where)
            elif cache.get(where, [None])[0] == stamp:
                kept[where] = cache[where]
            elif stamp[0] > LARGEST_MIRRORED or NOT_MIRRORED & set(Path(where).parts[:-1]):
                kept[where] = [stamp, [{"RuleID": "private-key", "StartLine": 0}] if _private_key(path) else []]
            else:
                to_scan.append((where, path))
    for where, entries in _scan_files(root, to_scan).items():
        if where in env_lines:
            findings += _env_shapes(settings, where, env_lines[where], entries)
        else:
            kept[where] = [_stamp(root / where), entries]
    _save_cache(root, key, kept)
    findings += [_shape_finding(where, entry) for where, (_, entries) in sorted(kept.items()) for entry in entries
                 if _kept(where, entry)]
    if too_large and notes is not None:
        notes.append(f"{len(too_large)} files that git does not track are over {LARGEST_READ // 1_000_000} MB, so they "
                     f"were not read: {', '.join(too_large[:SHOWN_SKIPPED])}{' and more' if len(too_large) > SHOWN_SKIPPED else ''}")
    return findings


def _env_shapes(settings: Settings, where: str, lines: dict[int, Assignment | None],
                entries: list[dict[str, object]]) -> list[Finding]:
    findings: list[Finding] = []
    for entry in entries:
        if not _kept(where, entry):
            continue
        line = int(entry["StartLine"])  # type: ignore[call-overload]
        if line in lines and lines[line] is None:
            continue
        item = lines.get(line)
        shown = _shown(settings, item) if item else f"line {line}"
        findings.append(Finding("credential-shape", where, shown, f"{shown} has the shape of a real credential",
                                f"replace it at its provider, then {KEEP_OUT}"))
    return findings


def in_staged(root: Path) -> list[Finding]:
    merging = git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD", ok=(0, 1)).strip()
    if merging:
        return []
    return [
        Finding("credential-staged", str(entry["File"]), f"{entry['RuleID']}:{entry['StartLine']}",
                f"line {entry['StartLine']} about to be committed has the shape of a credential ({entry['RuleID']})",
                f"take it out of the file and {KEEP_OUT}; if it is not a credential, add its fingerprint to .gitleaksignore")
        for entry in _gitleaks_report(root, ["git", "--pre-commit", "--staged", "."])
        if entry["RuleID"] not in PUBLIC_BY_DESIGN
    ]


def in_commits(root: Path, base: str | None) -> list[Finding]:
    if not git(root, "rev-parse", "-q", "--verify", "HEAD", ok=(0, 1)).strip():
        return []
    span = f"{base}..HEAD" if base else "HEAD"
    found = _gitleaks_report(root, ["git", "--log-opts", f"{span} --", "."])
    findings = [
        Finding("credential-in-commit", str(entry["File"]), f"{str(entry['Commit'])[:12]}:{entry['RuleID']}:{entry['StartLine']}",
                f"line {entry['StartLine']} of commit {str(entry['Commit'])[:12]} has the shape of a credential ({entry['RuleID']})",
                "if it is real, replace it at its provider: deleting the line leaves it in the history; if it is not, add its "
                f"fingerprint to .gitleaksignore: {entry['Fingerprint']}")
        for entry in found if entry["RuleID"] not in PUBLIC_BY_DESIGN
    ]
    seen = {finding.path for finding in findings}
    return findings + [finding for finding in _in_result(root, base) if finding.path not in seen]


def _allowed_paths(root: Path) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    for block in gitleaks_config(root).split("[[allowlists]]")[1:]:
        for line in block.splitlines():
            if line.startswith("paths = "):
                patterns += [re.compile(item) for item in json.loads(line[len("paths = "):])]
    return patterns


def _ignored_files(root: Path) -> set[tuple[str, str]]:
    try:
        lines = (root / ".gitleaksignore").read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    parts = [line.strip().split(":") for line in lines if line.strip() and not line.startswith("#")]
    return {(part[-3], part[-2]) for part in parts if len(part) >= 3}


def _added_lines(root: Path, parent: str, merge: str, name: str) -> set[int]:
    diff = git(root, "diff", "--no-color", "--no-ext-diff", "-U0", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/",
               parent, merge, "--", f":(literal){name}")
    added: set[int] = set()
    for match in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE):
        start, count = int(match[1]), int(match[2] if match[2] is not None else 1)
        added |= set(range(start, start + count))
    return added


def _in_result(root: Path, base: str | None) -> list[Finding]:
    span = f"{base}..HEAD" if base else "HEAD"
    merges = git(root, "rev-list", "--merges", span, "--").split()
    allowed = _allowed_paths(root)
    ignored = _ignored_files(root)
    findings = []
    for merge in merges:
        parents = git(root, "rev-list", "--parents", "-n", "1", merge).split()[1:]
        touched = set.intersection(*(set(git(root, "diff", "--name-only", "--no-renames", "-z", parent, merge, "--")
                                         .split("\0")) - {""} for parent in parents))
        touched = {name for name in touched if not any(pattern.search(name) for pattern in allowed)}
        present = [name for name in sorted(touched)
                   if git(root, "cat-file", "-t", f"{merge}:{name}", ok=(0, 1, 128)).strip() == "blob"]
        if not present:
            continue
        with tempfile.TemporaryDirectory(prefix="bkf-merge.") as directory:
            mirror = Path(directory).resolve()
            for name in present:
                target = mirror / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(subprocess.run(["git", "-C", str(root), "cat-file", "blob", f"{merge}:{name}"],
                                                  capture_output=True, check=True).stdout)
            found = _gitleaks_report(root, ["dir", str(mirror)])
            for entry in found:
                if entry["RuleID"] in PUBLIC_BY_DESIGN:
                    continue
                where = Path(str(entry["File"])).resolve().relative_to(mirror).as_posix()
                line = int(entry["StartLine"])
                if (where, str(entry["RuleID"])) in ignored or line not in _added_lines(root, parents[0], merge, where):
                    continue
                text = (mirror / where).read_text(encoding="utf-8", errors="replace").splitlines()[line - 1]
                digest = hashlib.sha256(text.encode()).hexdigest()[:12]
                findings.append(Finding(
                    "credential-in-commit", where, f"{merge[:12]}:{entry['RuleID']}:{digest}",
                    f"merge commit {merge[:12]} brings, at line {line}, the shape of a credential ({entry['RuleID']})",
                    "if it is real, replace it at its provider; if it is not, add the file to an allowlist of .gitleaks.toml"))
    return findings
