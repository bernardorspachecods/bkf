from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import release_runs
from release_runs import FetchError, Rejected, Succeeded, Unknown

MODULE = Path(release_runs.__file__)
REPO = "owner/app"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
PIN = "89abcdef0123456789abcdef0123456789abcdef"
TAG = "release/production/20261217T120000Z"
OLDER = "release/production/20261216T120000Z"
RUN = 1001


def url(run_id: int) -> str:
    return f"https://github.com/{REPO}/actions/runs/{run_id}"


def attempt(run_id: int = RUN, **overrides: object) -> dict:
    run = {
        "id": run_id,
        "name": "release",
        "event": "push",
        "head_branch": TAG,
        "head_sha": COMMIT,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "path": ".github/workflows/production.yml",
        "html_url": url(run_id),
        "referenced_workflows": [
            {"path": "actions/other/.github/workflows/lint.yml@main", "ref": "refs/heads/main", "sha": "f" * 40},
            {"path": release_runs.WORKFLOW + PIN, "sha": PIN},
        ],
    }
    run.update(overrides)
    return run


def job(name: str = "bkf / release", conclusion: object = "success") -> dict:
    return {"name": name, "status": "completed", "conclusion": conclusion, "run_attempt": 1}


def page(items: list, key: str, number: int, total: int | None) -> dict:
    return {"total_count": len(items) if total is None else total, key: items[(number - 1) * 100:number * 100]}


class FakeGitHub:

    def __init__(self, *runs: dict, jobs: dict | None = None, listing: list | None = None,
                 total: int | None = None, overrides: dict | None = None) -> None:
        self.attempts = {run["id"]: run for run in runs}
        self.listing = listing if listing is not None else [
            {"id": run["id"], "head_branch": run["head_branch"]} for run in runs]
        self.jobs = jobs if jobs is not None else {}
        self.total = total
        self.overrides = overrides or {}
        self.paths: list[str] = []

    def __call__(self, path: str) -> object:
        self.paths.append(path)
        if path in self.overrides:
            answer = self.overrides[path]
            if isinstance(answer, Exception):
                raise answer
            return answer
        listing = re.fullmatch(rf"repos/{REPO}/actions/runs\?head_sha={COMMIT}&event=push&per_page=100&page=(\d+)", path)
        if listing:
            return page(self.listing, "workflow_runs", int(listing[1]), self.total)
        found = re.fullmatch(rf"repos/{REPO}/actions/runs/(\d+)/attempts/1", path)
        if found:
            return self.attempts[int(found[1])]
        jobs = re.fullmatch(rf"repos/{REPO}/actions/runs/(\d+)/attempts/1/jobs\?per_page=100&page=(\d+)", path)
        if jobs:
            return page(self.jobs.get(int(jobs[1]), [job()]), "jobs", int(jobs[2]), None)
        raise AssertionError(f"rule R asked for an unexpected path: {path}")


def confirm(github: FakeGitHub, tag: str = TAG, pin: str = PIN) -> object:
    return release_runs.confirm(github, REPO, tag, COMMIT, pin)


def attempt_path(run_id: int = RUN) -> str:
    return f"repos/{REPO}/actions/runs/{run_id}/attempts/1"


