from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

import bkf_help
import merge_git
from bkf_common import DECLARATION_NAME, OFF_KEY
from credential_stores import AUDITED, CLOUDFLARE, GCLOUD

SECTION = "prod"
VERSION = 1
REF = re.compile(r"[a-z0-9]{20}")
EXAMPLE = '"prod": {"version": 1, "supabase_refs": ["<20-char Supabase project ref>"]}'
CLI_SECONDS = 30
TOKENS = tuple(name for service in AUDITED for name in service.tokens)
NOT_INSTALLED = 127
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2


class ProdError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Prod:
    supabase_refs: tuple[str, ...]


def _strings(value: object, where: str, pattern: re.Pattern[str], shape: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and pattern.fullmatch(item) for item in value):
        raise ProdError(f"{DECLARATION_NAME}: {where} must be a list of {shape}")
    if len(set(value)) != len(value):
        raise ProdError(f"{DECLARATION_NAME}: {where} names something twice: keep each once")
    return tuple(value)


def _keys(entry: object, where: str, required: set[str], optional: set[str] = frozenset()) -> dict:
    if not isinstance(entry, dict):
        raise ProdError(f"{DECLARATION_NAME}: {where} must be an object")
    missing, unknown = sorted(required - set(entry)), sorted(set(entry) - required - optional)
    if missing or unknown:
        allowed = ", ".join(sorted(required | optional))
        raise ProdError(f"{DECLARATION_NAME}: {where} " + (f"lacks {', '.join(missing)}" if missing else
                        f"has unknown keys {', '.join(unknown)}") + f"; its keys are {allowed}")
    return entry


def parse(content: object) -> Prod | None:
    if not isinstance(content, dict) or SECTION not in content:
        return None
    entry = content[SECTION]
    if isinstance(entry, dict) and OFF_KEY in entry:
        reason = entry[OFF_KEY]
        if set(entry) != {OFF_KEY} or not isinstance(reason, str) or not reason.strip():
            raise ProdError(f'{DECLARATION_NAME}: prod must be {{"off": "<reason>"}} with a non-empty reason')
        return None
    entry = _keys(entry, SECTION, {"version"}, {"supabase_refs"})
    if entry["version"] != VERSION:
        raise ProdError(f"{DECLARATION_NAME}: prod.version must be {VERSION}; the section is {EXAMPLE}")
    refs = _strings(entry.get("supabase_refs", []), "prod.supabase_refs", REF,
                    "Supabase project refs (20 lowercase letters and digits)")
    return Prod(refs)


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(root), *arguments],
                          capture_output=True, text=True, check=False)


def committed(root: Path) -> Prod | None:
    shown = _git(root, "show", f"HEAD:{DECLARATION_NAME}")
    if shown.returncode != 0:
        return None
    try:
        return parse(json.loads(shown.stdout))
    except ValueError as error:
        if isinstance(error, ProdError):
            raise
        raise ProdError(f"{DECLARATION_NAME} at HEAD is not readable JSON: {error}") from None


def _root(directory: str | Path | None) -> Path:
    top = merge_git.toplevel(directory or os.getcwd())
    if top is None:
        raise ProdError("run it inside a git repository")
    return Path(top).resolve()


Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _cli(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=CLI_SECONDS, check=False, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return subprocess.CompletedProcess(command, NOT_INSTALLED, "", f"{command[0]} is not installed")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 124, "", f"no answer within {CLI_SECONDS} seconds")


SIGNED_OUT = {
    "vercel": ("Logged out", "No existing credentials found"),
    "railway": ("Unauthorized", "not logged in", "Please login"),
}


def _whoami(cli: Runner, program: str) -> list[str]:
    done = cli([program, "whoami"])
    text = f"{done.stdout}\n{done.stderr}"
    if done.returncode == NOT_INSTALLED or done.returncode != 0 and any(mark in text for mark in SIGNED_OUT[program]):
        return []
    if done.returncode == 0:
        return [f"{program} has a session open: run `{program} logout`; its token reaches Production from this Mac"]
    return [f"{program} whoami could not say whether a session is open ({text.strip()[-200:]}): run `{program} logout`, "
            "or run this again when it answers"]


