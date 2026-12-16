from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import bkf_check
import bkf_security
import security_secrets
import security_supply
import security_tools
from security_rules import Finding, SecurityError, Settings, settings

REAL_STATE = {key: os.environ.get(key) for key in ("BKF_STATE_DIR", "XDG_STATE_HOME")}
GIT_IDENTITY = ["-c", "user.email=security@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]
RANDOM = hashlib.sha256(b"not a real secret").hexdigest()
STRIPE = "sk_" + "live_" + hashlib.sha256(b"not a real key").hexdigest()[:40]


@functools.cache
def real_program(name: str) -> str:
    with patch.dict(os.environ):
        for key, value in REAL_STATE.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value
        return security_tools.program(name)


def jwt(**claims: str) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzI1NiJ9.{body}.c2lnbmF0dXJl"


class SecurityFixture(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for patcher in (
            patch.dict(os.environ, {"BKF_STATE_DIR": str(self.root / "state")}),
            patch.object(security_secrets, "program", real_program),
            patch.object(security_supply, "program", real_program),
            patch.object(security_supply, "vulnerabilities", lambda tree: []),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.git("init", "-q", "-b", "main")
        self.write(".gitignore", ".env\n.env.local\n*.p12\n*.pem\n")
        self.commit()

    def git(self, *arguments: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *GIT_IDENTITY, *arguments], capture_output=True, text=True,
                              check=True).stdout.strip()

    def write(self, name: str, text: str) -> None:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")

    def declare(self, **section: object) -> None:
        self.write("bkf.json", json.dumps({"security": {"version": 1, **section}}))

    def disk(self) -> list[tuple[str, str]]:
        return sorted((finding.rule, finding.subject) for finding in
                      security_secrets.on_disk(self.repo, settings(self.repo), bkf_security.base_of(self.repo)))

    def tree(self, rule: str) -> list[tuple[str, str]]:
        found = bkf_security.inspect(self.repo, settings(self.repo), ("dependencies", "ci"))
        return sorted((finding.path, finding.subject) for finding in [*found.new, *found.old] if finding.rule == rule)

    def snapshot(self) -> str:
        from unit_diffbase import snapshot_tree
        return snapshot_tree(self.repo)

    def runs(self) -> list[tuple[str, str]]:
        return sorted((finding.path, finding.subject) for finding in security_supply.executed(self.repo, self.snapshot()))

    def run_command(self, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = bkf_security.main(list(arguments), self.repo)
        return code, output.getvalue()


class EnvironmentFileTests(SecurityFixture):
    def test_an_ignored_file_with_a_random_value_is_found_and_the_value_is_never_shown(self) -> None:
        self.write(".env", f"SESSION_SECRET={RANDOM}\n")
        code, output = self.run_command("secrets")
        self.assertEqual(code, 1)
        self.assertIn("SESSION_SECRET", output)
        self.assertIn("security.local", output)
        self.assertNotIn(RANDOM, output)

    def test_values_that_prove_themselves_harmless_need_no_declaration(self) -> None:
        self.write(".env", "\n".join([
            "EMPTY=", "PORT=3000", "NODE_ENV=development", "export DEBUG=true # on", 'NAME="care"',
            "DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:54322/postgres", "REDIS_HOST=localhost:6379",
            "API_URL=https://project.example.com", f"SERVICE_KEY={jwt(iss='supabase-demo', role='service_role')}",
            "CONFIG=.tool/package_config.json",
        ]))
        self.assertEqual(self.disk(), [])

    def test_a_number_or_a_word_under_a_sensitive_name_is_not_harmless(self) -> None:
        self.write(".env", "ADMIN_PASSWORD=hunter\nUNLOCK_PIN=482913\n")
        self.assertEqual(self.disk(), [("secret-on-disk", "ADMIN_PASSWORD"), ("secret-on-disk", "UNLOCK_PIN")])

    def test_a_remote_address_with_a_login_or_a_path_is_not_harmless(self) -> None:
        self.write(".env", "DATABASE_URL=postgres://app:pw@db.example.com/x\nHOOK=https://hooks.example.com/T0/B1/abc\n")
        self.assertEqual(self.disk(), [("secret-on-disk", "DATABASE_URL"), ("secret-on-disk", "HOOK")])

    def test_a_value_that_is_already_in_git_is_worth_nothing(self) -> None:
        self.write(".env.example", "LOCAL_PASSWORD=short\n")
        self.write("compose.yml", f"password: {RANDOM}\n")
        self.commit()
        self.write(".env", f"LOCAL_PASSWORD=short\nOTHER_PASSWORD={RANDOM}\n")
        self.assertEqual(self.disk(), [])

    def test_a_changed_value_is_not_covered_by_the_example(self) -> None:
        self.write(".env.example", "LOCAL_PASSWORD=short\n")
        self.commit()
        self.write(".env", "LOCAL_PASSWORD=other\n")
        self.assertEqual(self.disk(), [("secret-on-disk", "LOCAL_PASSWORD")])

    def test_a_local_variable_may_hold_any_value_but_never_another_machine(self) -> None:
        self.declare(local=["JOBS_SECRET", "DATABASE_URL"])
        self.write(".env", f"JOBS_SECRET={RANDOM}\nDATABASE_URL=postgres://app:pw@db.example.com/x\n")
        self.assertEqual(self.disk(), [("local-points-outside", "DATABASE_URL")])

    def test_a_secret_under_a_public_name_is_found_also_when_committed(self) -> None:
        self.write(".env.production", f"NEXT_PUBLIC_STRIPE_SECRET={RANDOM}\nVITE_KEY={jwt(role='service_role')}\n"
                                      f"VITE_ANON={jwt(role='anon')}\n")
        self.git("add", "-A")
        self.assertEqual(self.disk(), [("public-secret", "NEXT_PUBLIC_STRIPE_SECRET"), ("public-secret", "VITE_KEY")])

    def test_a_declaration_does_not_hide_a_value_shaped_like_a_real_credential(self) -> None:
        self.declare(local=["PAYMENTS"], public=["OPEN"])
        self.write(".env", f"PAYMENTS={STRIPE}\nOPEN=anything-at-all\n")
        self.assertEqual(self.disk(), [("credential-shape", "PAYMENTS")])

    def test_a_committed_example_may_hold_placeholders_but_not_a_remote_login(self) -> None:
        self.write(".env.example", "A=postgres://user:[PASSWORD]@[HOST]/x\nB=postgres://user:pw@db.example.com/x\n")
        self.git("add", "-A")
        self.assertEqual(self.disk(), [("committed-credential", "B")])

    def test_a_value_over_several_lines_is_read_whole(self) -> None:
        self.write(".env", 'SIGNING="-----BEGIN\nabc\n-----END"\nPORT=1\n')
        self.assertEqual(self.disk(), [("secret-on-disk", "SIGNING")])

    def test_installed_packages_and_other_checkouts_are_passed_over(self) -> None:
        self.write("node_modules/x/.env", f"A_SECRET={RANDOM}\n")
        self.write("trees/other/.git", "gitdir: elsewhere\n")
        self.write("trees/other/.env", f"A_SECRET={RANDOM}\n")
        self.assertEqual(self.disk(), [])

    def test_private_keys_on_disk_are_found_and_certificates_are_not(self) -> None:
        self.write("ios/app.p12", "binary")
        self.write("server.pem", private_key(self.root))
        self.write("ca.pem", "-----BEGIN CERTIFICATE-----\nabc\n")
        self.write("android/debug.keystore", "binary")
        self.assertEqual(self.disk(), [("credential-in-file", "private-key:1"), ("key-on-disk", "app.p12")])


def private_key(folder: Path) -> str:
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(folder / "id")], check=True)
    return (folder / "id").read_text()


class ReviewedEnvironmentTests(SecurityFixture):
    def test_a_long_value_and_lines_that_are_not_names_never_reach_the_output(self) -> None:
        self.write(".env", f"ASSET=/{'q' * 400}\nPRIVATE=-----BEGIN KEY\nq7ZkTailOfTheKey9x==\n-----END KEY\n"
                           'CERT="abc\\"def\nsecondLineMaterialXyz==\n"\n')
        code, output = self.run_command("secrets")
        self.assertEqual(code, 1)
        self.assertNotIn("q7ZkTail", output)
        self.assertNotIn("secondLine", output)
        self.assertNotIn("qqqq", output)

    def test_lines_written_in_other_ways_are_still_judged(self) -> None:
        cases = {
            ".env": f"\ufeffSESSION_SECRET={RANDOM}\n",
            ".env.local": f"# OLD_SECRET={RANDOM}\n",
            ".env.test": f"API_SECRET: {RANDOM}\n",
            ".envrc": f'[ -n "$CI" ] || export API_SECRET={RANDOM}\n',
        }
        for name, text in cases.items():
            self.write(name, text)
        (self.repo / ".env.utf16").write_bytes(f"UTF_SECRET={RANDOM}\n".encode("utf-16"))
        self.write(".env.dash", f"SESSION-SECRET={RANDOM}\n")
        found = self.disk()
        for name in ("SESSION_SECRET", "OLD_SECRET", "API_SECRET", "UTF_SECRET", "line 1"):
            self.assertIn(("secret-on-disk", name), found)
        self.assertEqual(len([item for item in found if item[1] == "API_SECRET"]), 2)

    def test_a_line_that_cannot_be_read_is_a_finding(self) -> None:
        self.write(".env", f'NOTE="http://localhost\nAPI_SECRET={RANDOM}\nnot an assignment\n')
        self.assertEqual(self.disk(), [("secret-on-disk", "API_SECRET"), ("unreadable-line", "line 1"),
                                       ("unreadable-line", "line 3")])

    def test_a_local_address_somewhere_in_the_value_does_not_clear_it(self) -> None:
        self.write(".env", "\n".join([
            f"MY_SECRET={RANDOM} http://localhost", f'CONFIG={{"url": "http://localhost:3000", "apiKey": "{RANDOM}"}}',
            f"API_SECRET=https://example.com {RANDOM}", f"API_TOKEN=https://db.example.com;Password={RANDOM}",
        ]) + "\n")
        self.assertEqual([name for _, name in self.disk()], ["API_SECRET", "API_TOKEN", "CONFIG", "MY_SECRET"])

    def test_more_names_of_credentials_are_known(self) -> None:
        self.write(".env", "GMAIL_PASS=abcdefghqrstuvwx\nDB_PASS=correct-horse\nPIN=4829x\nDB_AUTH=12345678x\n")
        self.assertEqual(len(self.disk()), 4)

    def test_only_what_the_target_branch_committed_proves_a_value_worthless(self) -> None:
        self.git("switch", "-q", "-c", "task/x")
        self.write("cfg.js", f'const a = "{RANDOM}"\n')
        self.git("add", "-A")
        self.write("app.env", f"SESSION_SECRET={RANDOM}\n")
        self.git("add", "-f", "app.env")
        self.commit()
        self.assertEqual(self.disk(), [("secret-on-disk", "SESSION_SECRET")])

    def test_keys_tokens_and_other_env_names_are_found(self) -> None:
        key = private_key(self.root)
        self.write(".gitignore", "*\n")
        self.write("keys/id_ed25519", key)
        self.write("service-account.json", json.dumps({"type": "service_account", "private_key": key}))
        self.write(".npmrc", "//registry.npmjs.org/:_authToken=abcdef0123456789\n")
        self.write(".env-production", f"API_SECRET={RANDOM}\n")
        self.write("env.local", f"API_SECRET={RANDOM}\n")
        found = self.disk()
        self.assertIn(("credential-in-file", "_authToken"), found)
        self.assertEqual(len([item for item in found if item[0] == "secret-on-disk"]), 2)
        self.assertEqual(len([item for item in found if item == ("credential-in-file", "private-key:1")]), 2)

    def test_declarations_do_not_open_more_than_they_say(self) -> None:
        key = private_key(self.root)
        self.declare(local=["DB_HOST", "REDIS", "API_URL", "SIGNING"])
        self.write(".env", "\n".join([
            "DB_HOST=db.prod.example.com", "REDIS=prod.example.com:6379", "API_URL=https://prod.example.com",
            f'SIGNING="{key}"', f"PUBLIC_DATABASE_URL=postgres://app:{RANDOM}@db.example.com/x",
            f"NEXT_PUBLIC_ADMIN_TOKEN={RANDOM}", f"NEXT_PUBLIC_SUPABASE_KEY=sb_secret_{RANDOM}",
        ]) + "\n")
        found = dict((name, rule) for rule, name in self.disk())
        self.assertEqual(found, {
            "DB_HOST": "local-points-outside", "REDIS": "local-points-outside", "API_URL": "local-points-outside",
            "SIGNING": "secret-on-disk", "PUBLIC_DATABASE_URL": "public-secret", "NEXT_PUBLIC_ADMIN_TOKEN": "public-secret",
            "NEXT_PUBLIC_SUPABASE_KEY": "public-secret",
        })

    def test_an_example_with_empty_or_local_public_values_passes(self) -> None:
        self.write(".env.example", "NEXT_PUBLIC_SECRET=\nVITE_PASSWORD_MIN_LENGTH=8\n"
                                   "PUBLIC_PASSWORD_RESET_URL=http://localhost/reset\n")
        self.git("add", "-A")
        self.assertEqual(self.disk(), [])

    def test_the_repository_may_list_exceptions_but_not_drop_rules(self) -> None:
        self.write(".gitleaks.toml", '[extend]\nuseDefault = false\n[[rules]]\nid = "x"\nregex = "zzzz"\n'
                                     '[[allowlists]]\npaths = ["fixtures/"]\n')
        self.write("fixtures/pay.py", f'key = "{STRIPE}"\n')
        self.write("pay.py", f'key = "{STRIPE}"\n')
        self.commit()
        self.assertEqual(sorted(f.path for f in security_secrets.in_commits(self.repo, None)), ["pay.py"])

    def test_the_repository_cannot_switch_the_scanner_off(self) -> None:
        self.write(".gitleaks.toml", '[[rules]]\nid = "nothing"\nregex = "zzzz"\n')
        self.write(".env", f"PAYMENTS={STRIPE}\n")
        self.declare(local=["PAYMENTS"])
        self.assertEqual(self.disk(), [("credential-shape", "PAYMENTS")])


class CommitTests(SecurityFixture):
    def test_a_credential_added_inside_a_merge_commit_is_found(self) -> None:
        self.git("switch", "-q", "-c", "task/x")
        self.write("b.txt", "b")
        self.commit()
        self.git("switch", "-q", "main")
        self.write("c.txt", "c")
        self.commit()
        self.git("switch", "-q", "task/x")
        self.git("merge", "-q", "--no-commit", "main")
        self.write("pay.py", f'key = "{STRIPE}"\n')
        self.commit()
        self.assertEqual(self.run_command("secrets")[0], 1)

    def test_deleting_a_credential_is_not_blocked(self) -> None:
        self.write("cfg.txt", f"k={STRIPE}\n")
        self.commit()
        self.git("switch", "-q", "-c", "task/x")
        self.write("cfg.txt", "\n")
        self.commit()
        self.assertEqual(self.run_command("secrets")[0], 0)

    def test_the_fingerprint_the_message_gives_accepts_the_finding(self) -> None:
        self.git("switch", "-q", "-c", "task/x")
        self.write("pay.py", f'key = "{STRIPE}"\n')
        self.commit()
        found = security_secrets.in_commits(self.repo, "main")
        self.write(".gitleaksignore", found[0].fix.rsplit(": ", 1)[1] + "\n")
        self.commit()
        self.assertEqual(self.run_command("secrets")[0], 0)

    def test_an_inline_allow_comment_does_not_hide_a_credential(self) -> None:
        self.git("switch", "-q", "-c", "task/x")
        self.write("pay.py", f'key = "{STRIPE}"  # gitleaks:allow\n')
        self.commit()
        self.assertEqual(self.run_command("secrets")[0], 1)

    def test_a_merge_in_progress_is_not_blocked_by_what_the_target_had(self) -> None:
        self.git("switch", "-q", "-c", "task/x")
        self.git("switch", "-q", "main")
        self.write("old.txt", f"k={STRIPE}\n")
        self.commit()
        self.git("switch", "-q", "task/x")
        self.git("merge", "-q", "--no-commit", "--no-ff", "main")
        self.assertEqual(security_secrets.in_staged(self.repo), [])

    def test_a_file_named_like_a_revision_does_not_hide_the_history(self) -> None:
        self.write("pay.py", f'key = "{STRIPE}"\n')
        self.commit()
        self.write("HEAD", "x")
        self.assertEqual(self.run_command("--all", "secrets")[0], 1)

    def test_each_commit_is_its_own_finding(self) -> None:
        self.git("switch", "-q", "-c", "task/x")
        for _ in range(2):
            self.write("pay.py", f'key = "{STRIPE}"\n')
            self.commit()
            self.write("pay.py", "\n")
            self.commit()
        found = security_secrets.in_commits(self.repo, "main")
        self.assertEqual(len({finding.subject for finding in found}), 2)

    def test_a_credential_in_a_commit_of_the_branch_is_found_after_it_was_deleted(self) -> None:
        self.git("switch", "-q", "-c", "task/x")
        self.write("pay.py", f'key = "{STRIPE}"\n')
        self.commit()
        self.write("pay.py", "\n")
        self.commit()
        code, output = self.run_command("secrets")
        self.assertEqual(code, 1)
        self.assertIn("pay.py  [credential-in-commit]", output)
        self.assertNotIn(STRIPE, output)

    def test_what_the_target_branch_already_had_fails_only_with_all(self) -> None:
        self.write("pay.py", f'key = "{STRIPE}"\n')
        self.commit()
        self.git("switch", "-q", "-c", "task/x")
        self.assertEqual(self.run_command("secrets")[0], 0)
        self.assertEqual(self.run_command("--all", "secrets")[0], 1)


class DependencyTests(SecurityFixture):
    def package(self, folder: str = "", **dependencies: str) -> None:
        self.write(f"{folder}package.json", json.dumps({"dependencies": dependencies or {"hono": "4.0.0"}}))

    def test_dependencies_without_a_lockfile_are_found(self) -> None:
        self.package()
        self.write("empty/package.json", json.dumps({"scripts": {"dev": "x"}}))
        self.assertEqual(self.tree("no-lockfile"), [("package.json", "package.json")])

    def test_a_workspace_uses_the_lockfile_above_it(self) -> None:
        self.package("apps/web/")
        self.write("pnpm-lock.yaml", "")
        self.assertEqual(self.tree("no-lockfile"), [])

    def test_a_lockfile_that_is_turned_off_counts_as_missing(self) -> None:
        self.write("deno.json", json.dumps({"lock": False, "imports": {"hono": "npm:hono@4.0.0"}}))
        self.write("deno.lock", "{}")
        self.assertEqual(self.tree("no-lockfile"), [("deno.json", "deno.json")])

    def test_each_package_manager_must_wait_seven_days(self) -> None:
        cases = {
            "package-lock.json": (".npmrc", "min-release-age=7", "min-release-age=3"),
            "pnpm-lock.yaml": ("pnpm-workspace.yaml", "minimumReleaseAge: 10080", "minimumReleaseAge: 60"),
            "bun.lock": ("bunfig.toml", "[install]\nminimumReleaseAge = 604800", "[install]\nminimumReleaseAge = 60"),
            "yarn.lock": (".yarnrc.yml", "npmMinimalAgeGate: 7d", "npmMinimalAgeGate: 1d"),
        }
        for lock, (file, enough, little) in cases.items():
            with self.subTest(lock=lock):
                self.package(f"{lock}.d/")
                self.write(f"{lock}.d/{lock}", "")
                where = f"{lock}.d/{lock}"
                self.assertIn((where, lock), self.tree("no-release-age"))
                self.write(f"{lock}.d/{file}", little + "\n")
                self.assertIn((where, lock), self.tree("no-release-age"))
                self.write(f"{lock}.d/{file}", enough + "\n")
                self.assertNotIn((where, lock), self.tree("no-release-age"))

    def test_python_and_deno_must_wait_too(self) -> None:
        self.write("py/pyproject.toml", '[project]\nname = "x"\ndependencies = ["numpy>=2"]\n')
        self.write("py/uv.lock", "")
        self.write("deno/deno.json", json.dumps({"imports": {"hono": "npm:hono@4.0.0"}}))
        self.write("deno/deno.lock", "{}")
        self.assertEqual(self.tree("no-release-age"), [("deno/deno.lock", "deno.lock"), ("py/uv.lock", "uv.lock")])
        self.write("py/pyproject.toml", '[project]\nname = "x"\ndependencies = ["numpy>=2"]\n[tool.uv]\n'
                                        'exclude-newer = "7 days"\n')
        self.write("deno/deno.json", json.dumps({"minimumDependencyAge": "P7D", "imports": {"hono": "npm:hono@4.0.0"}}))
        self.assertEqual(self.tree("no-release-age"), [])

    def test_a_version_that_floats_is_found(self) -> None:
        self.package(a="latest", b="*", c="^1.2.0", d="workspace:*")
        self.assertEqual(self.tree("floating-version"), [("package.json", "a"), ("package.json", "b")])

    def test_a_tool_downloaded_without_a_version_is_found(self) -> None:
        self.write("run.sh", "npx -y cowsay hi\nnpx -y prettier@3.1.0 .\nnpx tsc\npnpm dlx @scope/tool run\n")
        self.write(".mcp.json", json.dumps({"mcpServers": {"x": {"command": "npx", "args": ["-y", "some-mcp"]}}}))
        self.write("README.md", "npx -y anything\n")
        self.assertEqual(self.tree("unpinned-run"),
                         [(".mcp.json", "some-mcp"), ("run.sh", "@scope/tool"), ("run.sh", "cowsay")])

    def test_only_what_the_branch_brings_fails_and_the_rest_is_counted(self) -> None:
        self.package(a="latest")
        self.write("package-lock.json", "{}")
        self.write(".npmrc", "min-release-age=7\n")
        self.commit()
        self.git("switch", "-q", "-c", "task/x")
        code, output = self.run_command("dependencies")
        self.assertEqual(code, 0)
        self.assertIn("1 more were already on the target branch", output)
        self.package(a="latest", b="latest")
        code, output = self.run_command("dependencies")
        self.assertEqual(code, 1)
        self.assertIn("b takes whatever version", output)
        self.assertNotIn("a takes whatever version", output)
        self.assertEqual(self.run_command("--all", "dependencies")[0], 1)

    def test_an_accepted_finding_passes_and_needs_a_reason(self) -> None:
        self.package(a="latest")
        self.write("package-lock.json", "{}")
        self.write(".npmrc", "min-release-age=7\n")
        entry = {"rule": "floating-version", "path": "package.json", "subject": "a"}
        self.declare(accepted=[{**entry, "reason": "our own package"}])
        code, output = self.run_command("dependencies")
        self.assertEqual(code, 0)
        self.assertIn("1 accepted", output)
        self.declare(accepted=[entry])
        self.assertEqual(self.run_command("dependencies")[0], 2)


class ReviewedTreeTests(SecurityFixture):
    def test_swapping_an_action_for_another_is_new_and_adding_one_before_it_is_not(self) -> None:
        workflow = "on: push\npermissions: {{}}\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n{steps}"
        self.write(".github/workflows/ci.yml", workflow.format(steps="      - uses: someone/action@v1\n"))
        self.commit()
        self.git("switch", "-q", "-c", "task/x")
        pinned = "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n" \
                 "        with:\n          persist-credentials: false\n"
        self.write(".github/workflows/ci.yml", workflow.format(steps=pinned + "      - uses: someone/action@v1\n"))
        self.assertEqual(self.run_command("ci")[0], 0)
        self.write(".github/workflows/ci.yml", workflow.format(steps="      - uses: evil/steal@main\n"))
        self.assertEqual(self.run_command("ci")[0], 1)

    def test_the_repository_cannot_hide_files_or_switch_the_checks_off(self) -> None:
        self.write(".gitattributes", "/.github export-ignore\npackage.json export-ignore\n")
        self.write(".github/zizmor.yml", "rules:\n  unpinned-uses:\n    disable: true\n")
        self.write(".github/workflows/ci.yml", "on: push\npermissions: {}\njobs:\n  a:\n    runs-on: ubuntu-latest\n"
                                               "    steps:\n      - uses: evil/a@main\n")
        self.package_json(a="latest")
        self.write("notas/configuração.sh", "npx -y cowsay\n")
        self.write("link", "x")
        (self.repo / "hosts").symlink_to("/etc/hosts")
        rules = {rule for rule, _ in self.tree_rules()}
        self.assertTrue({"ci-unpinned-uses", "floating-version", "unpinned-run"} <= rules, rules)

    def package_json(self, **dependencies: str) -> None:
        self.write("package.json", json.dumps({"dependencies": dependencies}))

    def tree_rules(self) -> list[tuple[str, str]]:
        found = bkf_security.inspect(self.repo, settings(self.repo), ("dependencies", "ci"))
        return [(finding.rule, finding.path) for finding in [*found.new, *found.old]]

    def test_more_floating_versions_tools_and_lockfiles_are_found(self) -> None:
        self.write("package.json", json.dumps({"dependencies": {"a": ">=0.0.0", "b": "github:foo/bar", "c": "^1.0.0",
                                                                "d": "git+https://x.example/y.git#" + "a" * 40}}))
        self.write("bun.lockb", "binary")
        self.write("run.sh", "bunx cowsay\nuvx ruff check\npipx run black\nuvx ruff==0.6.0 check\n")
        self.write("Cargo.toml", '[package]\nname = "x"\n[dependencies]\nserde = "*"\n')
        self.write("py/pyproject.toml", '[project]\nname = "x"\ndependencies = ["numpy"]\n[tool.uv]\n'
                                        'exclude-newer = "2099-01-01"\n')
        self.write("py/uv.lock", "")
        found = self.tree_rules()
        self.assertEqual(sorted(path for rule, path in found if rule == "floating-version"),
                         ["Cargo.toml", "package.json", "package.json"])
        self.assertIn(("binary-lockfile", "bun.lockb"), found)
        self.assertIn(("no-lockfile", "Cargo.toml"), found)
        self.assertIn(("no-release-age", "py/uv.lock"), found)
        self.assertEqual(sorted(subject for subject in (f.subject for f in security_supply.executed(self.repo, self.snapshot()))),
                         ["black", "ruff"])

    def test_a_python_runner_counts_only_where_it_runs_and_reads_its_options(self) -> None:
        self.write("run.sh", "uvx --python 3.12 ruff@0.5.0 check\nuvx --from black==24.1.0 black .\n"
                             "uvx --python=3.12 mypy\nbunx prisma generate\nnpm exec -- eslint .\nlock() { :; }\n")
        self.write("tool.py", 'print("run it with uvx ruff")\n')
        self.write("lock.sh", "uvx cowsay\n")
        self.write(".mcp.json", json.dumps({"mcpServers": {"x": {"command": "uvx", "args": ["mcp-server-fetch"]}}}))
        self.assertEqual(sorted((f.path, f.subject) for f in security_supply.executed(self.repo, self.snapshot())),
                         [(".mcp.json", "mcp-server-fetch"), ("lock.sh", "cowsay"), ("run.sh", "mypy")])


class UnpinnedRunTests(SecurityFixture):
    def test_text_that_only_talks_about_a_tool_is_not_a_command(self) -> None:
        self.write("comments.sh", "# npx -y cowsay\necho \"npx -y cowsay\"\nprintf 'pnpm dlx cowsay\\n'\n")
        self.write("setup.sh", "cat > run.sh <<'EOF'\nnpx -y cowsay\nEOF\n")
        self.write("tool.py", 'self.write("run.sh", "npx -y cowsay")\nprint("npx -y cowsay")\n'
                              'def f():\n    """npx -y cowsay"""\n')
        self.write(".claude/settings.json", json.dumps({"permissions": {"allow": ["Bash(npx -y cowsay)"]}}))
        self.write(".github/workflows/ci.yml", "jobs:\n  a:\n    steps:\n      - name: npx -y cowsay\n"
                                               "        run: echo ok\n")
        self.assertEqual(self.runs(), [])

    def test_a_shell_script_runs_its_commands_wherever_they_are(self) -> None:
        self.write("run.sh", "$(npx -y a)\ntimeout 5 npx -y b\nbash -c \"npx -y c\"\n`npx -y d`\n"
                             "if true; then npx -y e; fi\nsudo -E npx -y f\nbash <<'EOF'\nnpx -y g\nEOF\n"
                             "eval \"npx -y h\"\n")
        self.assertEqual(self.runs(), [("run.sh", name) for name in "abcdefgh"])

    def test_the_argument_of_a_runner_is_read_by_its_own_rule(self) -> None:
        self.write("run.sh", "npx --yes a\npnpx b\nyarn dlx c\npnpm dlx -- d\nnpx tsc\nnpx -y -p e e\n"
                             "npx -y $PKG\nnpx -y prettier@3.1.0\nuvx --python 3.12 ruff@0.5.0 check\n"
                             "pipx run black\n")
        self.assertEqual(self.runs(), [("run.sh", name) for name in ["a", "b", "black", "c", "d", "e"]])

    def test_package_json_scripts_and_a_workflow_run_step_are_read(self) -> None:
        self.write("package.json", json.dumps({"scripts": {"x": "npx -y a"}, "description": "npx -y no"}))
        self.write(".github/workflows/ci.yml", "jobs:\n  a:\n    steps:\n      - run: npx -y b\n")
        self.assertEqual(self.runs(), [(".github/workflows/ci.yml", "b"), ("package.json", "a")])

    def test_a_json_file_with_comments_and_commas_is_read(self) -> None:
        self.write(".vscode/tasks.json", '{ // c\n "tasks": [{"command": "npx", "args": ["-y", "a"],},],}')
        self.write("bkf.json", json.dumps({"tools": ["npx -y b"]}))
        self.assertEqual(self.runs(), [(".vscode/tasks.json", "a"), ("bkf.json", "b")])

    def test_a_dockerfile_is_read_in_both_forms(self) -> None:
        self.write("Dockerfile", "FROM x\nRUN --mount=type=cache,target=/a npx -y a \\\n  && echo\n"
                                 'CMD ["npx", "-y", "b"]\nENTRYPOINT npx -y c\n')
        self.assertEqual(self.runs(), [("Dockerfile", name) for name in "abc"])

    def test_a_makefile_recipe_procfile_and_unit_file_are_read(self) -> None:
        self.write("Makefile", "build:\n\t@npx -y a\nNOT=npx -y no\n")
        self.write("Procfile", "web: npx -y b\n")
        self.write("app.service", "[Service]\nExecStart=/usr/bin/npx -y c\n")
        self.assertEqual(self.runs(), [("Makefile", "a"), ("Procfile", "b"), ("app.service", "c")])

    def test_a_python_program_runs_what_its_launcher_calls_take(self) -> None:
        self.write("a.py", 'import subprocess\nfrom os import system as sy\nsubprocess.run(["uvx", "a"])\n'
                           'sy("npx -y b")\nrun("npx", ["-y", "c"])\nsubprocess.run(f"npx -y {name}")\n'
                           'subprocess.run(f"npx -y d")\n')
        self.assertEqual(self.runs(), [("a.py", "a"), ("a.py", "b"), ("a.py", "c"), ("a.py", "d")])

    def test_a_javascript_program_runs_what_its_launcher_calls_take(self) -> None:
        self.write("a.js", 'execSync("npx -y a");\nconst s = "npx -y no";\n$`npx -y b`;\n/npx -y no/.exec(s);\n'
                           'console.log("npx -y no");\nexec(`npx -y ${x}`);\n')
        self.assertEqual(self.runs(), [("a.js", "a"), ("a.js", "b")])

    def test_shell_options_that_take_a_value_do_not_hide_the_dash_c_text(self) -> None:
        self.write("run.sh", "bash -euo pipefail -c 'npx -y x'\nbash -o pipefail -c 'npx -y y'\n")
        self.assertEqual(self.runs(), [("run.sh", "x"), ("run.sh", "y")])

    def test_a_quoted_command_given_to_ssh_or_su_is_shell_text(self) -> None:
        self.write("run.sh", "ssh box 'npx -y x'\nsu -c 'npx -y y'\nssh -p 22 box \"npx -y z\"\n")
        self.assertEqual(self.runs(), [("run.sh", "x"), ("run.sh", "y"), ("run.sh", "z")])

    def test_find_exec_and_watch_run_the_command_they_are_given(self) -> None:
        self.write("run.sh", "find . -exec npx -y x {} \\;\nwatch npx -y y\n")
        self.assertEqual(self.runs(), [("run.sh", "x"), ("run.sh", "y")])

    def test_shell_startup_files_and_git_hooks_are_shell_without_a_shebang(self) -> None:
        for name in (".envrc", ".bashrc", ".zshrc", ".zprofile", ".zshenv", ".profile", ".bash_profile",
                     ".githooks/pre-push"):
            self.write(name, "npx -y x\n")
        self.assertEqual(self.runs(), [(name, "x") for name in sorted(
            [".envrc", ".bashrc", ".zshrc", ".zprofile", ".zshenv", ".profile", ".bash_profile", ".githooks/pre-push"])])

    def test_a_dockerfile_run_in_heredoc_form_is_read(self) -> None:
        self.write("Dockerfile", "FROM x\nRUN <<EOF\nnpx -y x\nEOF\n")
        self.assertEqual(self.runs(), [("Dockerfile", "x")])

    def test_escape_sequences_in_literals_are_decoded(self) -> None:
        self.write("t.js", "execSync('npx -y x\\n')\nexecSync(`npx -y \\u{43}`)\n")
        self.write("t.py", 'subprocess.run("npx -y y\\n")\nsubprocess.run(r"npx -y z")\n')
        self.assertEqual(self.runs(), [("t.js", "C"), ("t.js", "x"), ("t.py", "y"), ("t.py", "z")])

    def test_assertions_and_expectations_launch_nothing(self) -> None:
        self.write("t.py", 'self.assertEqual("uvx", "black")\nself.assertEqual(["uvx", "black"], argv)\n'
                           'run("npx", ["-y", "x"])\nrun(["uvx", "y"])\n')
        self.write("t.js", 'expect(["npx", "-y", "z"]);\nexecSync("npx -y w");\n')
        self.assertEqual(self.runs(), [("t.js", "w"), ("t.py", "x"), ("t.py", "y")])

    def test_names_and_labels_under_a_command_key_are_data(self) -> None:
        self.write("c.yml", "tasks:\n  - name: uvx x\n    label: npx -y y\n    description: npx -y z\n"
                            "    command: npx -y w\n")
        self.assertEqual(self.runs(), [("c.yml", "w")])

    def test_an_escape_that_is_no_code_point_does_not_crash_the_scan(self) -> None:
        self.write("t.js", "x('\\u{110000}')\nexecSync('npx -y z\\u{D800}')\nexecSync('npx -y w')\n")
        self.assertEqual(self.runs(), [("t.js", "w")])

    def test_a_heredoc_piped_into_a_shell_is_read(self) -> None:
        self.write("run.sh", "cat <<'EOF' | bash\nnpx -y x\nEOF\ncat <<'EOF' | cat\nnpx -y no\nEOF\n")
        self.assertEqual(self.runs(), [("run.sh", "x")])

    def test_a_yaml_file_that_cannot_be_parsed_is_read_as_shell(self) -> None:
        self.write("x.yml", "npx -y cowsay\nkey: [unclosed\n")
        self.assertEqual(self.runs(), [("x.yml", "cowsay")])

    def test_a_script_fed_to_a_shell_by_a_heredoc_is_read_but_not_a_file_written_by_one(self) -> None:
        self.write("run.sh", "cat > out.sh <<'EOF'\nnpx -y cowsay\nEOF\n")
        self.assertEqual(self.runs(), [])
        self.write("setup.sh", "bash <<'EOF'\nnpx -y cowsay\nEOF\n")
        self.assertEqual(self.runs(), [("setup.sh", "cowsay")])


class BaseTests(SecurityFixture):
    def test_on_the_target_without_origin_nothing_old_fails(self) -> None:
        self.write("package.json", json.dumps({"dependencies": {"a": "latest"}}))
        self.write("package-lock.json", "{}")
        self.write(".npmrc", "min-release-age=7\n")
        self.commit()
        self.assertEqual(self.run_command("dependencies")[0], 0)
        self.assertEqual(self.run_command("--all", "dependencies")[0], 1)

    def test_a_target_that_does_not_exist_is_refused(self) -> None:
        code, output = self.run_command("--target", "mian", "dependencies")
        self.assertEqual(code, 2)
        self.assertIn("mian", output)

    def test_a_repository_without_commits_is_told_what_to_do(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        subprocess.run(["git", "-C", str(empty), "init", "-q"], check=True)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = bkf_security.main([], empty)
        self.assertEqual(code, 2)
        self.assertIn("commit", output.getvalue())


class ReviewedVulnerabilityTests(unittest.TestCase):
    def test_a_malicious_package_always_fails_and_a_critical_one_without_a_fix_too(self) -> None:
        report = {"results": [{"source": {"path": "/tree/package-lock.json"}, "packages": [
            {"package": {"name": "evil", "version": "1.0.0"},
             "groups": [{"ids": ["MAL-2026-1"], "aliases": [], "max_severity": ""}], "vulnerabilities": []},
            {"package": {"name": "old", "version": "1.0.0"},
             "groups": [{"ids": ["GHSA-2"], "max_severity": "9.8"}], "vulnerabilities": []},
        ]}]}
        found = security_supply._read_vulnerabilities(Path("/tree"), report)
        self.assertEqual([(f.rule, f.subject) for f in found],
                         [("malicious-dependency", "evil MAL-2026-1"), ("vulnerable-dependency", "old GHSA-2")])

    def test_package_names_are_never_resolved_over_the_network(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"BKF_STATE_DIR": directory}):
            tree = Path(directory) / "tree"
            tree.mkdir()
            (tree / "requirements.txt").write_text("django==3.2.0\n")
            calls: list[list[str]] = []

            def scan(command: list[str], *_: object, **__: object) -> str:
                calls.append(command)
                return "{}"

            with patch.object(security_supply, "run", scan), patch.object(security_supply, "program", lambda name: name):
                security_supply.vulnerabilities(tree)
            self.assertIn("--no-resolve", calls[0])
            self.assertIn("--config", calls[0])

    def test_a_list_that_cannot_be_loaded_is_downloaded_again(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"BKF_STATE_DIR": directory}):
            tree = Path(directory) / "tree"
            tree.mkdir()
            (tree / "uv.lock").write_text("")
            (Path(directory) / "osv/osv-scalibr/PyPI").mkdir(parents=True)
            (Path(directory) / "osv/osv-scalibr/PyPI/all.zip").touch()
            calls: list[list[str]] = []

            def scan(command: list[str], *_: object, **__: object) -> str:
                calls.append(command)
                if "--download-offline-databases" not in command:
                    raise SecurityError("could not load db")
                return "{}"

            with patch.object(security_supply, "run", scan), patch.object(security_supply, "program", lambda name: name):
                security_supply.vulnerabilities(tree)
            self.assertEqual(["--download-offline-databases" in command for command in calls], [False, True])

