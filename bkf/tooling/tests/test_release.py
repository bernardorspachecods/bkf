from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bkf_release

EMAIL = "release@example.invalid"
DECLARATION = {"release": {"version": 1, "environments": {"prod": {"run": "make deploy"}}}}
TAG = re.compile(r"release/prod/\d{8}T\d{6}Z")


class Terminal(io.StringIO):
    def __init__(self, text: str, terminal: bool) -> None:
        super().__init__(text)
        self.terminal = terminal

    def isatty(self) -> bool:
        return self.terminal


class ReleaseFixture(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.origin = self.root / "origin.git"
        self.repo = self.root / "repo"
        self.keys = self.root / "keys"
        self.repo.mkdir()
        self.keys.mkdir()
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-q", "-f", str(self.keys / "id_ed25519")], check=True)
        public = (self.keys / "id_ed25519.pub").read_text(encoding="utf-8").strip()
        (self.keys / "allowed_signers").write_text(f"{EMAIL} {public}\n", encoding="utf-8")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "release test")
        self.git("config", "user.email", EMAIL)
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "tag.gpgsign", "false")
        self.sign_with_ssh()
        self.git("config", "gpg.ssh.allowedSignersFile", str(self.keys / "allowed_signers"))
        self.write("bkf.json", json.dumps(DECLARATION))
        self.commit("first change")
        self.git("remote", "add", "origin", str(self.origin))
        self.git("push", "-q", "origin", "main")
        moments = iter([f"202601{day:02d}T000000Z" for day in range(1, 11)])
        patcher = patch.object(bkf_release, "stamp", side_effect=lambda: next(moments))
        patcher.start()
        self.addCleanup(patcher.stop)

    def sign_with_ssh(self) -> None:
        self.git("config", "gpg.format", "ssh")
        self.git("config", "user.signingkey", str(self.keys / "id_ed25519"))

    def git(self, *arguments: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *arguments], capture_output=True, text=True,
                              check=True).stdout.strip()

    def write(self, name: str, text: str) -> None:
        (self.repo / name).write_text(text, encoding="utf-8")

    def commit(self, subject: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)

    def publish_commit(self, subject: str) -> None:
        self.commit(subject)
        self.git("push", "-q", "origin", "main")

    def record(self, tag: str, object_name: str | None = None) -> None:
        target = object_name or self.git("rev-parse", f"refs/tags/{tag}")
        released = "released/" + tag.removeprefix("release/")
        subprocess.run(["git", "-C", str(self.origin), "update-ref", f"refs/tags/{released}", target],
                       capture_output=True, text=True, check=True)

    def forge(self, released: str, tag: str, signed: bool) -> None:
        self.git("tag", "-s" if signed else "-a", "-m", "forged", tag, "HEAD")
        self.git("push", "-q", "origin", f"{self.git('rev-parse', f'refs/tags/{tag}')}:refs/tags/released/{released}")
        self.git("tag", "-d", tag)

    def local_tags(self) -> str:
        return self.git("tag", "--list", "release/*")

    def remote_tags(self) -> str:
        return subprocess.run(["git", "-C", str(self.origin), "tag", "--list", "release/*"], capture_output=True,
                              text=True, check=True).stdout.strip()

    def assert_refused(self, reason: str, environment: str = "prod") -> None:
        code, output = self.run_command(environment)
        self.assertEqual(code, 2, output)
        self.assertIn("bkf release:", output)
        self.assertIn(reason, output)
        self.assertEqual(self.local_tags(), "")
        self.assertEqual(self.remote_tags(), "")

    def run_command(self, environment: str = "prod", answer: str = "y\n", terminal: bool = True) -> tuple[int, str]:
        output = io.StringIO()
        with patch.object(sys, "stdin", Terminal(answer, terminal)), contextlib.redirect_stdout(output), \
                contextlib.redirect_stderr(output):
            code = bkf_release.main([environment], self.repo)
        return code, output.getvalue()


