from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bkf_check
import bkf_security
import security_secrets
import security_supply
import security_tools
from security_rules import Finding, SecurityError, settings

REAL_PROGRAMS = {name: security_tools.program(name) for name in ("gitleaks", "zizmor")}
GIT_IDENTITY = ["-c", "user.email=security@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]
RANDOM = hashlib.sha256(b"not a real secret").hexdigest()
STRIPE = "sk_" + "live_" + hashlib.sha256(b"not a real key").hexdigest()[:40]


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
            patch.object(security_secrets, "program", REAL_PROGRAMS.__getitem__),
            patch.object(security_supply, "program", REAL_PROGRAMS.__getitem__),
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
                      security_secrets.on_disk(self.repo, settings(self.repo)))

    def tree(self, rule: str) -> list[tuple[str, str]]:
        found = bkf_security.inspect(self.repo, settings(self.repo), ("dependencies", "ci"))
        return sorted((finding.path, finding.subject) for finding in [*found.new, *found.old] if finding.rule == rule)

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
        self.git("add", "-A")
        self.write(".env", f"LOCAL_PASSWORD=short\nOTHER_PASSWORD={RANDOM}\n")
        self.assertEqual(self.disk(), [])

    def test_a_changed_value_is_not_covered_by_the_example(self) -> None:
        self.write(".env.example", "LOCAL_PASSWORD=short\n")
        self.git("add", "-A")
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
        self.write("server.pem", "-----BEGIN " + "PRIVATE KEY-----\nabc\n")
        self.write("ca.pem", "-----BEGIN CERTIFICATE-----\nabc\n")
        self.write("android/debug.keystore", "binary")
        self.assertEqual(self.disk(), [("key-on-disk", "app.p12"), ("key-on-disk", "server.pem")])


class CommitTests(SecurityFixture):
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
        npx, dlx = "np" + "x", "pnpm " + "dlx"
        self.write("run.sh", f"{npx} -y cowsay hi\n{npx} -y prettier@3.1.0 .\n{npx} tsc\n{dlx} @scope/tool run\n")
        self.write(".mcp.json", json.dumps({"mcpServers": {"x": {"command": npx, "args": ["-y", "some-mcp"]}}}))
        self.write("README.md", f"{npx} -y anything\n")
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
        self.assertEqual(self.report("9.8"), [])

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

            with patch.object(security_supply, "run", offline), \
                    patch.object(security_supply, "program", lambda name: name), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SecurityError):
                    security_supply.vulnerabilities(tree)
                stamp = Path(directory) / "osv/fetched-uv.lock"
                stamp.touch()
                os.utime(stamp, (0, 0))
                self.assertEqual(security_supply.vulnerabilities(tree), [])
            self.assertEqual(len(calls), 3)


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


class SettingsTests(SecurityFixture):
    def test_a_mistake_in_the_section_is_refused(self) -> None:
        for section in ({"version": 2}, {"version": 1, "secrets": []}, {"version": 1, "local": ["A"], "public": ["A"]},
                        {"version": 1, "local": "A"}):
            with self.subTest(section=section):
                self.write("bkf.json", json.dumps({"security": section}))
                self.assertEqual(self.run_command("secrets")[0], 2)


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
        for name, path in REAL_PROGRAMS.items():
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

    def test_a_repository_cannot_replace_the_steps_bkf_adds(self) -> None:
        self.write("bkf.json", json.dumps({"check": {"version": 1, "steps": {"bkf-secrets": {"run": "true", "inputs": ["."]}}}}))
        self.assertEqual(self.check()[0], 2)


if __name__ == "__main__":
    unittest.main()