def _supabase(cli: Runner, home: Path) -> list[str]:
    found = []
    stored = cli(["security", "find-generic-password", "-s", "Supabase CLI"])
    if stored.returncode == 0:
        found.append("the Supabase CLI keeps a token in the login keychain: run `supabase logout` for each profile "
                     "that signed in; its token reaches Production from this Mac")
    elif stored.returncode not in (44, NOT_INSTALLED):
        found.append(f"the keychain could not say whether the Supabase CLI keeps a token ({stored.stderr.strip()[-200:]})")
    if (home / ".supabase" / "access-token").exists():
        found.append(f"the Supabase CLI keeps a token in {home / '.supabase' / 'access-token'}: run `supabase logout`")
    return found


def _column(header: str, title: str) -> tuple[int, int]:
    found = re.search(rf"(?<!\S){title}(?:\s+|$)", header)
    if found is None:
        raise ProdError(f"infisical profile list printed no {title} column: check `infisical --version`")
    following = re.search(r"\S", header[found.end():])
    return found.start(), found.end() + following.start() if following else len(header) + 10_000


def infisical_sessions(listing: str) -> list[str]:
    lines = [line for line in listing.splitlines() if line.strip()]
    header = next((line for line in lines if re.search(r"(?<!\S)SESSION(?!\S)", line)), None)
    if header is None:
        raise ProdError("infisical profile list printed no SESSION column: check `infisical --version`")
    name, session = _column(header, "NAME"), _column(header, "SESSION")
    open_ = []
    for line in lines[lines.index(header) + 1:]:
        state = line[session[0]:session[1]].strip()
        if state != "none":
            open_.append(line[name[0]:name[1]].strip() or line.strip())
    return open_


NO_INFISICAL_PROFILES = "No login profiles found"


def _infisical(cli: Runner) -> list[str]:
    done = cli(["infisical", "profile", "list"])
    if done.returncode == NOT_INSTALLED:
        return []
    if done.returncode != 0:
        return [f"infisical profile list failed ({done.stderr.strip()[-200:]}): run `infisical logout --all`"]
    if NO_INFISICAL_PROFILES in f"{done.stdout}\n{done.stderr}":
        return []
    try:
        names = infisical_sessions(done.stdout)
    except ProdError as error:
        return [str(error)]
    return [f"the Infisical profile {name} has a session open: run `infisical logout --profile {name}`" for name in names]


@dataclasses.dataclass(frozen=True)
class CloudflareCli:
    program: str
    suffixes: tuple[str, ...]
    close_default: str
    close_profile: str

    def close(self, profile: str) -> str:
        return self.close_default if profile == "default" else f"{self.close_profile} {shlex.quote(profile)}"


CLOUDFLARE_CLIS = {
    ".wrangler": CloudflareCli("wrangler", (".toml", ".enc"), "npx wrangler logout", "npx wrangler auth delete"),
    "cloudflare": CloudflareCli("cf", (".json", ".enc"), "npx cf auth logout", "npx cf auth delete"),
}


def _cloudflare(home: Path) -> list[str]:
    logins: dict[tuple[CloudflareCli, str], list[str]] = {}
    for store in CLOUDFLARE.stores:
        folder = home / store
        cli = CLOUDFLARE_CLIS[folder.parent.name]
        try:
            names = sorted(os.listdir(folder))
        except FileNotFoundError:
            continue
        for name in names:
            profile, suffix = os.path.splitext(name)
            if suffix in cli.suffixes:
                logins.setdefault((cli, profile), []).append(str(folder / name))
    return [f"the Cloudflare CLI {cli.program} is signed in with the profile {profile} ({', '.join(files)}): run "
            f"`{cli.close(profile)}`; an agent in any folder of this Mac can use this login"
            for (cli, profile), files in logins.items()]


def _gcloud(cli: Runner, home: Path) -> list[str]:
    found = [f"the gcloud application default login is in {home / store}: run `gcloud auth application-default revoke`; "
             "any program on this Mac can use it" for store in GCLOUD.stores if (home / store).exists()]
    done = cli(["gcloud", "auth", "list", "--format=json"])
    if done.returncode == NOT_INSTALLED:
        return found
    try:
        accounts = [entry["account"] for entry in json.loads(done.stdout)] if done.returncode == 0 else None
    except (ValueError, TypeError, KeyError):
        accounts = None
    if accounts is None:
        return [*found, f"gcloud auth list could not say whether a login is open ({done.stderr.strip()[-200:]}): run "
                        "`gcloud auth revoke --all`, or run this again when it answers"]
    return found + [f"gcloud is signed in as {account}: run `gcloud auth revoke {shlex.quote(account)}`; its login reaches "
                    "every Google project of that account from this Mac" for account in accounts]


