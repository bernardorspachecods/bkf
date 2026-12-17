from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from ruamel.yaml import YAML

from test_security import GIT_IDENTITY

WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "release.yml"
SIGNERS_BLOCK = re.compile(r"<<'SIGNERS'\n.*?^SIGNERS\n", re.DOTALL | re.MULTILINE)


def workflow() -> dict:
    return YAML(typ="safe").load(WORKFLOW.read_text(encoding="utf-8"))


def step(step_id: str) -> dict:
    steps = [s for s in workflow()["jobs"]["release"]["steps"] if s.get("id") == step_id]
    if len(steps) != 1:
        raise AssertionError(f"release must have exactly one step with id {step_id}, found {len(steps)}")
    return steps[0]


def check_script() -> str:
    return step("check")["run"]


def identity_script() -> str:
    return step("identity")["run"]


def stamp(hours_ago: float = 0) -> str:
    moment = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return moment.strftime("%Y%m%dT%H%M%SZ")


def jwt(claims: dict) -> str:
    def encode(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    return ".".join([encode(b'{"alg":"RS256"}'), encode(json.dumps(claims).encode()), "signature"])


def with_signers(script: str, lines: str) -> str:
    if len(SIGNERS_BLOCK.findall(script)) != 1:
        raise AssertionError("the signers list must appear once in the check script")
    return SIGNERS_BLOCK.sub(lambda _: f"<<'SIGNERS'\n{lines}SIGNERS\n", script)


class ReleaseFixture(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "repo"
        self.origin = self.root / "origin.git"
        self.keys = {name: self.keygen(name) for name in ("signer", "other")}
        self.signers = self.root / "signers.sh"
        self.signers.write_text(self.script_with_key(self.keys["signer"][1]), encoding="utf-8")
        self.runner_temp = self.root / "runner"
        self.runner_temp.mkdir()
        self.output = self.root / "output"
        self.output.write_text("", encoding="utf-8")

        subprocess.run(["git", "init", "-q", "--bare", str(self.origin)], check=True)
        self.repo.mkdir()
        self.git_repo("init", "-q", "-b", "main")
        self.git_repo("remote", "add", "origin", str(self.origin))
        self.write_bkf({"release": {"version": 1, "environments": {"production": {"run": "echo deploy"}}}})
        self.git_repo("add", "-A")
        self.git_repo("commit", "-q", "-m", "release")
        self.git_repo("push", "-q", "origin", "main")

    def keygen(self, name: str) -> tuple[Path, str]:
        path = self.root / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(path)], check=True)
        public = path.with_suffix(".pub").read_text(encoding="utf-8").split()
        return path, f"{public[0]} {public[1]}"

    def script_with_key(self, public_key: str) -> str:
        return with_signers(check_script(), f"* {public_key}\n")

    def git_repo(self, *arguments: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *GIT_IDENTITY, *arguments], capture_output=True,
                              text=True, check=True).stdout.strip()

    def write_bkf(self, document: dict) -> None:
        (self.repo / "bkf.json").write_text(json.dumps(document), encoding="utf-8")

    def sign_tag(self, name: str, key: str = "signer") -> None:
        self.git_repo("-c", "gpg.format=ssh", "-c", f"user.signingkey={self.keys[key][0]}",
                      "tag", "-s", name, "-m", "release")

    def tag_name(self, environment: str = "production", hours_ago: float = 0) -> str:
        return f"release/{environment}/{stamp(hours_ago)}"

    def verify(self, *, ref: str | None = None, attempt: str = "1", script: Path | None = None,
               event_commit: str | None = None) -> subprocess.CompletedProcess:
        ref = ref or f"refs/tags/{self.tag_name()}"
        environment = {
            **os.environ,
            "GITHUB_REF": ref,
            "EVENT_COMMIT": event_commit or self.git_repo("rev-parse", f"{ref}^{{commit}}"),
            "RUN_ATTEMPT": attempt,
            "RUNNER_TEMP": str(self.runner_temp),
            "GITHUB_OUTPUT": str(self.output),
        }
        return subprocess.run(["bash", str(script or self.signers)], cwd=self.repo, env=environment,
                              capture_output=True, text=True)

    def assertRefused(self, result: subprocess.CompletedProcess, reason: str) -> None:
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn(reason, result.stderr)
        self.assertIn("To fix", result.stderr)