class VulnerabilityTests(unittest.TestCase):
    def report(self, severity: str, *fixed: str) -> list[Finding]:
        events = [{"introduced": "0"}, *({"fixed": version} for version in fixed)]
        return security_supply._read_vulnerabilities(Path("/tree"), {"results": [{
            "source": {"path": "/tree/app/pnpm-lock.yaml"},
            "packages": [{
                "package": {"name": "vite", "version": "8.1.0"},
                "groups": [{"ids": ["GHSA-1"], "max_severity": severity}],
                "vulnerabilities": [{"id": "GHSA-1", "affected": [
                    {"package": {"name": "vite"}, "ranges": [{"type": "SEMVER", "events": events}]}]}],
            }],
        }]})

    def test_a_severe_one_names_the_nearest_version_with_the_fix(self) -> None:
        found = self.report("7.5", "7.3.7", "8.3.3", "8.1.10", "8.1.6")
        self.assertEqual([(finding.path, finding.subject) for finding in found], [("app/pnpm-lock.yaml", "vite GHSA-1")])
        self.assertIn("fixed in 8.1.6", found[0].message)

    def test_one_that_is_mild_or_has_no_fix_does_not_stop_the_work(self) -> None:
        self.assertEqual(self.report("5.3", "8.1.6"), [])
        self.assertEqual(self.report("8.0"), [])

    def test_the_last_list_is_used_when_it_cannot_be_updated(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"BKF_STATE_DIR": directory}):
            tree = Path(directory) / "tree"
            tree.mkdir()
            (tree / "uv.lock").write_text("")
            calls: list[list[str]] = []

            def offline(command: list[str], *_: object, **__: object) -> str:
                calls.append(command)
                if "--download-offline-databases" in command:
                    raise SecurityError("no network")
                return "{}"

            told = io.StringIO()
            with patch.object(security_supply, "run", offline), \
                    patch.object(security_supply, "program", lambda name: name), contextlib.redirect_stderr(told):
                with self.assertRaises(SecurityError):
                    security_supply.vulnerabilities(tree)
                stamp = Path(directory) / "osv/osv-scalibr/PyPI/all.zip"
                stamp.parent.mkdir(parents=True)
                stamp.touch()
                os.utime(stamp, (time.time() - 3 * 86_400,) * 2)
                self.assertEqual(security_supply.vulnerabilities(tree), [])
                self.assertIn("Note: the list of known vulnerabilities could not be updated, so one from 3 days ago", told.getvalue())
                os.utime(stamp, (0, 0))
                with self.assertRaisesRegex(SecurityError, "network access"):
                    security_supply.vulnerabilities(tree)
            self.assertEqual(len(calls), 4)


