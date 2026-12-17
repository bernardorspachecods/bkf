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
        self.state = self.root / "state"
        patch = mock.patch.dict(os.environ, {"BKF_STATE_DIR": str(self.state)})
        patch.start()
        self.addCleanup(patch.stop)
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

    def history(self, display, pasted=None, ts=1767225600000, sid="s"):
        return {"display": display, "pastedContents": pasted or {}, "timestamp": ts,
                "project": "/repo", "sessionId": sid}

    def full_texts(self):
        return [r[0] for r in self.q("SELECT full_text FROM typed_prompts ORDER BY ts")]

    def test_inline_pasted_content_is_expanded_and_images_keep_their_placeholder(self):
        self.write("history.jsonl", self.history(
            "fix [Pasted text #1 +2 lines] and [Image #2] then [Pasted text #3]",
            {"1": {"id": 1, "type": "text", "content": "line a\nline b"},
             "2": {"id": 2, "type": "image", "content": "AAAA"},
             "3": {"id": "3", "type": "text", "content": "third"}}))
        self.ingest()
        self.assertEqual(self.full_texts(), ["fix line a\nline b and [Image #2] then third"])
        self.assertEqual(self.q("SELECT text FROM typed_prompts"),
                         [("fix [Pasted text #1 +2 lines] and [Image #2] then [Pasted text #3]",)])

    def test_cached_pasted_content_is_read_and_a_missing_cache_file_keeps_the_placeholder(self):
        cache = self.root / "paste-cache"
        cache.mkdir()
        (cache / "abc123.txt").write_text("from cache")
        self.write("history.jsonl", self.history(
            "a [Pasted text #1] b [Pasted text #2] c [Pasted text #3]",
            {"1": {"id": 1, "type": "text", "contentHash": "abc123"},
             "2": {"id": 2, "type": "text", "contentHash": "missing"},
             "3": {"id": 3, "type": "text", "contentHash": "../history"}}))
        self.ingest()
        self.assertEqual(self.full_texts(), ["a from cache b [Pasted text #2] c [Pasted text #3]"])

    def test_full_text_is_filled_for_rows_ingested_before_the_column_existed(self):
        self.write("history.jsonl", self.history("x [Pasted text #1]", {"1": {"id": 1, "type": "text", "content": "y"}}))
        self.ingest()
        self.con.execute("UPDATE typed_prompts SET full_text = NULL")
        self.ingest()
        self.assertEqual(self.full_texts(), ["x y"])

    def sent_log(self, *lines):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "sent-prompts.jsonl").write_text(jl(*lines))

    def entry(self, text, kind="send"):
        return {"ts": "2026-01-01T00:00:00Z", "sha256": insights_store.text_hash(text), "kind": kind}

    def test_prompt_whose_hash_is_in_the_log_gets_sent_by(self):
        paste = {"1": {"id": 1, "type": "text", "content": "long body"}}
        self.write("history.jsonl",
                   self.history("typed by me", ts=1767225600000),
                   self.history("sent one", ts=1767225601000),
                   self.history("pasted [Pasted text #1]", paste, ts=1767225602000),
                   self.history("launched", ts=1767225603000))
        self.sent_log(self.entry("sent one \n"), self.entry("pasted long body"),
                      self.entry("launched", "launch"), "not json", {"sha256": "x", "kind": "other"})
        out = self.ingest()
        self.assertEqual(self.q("SELECT text, sent_by FROM typed_prompts ORDER BY ts"),
                         [("typed by me", None), ("sent one", "send"),
                          ("pasted [Pasted text #1]", "send"), ("launched", "launch")])
        self.assertEqual(self.q("SELECT count(*) FROM sent_prompts"), [(3,)])
        self.assertIn("bad lines 2", out)

    def test_sent_by_is_recomputed_on_every_ingest(self):
        self.write("history.jsonl", self.history("hello"))
        self.ingest()
        self.assertEqual(self.q("SELECT sent_by FROM typed_prompts"), [(None,)])
        self.sent_log(self.entry("hello", "launch"))
        self.ingest()
        self.assertEqual(self.q("SELECT sent_by FROM typed_prompts"), [("launch",)])
        self.con.execute("DELETE FROM sent_prompts")
        self.ingest()
        self.assertEqual(self.q("SELECT sent_by FROM typed_prompts"), [("launch",)])
        (self.state / "sent-prompts.jsonl").unlink()
        self.con.execute("DELETE FROM sent_prompts")
        self.ingest()
        self.assertEqual(self.q("SELECT sent_by FROM typed_prompts"), [(None,)])

    def test_missing_log_is_normal(self):
        self.write("history.jsonl", self.history("hello"))
        self.assertIn("bad lines 0", self.ingest())
        self.assertEqual(self.q("SELECT count(*) FROM sent_prompts"), [(0,)])

    def test_version_1_database_gains_the_columns(self):
        db = self.root / "old.duckdb"
        old = duckdb.connect(str(db))
        old.execute("CREATE TABLE meta (version INTEGER)")
        old.execute("INSERT INTO meta VALUES (1)")
        old.execute("CREATE TABLE typed_prompts (ts VARCHAR, project VARCHAR, session_id VARCHAR, "
                    "text VARCHAR, pasted BOOLEAN)")
        old.execute("INSERT INTO typed_prompts VALUES ('t', 'p', 's', 'old prompt', false)")
        old.close()
        con = insights_store.connect(db)
        self.addCleanup(con.close)
        columns = [r[0] for r in con.execute("SELECT name FROM pragma_table_info('typed_prompts')").fetchall()]
        self.assertEqual(columns, ["ts", "project", "session_id", "text", "pasted", "full_text", "sent_by", "source"])
        self.assertEqual(con.execute("SELECT count(*) FROM sent_prompts").fetchone(), (0,))
        self.sent_log(self.entry("old prompt"))
        insights_store.ingest_sent_log(con, self.state / "sent-prompts.jsonl")
        insights_store.recompute_sent_by(con)
        self.assertEqual(con.execute("SELECT text, full_text, sent_by FROM typed_prompts").fetchall(),
                         [("old prompt", None, "send")])


if __name__ == "__main__":
    unittest.main()
