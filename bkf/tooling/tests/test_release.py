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
import release_runs
from test_security import copy_fixture

EMAIL = "release@example.invalid"
DECLARATION = {"release": {"version": 1, "environments": {"prod": {"run": "make deploy"}}}}
TAG = re.compile(r"release/prod/\d{8}T\d{6}Z")
GITHUB = "https://github.com/owner/app.git"
REPOSITORY = "owner/app"
PIN = "89abcdef0123456789abcdef0123456789abcdef"
OTHER_PIN = "0123456789abcdef0123456789abcdef01234567"
GET = ["api", "--hostname", "github.com", "-H", "Accept: application/vnd.github+json",
       "-H", "X-GitHub-Api-Version: 2022-11-28"]
FAKE_GH = """import json
import sys
from pathlib import Path

folder = Path(__file__).parent
arguments = sys.argv[1:]
with open(folder / "gh-calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps(arguments) + "\\n")
writes = ("-f", "-F", "-X", "--method", "--input", "--field", "--raw-field")
if any(argument in writes or argument.startswith(tuple(w + "=" for w in writes if w.startswith("--")))
       for argument in arguments):
    print("fake gh: only GET requests are allowed", file=sys.stderr)
    sys.exit(3)
state = json.loads((folder / "gh-state.json").read_text(encoding="utf-8"))
if state["failure"]:
    print(state["failure"], file=sys.stderr)
    sys.exit(1)
answer = state["answers"].get(arguments[-1])
if answer is None:
    print("gh: Not Found (HTTP 404)", file=sys.stderr)
    sys.exit(1)
print(json.dumps(answer))
"""


def workflow(*pins: str) -> str:
    calls = "".join(f"  call-{index}:\n    uses: {release_runs.WORKFLOW}{pin}\n" for index, pin in enumerate(pins))
    return f"on:\n  push:\n    tags: ['release/**']\njobs:\n{calls or '  none: {}\n'}"


