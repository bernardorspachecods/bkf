import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import duckdb

import insights_store

SID = "019a0000-1111-2222-3333-444444444444"


def jl(*records):
    return "\n".join(r if isinstance(r, str) else json.dumps(r) for r in records)


def meta(cwd="/Users/x/repo", sid=SID, **extra):
    payload = {"id": sid, "timestamp": "2026-02-01T10:00:00Z", "cwd": cwd,
               "originator": "codex_exec", "cli_version": "0.99.0", **extra}
    return {"timestamp": "2026-02-01T10:00:00Z", "type": "session_meta", "payload": payload}


def context(model="gpt-x", cwd="/Users/x/repo"):
    return {"timestamp": "2026-02-01T10:00:01Z", "type": "turn_context",
            "payload": {"model": model, "effort": "high", "cwd": cwd}}


def message(role, text, kind=None, ts="2026-02-01T10:00:02Z"):
    kind = kind or ("output_text" if role == "assistant" else "input_text")
    return {"timestamp": ts, "type": "response_item",
            "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}}


def custom_call(call_id, text, name="apply_patch"):
    return {"timestamp": "2026-02-01T10:00:03Z", "type": "response_item",
            "payload": {"type": "custom_tool_call", "call_id": call_id, "name": name, "input": text}}


def function_call(call_id, arguments, name="shell", namespace=None):
    payload = {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}
    if namespace:
        payload["namespace"] = namespace
    return {"timestamp": "2026-02-01T10:00:03Z", "type": "response_item", "payload": payload}


def output(call_id, text, kind="function_call_output"):
    return {"timestamp": "2026-02-01T10:00:04Z", "type": "response_item",
            "payload": {"type": kind, "call_id": call_id, "output": text}}


def tokens(inp, cached, out):
    usage = {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out}
    return {"timestamp": "2026-02-01T10:00:05Z", "type": "event_msg",
            "payload": {"type": "token_count", "info": {"total_token_usage": usage}}}


class CodexIngestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.claude = Path(tmp.name) / "claude"
        self.codex = Path(tmp.name) / "codex"
        self.claude.mkdir()
        patch = mock.patch.dict(os.environ, {"BKF_STATE_DIR": str(Path(tmp.name) / "state")})
        patch.start()
        self.addCleanup(patch.stop)
        self.con = insights_store.connect(":memory:")
        self.addCleanup(self.con.close)

    def write(self, name, *records, root=None):
        path = (root or self.codex) / "sessions/2026/02/01" / f"rollout-2026-02-01T10-00-00-{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(jl(*records))
        return path

    def ingest(self, codex_root="default"):
        root = self.codex if codex_root == "default" else codex_root
        with contextlib.redirect_stdout(io.StringIO()) as out:
            insights_store.ingest(self.con, self.claude, root)
        return out.getvalue()

    def q(self, sql, *params):
        return self.con.execute(sql, list(params)).fetchall()

    def test_session_fields_come_from_meta_and_turn_context(self):
        self.write(SID, meta(), context(), message("user", "hi"))
        self.ingest()
        self.assertEqual(
            self.q("SELECT session_id, agent_id, source, project, cwd, entrypoint, version, model, "
                   "started_at, ended_at FROM sessions"),
            [(SID, "", "codex", "/Users/x/repo", "/Users/x/repo", "codex_exec", "0.99.0", "gpt-x",
              "2026-02-01T10:00:00Z", "2026-02-01T10:00:02Z")])

    def test_session_id_falls_back_to_the_file_name(self):
        self.write(SID, message("user", "hi"))
        self.ingest()
        self.assertEqual(self.q("SELECT session_id FROM sessions"), [(SID,)])
        self.assertEqual(self.q("SELECT session_id FROM messages"), [(SID,)])

    def test_meta_id_wins_over_file_name_for_every_row(self):
        self.write(SID, message("user", "early"), meta(sid="real"), function_call("c", "{}"))
        self.ingest()
        self.assertEqual(self.q("SELECT session_id FROM sessions"), [("real",)])
        self.assertEqual(self.q("SELECT DISTINCT session_id FROM messages"), [("real",)])
        self.assertEqual(self.q("SELECT DISTINCT session_id FROM tool_calls"), [("real",)])

    def test_both_unit_worktree_shapes_map_to_the_repository(self):
        cwds = [
            "/Users/x/.plan-runs/care_app/plan1/unit1",
            "/Users/x/.plan-runs-pending/care_app/plan1/unit1/app/src",
            "/Users/x/.plan-runs/care_app/plan1/units/unit1/worktree",
            "/Users/x/.plan-runs-pending/care_app/plan1/units/unit1/worktree/app",
        ]
        for i, cwd in enumerate(cwds):
            self.write(f"019a0000-1111-2222-3333-44444444444{i}", meta(cwd=cwd, sid=f"s{i}"))
        self.ingest()
        self.assertEqual(self.q("SELECT DISTINCT project FROM sessions"), [("/Users/x/care_app",)])

    def history(self, *lines):
        self.codex.mkdir(exist_ok=True)
        (self.codex / "history.jsonl").write_text(jl(*lines))

    def test_codex_history_becomes_codex_typed_prompts_with_the_session_project(self):
        self.write(SID, meta(cwd="/Users/x/repo"))
        self.history({"session_id": SID, "ts": 1767225600, "text": "known"},
                     {"session_id": "other", "ts": 1767225601, "text": "unknown"},
                     "not json", {"session_id": "s", "text": "no ts"})
        out = self.ingest()
        self.assertIn("bad lines 2", out)
        self.assertEqual(
            self.q("SELECT ts, project, session_id, text, full_text, pasted, source FROM typed_prompts ORDER BY ts"),
            [("2026-01-01T00:00:00+00:00", "/Users/x/repo", SID, "known", "known", False, "codex"),
             ("2026-01-01T00:00:01+00:00", "", "other", "unknown", "unknown", False, "codex")])
        self.ingest()
        self.assertEqual(self.q("SELECT count(*) FROM typed_prompts"), [(2,)])

    def test_history_rows_without_pastes_are_not_rewritten(self):
        rows = [("t1", "", "s", "plain", False, "plain", "codex"),
                ("t2", "", "s", "see [Pasted text #1]", True, "see pasted body", "claude-code")]
        updates = []

        class Spy:
            def __init__(self, con):
                self.con = con

            def execute(self, sql, *args):
                return self.con.execute(sql, *args)

            def executemany(self, sql, params):
                if sql.startswith("UPDATE typed_prompts SET full_text"):
                    updates.extend(params)
                return self.con.executemany(sql, params)

        insights_store.ingest_history(Spy(self.con), Path("unused"), lambda _path: (rows, 0))
        self.assertEqual(updates, [("see pasted body", "s", "t2", "see [Pasted text #1]")])

    def test_prompt_without_project_gets_it_when_its_session_is_ingested_later(self):
        self.history({"session_id": SID, "ts": 1767225600, "text": "early"})
        self.ingest()
        self.assertEqual(self.q("SELECT project FROM typed_prompts"), [("",)])
        self.write(SID, meta(cwd="/Users/x/repo"))
        self.ingest()
        self.assertEqual(self.q("SELECT project FROM typed_prompts"), [("/Users/x/repo",)])

    def test_claude_history_rows_are_claude_code_and_old_rows_gain_the_source(self):
        path = Path(tempfile.mkdtemp()) / "old.duckdb"
        old = duckdb.connect(str(path))
        columns = [c for c in insights_store.COLUMNS["typed_prompts"] if c[0] != "source"]
        old.execute("CREATE TABLE typed_prompts (%s)" % ", ".join(f"{n} {k}" for n, k in columns))
        old.execute("INSERT INTO typed_prompts (ts, project, session_id, text) VALUES ('t', 'p', 's', 'old')")
        old.close()
        con = insights_store.connect(path)
        self.addCleanup(con.close)
        (self.claude / "history.jsonl").write_text(jl(
            {"display": "new", "pastedContents": {}, "timestamp": 1767225600000, "project": "/p", "sessionId": "c"}))
        with contextlib.redirect_stdout(io.StringIO()):
            insights_store.ingest(con, self.claude)
        self.assertEqual(con.execute("SELECT text, source FROM typed_prompts ORDER BY text").fetchall(),
                         [("new", "claude-code"), ("old", "claude-code")])

    def test_delegate_run_worktree_is_named_by_its_run(self):
        self.assertEqual(
            insights_store.normalize_project("/Users/x/.delegate-runs/software-factory-api/run1/worktree/app"),
            "/Users/x/.delegate-runs/software-factory-api")
        self.assertEqual(insights_store.normalize_project("/Users/x/.delegate-runs/software-factory-api"),
                         "/Users/x/.delegate-runs/software-factory-api")

    def test_unrelated_paths_keep_their_project(self):
        self.assertEqual(insights_store.normalize_project("/Users/x/.plan-runs/care_app"),
                         "/Users/x/.plan-runs/care_app")
        self.assertEqual(insights_store.normalize_project("/Users/x/repo/.claude/worktrees/w/a"),
                         "/Users/x/repo")

    def test_only_user_and_assistant_messages_are_kept(self):
        self.write(SID, meta(), message("developer", "rules"), message("user", "do it"),
                   message("assistant", "done"), message("user", ""),
                   {"type": "response_item", "payload": {"type": "reasoning"}})
        self.ingest()
        self.assertEqual(self.q("SELECT seq, role, kind, text FROM messages ORDER BY seq"),
                         [(1, "user", "prompt", "do it"), (2, "assistant", "assistant_text", "done")])

    def test_tool_calls_are_matched_to_their_outputs(self):
        long_args = json.dumps({"cmd": "x" * 300})
        self.write(
            SID, meta(),
            function_call("c1", long_args, namespace="ns"),
            custom_call("c2", "*** Begin Patch", name="apply_patch"),
            function_call("c3", '{"cmd":"true"}'),
            function_call("c4", '{"cmd":"none"}'),
            output("c1", "Process exited with code 2\nboom"),
            output("c2", [{"text": "Done"}, {"text": "ok"}], kind="custom_tool_call_output"),
            output("c3", "Exit code: 0\nWall time: 1s"),
            output("orphan", "Process exited with code 1"),
        )
        self.ingest()
        rows = self.q("SELECT tool_use_id, tool, arg, result_chars, is_error, result_head "
                      "FROM tool_calls ORDER BY seq")
        self.assertEqual(rows, [
            ("c1", "shell", long_args[:200], len("Process exited with code 2\nboom"), True,
             "Process exited with code 2\nboom"),
            ("c2", "apply_patch", "*** Begin Patch", 7, False, "Done\nok"),
            ("c3", "shell", '{"cmd":"true"}', len("Exit code: 0\nWall time: 1s"), False, "Exit code: 0\nWall time: 1s"),
            ("c4", "shell", '{"cmd":"none"}', None, None, None),
        ])
        self.assertEqual(len(rows[0][2]), 200)

    def test_exit_code_in_the_output_marks_the_error(self):
        for i, (text, failed) in enumerate([
            ("exit code 127", True), ("Exit code: 1", True), ('{"metadata":{"exit_code":3}}', True),
            ("Process exited with code 0", False), ("all fine", False),
        ]):
            self.assertIs(insights_store.codex_exit_failed(text), failed, text)

    def test_tokens_come_from_the_last_cumulative_count(self):
        self.write(SID, meta(), tokens(10, 2, 1), message("user", "a"), tokens(30, 12, 5),
                   {"type": "event_msg", "payload": {"type": "token_count", "info": None}},
                   message("user", "b"), tokens(70, 40, 9))
        self.ingest()
        self.assertEqual(
            self.q("SELECT requests, input_tokens, cache_read_tokens, output_tokens, cache_write_tokens "
                   "FROM sessions"), [(3, 70, 40, 9, 0)])
        self.assertEqual(self.q("SELECT text, request_no FROM messages ORDER BY seq"), [("a", 1), ("b", 2)])

    def test_compactions_are_counted(self):
        self.write(SID, meta(), {"type": "compacted", "payload": {}}, {"type": "compacted", "payload": {}})
        self.ingest()
        self.assertEqual(self.q("SELECT compactions FROM sessions"), [(2,)])

    def test_unchanged_file_is_skipped_and_changed_file_is_replaced(self):
        path = self.write(SID, meta(), message("user", "old"), function_call("c", "{}"))
        self.ingest()
        first = self.q("SELECT ingested_at FROM sources")
        self.assertIn("skipped 1", self.ingest())
        self.assertEqual(self.q("SELECT ingested_at FROM sources"), first)
        path.write_text(jl(meta(), message("user", "new")))
        os.utime(path, (1, 1))
        self.ingest()
        self.assertEqual(self.q("SELECT text FROM messages"), [("new",)])
        self.assertEqual(self.q("SELECT count(*) FROM tool_calls"), [(0,)])
        self.assertEqual(self.q("SELECT count(*) FROM sessions"), [(1,)])
        self.assertEqual(self.q("SELECT count(*) FROM sources"), [(1,)])

    def test_claude_and_codex_files_are_ingested_together(self):
        claude = self.claude / "projects/p/s.jsonl"
        claude.parent.mkdir(parents=True)
        claude.write_text(jl({"type": "user", "timestamp": "t", "message": {"content": "hi"},
                              "cwd": "/Users/x/repo"}))
        self.write(SID, meta(), message("user", "codex"))
        self.ingest()
        self.assertEqual(self.q("SELECT source, model FROM sessions ORDER BY source"),
                         [("claude-code", None), ("codex", None)])
        self.assertEqual(self.q("SELECT count(*) FROM sources"), [(2,)])

    def test_codex_root_is_optional(self):
        self.write(SID, meta())
        self.ingest(codex_root=None)
        self.assertEqual(self.q("SELECT count(*) FROM sessions"), [(0,)])

    def test_missing_model_column_is_added_to_an_existing_database(self):
        path = Path(tempfile.mkdtemp()) / "old.duckdb"
        old = duckdb.connect(str(path))
        columns = [c for c in insights_store.COLUMNS["sessions"] if c[0] != "model"]
        old.execute("CREATE TABLE sessions (%s)" % ", ".join(f"{n} {k}" for n, k in columns))
        old.execute("CREATE UNIQUE INDEX sessions_key ON sessions(session_id, agent_id)")
        old.execute("INSERT INTO sessions (session_id, agent_id) VALUES ('s', '')")
        old.close()
        con = insights_store.connect(path)
        self.addCleanup(con.close)
        self.assertEqual(con.execute("SELECT session_id, model FROM sessions").fetchall(), [("s", None)])


if __name__ == "__main__":
    unittest.main()