class RuleTests(unittest.TestCase):
    def assertRejected(self, github: FakeGitHub, *fragments: str) -> None:
        result = confirm(github)
        self.assertIsInstance(result, Rejected, result)
        self.assertEqual(len(result.reasons), 1, result.reasons)
        for fragment in fragments:
            self.assertIn(fragment, result.reasons[0])

    def test_a_run_that_meets_every_condition_succeeds_with_its_url(self) -> None:
        self.assertEqual(confirm(FakeGitHub(attempt())), Succeeded(url(RUN)))

    def test_the_recorded_goreleaser_shapes_are_read(self) -> None:
        run = {"id": 35975432786, "name": "goreleaser", "event": "push", "head_branch": TAG, "head_sha": COMMIT,
               "run_attempt": 1, "status": "completed", "conclusion": "success",
               "path": ".github/workflows/goreleaser.yml", "html_url": url(35975432786),
               "referenced_workflows": [{"path": release_runs.WORKFLOW + "main", "ref": "refs/heads/main", "sha": PIN}]}
        github = FakeGitHub(run, jobs={35975432786: [{"name": "goreleaser / release", "status": "completed",
                                                       "conclusion": "success", "run_attempt": 1}]})
        self.assertEqual(confirm(github), Succeeded(url(35975432786)))

    def test_the_pin_and_the_workflow_path_compare_case_insensitively(self) -> None:
        run = attempt(referenced_workflows=[{"path": release_runs.WORKFLOW.upper() + PIN, "sha": PIN.upper()}])
        self.assertEqual(confirm(FakeGitHub(run), pin=PIN), Succeeded(url(RUN)))

    def test_no_listed_run_of_the_tag_is_rejected_with_its_likely_causes(self) -> None:
        github = FakeGitHub(attempt(head_branch=OLDER))
        self.assertRejected(github, f"GitHub lists no push run of {TAG} at {COMMIT}", "may not be listed yet",
                            "Actions may be disabled", "skip CI", "expired")
        self.assertNotIn(attempt_path(), github.paths)

    def test_the_listing_is_filtered_by_the_exact_tag(self) -> None:
        github = FakeGitHub(listing=[{"id": RUN, "head_branch": TAG + "x"}, {"id": 7, "head_branch": TAG.upper()}])
        self.assertRejected(github, "lists no push run")

    def test_a_non_push_event_is_rejected(self) -> None:
        self.assertRejected(FakeGitHub(attempt(event="workflow_dispatch")),
                            url(RUN), "event 'workflow_dispatch'", "not that push")

    def test_another_head_sha_is_rejected(self) -> None:
        self.assertRejected(FakeGitHub(attempt(head_sha="f" * 40)), url(RUN), "head_sha", "not that push")

    def test_another_head_branch_in_the_attempt_is_rejected(self) -> None:
        github = FakeGitHub(attempt(head_branch="main"), listing=[{"id": RUN, "head_branch": TAG}])
        self.assertRejected(github, url(RUN), "head_branch 'main'", "not that push")

    def test_another_attempt_number_is_rejected(self) -> None:
        self.assertRejected(FakeGitHub(attempt(run_attempt=2)), url(RUN), "run_attempt 2", "not that push")

    def test_a_run_not_completed_says_to_wait(self) -> None:
        self.assertRejected(FakeGitHub(attempt(status="in_progress", conclusion=None)),
                            url(RUN), "still in_progress", "wait for it to finish")

    def test_a_startup_failure_names_the_permissions_the_job_must_grant(self) -> None:
        self.assertRejected(FakeGitHub(attempt(conclusion="startup_failure")), url(RUN), "did not start",
                            "contents: write", "id-token: write", "actions: read")

    def test_every_other_conclusion_is_rejected_by_name(self) -> None:
        for conclusion in ("failure", "cancelled", "skipped", "timed_out", "action_required", "neutral", "stale"):
            with self.subTest(conclusion=conclusion):
                self.assertRejected(FakeGitHub(attempt(conclusion=conclusion)), url(RUN), f"ended {conclusion!r}")

    def test_a_run_that_does_not_call_bkf_is_rejected(self) -> None:
        for references in ([], None, [{"path": "other/bkf/.github/workflows/release.yml@" + PIN, "sha": PIN}]):
            with self.subTest(references=references):
                self.assertRejected(FakeGitHub(attempt(referenced_workflows=references)),
                                    url(RUN), "does not call bkf's release.yml")

    def test_another_pinned_sha_names_both(self) -> None:
        other = "c" * 40
        run = attempt(referenced_workflows=[{"path": release_runs.WORKFLOW + other, "sha": other}])
        self.assertRejected(FakeGitHub(run), url(RUN), other, PIN, "must pin the same bkf commit")

    def test_a_run_with_no_jobs_is_rejected(self) -> None:
        self.assertRejected(FakeGitHub(attempt(), jobs={RUN: []}), url(RUN), "has no jobs")

    def test_a_skipped_job_is_rejected_by_name(self) -> None:
        github = FakeGitHub(attempt(), jobs={RUN: [job(), job("untrusted", "skipped")]})
        self.assertRejected(github, url(RUN), "'untrusted' (skipped)", "workflow of their own")

    def test_a_failed_job_is_rejected_by_name(self) -> None:
        github = FakeGitHub(attempt(), jobs={RUN: [job("lint", "failure"), job()]})
        self.assertRejected(github, url(RUN), "'lint' (failure)", "only the job that calls bkf")

    def test_a_run_without_a_release_job_of_bkf_is_rejected(self) -> None:
        github = FakeGitHub(attempt(), jobs={RUN: [job("bkf / check"), job("release")]})
        self.assertRejected(github, url(RUN), "no job of bkf's release workflow", "' / release'")

    def test_a_later_run_of_the_same_tag_can_succeed(self) -> None:
        github = FakeGitHub(attempt(1, conclusion="failure"), attempt(2), attempt(3))
        self.assertEqual(confirm(github), Succeeded(url(2)))
        self.assertNotIn(attempt_path(3), github.paths)

    def test_every_failed_run_of_the_tag_gives_its_reason(self) -> None:
        github = FakeGitHub(attempt(1, conclusion="failure"), attempt(2, status="queued", conclusion=None))
        result = confirm(github)
        self.assertIsInstance(result, Rejected)
        self.assertEqual(len(result.reasons), 2)
        self.assertIn(url(1), result.reasons[0])
        self.assertIn(url(2), result.reasons[1])

    def test_runs_are_read_across_pages_until_the_total(self) -> None:
        listing = [{"id": 5000 + index, "head_branch": OLDER} for index in range(150)]
        listing.insert(120, {"id": RUN, "head_branch": TAG})
        github = FakeGitHub(attempt(), listing=listing)
        self.assertEqual(confirm(github), Succeeded(url(RUN)))
        pages = [path for path in github.paths if "event=push" in path]
        self.assertEqual([path[-7:] for path in pages], ["&page=1", "&page=2"])

    def test_reading_stops_at_an_empty_page_even_if_the_total_is_higher(self) -> None:
        github = FakeGitHub(attempt(), total=500)
        self.assertEqual(confirm(github), Succeeded(url(RUN)))
        self.assertEqual(len([path for path in github.paths if "event=push" in path]), 2)

    def test_jobs_are_read_across_pages_until_the_total(self) -> None:
        jobs = [job(f"bkf / step {index}") for index in range(130)] + [job()]
        self.assertEqual(confirm(FakeGitHub(attempt(), jobs={RUN: jobs})), Succeeded(url(RUN)))
        failing = jobs[:-1] + [job("late", "failure"), job()]
        self.assertRejected(FakeGitHub(attempt(), jobs={RUN: failing}), "'late' (failure)")

    def test_over_ten_pages_of_runs_is_unknown(self) -> None:
        listing = [{"id": 5000 + index, "head_branch": OLDER} for index in range(1001)]
        github = FakeGitHub(listing=listing)
        result = confirm(github)
        self.assertIsInstance(result, Unknown)
        self.assertIn("over 1000 push runs at this commit", result.cause)
        self.assertIn("by hand", result.cause)
        self.assertEqual(len(github.paths), 10)

    def test_exactly_ten_full_pages_of_runs_are_read(self) -> None:
        listing = [{"id": 5000 + index, "head_branch": OLDER} for index in range(999)] + [{"id": RUN, "head_branch": TAG}]
        self.assertEqual(confirm(FakeGitHub(attempt(), listing=listing)), Succeeded(url(RUN)))

    def test_over_ten_pages_of_jobs_is_unknown(self) -> None:
        jobs = [job(f"bkf / step {index}") for index in range(1001)]
        result = confirm(FakeGitHub(attempt(), jobs={RUN: jobs}))
        self.assertIsInstance(result, Unknown)
        self.assertIn("over 1000 jobs", result.cause)

    def test_a_fetch_error_anywhere_is_unknown_with_its_message(self) -> None:
        for path in (f"repos/{REPO}/actions/runs?head_sha={COMMIT}&event=push&per_page=100&page=1", attempt_path(),
                     f"{attempt_path()}/jobs?per_page=100&page=1"):
            with self.subTest(path=path):
                github = FakeGitHub(attempt(), overrides={path: FetchError("GitHub is down; run again")})
                self.assertEqual(confirm(github), Unknown("GitHub is down; run again"))

    def test_malformed_responses_are_unknown_naming_the_path(self) -> None:
        listing_path = f"repos/{REPO}/actions/runs?head_sha={COMMIT}&event=push&per_page=100&page=1"
        jobs_path = f"{attempt_path()}/jobs?per_page=100&page=1"
        cases = {
            "listing is a list": ({listing_path: []}, listing_path, "total_count"),
            "listing without total": ({listing_path: {"workflow_runs": []}}, listing_path, "total_count"),
            "total is a string": ({listing_path: {"total_count": "1", "workflow_runs": []}}, listing_path, "total_count"),
            "runs not a list": ({listing_path: {"total_count": 1, "workflow_runs": {}}}, listing_path, "workflow_runs"),
            "run not an object": ({listing_path: {"total_count": 1, "workflow_runs": ["x"]}}, listing_path,
                                  "workflow_runs[0].head_branch"),
            "run id is a bool": ({listing_path: {"total_count": 1, "workflow_runs": [{"id": True, "head_branch": TAG}]}},
                                 listing_path, "workflow_runs[0].id"),
            "attempt is null": ({attempt_path(): None}, attempt_path(), "html_url"),
            "attempt without status": ({attempt_path(): {k: v for k, v in attempt().items() if k != "status"}},
                                       attempt_path(), "status"),
            "attempt without references": ({attempt_path(): {k: v for k, v in attempt().items()
                                                             if k != "referenced_workflows"}},
                                           attempt_path(), "referenced_workflows"),
            "reference without sha": ({attempt_path(): attempt(referenced_workflows=[
                {"path": release_runs.WORKFLOW + PIN}])}, attempt_path(), "referenced_workflows[0].sha"),
            "attempt number is a string": ({attempt_path(): attempt(run_attempt="1")}, attempt_path(), "run_attempt"),
            "jobs without list": ({jobs_path: {"total_count": 1}}, jobs_path, "jobs"),
            "job name is a number": ({jobs_path: {"total_count": 1, "jobs": [{"name": 3, "conclusion": "success"}]}},
                                     jobs_path, "jobs[0].name"),
        }
        for name, (overrides, path, field) in cases.items():
            with self.subTest(name):
                result = confirm(FakeGitHub(attempt(), overrides=overrides))
                self.assertIsInstance(result, Unknown, result)
                self.assertIn(path, result.cause)
                self.assertIn(field, result.cause)
                self.assertIn("run the check again", result.cause)

    def test_rule_r_reads_no_clock_and_no_network_of_its_own(self) -> None:
        forbidden = AssertionError("rule R must reach the clock and network only through what it is given")
        with patch("time.monotonic", side_effect=forbidden), patch("time.time", side_effect=forbidden), \
                patch("time.sleep", side_effect=forbidden), patch("socket.socket", side_effect=forbidden), \
                patch("urllib.request.urlopen", side_effect=forbidden):
            github = FakeGitHub(attempt(1, conclusion="failure"), attempt(2))
            self.assertEqual(release_runs.first_success(github, REPO, COMMIT, PIN, [OLDER, TAG]), (TAG, Succeeded(url(2))))