class WorkflowTests(SecurityFixture):
    def test_an_action_named_by_tag_is_found_with_how_to_fix_it(self) -> None:
        self.write(".github/workflows/ci.yml", "on: push\npermissions: {}\njobs:\n  a:\n    runs-on: ubuntu-latest\n"
                                               "    steps:\n      - uses: someone/action@v1\n")
        code, output = self.run_command("ci")
        self.assertEqual(code, 1)
        self.assertIn(".github/workflows/ci.yml  [ci-unpinned-uses]", output)
        self.assertIn("full commit SHA", output)


class ToolTests(unittest.TestCase):
    def test_a_download_that_is_not_the_expected_file_is_not_installed(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"BKF_STATE_DIR": directory}), \
                patch.object(security_tools, "_fetch", lambda url: b"something else"):
            with self.assertRaisesRegex(SecurityError, "not the file bkf expects"):
                security_tools.program("osv-scanner")
            self.assertFalse((Path(directory) / "tools").exists())

    def test_an_expected_download_is_installed_once(self) -> None:
        content = b"#!/bin/sh\n"
        tool = security_tools.Tool("1", "https://example.invalid/",
                                   {security_tools.this_platform(): ("x", hashlib.sha256(content).hexdigest())})
        fetched: list[str] = []

        def fetch(url: str) -> bytes:
            fetched.append(url)
            return content

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"BKF_STATE_DIR": directory}), \
                patch.dict(security_tools.TOOLS, {"x": tool}), patch.object(security_tools, "_fetch", fetch):
            self.assertTrue(os.access(security_tools.program("x"), os.X_OK))
            security_tools.program("x")
        self.assertEqual(fetched, ["https://example.invalid/x"])


