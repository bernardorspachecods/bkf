import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import insights_store


def jl(*records):
    return "\n".join(r if isinstance(r, str) else json.dumps(r) for r in records)


def user(text, ts="2026-01-01T00:00:00Z", **extra):
    return {"type": "user", "timestamp": ts, "message": {"content": text}, **extra}


def assistant(request_id, blocks=(), usage=None, model="m"):
    return {
        "type": "assistant", "requestId": request_id, "timestamp": "2026-01-01T00:00:01Z",
        "message": {"model": model, "usage": usage or {}, "content": list(blocks)},
    }


def tool_use(tool_id, name="Bash", **inp):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": inp}


def tool_result(tool_id, content, is_error=False):
    return {"type": "tool_result", "tool_use_id": tool_id, "content": content, "is_error": is_error}


class InsightsStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.con = insights_store.connect(":memory:")
        self.addCleanup(self.con.close)

    def write(self, rel, *records):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(jl(*records))
        return path

    def ingest(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            insights_store.ingest(self.con, self.root)
        return out.getvalue()

    def q(self, sql, *params):
        return self.con.execute(sql, list(params)).fetchall()

    def test_requests_are_deduplicated_by_request_id(self):
        usage = {"input_tokens": 4, "output_tokens": 2, "cache_read_input_tokens": 1,
                 "cache_creation_input_tokens": 3}
        self.write(
            "projects/p/s.jsonl", user("hi"),
            assistant("r1", [{"type": "text", "text": "a"}], usage),
            assistant("r1", [tool_use("t1", command="ls")], usage),
            assistant("r2", [], usage),
        )
        self.ingest()
        self.assertEqual(self.q("SELECT requests, input_tokens, output_tokens, cache_read_tokens, "
                                "cache_write_tokens FROM sessions"), [(2, 8, 4, 2, 6)])

    def test_synthetic_model_is_skipped(self):
        self.write("projects/p/s.jsonl", user("hi"), assistant("r1", [], {"input_tokens": 9}, "<synthetic>"))
        self.ingest()
        self.assertEqual(self.q("SELECT requests, input_tokens FROM sessions"), [(0, 0)])

    def test_subagent_file_is_stored_with_agent_id(self):
        self.write("projects/p/parent/subagents/agent-abc.jsonl", user("x"))
        self.ingest()
        self.assertEqual(self.q("SELECT session_id, agent_id FROM sessions"), [("parent", "abc")])

    def test_record_ids_win_over_path(self):
        self.write("projects/p/parent/subagents/agent-abc.jsonl",
                   user("x", sessionId="real", agentId="a1", isSidechain=True))
        self.ingest()
        self.assertEqual(self.q("SELECT session_id, agent_id FROM sessions"), [("real", "a1")])
        self.assertEqual(self.q("SELECT session_id, agent_id FROM messages"), [("real", "a1")])

    def test_worktree_cwd_is_normalized_to_repository(self):
        self.write("projects/p/s.jsonl", user("x", cwd="/repo/.claude/worktrees/wt/app/src"))
        self.ingest()
        self.assertEqual(self.q("SELECT project, cwd FROM sessions"),
                         [("/repo", "/repo/.claude/worktrees/wt/app/src")])

    def test_plan_unit_worktrees_are_normalized_to_repository(self):
        for name, cwd in (
            ("a", "/Users/x/.plan-runs/care_app/plan1/units/u1/worktree"),
            ("b", "/Users/x/.plan-runs-pending/care_app/plan1/units/u1/worktree/app/src"),
        ):
            self.write(f"projects/p/{name}.jsonl", user("x", cwd=cwd))
        self.ingest()
        self.assertEqual(self.q("SELECT DISTINCT project FROM sessions"), [("/Users/x/care_app",)])

    def test_new_rule_updates_projects_of_unchanged_files(self):
        self.write("projects/p/s.jsonl", user("x", cwd="/repo/sub"))
        self.write("history.jsonl", {"display": "a", "pastedContents": {}, "timestamp": 1767225600000,
                                     "project": "/repo/sub", "sessionId": "s"})
        self.ingest()
        self.assertEqual(self.q("SELECT project FROM sessions"), [("/repo/sub",)])
        with mock.patch.object(insights_store, "normalize_project",
                               lambda cwd, fallback="": cwd.removesuffix("/sub")):
            out = self.ingest()
        self.assertIn("skipped 1", out)
        self.assertEqual(self.q("SELECT project FROM sessions"), [("/repo",)])
        self.assertEqual(self.q("SELECT project FROM typed_prompts"), [("/repo",)])

    def test_unchanged_file_is_skipped(self):
        self.write("projects/p/s.jsonl", user("x"))
        self.ingest()
        first = self.q("SELECT ingested_at FROM sources")
        out = self.ingest()
        self.assertEqual(self.q("SELECT ingested_at FROM sources"), first)
        self.assertIn("skipped 1", out)
        self.assertEqual(self.q("SELECT count(*) FROM messages"), [(1,)])

    def test_changed_file_is_replaced_without_duplicates(self):
        path = self.write("projects/p/s.jsonl", user("old"), assistant("r1", [tool_use("t", command="a")]))
        self.ingest()
        path.write_text(jl(user("new")))
        os.utime(path, (1, 1))
        self.ingest()
        self.assertEqual(self.q("SELECT text FROM messages"), [("new",)])
        self.assertEqual(self.q("SELECT count(*) FROM tool_calls"), [(0,)])
        self.assertEqual(self.q("SELECT count(*) FROM sessions"), [(1,)])
        self.assertEqual(self.q("SELECT count(*) FROM sources"), [(1,)])

    def test_deleted_file_keeps_its_rows(self):
        path = self.write("projects/p/s.jsonl", user("x"))
        self.ingest()
        path.unlink()
        self.ingest()
        self.assertEqual(self.q("SELECT count(*) FROM sessions"), [(1,)])
        self.assertEqual(self.q("SELECT count(*) FROM messages"), [(1,)])

    def test_bad_line_is_counted_and_skipped(self):
        self.write("projects/p/s.jsonl", user("x"), "{not json")
        out = self.ingest()
        self.assertEqual(self.q("SELECT bad_lines FROM sources"), [(1,)])
        self.assertEqual(self.q("SELECT count(*) FROM messages"), [(1,)])
        self.assertIn("bad lines 1", out)

    def test_history_read_twice_has_no_duplicates(self):
        self.write("history.jsonl",
                   {"display": "a", "pastedContents": {}, "timestamp": 1767225600000,
                    "project": "/repo/.claude/worktrees/w", "sessionId": "s"},
                   {"display": "b", "pastedContents": {"1": {}}, "timestamp": 1767225601000,
                    "project": "/repo", "sessionId": "s"})
        self.ingest()
        self.ingest()
        self.assertEqual(self.q("SELECT text, project, pasted FROM typed_prompts ORDER BY ts"),
                         [("a", "/repo", False), ("b", "/repo", True)])

    def test_tool_call_is_matched_to_its_result(self):
        self.write(
            "projects/p/s.jsonl", user("go"),
            assistant("r1", [tool_use("t1", command="rm x", description="d")]),
            user([tool_result("t1", [{"type": "text", "text": "denied"}], True)],
                 toolDenialKind="permission-rule"),
        )
        self.ingest()
        self.assertEqual(
            self.q("SELECT tool, arg, request_no, result_chars, is_error, result_head, denial_kind "
                   "FROM tool_calls"),
            [("Bash", "rm x", 1, 6, True, "denied", "permission-rule")])

    def test_interrupt_is_a_message_of_kind_interrupt(self):
        self.write("projects/p/s.jsonl", user("go"), assistant("r1"),
                   user([{"type": "text", "text": "[Request interrupted by user]"}]))
        self.ingest()
        self.assertEqual(self.q("SELECT role, kind FROM messages WHERE seq = 2"), [("user", "interrupt")])

    def test_prompt_gets_the_number_of_the_request_that_follows(self):
        self.write("projects/p/s.jsonl", user("one"), assistant("r1"), assistant("r2"), user("two"),
                   assistant("r3"))
        self.ingest()
        self.assertEqual(self.q("SELECT text, request_no FROM messages ORDER BY seq"),
                         [("one", 1), ("two", 3)])

    def test_compact_summary_meta_and_origin_kinds(self):
        self.write("projects/p/s.jsonl",
                   user("summary", isCompactSummary=True), user("caveat", isMeta=True),
                   user("from peer", origin={"kind": "peer"}),
                   {"type": "system", "subtype": "compact_boundary"})
        self.ingest()
        self.assertEqual(self.q("SELECT kind, origin FROM messages ORDER BY seq"),
                         [("compact_summary", None), ("meta", None), ("prompt", "peer")])
        self.assertEqual(self.q("SELECT compactions FROM sessions"), [(1,)])

    def test_custom_title_wins_over_ai_title(self):
        self.write("projects/p/s.jsonl", user("x"), {"type": "custom-title", "customTitle": "mine"},
                   {"type": "ai-title", "aiTitle": "auto"})
        self.ingest()
        self.assertEqual(self.q("SELECT title FROM sessions"), [("mine",)])

    def test_schema_has_meta_version_and_empty_scores(self):
        self.assertEqual(self.q("SELECT version FROM meta"), [(1,)])
        self.assertEqual(self.q("SELECT count(*) FROM scores"), [(0,)])


if __name__ == "__main__":
    unittest.main()
