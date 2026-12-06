from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import search_agent_bench as bench
import search_eval


def init_event() -> dict:
    return {"type": "system", "subtype": "init", "permissionMode": "dontAsk",
            "tools": ["Bash", "Read"], "mcp_servers": []}


def tool_event(block_id: str, command: str, name: str = "Bash") -> dict:
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": block_id, "name": name, "input": {"command": command}}]}}


def stream(reply: str = "", *, subtype: str = "success", events: tuple = (), denials: tuple = (),
           usage: dict | None = None) -> str:
    rows = [init_event(), *events, {
        "type": "result", "subtype": subtype, "result": reply, "num_turns": 3, "duration_ms": 900,
        "total_cost_usd": 0.02, "permission_denials": list(denials),
        "usage": usage if usage is not None else {"input_tokens": 10, "output_tokens": 5,
                                                  "cache_creation_input_tokens": 2,
                                                  "cache_read_input_tokens": 7}}]
    return "\n".join(json.dumps(row) for row in rows) + "\n"


def answer(*documents: str) -> str:
    return "Done. " + json.dumps({"documents": list(documents)})


JOB = bench.Job("q1", 1, "informed")
RELEVANCE = {"/MAP.md": 2, "/other.md": 1}


class CommandTests(unittest.TestCase):
    def test_conditions_differ_only_in_tool_flags_and_condition_line(self) -> None:
        orient = "orient line\n"
        commands = {condition: bench.build_command("PROMPT", condition=condition, model="haiku", effort="medium",
                                                   max_turns=40, appended=bench.appended_text(orient, condition))
                    for condition in bench.CONDITIONS}

        def without_tool_flags(argv: list[str]) -> list[str]:
            kept, skip = [], False
            for index, item in enumerate(argv):
                if skip:
                    skip = False
                    continue
                if item in ("--allowedTools", "--disallowedTools", "--append-system-prompt"):
                    skip = True
                    continue
                kept.append(item)
            return kept

        base = without_tool_flags(commands["free"])
        self.assertEqual(without_tool_flags(commands["informed"]), base)
        self.assertEqual(without_tool_flags(commands["directed"]), base)
        self.assertEqual(commands["free"][commands["free"].index("--allowedTools") + 1].count("bkf search"), 0)
        self.assertIn("Bash(bkf search:*)", commands["informed"][commands["informed"].index("--allowedTools") + 1])
        self.assertIn("Bash(bkf search:*)", commands["directed"][commands["directed"].index("--allowedTools") + 1])
        self.assertEqual(commands["free"][commands["free"].index("--disallowedTools") + 1],
                         "Bash(bkf search:*),Bash(bkf:*)")
        self.assertNotIn("--disallowedTools", commands["informed"])
        self.assertNotIn("--disallowedTools", commands["directed"])
        self.assertEqual(commands["free"][commands["free"].index("--append-system-prompt") + 1], "orient line")
        self.assertIn('bkf search "<query>"', commands["informed"][-1])
        self.assertIn('bkf search "<query>"', commands["directed"][-1])
        self.assertEqual(commands["free"][2], "PROMPT")
        for flag in ("--permission-mode", "--setting-sources", "--strict-mcp-config", "--tools"):
            self.assertIn(flag, commands["free"])

    def test_agent_environment_drops_claude_code_and_effort_variables(self) -> None:
        environ = {"PATH": "/bin", "HOME": "/h", "CLAUDE_CODE_SSE_PORT": "1", "CLAUDE_CODE_X": "2",
                   "CLAUDE_EFFORT": "high", "CLAUDE_CONFIG_DIR": "/c"}
        self.assertEqual(bench.agent_environment(environ),
                         {"PATH": "/bin", "HOME": "/h", "CLAUDE_CONFIG_DIR": "/c"})


class StreamTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.snapshot = Path(self.temp.name) / "snap"
        self.snapshot.mkdir()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def row(self, launch: bench.Launch, job: bench.Job = JOB) -> dict:
        return bench.build_row(job, model="haiku", effort="medium", launch=launch, snapshot=self.snapshot,
                               relevance=RELEVANCE)

    def test_missing_result_event_is_an_infrastructure_error(self) -> None:
        row = self.row(bench.Launch(stdout=json.dumps(init_event()) + "\n", stderr="boom\nmore\n", returncode=1))
        self.assertEqual(row["error"], "infra: boom")
        self.assertIsNone(row["ndcg5"])
        self.assertEqual(row["documents"], [])

    def test_non_success_subtype_is_an_agent_error_scored_zero(self) -> None:
        text = stream(answer("/MAP.md"), subtype="error_max_turns")
        row = self.row(bench.Launch(stdout=text, returncode=0))
        self.assertEqual(row["error"], "error_max_turns")
        self.assertEqual(row["ndcg5"], 0.0)
        self.assertEqual(row["recall5"], 0.0)
        self.assertEqual(row["total_tokens"], 24)
        self.assertEqual(row["cache_read_tokens"], 7)

    def test_timeout_is_an_agent_error_with_null_usage(self) -> None:
        row = self.row(bench.Launch(stdout=json.dumps(init_event()) + "\n", timed_out=True))
        self.assertEqual(row["error"], "timeout")
        self.assertIsNone(row["total_tokens"])
        self.assertIsNone(row["cost_usd"])
        self.assertEqual(row["ndcg5"], 0.0)

    def test_no_parsable_documents_is_an_agent_error(self) -> None:
        row = self.row(bench.Launch(stdout=stream("I could not tell."), returncode=0))
        self.assertEqual(row["error"], "no documents")
        self.assertEqual(row["ndcg5"], 0.0)

    def test_duplicate_tool_use_ids_are_counted_once(self) -> None:
        events = (tool_event("t1", "bkf search widgets"), tool_event("t1", "bkf search widgets"),
                  tool_event("t2", "ls"))
        row = self.row(bench.Launch(stdout=stream(answer("/MAP.md"), events=events), returncode=0))
        self.assertEqual(row["tool_calls"], 2)
        self.assertEqual(row["search_calls"], 1)

    def test_bkf_search_inside_compound_command_counts(self) -> None:
        events = (tool_event("t1", "cd /x && bkf search 'a b' | head -3"), tool_event("t2", "cat MAP.md"))
        row = self.row(bench.Launch(stdout=stream(answer("/MAP.md"), events=events), returncode=0))
        self.assertEqual(row["search_calls"], 1)

    def test_permission_denials_are_counted(self) -> None:
        denials = ({"tool_name": "Bash", "tool_input": {"command": "bkf search widgets"}},
                   {"tool_name": "Bash", "tool_input": {"command": "rm -rf x"}})
        row = self.row(bench.Launch(stdout=stream(answer("/MAP.md"), denials=denials), returncode=0))
        self.assertEqual(row["permission_denials"], 2)
        self.assertEqual(row["search_denied"], 1)
        self.assertEqual(row["permission_mode"], "dontAsk")
        self.assertEqual(row["tools"], ["Bash", "Read"])

    def test_successful_run_scores_its_documents(self) -> None:
        row = self.row(bench.Launch(stdout=stream(answer("/other.md", "/MAP.md")), returncode=0))
        self.assertIsNone(row["error"])
        self.assertEqual(row["documents"], ["/other.md", "/MAP.md"])
        self.assertAlmostEqual(row["ndcg5"], search_eval.ndcg(["/other.md", "/MAP.md"], RELEVANCE, 5))
        self.assertEqual(row["recall5"], 1.0)
        self.assertEqual(row["total_tokens"], 10 + 5 + 7 + 2)


class DocumentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.snapshot = Path(self.temp.name) / "snap"
        self.snapshot.mkdir()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_paths_are_normalized_to_repository_roots(self) -> None:
        real = str(self.snapshot.resolve() / "deep" / "a.md")
        reply = 'x {"documents": ["/MAP.md", "MAP.md", "./notes/b.md", "/other.md#section", "/c.md:42", ' \
                f'"{real}", "/MAP.md", "./notes/b.md:7"]}}'
        self.assertEqual(bench.extract_documents(reply, self.snapshot),
                         ["/MAP.md", "/notes/b.md", "/other.md", "/c.md", "/deep/a.md"])

    def test_documents_are_capped_at_five(self) -> None:
        names = [f"/d{index}.md" for index in range(8)]
        reply = json.dumps({"documents": names})
        self.assertEqual(bench.extract_documents(reply, self.snapshot), names[:5])

    def test_last_json_object_with_documents_wins(self) -> None:
        reply = 'first {"documents": ["/x.md"]} then {"note": 1} and last {"documents": ["/y.md"]}'
        self.assertEqual(bench.extract_documents(reply, self.snapshot), ["/y.md"])

    def test_reply_without_documents_yields_none(self) -> None:
        self.assertEqual(bench.extract_documents('{"other": ["/x.md"]} nothing else', self.snapshot), [])


class ReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.snapshot = self.base / "snap"
        self.snapshot.mkdir()
        self.qrels = {"q1": RELEVANCE, "q2": {"/a.md": 2}}

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write_results(self, directory: Path, rows: list[dict]) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "results.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return directory

    def test_infrastructure_rows_are_excluded_from_means(self) -> None:
        good = bench.build_row(JOB, model="haiku", effort="medium", snapshot=self.snapshot, relevance=RELEVANCE,
                               launch=bench.Launch(stdout=stream(answer("/MAP.md")), returncode=0))
        bad = bench.build_row(JOB, model="haiku", effort="medium", snapshot=self.snapshot, relevance=RELEVANCE,
                              launch=bench.Launch(stdout="", stderr="down", returncode=1))
        summary = bench.summarize([good, bad])
        self.assertEqual(summary["runs"], 2)
        self.assertEqual(summary["infra_errors"], 1)
        self.assertEqual(summary["mean_ndcg5"], good["ndcg5"])

    def test_pool_lists_unjudged_documents_and_rescoring_uses_grades(self) -> None:
        results = self.write_results(self.base / "run", [
            {"condition": "free", "qid": "q1", "repeat": 1, "model": "haiku", "documents": ["/MAP.md", "/new.md"],
             "ndcg5": 0.5, "recall5": 1.0, "error": None, "total_tokens": 4, "cost_usd": 0.1,
             "output_tokens": 1, "num_turns": 2, "tool_calls": 1, "search_calls": 0, "search_denied": 0},
            {"condition": "free", "qid": "q2", "repeat": 1, "model": "haiku", "documents": ["/b.md"],
             "ndcg5": 0.0, "recall5": 0.0, "error": None, "total_tokens": 4, "cost_usd": 0.1,
             "output_tokens": 1, "num_turns": 2, "tool_calls": 1, "search_calls": 0, "search_denied": 0},
        ])
        pool_path = self.base / "pool.tsv"
        with redirect_stderr(io.StringIO()):
            self.assertEqual(bench.cmd_pool(SimpleNamespace(qrels=self._qrels_file(), dirs=[results],
                                                            out=pool_path)), 0)
        self.assertEqual(pool_path.read_text(encoding="utf-8"),
                         "qid\tpath\tgrade\nq1\t/new.md\t\nq2\t/b.md\t\n")

        pool_path.write_text("qid\tpath\tgrade\nq1\t/new.md\t2\nq2\t/b.md\t\n", encoding="utf-8")
        merged = bench.apply_pool(self.qrels, bench.read_pool(pool_path))
        rows = bench.rescore(list(bench.load_results(results).values()), merged)
        by_qid = {row["qid"]: row for row in rows}
        self.assertAlmostEqual(by_qid["q1"]["ndcg5"], search_eval.ndcg(["/MAP.md", "/new.md"], merged["q1"], 5))
        self.assertEqual(by_qid["q2"]["ndcg5"], 0.0)

    def test_report_json_compares_conditions_to_free(self) -> None:
        directory = self.write_results(self.base / "run2", [
            {"condition": cond, "qid": qid, "repeat": 1, "model": "haiku", "documents": ["/MAP.md"],
             "ndcg5": value, "recall5": 1.0, "error": None, "total_tokens": 10, "cost_usd": 0.1,
             "output_tokens": 2, "num_turns": 2, "tool_calls": 1, "search_calls": 1 if cond != "free" else 0,
             "search_denied": 0, "input_tokens": 5, "cache_read_tokens": 0, "cache_creation_tokens": 0}
            for cond, qid, value in (("free", "q1", 0.2), ("informed", "q1", 0.6), ("free", "q2", 0.4),
                                     ("informed", "q2", 0.8))
        ])
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(bench.main(["report", str(directory), "--json"]), 0)
        report = json.loads(stdout.getvalue())
        comparison = report["models"]["haiku"]["comparisons"]["informed"]
        self.assertEqual(comparison["questions"], 2)
        self.assertAlmostEqual(comparison["ndcg5_difference"], 0.4)
        self.assertEqual(report["models"]["haiku"]["conditions"]["informed"]["share_search_calls"], 1.0)

    def _qrels_file(self) -> Path:
        path = self.base / "qrels.json"
        path.write_text(json.dumps({"q1": {"/MAP.md": 2, "/other.md": 1}, "q2": {"/a.md": 2}}), encoding="utf-8")
        return path