class RefusalTests(ReleaseFixture):
    def test_refuses_a_branch_other_than_main(self) -> None:
        self.git("switch", "-q", "-c", "feature")
        self.assert_refused("not main")

    def test_refuses_changes_to_commit(self) -> None:
        self.write("notes.txt", "not committed\n")
        self.assert_refused("changes to commit")

    def test_refuses_a_head_that_origin_main_does_not_have(self) -> None:
        self.write("local.txt", "only here\n")
        self.commit("local only")
        self.assert_refused("is not origin/main")

    def test_refuses_a_bkf_json_that_does_not_declare_the_release(self) -> None:
        declarations = {
            "no release section": {},
            "version true": {"release": {"version": True, "environments": {"prod": {"run": "make deploy"}}}},
            "another environment": {"release": {"version": 1, "environments": {"staging": {"run": "make deploy"}}}},
            "empty run": {"release": {"version": 1, "environments": {"prod": {"run": " "}}}},
        }
        for name, declaration in declarations.items():
            with self.subTest(declaration=name):
                self.write("bkf.json", json.dumps(declaration))
                self.publish_commit(name)
                self.assert_refused("does not declare this release")

    def test_refuses_a_bkf_json_that_turns_the_release_off_with_its_reason(self) -> None:
        self.write("bkf.json", json.dumps({"release": {"off": "no deploys"}}))
        self.publish_commit("off")
        self.assert_refused("the repository turned the release off (no deploys)")

    def test_refuses_a_malformed_release_off_with_the_reason_error(self) -> None:
        self.write("bkf.json", json.dumps({"release": {"off": ""}}))
        self.publish_commit("malformed off")
        self.assert_refused('release must be {"off": "<reason>"} with a non-empty reason')

    def test_refuses_git_that_does_not_sign_with_an_ssh_key(self) -> None:
        for key, value in (("gpg.format", "openpgp"), ("gpg.format", ""), ("user.signingkey", "")):
            with self.subTest(key=key, value=value):
                self.git("config", key, value)
                self.assert_refused("does not sign with an SSH key")
                self.sign_with_ssh()

    def test_refuses_a_name_that_is_not_an_environment(self) -> None:
        self.assert_refused("is not an environment name", environment="prod/x")

    def test_refuses_an_environment_that_bkf_json_does_not_declare(self) -> None:
        self.assert_refused("does not declare this release", environment="staging")


class PromotionTests(ReleaseFixture):
    def setUp(self) -> None:
        super().setUp()
        self.write("bkf.json", json.dumps({"release": {"version": 2, "environments": {
            "prod": {"run": "make deploy", "after": "staging"},
            "staging": {"run": "make stage"},
        }}}))
        self.publish_commit("pipeline")

    def refusal(self, head: str) -> str:
        return (f"HEAD {head} has no successful release to staging: run `bkf release staging`, wait for its CI run "
                "to pass, and run this again")

    def head(self) -> str:
        return self.git("rev-parse", "--short", "HEAD")

    def staging_tag(self) -> str:
        return self.git("tag", "--list", "release/staging/*")

    def test_refuses_without_a_record_of_staging_for_head(self) -> None:
        self.assert_refused(self.refusal(self.head()))

    def test_refuses_when_the_record_is_of_another_commit(self) -> None:
        code, output = self.run_command("staging")
        self.assertEqual(code, 0, output)
        staging = self.staging_tag()
        self.record(staging)
        self.write("next.txt", "next\n")
        self.publish_commit("next")
        code, output = self.run_command("prod")
        self.assertEqual(code, 2, output)
        self.assertIn(self.refusal(self.head()), output)
        self.assertEqual(self.local_tags(), staging)
        self.assertEqual(self.remote_tags(), staging)

    def test_refuses_a_record_whose_signed_tag_has_another_name(self) -> None:
        self.forge("staging/20260108T000000Z", "release/staging/20260109T000000Z", signed=True)
        self.assert_refused(self.refusal(self.head()))

    def test_refuses_an_unsigned_record(self) -> None:
        self.forge("staging/20260101T000000Z", "release/staging/20260101T000000Z", signed=False)
        self.assert_refused(self.refusal(self.head()))

    def test_accepts_a_valid_record_and_shows_what_it_promotes(self) -> None:
        code, output = self.run_command("staging")
        self.assertEqual(code, 0, output)
        staging = self.staging_tag()
        self.record(staging)
        code, output = self.run_command("prod")
        self.assertEqual(code, 0, output)
        self.assertIn(f"Promoted from: {staging}", output)
        self.assertIn("release/prod/20260102T000000Z", self.local_tags())
        self.assertEqual(self.local_tags(), self.remote_tags())