class FakeGh:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.script = folder / "gh"
        self.script.write_text(f"#!{sys.executable}\n{FAKE_GH}", encoding="utf-8")
        self.script.chmod(0o755)
        self.answers: dict[str, object] = {}
        self.listings: dict[str, list[dict]] = {}
        self.failure = ""
        self.save()

    def save(self) -> None:
        state = {"answers": self.answers, "failure": self.failure}
        (self.folder / "gh-state.json").write_text(json.dumps(state), encoding="utf-8")

    def run(self, tag: str, commit: str, conclusion: str = "success", pin: str = PIN) -> str:
        run_id = sum(len(runs) for runs in self.listings.values()) + 1
        url = f"https://github.com/{REPOSITORY}/actions/runs/{run_id}"
        runs = self.listings.setdefault(commit, [])
        runs.append({"id": run_id, "head_branch": tag})
        prefix = f"repos/{REPOSITORY}/actions/runs"
        self.answers[f"{prefix}?head_sha={commit}&event=push&per_page=100&page=1"] = {
            "total_count": len(runs), "workflow_runs": runs}
        self.answers[f"{prefix}/{run_id}/attempts/1"] = {
            "id": run_id, "event": "push", "head_sha": commit, "head_branch": tag, "run_attempt": 1,
            "status": "completed", "conclusion": conclusion, "html_url": url,
            "referenced_workflows": [{"path": release_runs.WORKFLOW + pin, "sha": pin}]}
        self.answers[f"{prefix}/{run_id}/attempts/1/jobs?per_page=100&page=1"] = {
            "total_count": 1, "jobs": [{"name": "bkf / release", "conclusion": conclusion}]}
        self.save()
        return url

    def fail(self, message: str) -> None:
        self.failure = message
        self.save()

    def calls(self) -> list[list[str]]:
        log = self.folder / "gh-calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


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
        self.locate(Path(directory.name).resolve())
        self.build()
        moments = iter([f"202601{day:02d}T000000Z" for day in range(1, 31)])
        self.gh = FakeGh(self.root)
        for name, value in (("stamp", patch.object(bkf_release, "stamp", side_effect=lambda: next(moments))),
                            ("GH", patch.object(bkf_release, "GH", str(self.gh.script)))):
            value.start()
            self.addCleanup(value.stop)
        self.addCleanup(self.assert_only_gets)

    def locate(self, root: Path) -> None:
        self.root = root
        self.origin = root / "origin.git"
        self.repo = root / "repo"
        self.keys = root / "keys"

    def build(self) -> None:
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
        self.write(".github/workflows/release-staging.yml", workflow(PIN))
        self.commit("first change")
        self.git("remote", "add", "origin", GITHUB)
        self.git("config", f"url.{self.origin}.insteadOf", GITHUB)
        self.git("push", "-q", "origin", "main")

    def assert_only_gets(self) -> None:
        for call in self.gh.calls():
            self.assertEqual(call[:-1], GET, call)
            self.assertRegex(call[-1], r"^repos/owner/app/actions/runs[/?]", call)

    def sign_with_ssh(self) -> None:
        self.git("config", "gpg.format", "ssh")
        self.git("config", "user.signingkey", str(self.keys / "id_ed25519"))

    def git(self, *arguments: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *arguments], capture_output=True, text=True,
                              check=True).stdout.strip()

    def write(self, name: str, text: str) -> None:
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / name).write_text(text, encoding="utf-8")

    def commit(self, subject: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)

    def publish_commit(self, subject: str) -> None:
        self.commit(subject)
        self.git("push", "-q", "origin", "main")

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def release(self, environment: str = "prod") -> str:
        code, output = self.run_command(environment)
        self.assertEqual(code, 0, output)
        return self.git("tag", "--list", f"release/{environment}/*").splitlines()[-1]

    def forge(self, published_as: str, tag_header: str, signed: bool) -> None:
        self.forge_locally(published_as, tag_header, signed)
        self.push_tags(published_as)

    def forge_locally(self, published_as: str, tag_header: str, signed: bool) -> None:
        self.git("tag", "-s" if signed else "-a", "-m", "forged", tag_header, "HEAD")
        target = self.git("rev-parse", f"refs/tags/{tag_header}")
        if published_as != tag_header:
            self.git("update-ref", f"refs/tags/{published_as}", target)
            self.git("tag", "-d", tag_header)

    def push_tags(self, *names: str) -> None:
        self.git("push", "-q", "origin", *(f"refs/tags/{name}" for name in names))

    def local_tags(self) -> str:
        return self.git("tag", "--list", "release/*")

    def remote_tags(self) -> str:
        return subprocess.run(["git", "-C", str(self.origin), "tag", "--list", "release/*"], capture_output=True,
                              text=True, check=True).stdout.strip()

    def assert_refused(self, reason: str, environment: str = "prod") -> str:
        local, remote = self.local_tags(), self.remote_tags()
        code, output = self.run_command(environment)
        self.assertEqual(code, 2, output)
        self.assertIn("bkf release:", output)
        self.assertIn(reason, output)
        self.assertNotIn("Type y", output)
        self.assertEqual(self.local_tags(), local)
        self.assertEqual(self.remote_tags(), remote)
        return output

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
        self.write(".github/workflows/release-prod.yml", workflow(PIN))
        self.publish_commit("pipeline")

    def refusal(self) -> str:
        return (f"HEAD {self.git('rev-parse', '--short', 'HEAD')} has no successful release to staging: run "
                "`bkf release staging`, wait for its CI run to pass, and run this again")

    def confirmed_staging(self) -> str:
        staging = self.release("staging")
        self.gh.run(staging, self.head())
        return staging

    def test_a_staging_release_that_github_confirms_is_promoted_and_named_in_the_summary(self) -> None:
        staging = self.release("staging")
        self.gh.run(staging, self.head(), conclusion="failure")
        url = self.gh.run(staging, self.head())
        code, output = self.run_command("prod")
        self.assertEqual(code, 0, output)
        self.assertIn(f"Promoted from: {staging} (GitHub run {url})\n", output)
        self.assertIn("release/prod/20260102T000000Z", self.local_tags())
        self.assertEqual(self.local_tags(), self.remote_tags())

    def test_refuses_without_a_signed_staging_release_at_head(self) -> None:
        self.assert_refused(self.refusal())
        self.assertEqual(self.gh.calls(), [])

    def test_refuses_an_unsigned_staging_tag(self) -> None:
        self.forge("release/staging/20260101T000000Z", "release/staging/20260101T000000Z", signed=False)
        self.gh.run("release/staging/20260101T000000Z", self.head())
        self.assert_refused(self.refusal())

    def test_refuses_a_signed_staging_tag_whose_object_has_another_name(self) -> None:
        self.forge("release/staging/20260109T000000Z", "release/staging/20260108T000000Z", signed=True)
        self.gh.run("release/staging/20260109T000000Z", self.head())
        self.assert_refused(self.refusal())

    def test_refuses_a_staging_release_of_another_commit(self) -> None:
        self.confirmed_staging()
        self.write("next.txt", "next\n")
        self.publish_commit("next")
        self.assert_refused(self.refusal())

    def test_refuses_a_staging_release_whose_run_failed_and_shows_why(self) -> None:
        staging = self.release("staging")
        url = self.gh.run(staging, self.head(), conclusion="failure")
        output = self.assert_refused(f"GitHub does not confirm that a release of HEAD")
        self.assertIn(f"  {staging}: run {url} ended 'failure', not 'success'", output)
        self.assertIn("then run this again", output)

    def test_refuses_when_gh_is_missing(self) -> None:
        self.confirmed_staging()
        with patch.object(bkf_release, "GH", str(self.root / "no-such-gh")):
            output = self.assert_refused("GitHub could not confirm the release of HEAD")
        self.assertIn("install it with `brew install gh` and sign in with `gh auth login`", output)
        self.assertIn("run this again when GitHub answers", output)

    def test_refuses_when_gh_fails_and_shows_its_error(self) -> None:
        self.confirmed_staging()
        self.gh.fail("HTTP 401: Bad credentials (https://api.github.com/)")
        output = self.assert_refused("HTTP 401: Bad credentials")
        self.assertIn("check `gh auth status`; a 404 means the signed-in account cannot see this repository", output)
        self.assertIn("run this again when GitHub answers", output)

    def test_refuses_when_origin_is_not_a_github_repository(self) -> None:
        self.confirmed_staging()
        self.git("config", "remote.origin.url", str(self.origin))
        output = self.assert_refused("is not a GitHub repository")
        self.assertIn("git remote set-url origin https://github.com/<owner>/<name>.git", output)
        self.assertEqual(self.gh.calls(), [])

    def test_refuses_when_the_workflows_at_head_do_not_pin_bkf(self) -> None:
        self.write(".github/workflows/release-staging.yml", workflow())
        self.write(".github/workflows/release-prod.yml", workflow())
        self.publish_commit("unpinned")
        self.confirmed_staging()
        output = self.assert_refused("do not pin bkf's release.yml to a full commit SHA")
        self.assertIn("run `bkf release staging`", output)

    def test_refuses_when_the_workflows_at_head_pin_two_bkf_commits(self) -> None:
        self.write(".github/workflows/release-prod.yml", workflow(OTHER_PIN))
        self.publish_commit("two pins")
        self.confirmed_staging()
        output = self.assert_refused("every environment's workflow must pin the same bkf commit")
        self.assertIn(f"{OTHER_PIN}, {PIN}", output)