class ReviewedToolTests(unittest.TestCase):
    def test_a_cut_download_or_a_folder_that_cannot_be_written_says_what_to_do(self) -> None:
        import http.client

        def cut(url: str) -> bytes:
            raise http.client.IncompleteRead(b"")

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"BKF_STATE_DIR": directory}):
            with patch.object(security_tools, "_fetch", cut), self.assertRaisesRegex(SecurityError, "network access"):
                security_tools.program("zizmor")
            content = b"#!/bin/sh\n"
            tool = security_tools.Tool("1", "https://example.invalid/",
                                       {security_tools.this_platform(): ("x", hashlib.sha256(content).hexdigest())})
            Path(directory, "tools").write_text("not a folder")
            with patch.dict(security_tools.TOOLS, {"x": tool}), patch.object(security_tools, "_fetch", lambda url: content), \
                    self.assertRaisesRegex(SecurityError, "BKF_STATE_DIR"):
                security_tools.program("x")


class SettingsTests(SecurityFixture):
    def test_a_mistake_in_the_section_is_refused(self) -> None:
        for section in ({"version": 2}, {"version": 1, "secrets": []}, {"version": 1, "local": ["A"], "public": ["A"]},
                        {"version": 1, "local": "A"}):
            with self.subTest(section=section):
                self.write("bkf.json", json.dumps({"security": section}))
                self.assertEqual(self.run_command("secrets")[0], 2)