class SuccessSummaryTests(ReleaseFixture):
    def test_compares_with_the_last_record_and_lists_the_newer_tags_that_did_not_succeed(self) -> None:
        self.assertEqual(self.run_command()[0], 0)
        first = self.local_tags()
        self.record(first)
        self.write("second-change.txt", "second change\n")
        self.publish_commit("second change")
        self.assertEqual(self.run_command()[0], 0)
        failed = self.local_tags().splitlines()[-1]
        self.write("third-change.txt", "third change\n")
        self.publish_commit("third change")
        code, output = self.run_command(answer="n\n")
        self.assertEqual(code, 1, output)
        self.assertIn(f"Last successful release: {first}", output)
        self.assertIn(f"Not succeeded (failed or still running):\n  {failed}\n", output)
        self.assertNotIn(f"  {first}", output)
        self.assertIn("second change", output)
        self.assertIn("third change", output)
        self.assertNotIn("first change", output)

    def test_an_invalid_record_is_ignored_as_if_absent(self) -> None:
        self.assertEqual(self.run_command()[0], 0)
        first = self.local_tags()
        self.record(first)
        self.write("second-change.txt", "second change\n")
        self.publish_commit("second change")
        self.assertEqual(self.run_command()[0], 0)
        failed = self.local_tags().splitlines()[-1]
        self.forge("prod/20260109T000000Z", "release/prod/20260109T000000Z", signed=False)
        self.write("third-change.txt", "third change\n")
        self.publish_commit("third change")
        code, output = self.run_command(answer="n\n")
        self.assertEqual(code, 1, output)
        self.assertIn(f"Last successful release: {first}", output)
        self.assertIn(f"  {failed}\n", output)
        self.assertNotIn("20260109", output)

    def test_without_any_release_the_summary_says_none_yet(self) -> None:
        code, output = self.run_command(answer="n\n")
        self.assertEqual(code, 1, output)
        self.assertIn("Last release: none yet", output)

    def test_without_records_the_last_release_says_no_success_is_recorded(self) -> None:
        self.assertEqual(self.run_command()[0], 0)
        released = self.local_tags()
        self.write("second-change.txt", "second change\n")
        self.publish_commit("second change")
        code, output = self.run_command(answer="n\n")
        self.assertEqual(code, 1, output)
        self.assertIn(f"Last release: {released} (no success recorded)", output)
        self.assertNotIn("Not succeeded", output)
        self.assertNotIn("Last successful release", output)


class ChooseTests(unittest.TestCase):
    def release(self, stamp: str, commit: str, environment: str = "prod") -> bkf_release.Release:
        return bkf_release.Release(f"release/{environment}/{stamp}", commit)

    def test_the_newest_record_by_name_is_the_last_success_and_newer_unrecorded_tags_did_not_succeed(self) -> None:
        records = [self.release("20260101T000000Z", "a"), self.release("20260103T000000Z", "c")]
        tags = [self.release(stamp, commit) for stamp, commit in
                (("20260104T000000Z", "d"), ("20260103T000000Z", "c"), ("20260102T000000Z", "b"),
                 ("20260101T000000Z", "a"))]
        choice = bkf_release.choose("prod", None, "d", records, tags)
        self.assertEqual(choice.last, self.release("20260103T000000Z", "c"))
        self.assertTrue(choice.succeeded)
        self.assertEqual(choice.unsucceeded, ("release/prod/20260104T000000Z",))
        self.assertIsNone(choice.promoted)

    def test_a_promotion_needs_a_record_of_the_after_environment_at_head(self) -> None:
        records = [self.release("20260101T000000Z", "old", "staging"), self.release("20260102T000000Z", "head", "staging")]
        choice = bkf_release.choose("prod", "staging", "head", records, [])
        self.assertEqual(choice.promoted, self.release("20260102T000000Z", "head", "staging"))
        choice = bkf_release.choose("prod", "staging", "other", records, [])
        self.assertIsNone(choice.promoted)

    def test_without_records_the_newest_tag_is_the_fallback_and_nothing_is_said_to_be_unsucceeded(self) -> None:
        tags = [self.release("20260102T000000Z", "b"), self.release("20260101T000000Z", "a")]
        choice = bkf_release.choose("prod", None, "c", [], tags)
        self.assertEqual(choice.last, self.release("20260102T000000Z", "b"))
        self.assertFalse(choice.succeeded)
        self.assertEqual(choice.unsucceeded, ())
        self.assertIsNone(bkf_release.choose("prod", None, "c", [], []).last)