class VerifyTests(ReleaseFixture):
    def test_a_tag_signed_by_a_listed_key_on_main_passes(self) -> None:
        name = self.tag_name()
        self.sign_tag(name)
        result = self.verify(ref=f"refs/tags/{name}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(encoding="utf-8").strip(), "environment=production")

    def test_an_unsigned_annotated_tag_is_refused(self) -> None:
        name = self.tag_name()
        self.git_repo("tag", "-a", name, "-m", "release")
        self.assertRefused(self.verify(ref=f"refs/tags/{name}"), "no valid SSH signature")

    def test_a_tag_signed_by_another_key_is_refused(self) -> None:
        name = self.tag_name()
        self.sign_tag(name, key="other")
        self.assertRefused(self.verify(ref=f"refs/tags/{name}"), "no valid SSH signature")

    def test_a_lightweight_tag_is_refused(self) -> None:
        name = self.tag_name()
        self.git_repo("tag", name)
        self.assertRefused(self.verify(ref=f"refs/tags/{name}"), "not annotated")

    def test_a_signed_tag_copied_to_another_environment_is_refused(self) -> None:
        signed = self.tag_name(environment="test")
        self.sign_tag(signed)
        copied = f"refs/tags/release/production/{stamp()}"
        self.git_repo("update-ref", copied, self.git_repo("rev-parse", f"refs/tags/{signed}"))
        self.assertRefused(self.verify(ref=copied), "the tag object is named 'release/test/")

    def test_a_signed_tag_copied_under_a_new_stamp_is_refused(self) -> None:
        signed = self.tag_name(hours_ago=3)
        self.sign_tag(signed)
        copied = f"refs/tags/release/production/{stamp()}"
        self.git_repo("update-ref", copied, self.git_repo("rev-parse", f"refs/tags/{signed}"))
        self.assertRefused(self.verify(ref=copied), f"the tag object is named 'release/production/{signed.split('/')[-1]}'")

    def test_a_tag_on_another_commit_than_the_run_is_refused(self) -> None:
        name = self.tag_name()
        self.sign_tag(name)
        self.git_repo("commit", "-q", "--allow-empty", "-m", "later")
        later = self.git_repo("rev-parse", "HEAD")
        self.assertRefused(self.verify(ref=f"refs/tags/{name}", event_commit=later), "the tag points at")

    def test_a_commit_outside_main_is_refused(self) -> None:
        name = self.tag_name()
        self.git_repo("checkout", "-q", "-b", "feature")
        (self.repo / "feature.txt").write_text("feature\n", encoding="utf-8")
        self.git_repo("add", "-A")
        self.git_repo("commit", "-q", "-m", "feature")
        self.sign_tag(name)
        self.assertRefused(self.verify(ref=f"refs/tags/{name}"), "is not on main")

    def test_a_stamp_older_than_one_hour_is_refused(self) -> None:
        name = self.tag_name(hours_ago=2)
        self.sign_tag(name)
        self.assertRefused(self.verify(ref=f"refs/tags/{name}"), "over an hour old")

    def test_a_second_attempt_is_refused(self) -> None:
        name = self.tag_name()
        self.sign_tag(name)
        self.assertRefused(self.verify(ref=f"refs/tags/{name}", attempt="2"), "attempt 2")

    def test_a_ref_outside_release_is_refused(self) -> None:
        name = f"deploy/production/{stamp()}"
        self.sign_tag(name)
        self.assertRefused(self.verify(ref=f"refs/tags/{name}"), "is not a tag refs/tags/release/")

    def test_an_environment_missing_from_bkf_json_is_refused(self) -> None:
        name = self.tag_name(environment="staging")
        self.sign_tag(name)
        self.assertRefused(self.verify(ref=f"refs/tags/{name}"), "release.environments.staging.run")

    def test_an_empty_signers_list_refuses_every_tag(self) -> None:
        name = self.tag_name()
        self.sign_tag(name)
        shipped = self.root / "shipped.sh"
        shipped.write_text(with_signers(check_script(), ""), encoding="utf-8")
        self.assertRefused(self.verify(ref=f"refs/tags/{name}", script=shipped), "signer list")


class IdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.script = Path(directory.name) / "identity.sh"
        self.script.write_text(identity_script(), encoding="utf-8")

    def run_identity(self, token: str) -> subprocess.CompletedProcess:
        body = json.dumps({"value": token}).encode()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *arguments: object) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        environment = {
            **os.environ,
            "ACTIONS_ID_TOKEN_REQUEST_URL": f"http://127.0.0.1:{server.server_address[1]}/",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "request-token",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }
        return subprocess.run(["bash", str(self.script)], env=environment, capture_output=True, text=True)

    def claims(self, **overrides: str) -> dict:
        claims = {
            "sub": "repo:owner/repo:environment:production",
            "aud": "https://github.com/owner",
            "job_workflow_ref": "owner/repo/.github/workflows/release.yml@" + "a" * 40,
            "run_attempt": "1",
        }
        claims.update(overrides)
        return claims

    def test_prints_the_four_claims_and_never_the_token(self) -> None:
        token = jwt(self.claims())
        result = self.run_identity(token)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"::add-mask::{token}", result.stdout)
        for line in ("  sub: repo:owner/repo:environment:production", "  aud: https://github.com/owner",
                     f"  job_workflow_ref: owner/repo/.github/workflows/release.yml@{'a' * 40}",
                     "  run_attempt: 1"):
            self.assertIn(line, result.stdout.splitlines())
        visible = "\n".join(line for line in result.stdout.splitlines() if not line.startswith("::add-mask::"))
        self.assertNotIn(token, visible)
        self.assertNotIn(token, result.stderr)

    def test_a_token_without_job_workflow_ref_fails_the_step(self) -> None:
        claims = self.claims()
        del claims["job_workflow_ref"]
        result = self.run_identity(jwt(claims))
        self.assertNotEqual(result.returncode, 0)

    def test_a_branch_ref_warns_and_passes(self) -> None:
        result = self.run_identity(jwt(self.claims(job_workflow_ref="owner/repo/.github/workflows/release.yml@refs/heads/main")))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("::warning::release: the reusable workflow is not pinned to a commit", result.stdout)

    def test_a_full_commit_sha_does_not_warn(self) -> None:
        result = self.run_identity(jwt(self.claims()))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("::warning::", result.stdout)