CHECKS: dict[str, Callable[[Runner, Path], list[str]]] = {
    "Supabase": _supabase,
    "Vercel": lambda cli, home: _whoami(cli, "vercel"),
    "Railway": lambda cli, home: _whoami(cli, "railway"),
    "Infisical": lambda cli, home: _infisical(cli),
    "Cloudflare": lambda cli, home: _cloudflare(home),
    "gcloud": _gcloud,
}


def sessions(cli: Runner, environ: Mapping[str, str], home: Path) -> list[str]:
    missing = [service.name for service in AUDITED if service.name not in CHECKS]
    if missing:
        raise ProdError(f"credential_stores.py audits {', '.join(missing)} and bkf_prod.CHECKS has no check for it: "
                        "add the check, or give the service a not_audited reason")
    found = [f"{name} is set in this environment: remove it from your shell profile; an agent could use it to reach Production"
             for name in TOKENS if environ.get(name)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(AUDITED)) as pool:
        for check in [pool.submit(CHECKS[service.name], cli, home) for service in AUDITED]:
            found += check.result()
    return found


def _tracked(root: Path, pattern: str) -> list[str]:
    listed = _git(root, "ls-files", "-z", "--", f":(glob){pattern}")
    if listed.returncode != 0:
        raise ProdError(f"git ls-files failed: {listed.stderr.strip()}")
    return [name for name in listed.stdout.split("\0") if name]


def linked_refs(root: Path, refs: Iterable[str]) -> list[str]:
    production = set(refs)
    found = []
    for config in _tracked(root, "**/supabase/config.toml"):
        link = root / Path(config).parent / ".temp" / "project-ref"
        if link.is_file() and link.read_text(encoding="utf-8").strip() in production:
            found.append(f"{link.relative_to(root)} links the Supabase CLI to Production: run `supabase unlink` "
                         f"in {Path(config).parent.parent}, or link the test project")
    return found


def audit_findings(root: Path | None, prod: Prod | None, cli: Runner, environ: Mapping[str, str], home: Path) -> list[str]:
    linked = linked_refs(root, prod.supabase_refs) if root is not None and prod is not None else []
    return sessions(cli, environ, home) + linked


def _listed(title: str, found: list[str]) -> str:
    return "\n".join([f"bkf prod: {title}", *(f"  {item}" for item in found)])


def audit(directory: str | Path | None = None, cli: Runner = _cli, environ: Mapping[str, str] = os.environ,
          home: Path | None = None) -> int:
    root = _root(directory)
    home = home or Path.home()
    try:
        prod = committed(root)
    except ProdError:
        if found := audit_findings(root, None, cli, environ, home):
            print(_listed("open on this Mac:", found), file=sys.stderr)
        raise
    found = audit_findings(root, prod, cli, environ, home)
    if prod is None:
        undeclared = "this repository declares no Production"
        print(_listed(f"{undeclared}, so this does not fail, but these are open on this Mac:", found) if found else
              f"bkf prod: {undeclared}, and nothing is open on this Mac")
        return EXIT_OK
    if not found:
        print("bkf prod: no way to reach Production from this Mac")
        return EXIT_OK
    print(_listed("Production can be reached from this Mac:", found), file=sys.stderr)
    return EXIT_FAILED


DESCRIPTION = """Name every login an agent could use from this Mac: an open session of the Vercel, Railway, Supabase,
Infisical, Cloudflare or Google Cloud CLI, and a token variable in the environment. In a repository whose bkf.json declares Production
it also names a Supabase link to a declared project ref, and fails on anything it finds; elsewhere it only lists (bkf check
and session start run it). Production operations run in CI through bkf release."""


def build_parser() -> argparse.ArgumentParser:
    parser = bkf_help.GroupParser(prog="bkf prod", description=DESCRIPTION)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("audit", help="run the audit and name every way found")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments in (["-h"], ["--help"]):
        build_parser().print_help()
        return EXIT_OK
    if not arguments or arguments[0] != "audit":
        build_parser().print_help(sys.stderr)
        return EXIT_REFUSED
    try:
        if arguments[1:]:
            raise ProdError("bkf prod audit takes no arguments")
        return audit()
    except ProdError as error:
        print(f"bkf prod: {error}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