class VersionTwoTests(ReleaseFixture):
    def declare(self, release: dict) -> None:
        self.write("bkf.json", json.dumps({"release": release}))
        self.publish_commit("declare")

    def assert_created(self, code: int, output: str) -> None:
        self.assertEqual(code, 0, output)
        self.assertRegex(self.local_tags(), TAG)
        self.assertEqual(self.local_tags(), self.remote_tags())

    def test_version_2_without_after_releases_like_version_1(self) -> None:
        self.declare({"version": 2, "environments": {"prod": {"run": "make deploy"}}})
        code, output = self.run_command()
        self.assert_created(code, output)
        self.assertIn("CI runs: make deploy", output)

    def test_version_2_with_an_after_that_has_no_record_is_refused(self) -> None:
        self.declare({"version": 2, "environments": {
            "prod": {"run": "make deploy", "after": "staging"},
            "staging": {"run": "make stage"},
        }})
        self.assert_refused("HEAD " + self.git("rev-parse", "--short", "HEAD") +
                            " has no successful release to staging: run `bkf release staging`, wait for its CI run "
                            "to pass, and run this again")

    def test_refuses_a_release_version_that_is_not_1_or_2(self) -> None:
        self.declare({"version": 3, "environments": {"prod": {"run": "make deploy"}}})
        self.assert_refused("does not declare this release")

    def test_refuses_after_with_release_version_1(self) -> None:
        self.declare({"version": 1, "environments": {
            "prod": {"run": "make deploy", "after": "staging"},
            "staging": {"run": "make stage"},
        }})
        self.assert_refused("which needs release.version 2: set release.version to 2, commit it on main")

    def test_refuses_an_after_that_is_not_another_declared_environment(self) -> None:
        staging = {"staging": {"run": "make stage"}}
        cases = {
            "names itself": {"prod": {"run": "make deploy", "after": "prod"}, **staging},
            "names an undeclared environment": {"prod": {"run": "make deploy", "after": "qa"}, **staging},
            "is a number": {"prod": {"run": "make deploy", "after": 5}, **staging},
            "is null": {"prod": {"run": "make deploy", "after": None}, **staging},
            "is a list": {"prod": {"run": "make deploy", "after": ["staging"]}, **staging},
        }
        for name, environments in cases.items():
            with self.subTest(after=name):
                self.declare({"version": 2, "environments": environments})
                self.assert_refused("must name another environment of release.environments: fix it in bkf.json")

    def test_an_invalid_after_in_another_environment_does_not_block_the_requested_one(self) -> None:
        self.declare({"version": 2, "environments": {
            "prod": {"run": "make deploy"},
            "staging": {"run": "make stage", "after": "staging"},
        }})
        code, output = self.run_command()
        self.assert_created(code, output)


class ConfirmationTests(ReleaseFixture):
    def test_without_a_terminal_nothing_is_created(self) -> None:
        code, output = self.run_command(answer="y\n", terminal=False)
        self.assertEqual(code, 2)
        self.assertIn("cannot run it", output)
        self.assertEqual(self.local_tags(), "")
        self.assertEqual(self.remote_tags(), "")

    def test_y_creates_a_signed_annotated_tag_that_origin_has_and_verifies(self) -> None:
        code, output = self.run_command(answer="y\n")
        self.assertEqual(code, 0, output)
        self.assertIn("Release prod of main at", output)
        self.assertIn("CI runs: make deploy", output)
        tag = "release/prod/20260101T000000Z"
        self.assertRegex(tag, TAG)
        self.assertEqual(self.local_tags(), tag)
        self.assertEqual(self.remote_tags(), tag)
        self.assertEqual(self.git("cat-file", "-t", tag), "tag")
        self.assertEqual(self.git("rev-parse", f"{tag}^{{commit}}"), self.git("rev-parse", "HEAD"))
        verified = subprocess.run(["git", "-C", str(self.repo), "verify-tag", tag], capture_output=True, text=True)
        self.assertEqual(verified.returncode, 0, verified.stderr)

    def test_n_creates_nothing(self) -> None:
        for answer in ("n\n", "\n", "yes\n"):
            with self.subTest(answer=answer):
                code, output = self.run_command(answer=answer)
                self.assertEqual(code, 1, output)
                self.assertIn("nothing was created", output)
                self.assertEqual(self.local_tags(), "")
                self.assertEqual(self.remote_tags(), "")

    def test_the_summary_shows_what_leaves_since_the_last_release(self) -> None:
        code, _ = self.run_command()
        self.assertEqual(code, 0)
        self.write("second.txt", "second\n")
        self.publish_commit("second change")
        self.write("notes.txt", "new\n")
        self.publish_commit("third change")
        code, output = self.run_command()
        self.assertEqual(code, 0, output)
        self.assertIn("Last release: release/prod/20260101T000000Z", output)
        self.assertIn("third change", output)
        self.assertNotIn("first change", output)
        self.assertIn("notes.txt", output)
        self.assertEqual(self.remote_tags(), "release/prod/20260101T000000Z\nrelease/prod/20260102T000000Z")


if __name__ == "__main__":
    unittest.main()
