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


def record_script() -> str:
    return workflow()["jobs"]["release"]["steps"][-1]["run"]


def identity_script() -> str:
    return step("identity")["run"]


def workflow_inputs() -> dict:
    document = workflow()
    triggers = document["on"] if "on" in document else document[True]
    return triggers["workflow_call"]["inputs"]


def input_default(name: str) -> str:
    return workflow_inputs()[name]["default"]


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
               event_commit: str | None = None, domain: str | None = None,
               secret_paths: str | None = None) -> subprocess.CompletedProcess:
        ref = ref or f"refs/tags/{self.tag_name()}"
        environment = {
            **os.environ,
            "GITHUB_REF": ref,
            "EVENT_COMMIT": event_commit or self.git_repo("rev-parse", f"{ref}^{{commit}}"),
            "RUN_ATTEMPT": attempt,
            "DOMAIN": domain if domain is not None else input_default("domain"),
            "SECRET_PATHS": secret_paths if secret_paths is not None else input_default("secret-paths"),
            "RUNNER_TEMP": str(self.runner_temp),
            "GITHUB_OUTPUT": str(self.output),
        }
        return subprocess.run(["bash", str(script or self.signers)], cwd=self.repo, env=environment,
                              capture_output=True, text=True)

    def outputs(self) -> dict[str, str]:
        return dict(line.split("=", 1) for line in self.output.read_text(encoding="utf-8").splitlines() if line)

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
        self.assertEqual(self.outputs()["environment"], "production")
        self.assertEqual(self.outputs()["path-1"], "/")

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


class PromotionTests(ReleaseFixture):
    RECORDED = "20260101T000000Z"
    NEWER = "20260102T000000Z"

    def commit_bkf(self, document: dict) -> None:
        self.write_bkf(document)
        self.git_repo("add", "-A")
        self.git_repo("commit", "-q", "-m", "bkf")
        self.git_repo("push", "-q", "origin", "main")

    def promotable(self, after: str | None = "test", version: int = 2) -> None:
        production = {"run": "echo p"}
        if after is not None:
            production["after"] = after
        self.commit_bkf({"release": {"version": version,
                                     "environments": {"test": {"run": "echo t"}, "production": production}}})

    def record(self, recorded_stamp: str, *, signed_stamp: str | None = None, key: str = "signer") -> None:
        name = f"release/test/{signed_stamp or recorded_stamp}"
        self.sign_tag(name, key=key)
        target = self.git_repo("rev-parse", f"refs/tags/{name}")
        self.git_repo("update-ref", f"refs/tags/released/test/{recorded_stamp}", target)

    def production(self) -> tuple[str, subprocess.CompletedProcess]:
        name = self.tag_name()
        self.sign_tag(name)
        return name, self.verify(ref=f"refs/tags/{name}")

    def test_a_version_2_promotion_with_a_record_of_the_commit_passes(self) -> None:
        self.promotable()
        self.record(self.RECORDED)
        name, result = self.production()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.outputs()["version"], "2")
        self.assertEqual(self.outputs()["tag"], name)
        self.assertEqual(self.outputs()["promoted-from"], f"release/test/{self.RECORDED}")

    def test_the_newest_valid_record_wins(self) -> None:
        self.promotable()
        self.record(self.RECORDED)
        self.record(self.NEWER)
        _, result = self.production()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.outputs()["promoted-from"], f"release/test/{self.NEWER}")

    def test_an_invalid_newer_record_is_skipped_for_an_older_valid_one(self) -> None:
        self.promotable()
        self.record(self.RECORDED)
        self.record(self.NEWER, key="other")
        _, result = self.production()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.outputs()["promoted-from"], f"release/test/{self.RECORDED}")

    def test_a_promotion_without_a_record_is_refused(self) -> None:
        self.promotable()
        _, result = self.production()
        self.assertRefused(result, "has no successful release to test")

    def test_a_record_of_another_commit_is_refused(self) -> None:
        self.promotable()
        self.record(self.RECORDED)
        self.git_repo("commit", "-q", "--allow-empty", "-m", "later")
        self.git_repo("push", "-q", "origin", "main")
        _, result = self.production()
        self.assertRefused(result, "has no successful release to test")

    def test_a_record_whose_tag_object_has_another_name_is_refused(self) -> None:
        self.promotable()
        self.record(self.RECORDED, signed_stamp=self.NEWER)
        _, result = self.production()
        self.assertRefused(result, "has no successful release to test")

    def test_a_record_signed_by_an_unlisted_key_is_refused(self) -> None:
        self.promotable()
        self.record(self.RECORDED, key="other")
        _, result = self.production()
        self.assertRefused(result, "has no successful release to test")

    def test_after_with_version_1_is_refused(self) -> None:
        self.promotable(version=1)
        _, result = self.production()
        self.assertRefused(result, "release.environments.production.after needs release.version 2")

    def test_after_naming_the_environment_itself_is_refused(self) -> None:
        self.promotable(after="production")
        _, result = self.production()
        self.assertRefused(result, "release.environments.production.after must name another environment")

    def test_after_naming_an_undeclared_environment_is_refused(self) -> None:
        self.promotable(after="staging")
        _, result = self.production()
        self.assertRefused(result, "release.environments.production.after must name another environment")

    def test_a_version_2_release_without_after_passes_with_an_empty_source(self) -> None:
        self.promotable(after=None)
        _, result = self.production()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.outputs()["version"], "2")
        self.assertEqual(self.outputs()["promoted-from"], "")

    def test_a_version_1_release_passes_with_an_empty_source(self) -> None:
        _, result = self.production()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.outputs()["version"], "1")
        self.assertEqual(self.outputs()["promoted-from"], "")

    def test_any_other_version_is_refused(self) -> None:
        self.promotable(version=3)
        _, result = self.production()
        self.assertRefused(result, "bkf.json does not have release.version 1 or 2")