class FirstSuccessTests(unittest.TestCase):
    def test_the_first_tag_that_succeeds_is_returned_and_later_ones_are_not_read(self) -> None:
        github = FakeGitHub(attempt(1, head_branch="release/production/c", conclusion="failure"),
                            attempt(2, head_branch="release/production/b"), attempt(3, head_branch="release/production/a"))
        result = release_runs.first_success(github, REPO, COMMIT, PIN,
                                            ["release/production/c", "release/production/b", "release/production/a"])
        self.assertEqual(result, ("release/production/b", Succeeded(url(2))))
        self.assertNotIn(attempt_path(3), github.paths)

    def test_it_stops_at_the_first_unknown(self) -> None:
        github = FakeGitHub(attempt(1, head_branch=TAG), attempt(2, head_branch=OLDER),
                            overrides={attempt_path(1): FetchError("GitHub did not answer; run again")})
        result = release_runs.first_success(github, REPO, COMMIT, PIN, [TAG, OLDER])
        self.assertEqual(result, Unknown("GitHub did not answer; run again"))
        self.assertNotIn(attempt_path(2), github.paths)

    def test_without_success_every_reason_is_prefixed_by_its_tag(self) -> None:
        github = FakeGitHub(attempt(1, head_branch=TAG, conclusion="failure"))
        result = release_runs.first_success(github, REPO, COMMIT, PIN, [TAG, OLDER])
        self.assertIsInstance(result, Rejected)
        self.assertEqual(len(result.reasons), 2)
        self.assertTrue(result.reasons[0].startswith(f"{TAG}: run {url(1)} ended 'failure'"), result.reasons[0])
        self.assertTrue(result.reasons[1].startswith(f"{OLDER}: GitHub lists no push run of {OLDER}"), result.reasons[1])

    def test_no_tags_is_rejected_with_a_reason(self) -> None:
        result = release_runs.first_success(FakeGitHub(), REPO, COMMIT, PIN, [])
        self.assertIsInstance(result, Rejected)
        self.assertEqual(len(result.reasons), 1)