class SuccessSummaryTests(ReleaseFixture):
    @classmethod
    def setUpClass(cls) -> None:
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.template = cls()
        cls.template.locate(Path(directory.name).resolve())
        ReleaseFixture.build(cls.template)

    def build(self) -> None:
        copy_fixture(self.template.root, self.root)

    def change(self, subject: str) -> None:
        self.write(subject.replace(" ", "-") + ".txt", subject + "\n")
        self.publish_commit(subject)

    def summary(self) -> str:
        code, output = self.run_command(answer="n\n")
        self.assertEqual(code, 1, output)
        return output

    def test_names_the_last_success_and_the_newer_releases_that_did_not_succeed(self) -> None:
        first = self.release()
        url = self.gh.run(first, self.head())
        self.change("second change")
        failed = self.release()
        failed_url = self.gh.run(failed, self.head(), conclusion="failure")
        self.change("third change")
        output = self.summary()
        self.assertIn(f"Last successful release: {first} (GitHub run {url})\n"
                      f"Not succeeded:\n  {failed}: run {failed_url} ended 'failure', not 'success'", output)
        self.assertNotIn("Success not checked", output)
        self.assertIn("second change", output)
        self.assertIn("third change", output)
        self.assertNotIn("first change", output)

    def test_an_unanswered_check_stops_and_compares_with_the_newest_release(self) -> None:
        first = self.release()
        self.gh.run(first, self.head())
        self.change("second change")
        unanswered = self.release()
        self.change("third change")
        failed = self.release()
        self.gh.run(failed, self.head(), conclusion="failure")
        self.change("fourth change")
        output = self.summary()
        self.assertIn(f"Last release: {failed}\nNot succeeded:\n  {failed}: run ", output)
        self.assertIn("Success not checked: gh api repos/owner/app/actions/runs?head_sha=", output)
        self.assertIn("Not Found (HTTP 404)", output)
        self.assertNotIn("Last successful release", output)
        self.assertNotIn(unanswered + ":", output)
        self.assertIn("fourth change", output)
        self.assertNotIn("third change", output)

    def test_ten_failed_releases_say_no_success_and_older_ones_are_not_asked(self) -> None:
        tags = [f"release/prod/202512{day:02d}T000000Z" for day in range(1, 12)]
        for tag in tags:
            self.forge_locally(tag, tag, signed=True)
            self.gh.run(tag, self.head(), conclusion="success" if tag == tags[0] else "failure")
        self.push_tags(*tags)
        self.change("second change")
        output = self.summary()
        self.assertIn(f"Last release: {tags[-1]}\nNot succeeded:\n", output)
        self.assertEqual(output.count(" ended 'failure', not 'success'"), 10, output)
        self.assertIn("No success among the last 10 releases", output)
        self.assertNotIn(tags[0], output)
        self.assertNotIn("repos/owner/app/actions/runs/1/attempts/1", [call[-1] for call in self.gh.calls()])
        self.assertIn("second change", output)
        self.assertNotIn("first change", output)

    def test_without_gh_a_release_without_after_still_creates_its_tag(self) -> None:
        first = self.release()
        self.change("second change")
        with patch.object(bkf_release, "GH", str(self.root / "no-such-gh")):
            code, output = self.run_command()
        self.assertEqual(code, 0, output)
        self.assertIn(f"Last release: {first}\nSuccess not checked: gh is not installed", output)
        self.assertIn("release/prod/20260102T000000Z", self.remote_tags())

    def test_an_origin_that_is_not_github_is_not_checked(self) -> None:
        first = self.release()
        self.gh.run(first, self.head())
        self.git("config", "remote.origin.url", str(self.origin))
        self.change("second change")
        output = self.summary()
        self.assertIn(f"Last release: {first}\nSuccess not checked: origin ({self.origin}) is not a GitHub repository",
                      output)
        self.assertEqual(self.gh.calls(), [])

    def test_a_release_whose_commit_pins_no_bkf_is_not_checked(self) -> None:
        self.write(".github/workflows/release-staging.yml", workflow())
        self.publish_commit("unpin")
        first = self.release()
        self.gh.run(first, self.head())
        output = self.summary()
        self.assertIn(f"Last release: {first}\nSuccess not checked: the workflows at {self.head()[:12]} do not pin "
                      "bkf's release.yml to a full commit SHA", output)

    def test_an_unsigned_future_dated_tag_does_not_hide_the_commits(self) -> None:
        first = self.release()
        url = self.gh.run(first, self.head())
        self.change("second change")
        self.forge("release/prod/99990101T000000Z", "release/prod/99990101T000000Z", signed=False)
        self.gh.run("release/prod/99990101T000000Z", self.head())
        output = self.summary()
        self.assertIn(f"Last successful release: {first} (GitHub run {url})", output)
        self.assertIn("second change", output)
        self.assertNotIn("99990101", output)

    def test_without_any_release_the_summary_says_none_yet(self) -> None:
        output = self.summary()
        self.assertIn("Last release: none yet", output)
        self.assertEqual(self.gh.calls(), [])