class SecretFolderTests(ReleaseFixture):
    def passing(self, **inputs: str) -> subprocess.CompletedProcess:
        name = self.tag_name()
        self.sign_tag(name)
        return self.verify(ref=f"refs/tags/{name}", **inputs)

    def paths(self, secret_paths: str) -> list[str]:
        result = self.passing(secret_paths=secret_paths)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [self.outputs()[f"path-{n}"] for n in range(1, 6)]

    def test_the_default_reads_only_the_root_folder(self) -> None:
        self.assertEqual(self.paths(input_default("secret-paths")), ["/", "", "", "", ""])

    def test_three_folders_keep_their_order_and_skip_blank_lines(self) -> None:
        self.assertEqual(self.paths("\n  /a  \n\n/b/c\n   /d_e-f  \n\n"), ["/a", "/b/c", "/d_e-f", "", ""])

    def test_a_relative_folder_is_refused(self) -> None:
        self.assertRefused(self.passing(secret_paths="a/b"), "the secret folder 'a/b' is not an Infisical path")

    def test_a_folder_with_dot_dot_is_refused(self) -> None:
        self.assertRefused(self.passing(secret_paths="/a/../b"), "the secret folder '/a/../b' is not an Infisical path")

    def test_a_repeated_folder_is_refused(self) -> None:
        self.assertRefused(self.passing(secret_paths="/a\n/b\n/a"), "the secret folder '/a' is listed twice")

    def test_six_folders_are_refused(self) -> None:
        self.assertRefused(self.passing(secret_paths="/a\n/b\n/c\n/d\n/e\n/f"),
                           "secret-paths lists 6 folders; at most 5 are read")

    def test_an_empty_list_is_refused(self) -> None:
        self.assertRefused(self.passing(secret_paths="  \n\n "), "secret-paths lists no folder")

    def test_an_http_domain_is_refused(self) -> None:
        self.assertRefused(self.passing(domain="http://app.example.com"),
                           "the domain 'http://app.example.com' is not an https URL of an Infisical instance")

    def test_a_domain_with_a_path_is_refused(self) -> None:
        self.assertRefused(self.passing(domain="https://example.com/path"),
                           "the domain 'https://example.com/path' is not an https URL")

    def test_a_domain_with_a_space_is_refused(self) -> None:
        self.assertRefused(self.passing(domain="https://exa mple.com"),
                           "the domain 'https://exa mple.com' is not an https URL")

    def test_a_domain_with_a_port_and_a_trailing_slash_is_accepted(self) -> None:
        result = self.passing(domain="https://infisical.example.com:8443/")
        self.assertEqual(result.returncode, 0, result.stderr)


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