class BoundedTests(unittest.TestCase):
    def test_calls_pass_until_the_deadline_and_fail_after_it(self) -> None:
        clock = [100.0]
        calls: list[str] = []
        fetch = release_runs.bounded(lambda path: calls.append(path) or {"path": path}, 300, now=lambda: clock[0])
        clock[0] = 400.0
        self.assertEqual(fetch("a"), {"path": "a"})
        clock[0] = 400.5
        with self.assertRaises(FetchError) as caught:
            fetch("b")
        self.assertIn("did not answer within 300 seconds", str(caught.exception))
        self.assertIn("run the check again", str(caught.exception))
        self.assertEqual(calls, ["a"])

    def test_an_expired_bound_makes_rule_r_unknown(self) -> None:
        clock = iter([0.0, 10.0, 1000.0])
        fetch = release_runs.bounded(FakeGitHub(attempt()), 60, now=lambda: next(clock))
        result = confirm(fetch)
        self.assertIsInstance(result, Unknown)
        self.assertIn("within 60 seconds", result.cause)


class Server:

    def __init__(self, test: unittest.TestCase, answers: list | None = None, github: FakeGitHub | None = None) -> None:
        self.requests: list[dict] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                server.requests.append({"method": self.command, "path": self.path, "headers": self.headers,
                                        "body": self.rfile.read(length) if length else b""})
                if github is not None:
                    status, body = 200, json.dumps(github(self.path.removeprefix("/api/"))).encode()
                else:
                    status, body = answers.pop(0)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = answer

            def log_message(self, *arguments: object) -> None:
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        test.addCleanup(self.http.server_close)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        test.addCleanup(self.http.shutdown)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/api/"
        proxy = patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        proxy.start()
        test.addCleanup(proxy.stop)


