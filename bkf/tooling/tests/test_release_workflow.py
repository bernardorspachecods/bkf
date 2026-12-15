from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ruamel.yaml import YAML

from test_security import GIT_IDENTITY

WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "release.yml"
SIGNERS_BLOCK = re.compile(r"<<'SIGNERS'\n.*?^SIGNERS\n", re.DOTALL | re.MULTILINE)


def workflow() -> dict:
    return YAML(typ="safe").load(WORKFLOW.read_text(encoding="utf-8"))


def verify_script() -> str:
    steps = workflow()["jobs"]["verify"]["steps"]
    scripts = [step["run"] for step in steps if "run" in step]
    if len(scripts) != 1:
        raise AssertionError(f"verify must have exactly one run step, found {len(scripts)}")
    return scripts[0]


def stamp(hours_ago: float = 0) -> str:
    moment = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return moment.strftime("%Y%m%dT%H%M%SZ")



def with_signers(script: str, lines: str) -> str:
    if len(SIGNERS_BLOCK.findall(script)) != 1:
        raise AssertionError("the signers list must appear once in the verify script")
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
        return with_signers(verify_script(), f"* {public_key}\n")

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

    def verify(self, *, ref: str | None = None, attempt: str = "1", script: Path | None = None) -> subprocess.CompletedProcess:
        environment = {
            **os.environ,
            "GITHUB_REF": ref or f"refs/tags/{self.tag_name()}",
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
        shipped.write_text(with_signers(verify_script(), ""), encoding="utf-8")
        self.assertRefused(self.verify(ref=f"refs/tags/{name}", script=shipped), "signer list")


class WorkflowShapeTests(unittest.TestCase):
    def test_verify_has_only_read_permissions_and_no_identity_token(self) -> None:
        self.assertEqual(workflow()["jobs"]["verify"]["permissions"], {"contents": "read"})

    def test_release_waits_for_verify_and_asks_for_an_identity_token(self) -> None:
        release = workflow()["jobs"]["release"]
        self.assertEqual(release["needs"], "verify")
        self.assertEqual(release["permissions"], {"contents": "write", "id-token": "write"})
        checkout = next(
            s for s in release["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")
        )
        self.assertEqual(checkout["with"]["fetch-depth"], 0)
        run_step = next(s for s in release["steps"] if "run" in s)
        self.assertEqual(run_step["env"]["GITHUB_TOKEN"], "${{ github.token }}")

    def test_expressions_never_enter_a_run_step(self) -> None:
        for name, job in workflow()["jobs"].items():
            for step in job["steps"]:
                if "run" in step:
                    self.assertNotIn("${{", step["run"], f"{name} has an expression in run")

    def test_every_checkout_keeps_no_credentials(self) -> None:
        for name, job in workflow()["jobs"].items():
            for step in job["steps"]:
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    self.assertIs(step["with"]["persist-credentials"], False, name)

    def test_every_action_is_pinned_to_a_full_sha(self) -> None:
        for name, job in workflow()["jobs"].items():
            for step in job["steps"]:
                if "uses" in step:
                    self.assertRegex(step["uses"], r"@[0-9a-f]{40}$", f"{name}: {step['uses']}")


if __name__ == "__main__":
    unittest.main()