class WorkflowShapeTests(unittest.TestCase):
    def test_release_is_the_only_job_with_read_and_identity_permissions(self) -> None:
        jobs = workflow()["jobs"]
        self.assertEqual(list(jobs), ["release"])
        self.assertEqual(jobs["release"]["permissions"], {"contents": "write", "id-token": "write"})
        self.assertNotIn("needs", jobs["release"])

    def test_checks_run_before_the_secrets_are_read(self) -> None:
        steps = workflow()["jobs"]["release"]["steps"]
        check = next(i for i, s in enumerate(steps) if s.get("id") == "check")
        identity = next(i for i, s in enumerate(steps) if s.get("id") == "identity")
        infisical = [i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("Infisical/")]
        self.assertEqual(len(infisical), 1)
        self.assertLess(check, infisical[0])
        self.assertLess(identity, infisical[0])

    def test_the_environment_comes_from_the_check_step(self) -> None:
        steps = workflow()["jobs"]["release"]["steps"]
        infisical = next(s for s in steps if str(s.get("uses", "")).startswith("Infisical/"))
        self.assertEqual(infisical["with"]["env-slug"], "${{ steps.check.outputs.environment }}")
        run_step = next(s for s in steps if "GITHUB_TOKEN" in s.get("env", {}))
        self.assertEqual(run_step["env"]["ENVIRONMENT"], "${{ steps.check.outputs.environment }}")
        self.assertEqual(run_step["env"]["GITHUB_TOKEN"], "${{ github.token }}")

    def test_release_checks_out_full_history_without_credentials(self) -> None:
        steps = workflow()["jobs"]["release"]["steps"]
        checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
        self.assertEqual(checkout["with"]["fetch-depth"], 0)

    def test_expressions_never_enter_a_run_step(self) -> None:
        for name, job in workflow()["jobs"].items():
            for step_ in job["steps"]:
                if "run" in step_:
                    self.assertNotIn("${{", step_["run"], f"{name} has an expression in run")

    def test_every_checkout_keeps_no_credentials(self) -> None:
        for name, job in workflow()["jobs"].items():
            for step_ in job["steps"]:
                if str(step_.get("uses", "")).startswith("actions/checkout@"):
                    self.assertIs(step_["with"]["persist-credentials"], False, name)

    def test_every_action_is_pinned_to_a_full_sha(self) -> None:
        for name, job in workflow()["jobs"].items():
            for step_ in job["steps"]:
                if "uses" in step_:
                    self.assertRegex(step_["uses"], r"@[0-9a-f]{40}$", f"{name}: {step_['uses']}")


if __name__ == "__main__":
    unittest.main()