def ok(body: object) -> tuple[int, bytes]:
    return 200, json.dumps(body).encode()


class HttpFetchTests(unittest.TestCase):
    def fetch(self, server: Server) -> tuple[release_runs.Fetch, list[float]]:
        sleeps: list[float] = []
        return release_runs.http_fetch(server.url, "secret-token", sleep=sleeps.append), sleeps

    def test_it_sends_one_get_with_github_headers_and_parses_json(self) -> None:
        server = Server(self, [ok({"total_count": 0})])
        fetch, sleeps = self.fetch(server)
        self.assertEqual(fetch("repos/o/r/actions/runs?page=1"), {"total_count": 0})
        [request] = server.requests
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["path"], "/api/repos/o/r/actions/runs?page=1")
        self.assertEqual(request["body"], b"")
        self.assertNotIn("Content-Length", request["headers"])
        self.assertEqual(request["headers"]["Accept"], "application/vnd.github+json")
        self.assertEqual(request["headers"]["Authorization"], "Bearer secret-token")
        self.assertEqual(request["headers"]["X-GitHub-Api-Version"], "2022-11-28")
        self.assertEqual(sleeps, [])

    def test_it_asks_for_a_thirty_second_timeout(self) -> None:
        opened: list[float] = []

        def urlopen(request: urllib.request.Request, timeout: float) -> object:
            opened.append(timeout)
            return contextlib.nullcontext(io.BytesIO(b"{}"))

        with patch("urllib.request.urlopen", urlopen):
            self.assertEqual(release_runs.http_fetch("https://api.example", "t")("x"), {})
        self.assertEqual(opened, [30])

    def test_a_server_error_is_retried_after_sleeping(self) -> None:
        server = Server(self, [(500, b"{}"), (502, b"bad gateway"), ok([1])])
        fetch, sleeps = self.fetch(server)
        self.assertEqual(fetch("p"), [1])
        self.assertEqual(len(server.requests), 3)
        self.assertEqual(len(sleeps), 2)

    def test_three_failed_attempts_raise_with_the_last_failure(self) -> None:
        server = Server(self, [(500, b"{}"), (429, b"{}"), (503, b'{"message": "unavailable"}')])
        fetch, sleeps = self.fetch(server)
        with self.assertRaises(FetchError) as caught:
            fetch("p")
        self.assertIn("HTTP 503 to GET p: unavailable", str(caught.exception))
        self.assertIn("after 3 attempts", str(caught.exception))
        self.assertEqual(len(server.requests), 3)
        self.assertEqual(len(sleeps), 2)

    def test_a_404_is_not_retried_and_names_the_missing_permission(self) -> None:
        server = Server(self, [(404, b'{"message": "Not Found"}')])
        fetch, sleeps = self.fetch(server)
        with self.assertRaises(FetchError) as caught:
            fetch("repos/o/r/actions/runs/1/attempts/1")
        message = str(caught.exception)
        self.assertIn("HTTP 404 to GET repos/o/r/actions/runs/1/attempts/1: Not Found", message)
        self.assertIn("actions: read", message)
        self.assertEqual((len(server.requests), sleeps), (1, []))

    def test_a_403_names_the_missing_permission_and_another_status_does_not(self) -> None:
        server = Server(self, [(403, b'{"message": "Resource not accessible by integration"}'),
                               (422, b'{"message": "Validation Failed"}')])
        fetch, _ = self.fetch(server)
        with self.assertRaises(FetchError) as forbidden:
            fetch("p")
        self.assertIn("Resource not accessible by integration", str(forbidden.exception))
        self.assertIn("actions: read", str(forbidden.exception))
        with self.assertRaises(FetchError) as invalid:
            fetch("p")
        self.assertIn("HTTP 422 to GET p: Validation Failed", str(invalid.exception))
        self.assertNotIn("actions: read", str(invalid.exception))

    def test_a_connection_error_is_retried(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        sleeps: list[float] = []
        with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
            fetch = release_runs.http_fetch(f"http://127.0.0.1:{port}", "t", sleep=sleeps.append)
            with self.assertRaises(FetchError) as caught:
                fetch("p")
        self.assertIn("after 3 attempts", str(caught.exception))
        self.assertEqual(len(sleeps), 2)

    def test_an_answer_that_is_not_json_raises(self) -> None:
        server = Server(self, [(200, b"<html>")])
        fetch, _ = self.fetch(server)
        with self.assertRaises(FetchError) as caught:
            fetch("p")
        self.assertIn("not JSON", str(caught.exception))


class MainTests(unittest.TestCase):
    def main(self, argv: list[str], environ: dict) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = release_runs.main(argv, environ)
        return code, out.getvalue(), err.getvalue()

    def serve(self, github: FakeGitHub) -> dict:
        return {"GITHUB_TOKEN": "t", "GITHUB_API_URL": Server(self, github=github).url}

    def test_success_prints_only_the_tag_on_stdout_and_the_url_on_stderr(self) -> None:
        github = FakeGitHub(attempt(1, head_branch=TAG, conclusion="failure"), attempt(2, head_branch=OLDER))
        code, out, err = self.main([REPO, COMMIT, PIN, TAG, OLDER], self.serve(github))
        self.assertEqual((code, out), (0, OLDER + "\n"))
        self.assertEqual(err, url(2) + "\n")

    def test_rejection_prints_each_reason_on_its_own_line(self) -> None:
        github = FakeGitHub(attempt(1, head_branch=TAG, conclusion="failure"))
        code, out, err = self.main([REPO, COMMIT, PIN, TAG, OLDER], self.serve(github))
        self.assertEqual((code, out), (1, ""))
        lines = err.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith(f"{TAG}: "))
        self.assertTrue(lines[1].startswith(f"{OLDER}: "))

    def test_an_unknown_answer_exits_two_with_its_cause(self) -> None:
        github = FakeGitHub(overrides={f"repos/{REPO}/actions/runs?head_sha={COMMIT}&event=push&per_page=100&page=1": {}})
        code, out, err = self.main([REPO, COMMIT, PIN, TAG], self.serve(github))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("total_count", err)

    def test_wrong_arguments_and_a_missing_token_exit_two(self) -> None:
        cases = {
            "too few": [REPO, COMMIT, PIN],
            "bad repository": ["owner", COMMIT, PIN, TAG],
            "short commit": [REPO, COMMIT[:12], PIN, TAG],
            "bad pin": [REPO, COMMIT, "z" * 40, TAG],
            "empty tag": [REPO, COMMIT, PIN, ""],
        }
        for name, argv in cases.items():
            with self.subTest(name):
                code, out, err = self.main(argv, {"GITHUB_TOKEN": "t"})
                self.assertEqual((code, out), (2, ""))
                self.assertIn("usage:", err)
        code, out, err = self.main([REPO, COMMIT, PIN, TAG], {})
        self.assertEqual((code, out), (2, ""))
        self.assertIn("GITHUB_TOKEN", err)

    def test_the_api_url_defaults_to_github_and_ignores_a_trailing_slash(self) -> None:
        roots: list[str] = []

        def http_fetch(api_url: str, token: str) -> release_runs.Fetch:
            roots.append(api_url)
            return FakeGitHub(attempt())

        with patch.object(release_runs, "http_fetch", http_fetch):
            self.assertEqual(self.main([REPO, COMMIT, PIN, TAG], {"GITHUB_TOKEN": "t"})[0], 0)
        self.assertEqual(roots, ["https://api.github.com"])
        server = Server(self, github=FakeGitHub(attempt()))
        environ = {"GITHUB_TOKEN": "t", "GITHUB_API_URL": server.url.rstrip("/") + "/"}
        self.assertEqual(self.main([REPO, COMMIT, PIN, TAG], environ)[0], 0)
        self.assertFalse(any(request["path"].startswith("/api//") for request in server.requests))

    def test_the_file_runs_alone_as_a_script(self) -> None:
        github = FakeGitHub(attempt())
        server = Server(self, github=github)
        environment = {"PATH": os.environ.get("PATH", ""), "GITHUB_TOKEN": "t", "GITHUB_API_URL": server.url,
                       "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        result = subprocess.run([sys.executable, "-I", str(MODULE), REPO, COMMIT, PIN, TAG],
                                env=environment, capture_output=True, text=True, timeout=60)
        self.assertEqual((result.returncode, result.stdout), (0, TAG + "\n"), result.stderr)


class EmbeddingTests(unittest.TestCase):
    def test_the_text_can_be_embedded_in_the_release_workflow(self) -> None:
        text = MODULE.read_text(encoding="utf-8")
        self.assertNotIn("${{", text, "release_runs.py: GitHub would expand ${{ inside release.yml; remove it")
        for number, line in enumerate(text.splitlines(), 1):
            self.assertNotEqual(line, "RULE", f"release_runs.py:{number} would end the heredoc in release.yml")
            self.assertEqual(line, line.rstrip(), f"release_runs.py:{number} has trailing whitespace; remove it")

    def test_it_imports_only_the_standard_library(self) -> None:
        for node in ast.walk(ast.parse(MODULE.read_text(encoding="utf-8"))):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else \
                [node.module] if isinstance(node, ast.ImportFrom) else []
            for name in names:
                root = name.split(".")[0]
                self.assertTrue(root == "__future__" or root in sys.stdlib_module_names,
                                f"release_runs.py imports {name}, which is not in the standard library; release.yml"
                                " runs it with a bare Python")


if __name__ == "__main__":
    unittest.main()