class RecordTests(ReleaseFixture):
    def setUp(self) -> None:
        super().setUp()
        self.script = self.root / "record.sh"
        self.script.write_text(record_script(), encoding="utf-8")
        self.name = self.tag_name()
        self.sign_tag(self.name)
        self.object = self.git_repo("rev-parse", f"refs/tags/{self.name}")
        self.record_ref = "refs/tags/released/" + self.name[len("release/"):]

    def record(self, *, version: str = "2", repository: str = "origin", token: str = "token-value") -> subprocess.CompletedProcess:
        environment = {
            **os.environ,
            "TAG": self.name,
            "VERSION": version,
            "GITHUB_TOKEN": token,
            "GITHUB_SERVER_URL": str(self.root),
            "GITHUB_REPOSITORY": repository,
        }
        return subprocess.run(["bash", str(self.script)], cwd=self.repo, env=environment,
                              capture_output=True, text=True)

    def pushed(self) -> str:
        return subprocess.run(["git", "-C", str(self.origin), "rev-parse", "-q", "--verify", self.record_ref],
                              capture_output=True, text=True).stdout.strip()

    def test_the_record_is_pushed_and_points_at_the_tag_object(self) -> None:
        result = self.record()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pushed(), self.object)

    def test_a_second_run_of_the_same_tag_succeeds(self) -> None:
        self.assertEqual(self.record().returncode, 0)
        result = self.record()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pushed(), self.object)

    def test_a_failed_push_fails_a_version_2_run(self) -> None:
        result = self.record(version="2", repository="missing")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"::error::release: the release ran, but its record {self.record_ref} was not pushed", result.stderr)
        self.assertIn(f"To fix: push it with git push origin {self.object}:{self.record_ref}", result.stderr)

    def test_a_failed_push_only_warns_a_version_1_run(self) -> None:
        result = self.record(version="1", repository="missing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"::warning::release: the release ran, but its record {self.record_ref} was not pushed; "
                      f"push it with git push origin {self.object}:{self.record_ref}", result.stdout)
        self.assertNotIn("::error::", result.stdout + result.stderr)

    def test_the_auth_value_is_masked_and_printed_nowhere_else(self) -> None:
        token = "token-value-123"
        auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        for repository in ("origin", "missing"):
            result = self.record(token=token, repository=repository, version="2")
            self.assertIn(f"::add-mask::{auth}", result.stdout.splitlines(), repository)
            output = result.stdout + result.stderr
            self.assertNotIn(token, output, repository)
            for line in output.splitlines():
                if line != f"::add-mask::{auth}":
                    self.assertNotIn(auth, line, repository)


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
        self.assertEqual(len(infisical), 5)
        self.assertLess(check, infisical[0])
        self.assertLess(identity, infisical[0])

    def test_the_environment_comes_from_the_check_step(self) -> None:
        steps = workflow()["jobs"]["release"]["steps"]
        infisical = next(s for s in steps if str(s.get("uses", "")).startswith("Infisical/"))
        self.assertEqual(infisical["with"]["env-slug"], "${{ steps.check.outputs.environment }}")
        run_step = next(s for s in steps if "GITHUB_TOKEN" in s.get("env", {}))
        self.assertEqual(run_step["env"]["ENVIRONMENT"], "${{ steps.check.outputs.environment }}")
        self.assertEqual(run_step["env"]["GITHUB_TOKEN"], "${{ github.token }}")

    def test_the_check_step_gets_the_domain_and_folders_from_inputs(self) -> None:
        self.assertEqual(step("check")["env"]["DOMAIN"], "${{ inputs.domain }}")
        self.assertEqual(step("check")["env"]["SECRET_PATHS"], "${{ inputs.secret-paths }}")

    def test_the_inputs_default_to_the_public_instance_and_the_root_folder(self) -> None:
        inputs = workflow_inputs()
        self.assertEqual(inputs["domain"]["default"], "https://app.infisical.com")
        self.assertEqual(inputs["secret-paths"]["default"], "/")
        self.assertIs(inputs["domain"]["required"], False)
        self.assertIs(inputs["secret-paths"]["required"], False)

    def test_five_secret_steps_each_read_their_folder_after_the_checks(self) -> None:
        steps = workflow()["jobs"]["release"]["steps"]
        check = next(i for i, s in enumerate(steps) if s.get("id") == "check")
        identity = next(i for i, s in enumerate(steps) if s.get("id") == "identity")
        run = next(i for i, s in enumerate(steps) if "GITHUB_TOKEN" in s.get("env", {}))
        secrets = [(i, s) for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("Infisical/")]
        self.assertEqual(len(secrets), 5)
        for n, (index, secret) in enumerate(secrets, start=1):
            self.assertGreater(index, check)
            self.assertGreater(index, identity)
            self.assertLess(index, run)
            self.assertEqual(secret["if"], f"steps.check.outputs.path-{n} != ''")
            self.assertEqual(secret["with"]["secret-path"], f"${{{{ steps.check.outputs.path-{n} }}}}")
            self.assertEqual(secret["with"]["domain"], "${{ inputs.domain }}")
            self.assertNotIn("recursive", secret["with"])
            self.assertNotIn("include-imports", secret["with"])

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

    def test_the_record_step_is_last_and_runs_only_when_earlier_steps_passed(self) -> None:
        steps = workflow()["jobs"]["release"]["steps"]
        self.assertIn("record", record_script())
        self.assertNotIn("if", steps[-1])
        self.assertNotIn("continue-on-error", steps[-1])
        self.assertEqual(steps[-1]["env"]["TAG"], "${{ steps.check.outputs.tag }}")

    def test_the_run_step_receives_the_promotion_from_the_check_step(self) -> None:
        steps = workflow()["jobs"]["release"]["steps"]
        run_step = next(s for s in steps if "ENVIRONMENT" in s.get("env", {}))
        self.assertEqual(run_step["env"]["BKF_RELEASE_PROMOTED_FROM"], "${{ steps.check.outputs.promoted-from }}")


if __name__ == "__main__":
    unittest.main()