class GitHubReadingTests(ReleaseFixture):
    def test_the_repository_is_read_from_the_raw_origin_url_of_any_host(self) -> None:
        for url in ("https://github.com/owner/app.git", "https://github.com/owner/app", "git@github.com:owner/app.git",
                    "git@github-work:owner/app", "ssh://git@github.com/owner/app.git",
                    "ssh://git@github-work:2222/owner/app"):
            with self.subTest(url=url):
                self.git("config", "remote.origin.url", url)
                self.assertEqual(bkf_release._github(self.repo), REPOSITORY)
        for url in (str(self.origin), "file:///srv/owner/app.git", "https://github.com/owner", "owner/app"):
            with self.subTest(url=url):
                self.git("config", "remote.origin.url", url)
                with self.assertRaisesRegex(bkf_release.Unchecked, "is not a GitHub repository"):
                    bkf_release._github(self.repo)

    def test_the_pin_ignores_the_case_of_owner_and_repository_and_counts_distinct_commits(self) -> None:
        self.write(".github/workflows/release-prod.yml",
                   workflow(PIN).replace("bernardorspachecods/bkf", "BernardoRSPachecoDS/BKF") + f"# {PIN}\n")
        self.write(".github/workflows/release-qa.yml", workflow(PIN.upper()))
        self.write(".github/workflows/longer.yml", f"uses: {release_runs.WORKFLOW}{OTHER_PIN}0\n")
        self.write("other/release.yml", workflow(OTHER_PIN))
        self.publish_commit("pins")
        self.assertEqual(bkf_release._pin(self.repo, self.head()), PIN)

    def test_gh_that_prints_something_other_than_json_is_a_fetch_error(self) -> None:
        script = self.root / "chatty-gh"
        script.write_text("#!/bin/sh\necho 'not json'\n", encoding="utf-8")
        script.chmod(0o755)
        with patch.object(bkf_release, "GH", str(script)), \
                self.assertRaisesRegex(release_runs.FetchError, "is not JSON"):
            bkf_release._gh("repos/owner/app/actions/runs/1/attempts/1")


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

    def test_version_2_with_an_after_that_has_no_signed_release_is_refused(self) -> None:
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