class BootstrapTests(unittest.TestCase):
    def test_bootstrap_is_deterministic_under_a_seed(self) -> None:
        values = [0.1, 0.4, -0.2, 0.7, 0.3]
        first = bench.bootstrap_interval(values, 7)
        self.assertEqual(first, bench.bootstrap_interval(values, 7))
        self.assertLessEqual(first[0], sum(values) / len(values))
        self.assertGreaterEqual(first[1], sum(values) / len(values))
        self.assertIsNone(bench.bootstrap_interval([], 7))


class RunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        (self.repo / "MAP.md").write_text("# map\n", encoding="utf-8")
        (self.repo / "secret.md").write_text("hidden\n", encoding="utf-8")
        self.snapshot = self.base / "snap"
        self.snapshot.mkdir()
        self.questions = self.base / "questions.tsv"
        self.questions.write_text("id\tquestion\nq1\tfind the map\nq2\tfind a\n", encoding="utf-8")
        self.qrels = self.base / "qrels.json"
        self.qrels.write_text(json.dumps({"q1": {"/MAP.md": 2}, "q2": {"/a.md": 2}}), encoding="utf-8")
        self.out = self.base / "out"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def args(self, *extra: str) -> SimpleNamespace:
        argv = ["run", str(self.questions), str(self.qrels), "--repo", str(self.repo),
                "--work", str(self.snapshot), "--out", str(self.out), "--repeats", "1", *extra]
        return bench.build_parser().parse_args(argv)

    def fake_tool(self, argv, **_):
        if argv[:2] == ["bkf", "orient"]:
            return bench.Launch(stdout="ORIENT TEXT\n", returncode=0)
        return bench.Launch(returncode=0)

    def test_run_records_rows_retries_infrastructure_errors_and_skips_the_rest(self) -> None:
        calls: list[dict] = []
        failing = {"informed"}

        def launcher(argv, *, cwd, env, timeout):
            calls.append({"argv": argv, "cwd": cwd})
            condition = "informed" if "Bash(bkf search:*)" in argv[argv.index("--allowedTools") + 1] else "free"
            qid = "q1" if "find the map" in argv[2] else "q2"
            if condition in failing:
                failing.discard(condition)
                return bench.Launch(stderr="connection reset", returncode=1)
            return bench.Launch(stdout=stream(answer("/MAP.md" if qid == "q1" else "/a.md")), returncode=0)

        with redirect_stderr(io.StringIO()):
            self.assertEqual(bench.cmd_run(self.args("--conditions", "free,informed", "--jobs", "1"),
                                           launcher=launcher, tool=self.fake_tool), 0)
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(call["cwd"] == self.snapshot.resolve() for call in calls))
        appended = [call["argv"][call["argv"].index("--append-system-prompt") + 1] for call in calls]
        self.assertTrue(all(text.startswith("ORIENT TEXT") for text in appended))
        rows = [json.loads(line) for line in (self.out / "results.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(1 for row in rows if (row["error"] or "").startswith("infra:")), 1)
        self.assertTrue((self.out / "free" / "q1-r1.jsonl").exists())

        calls.clear()
        with redirect_stderr(io.StringIO()):
            bench.cmd_run(self.args("--conditions", "free,informed", "--jobs", "1"),
                          launcher=launcher, tool=self.fake_tool)
        self.assertEqual(len(calls), 1)
        latest = bench.load_results(self.out)
        self.assertEqual(len(latest), 4)
        self.assertFalse(any(bench.is_infra(row) for row in latest.values()))

    def test_out_inside_the_repository_or_snapshot_is_refused(self) -> None:
        calls: list = []
        for out in (self.repo / "out", self.snapshot / "out"):
            args = self.args()
            args.out = out
            with self.assertRaises(bench.BenchError):
                bench.cmd_run(args, launcher=lambda *a, **k: calls.append(a), tool=self.fake_tool)
        self.assertEqual(calls, [])

    def test_snapshot_copies_repository_without_git_claude_or_hidden_paths(self) -> None:
        (self.repo / ".git").mkdir()
        (self.repo / ".claude").mkdir()
        (self.repo / "private").mkdir()
        (self.repo / "private" / "judgments.md").write_text("x\n", encoding="utf-8")
        target = self.base / "fresh"
        bench.create_snapshot(self.repo, target, ["private"], bench.run_process)
        self.assertTrue((target / "MAP.md").exists())
        self.assertTrue((target / "secret.md").exists())
        self.assertFalse((target / ".git").exists())
        self.assertFalse((target / ".claude").exists())
        self.assertFalse((target / "private").exists())


if __name__ == "__main__":
    unittest.main()