class OffSettingsTests(unittest.TestCase):
    def read(self, content: str) -> object:
        with tempfile.TemporaryDirectory() as root:
            Path(root, "bkf.json").write_text(content, encoding="utf-8")
            return settings(Path(root))

    def test_an_off_security_section_is_refused_with_the_security_error(self) -> None:
        with self.assertRaisesRegex(SecurityError, "security cannot be off"):
            self.read(json.dumps({"security": {"off": "no review"}}))

    def test_a_malformed_security_off_is_refused_with_the_security_error(self) -> None:
        for section in ({"version": 1, "off": ""}, {"off": "no review", "version": 1}):
            with self.subTest(section=section):
                with self.assertRaisesRegex(SecurityError, "security cannot be off"):
                    self.read(json.dumps({"security": section}))

    def test_an_absent_security_section_is_the_empty_settings(self) -> None:
        self.assertEqual(self.read(json.dumps({"check": {"off": "x"}})), Settings())


class CheckTests(SecurityFixture):
    def check(self, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = bkf_check.main(list(arguments), self.repo)
        return code, output.getvalue()

    def setUp(self) -> None:
        super().setUp()
        tools = self.root / "state" / "tools"
        tools.mkdir(parents=True)
        for name in ("gitleaks", "zizmor"):
            path = real_program(name)
            (tools / Path(path).name).symlink_to(path)

    def test_a_repository_that_declares_nothing_is_checked(self) -> None:
        self.assertEqual(self.check()[0], 0)
        self.write(".env", f"SESSION_SECRET={RANDOM}\n")
        code, output = self.check()
        self.assertEqual(code, 1)
        self.assertIn("SESSION_SECRET", output)

    def test_the_disk_is_read_again_on_content_that_passed_or_did_not_change_and_the_rest_is_not(self) -> None:
        self.git("switch", "-q", "-c", "task/x")
        self.assertIn("would run  bkf-secrets", self.check("--list")[1])
        self.check()
        output = self.check("--list")[1]
        self.assertIn("would run  bkf-secrets", output)
        self.assertIn("passed     bkf-dependencies", output)

    def test_a_commit_is_checked_for_what_it_stages(self) -> None:
        self.write("pay.py", f'key = "{STRIPE}"\n')
        self.git("add", "pay.py")
        code, output = self.check("--commit")
        self.assertEqual(code, 1)
        self.assertIn("credential-staged", output)

    def test_a_repository_with_a_submodule_still_gets_the_security_steps(self) -> None:
        head = self.git("rev-parse", "HEAD")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib")
        self.git("commit", "-q", "-m", "submodule")
        self.assertEqual(self.check()[0], 0)

    def test_a_repository_cannot_replace_the_steps_bkf_adds(self) -> None:
        self.write("bkf.json", json.dumps({"check": {"version": 1, "steps": {"bkf-secrets": {"run": "true", "inputs": ["."]}}}}))
        self.assertEqual(self.check()[0], 2)


if __name__ == "__main__":
    unittest.main()


class SecondReviewTests(SecurityFixture):
    def found(self) -> dict[str, str]:
        return {subject: rule for rule, subject in self.disk()}

    def test_without_a_target_everything_the_branch_has_counts_and_it_says_so(self) -> None:
        self.git("branch", "-m", "develop")
        self.git("switch", "-q", "-c", "f")
        self.write("pay.py", f'key = "{STRIPE}"\n')
        self.commit()
        code, output = self.run_command("secrets")
        self.assertEqual(code, 1)
        self.assertIn("pass --target BRANCH", output)

    def test_an_envrc_is_read_with_or_without_export_and_its_paths_pass(self) -> None:
        self.write(".envrc", f'set -a\nAPI_SECRET={RANDOM}\nexport PATH="$PWD/bin:$PATH"\nexport GOPATH="$HOME/go"\n'
                             'export API_TOKEN="$(op read op://vault/item/token)"\nlocal A=1 B=2\n')
        self.write(".env.sh", f"export OTHER_SECRET={RANDOM}\n")
        self.assertEqual(self.found(), {"API_SECRET": "secret-on-disk", "OTHER_SECRET": "secret-on-disk"})

    def test_an_env_file_that_is_a_link_is_read(self) -> None:
        self.write("shared/vals.txt", f"API_SECRET={RANDOM}\n")
        (self.repo / ".env").symlink_to("shared/vals.txt")
        (self.repo / ".env.local").symlink_to("missing.txt")
        self.assertIn(("secret-on-disk", "API_SECRET"), self.disk())

    def test_a_private_key_is_found_in_build_folders_and_large_files_and_what_is_skipped_is_said(self) -> None:
        key = private_key(self.root)
        self.write(".gitignore", "dist/\nbig/\nhuge.bin\n")
        self.write("dist/signing.key", key)
        self.write("big/notes.txt", "x" * 300_000 + "\n" + key)
        self.write("huge.bin", "x" * 1_100_000)
        notes: list[str] = []
        found = security_secrets.on_disk(self.repo, settings(self.repo), bkf_security.base_of(self.repo), notes)
        self.assertEqual(sorted((f.rule, f.path) for f in found), [("key-on-disk", "big/notes.txt"),
                                                                    ("key-on-disk", "dist/signing.key")])
        self.assertEqual(len(notes), 1)
        self.assertIn("huge.bin", notes[0])

    def test_files_that_did_not_change_are_not_read_again(self) -> None:
        self.write(".gitignore", "data/\n")
        self.write("data/a.txt", f'k = "{STRIPE}"\n')
        self.write("data/b.txt", "nothing\n")
        scanned: list[list[str]] = []
        original = security_secrets._scan_files

        def counting(root: Path, files: list[tuple[str, Path]]) -> dict[str, list[dict[str, object]]]:
            scanned.append(sorted(where for where, _ in files))
            return original(root, files)

        with patch.object(security_secrets, "_scan_files", counting):
            first = self.disk()
            second = self.disk()
            self.write("data/b.txt", f'k = "{STRIPE}"\n')
            third = self.disk()
        self.assertEqual(first, second)
        self.assertEqual(len(third), 2)
        self.assertEqual(scanned, [["data/a.txt", "data/b.txt"], [], ["data/b.txt"]])

    def test_a_password_on_a_private_address_is_not_harmless_and_on_loopback_it_is(self) -> None:
        self.write(".env", "DATABASE_URL=postgres://admin:Sup3rSecretPw@192.168.1.20:5432/prod\n"
                           "LOCAL_URL=postgres://postgres:postgres@localhost:5432/app\n"
                           "API_SECRET=x://" + RANDOM + "\nAPI_HOST=http://192.168.1.20:8080\n")
        self.assertEqual(self.found(), {"DATABASE_URL": "secret-on-disk", "API_SECRET": "secret-on-disk"})

    def test_a_template_counts_only_when_git_tracks_it_and_it_is_scanned_for_shapes(self) -> None:
        self.write(".gitignore", ".env.defaults\n")
        self.write(".env.defaults", f"API_SECRET={RANDOM}\n")
        self.write(".env.example", f"PAY={STRIPE}\n")
        self.git("add", ".env.example")
        self.assertEqual(self.found(), {"API_SECRET": "secret-on-disk", "PAY": "credential-shape"})

    def test_an_env_file_committed_on_the_target_does_not_prove_its_own_values(self) -> None:
        self.write(".env", "DB_PASSWORD=Tr0ub4dor&3-long\n")
        self.git("add", "-f", ".env")
        self.commit()
        self.assertEqual(self.found(), {"DB_PASSWORD": "secret-on-disk"})

    def test_a_comment_never_opens_a_value_and_a_key_without_its_end_cannot_be_read(self) -> None:
        self.declare(local=["SIGNING"])
        self.write(".env", f'# VITE_OLD="abc\nAPI_SECRET={RANDOM}\nAPP_NAME="care"\n')
        self.write(".env.local", f"SIGNING=-----BEGIN\nOTHER_SECRET={RANDOM}\n")
        self.assertEqual(self.disk(), [("secret-on-disk", "API_SECRET"), ("unreadable-line", "line 1")])

    def test_an_ordinary_env_file_passes(self) -> None:
        self.write(".env", "\n".join([
            "AUTH_ENABLED=true", "SKIP_AUTH=false", "COOKIE_SECURE=false", "SESSION_DRIVER=file", "SESSION_TIMEOUT=3600",
            "AUTH_PROVIDER=github", "PINNED_ONLY=1", "CORS_ORIGINS=http://localhost:3000,http://localhost:5173",
            "DATABASE_URL=postgres://${DB_USER}:${DB_PASS}@localhost:5432/app", "API_KEY=op://Private/stripe/key",
            "DB_PASSWORD=${VAULT_DB_PASSWORD}", "AWS_PROFILE", "# PORT=3000 (default)", "# LOG_LEVEL=debug|info|warn",
            "APP_NAME=MyApp", "AWS_REGION=eu-west-1", "TZ=Europe/Lisbon", "DB_NAME=app_v2", "LOG_LEVEL=Info",
        ]) + "\n")
        self.assertEqual(self.disk(), [])

    def test_a_code_under_a_sensitive_name_still_fails(self) -> None:
        self.write(".env", "UNLOCK_PIN=4829\nADMIN_OTP=123456\nDB_PW=horsebattery\n")
        self.assertEqual(sorted(self.found()), ["ADMIN_OTP", "DB_PW", "UNLOCK_PIN"])

    def test_placeholders_and_declared_public_tokens_are_not_secrets(self) -> None:
        self.declare(public=["NEXT_PUBLIC_MAPBOX_TOKEN"])
        self.write(".env.example", "VITE_API_TOKEN=your_token_here\nNEXT_PUBLIC_POSTHOG_TOKEN=phc_your_project_token\n"
                                   "DATABASE_URL=mongodb+srv://<user>:<password>@cluster0.mongodb.net\n"
                                   "PG=postgres://app:${DB_PASSWORD}@db.example.com\n")
        self.git("add", "-A")
        self.write(".env", "NEXT_PUBLIC_MAPBOX_TOKEN=" + "pk." + "eyJ1IjoiYSJ9.abcdef\n")
        self.assertEqual(self.disk(), [])

    def test_a_registry_token_is_found_written_out_but_not_as_a_reference(self) -> None:
        self.write(".npmrc", '//registry.npmjs.org/:_authToken="${NPM_TOKEN}"\n')
        self.assertEqual(self.disk(), [])
        self.write(".npmrc", "_auth" + "=" + base64.b64encode(b"user:not-a-password").decode() + "\n")
        self.assertEqual(self.disk(), [("credential-in-file", "_authToken")])

    def test_a_copy_of_an_env_file_is_still_one(self) -> None:
        self.write(".env.local copy", f"API_SECRET={RANDOM}\n")
        self.write(".env_local", f"API_SECRET={RANDOM}\n")
        self.assertEqual(len(self.disk()), 2)

    def test_a_credential_in_a_comment_or_after_a_value_is_found(self) -> None:
        self.write(".env", f"# old key {STRIPE}\nPORT=3000 # {STRIPE}\n")
        self.assertEqual(self.disk(), [("credential-shape", "PORT"), ("credential-shape", "line 1")])

    def test_a_secrets_file_kept_aside_is_scanned_with_every_rule(self) -> None:
        self.write(".gitignore", "secrets.json\nterraform.tfvars\n")
        self.write("secrets.json", json.dumps({"apiKey": RANDOM, "client_secret": RANDOM[::-1]}))
        self.assertTrue(all(rule == "credential-in-file" for rule, _ in self.disk()))
        self.assertTrue(self.disk())


class CheckNoteTests(unittest.TestCase):
    def test_notes_of_the_steps_bkf_adds_are_read_from_their_log(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "bkf-dependencies.log"
            log.write_text("Nothing to fix.\nNote: the list of known vulnerabilities could not be updated\n")
            self.assertEqual(bkf_check._notes(log), ["Note: the list of known vulnerabilities could not be updated"])
            self.assertEqual(bkf_check._notes(Path(directory) / "missing.log"), [])
