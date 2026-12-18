import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

import unit_agent as agent
import unit_review
from unit_agent import AgentRequest


class BackendRegistryTests(unittest.TestCase):
    def test_backend_metadata(self):
        self.assertEqual(
            (
                agent.AgyBackend.executable,
                agent.AgyBackend.default_model,
                agent.AgyBackend.default_effort,
                agent.AgyBackend.host_launch,
            ),
            ("agy", "gemini-4-hydrogen-medium", "medium", True),
        )
        self.assertEqual(
            (
                agent.CodexBackend.executable,
                agent.CodexBackend.default_model,
                agent.CodexBackend.default_effort,
                agent.CodexBackend.host_launch,
            ),
            ("codex", "gpt-6-luna", "high", True),
        )
        self.assertEqual(
            (
                agent.ClaudeBackend.executable,
                agent.ClaudeBackend.default_model,
                agent.ClaudeBackend.default_effort,
                agent.ClaudeBackend.host_launch,
            ),
            ("claude", "haiku", "medium", True),
        )

    def test_launch_commands(self):
        agy_cmd, agy_stdin = agent.AgyBackend().command(AgentRequest(
            "/work", "m-agy", "low", "workspace-write", None, "/tmp/last.md", "do work"
        ))
        self.assertFalse(agy_stdin)
        self.assertEqual(
            agy_cmd,
            [
                "agy",
                "--output-format",
                "stream-json",
                "--disable-slash-commands",
                "--model",
                "m-agy",
                "--effort",
                "low",
                "--sandbox",
                "--dangerously-skip-permissions",
                "--print=do work",
            ],
        )

        codex_cmd, codex_stdin = agent.CodexBackend().command(AgentRequest(
            "/work", "m-codex", "high", "workspace-write", "fast", "/tmp/last.md", "do work"
        ))
        self.assertTrue(codex_stdin)
        self.assertEqual(
            codex_cmd,
            [
                "codex",
                "exec",
                "-c",
                'service_tier="fast"',
                "--skip-git-repo-check",
                "-C",
                "/work",
                "-m",
                "m-codex",
                "-c",
                'model_reasoning_effort="high"',
                "-s",
                "workspace-write",
                "--json",
                "-o",
                "/tmp/last.md",
                "-",
            ],
        )

        codex_no_tier, _ = agent.CodexBackend().command(AgentRequest(
            "/work", "m-codex", "high", "workspace-write", None, "/tmp/last.md", "do work"
        ))
        self.assertNotIn("-c", codex_no_tier[:3])

    def test_agy_resume_puts_the_conversation_before_the_prompt(self):
        argv, stdin = agent.AgyBackend().command(AgentRequest(
            "/work", "m-agy", "low", "workspace-write", None, "/tmp/last.md", "go on",
            resume_id="d3ae87fc-1111",
        ))
        self.assertFalse(stdin)
        self.assertEqual(
            argv,
            [
                "agy",
                "--output-format",
                "stream-json",
                "--disable-slash-commands",
                "--model",
                "m-agy",
                "--effort",
                "low",
                "--sandbox",
                "--dangerously-skip-permissions",
                "--conversation",
                "d3ae87fc-1111",
                "--print=go on",
            ],
        )

    def test_agy_session_id_and_started_read_the_init_event(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            events = root / "events.jsonl"
            backend = agent.AgyBackend()
            self.assertIsNone(backend.session_id(events))
            self.assertFalse(backend.started(events))

            events.write_text(
                "\n".join([
                    "{not json",
                    json.dumps({"event": "step", "step": {}}),
                    json.dumps({"event": "init", "conversation_id": "d3ae87fc-1111", "init": {"model": "m"}}),
                    json.dumps({"event": "init", "conversation_id": "later-id", "init": {}}),
                ]) + "\n",
                encoding="utf-8",
            )
            self.assertEqual(backend.session_id(events), "d3ae87fc-1111")
            self.assertTrue(backend.started(events))

            events.write_text(json.dumps({"event": "init", "conversation_id": "", "init": {}}) + "\n", encoding="utf-8")
            self.assertIsNone(backend.session_id(events))
            self.assertFalse(backend.started(events))

    def test_agy_compactions_count_each_checkpoint_step_once(self):
        with tempfile.TemporaryDirectory() as directory:
            events = pathlib.Path(directory) / "events.jsonl"
            backend = agent.AgyBackend()
            self.assertEqual(backend.compactions(events), [])

            def step(index, step_type, state):
                return json.dumps({"event": "step_update", "step_update": {
                    "step_index": index, "state": state, "step_type": step_type}})

            events.write_text("\n".join([
                step(5, "tool", "DONE"),
                step(6, "checkpoint", "ACTIVE"),
                step(6, "checkpoint", "DONE"),
                step(9, "checkpoint", "DONE"),
                json.dumps({"event": "result", "result": {"response": "the word checkpoint"}}),
            ]) + "\n", encoding="utf-8")
            self.assertEqual(backend.compactions(events), [None, None])
            self.assertEqual(agent.CodexBackend().compactions(events), [])

    def test_agy_denials_skip_the_calls_of_the_refused_turn(self):
        refusal = "tool call denied by pre-tool hook: This file was not read."

        def response(index):
            return {"event": "step_update", "step_update": {
                "step_index": index, "state": "DONE", "step_type": "agent_response"}}

        def tool(index, state, parameters, error=None):
            info = {"name": "read_file", "parameters": parameters}
            if error:
                info["error"] = {"type": "TOOL_ERROR", "message": error}
            return {"event": "step_update", "step_update": {
                "step_index": index, "state": state, "step_type": "tool",
                "tool_name": "read_file", "tool_info": info}}

        with tempfile.TemporaryDirectory() as directory:
            events = pathlib.Path(directory) / "events.jsonl"
            events.write_text("".join(json.dumps(event) + "\n" for event in [
                response(1),
                tool(2, "ACTIVE", {"Path": "/big.md"}),
                tool(2, "ERROR", {"Path": "/big.md"}, refusal),
                tool(3, "DONE", {"Path": "/sibling.md"}),
                response(4),
                tool(5, "ERROR", {"Path": "/missing.md"}, "file does not exist"),
                response(6),
                tool(7, "DONE", {"Path": "/big.md", "StartLine": 1}),
            ]), encoding="utf-8")

            found = agent.AgyBackend().denials(events, events.with_name("stderr.log"))

        self.assertEqual(
            [(r.call.input, r.reason, r.next_call.input) for r in found],
            [('{"Path": "/big.md"}', refusal, '{"Path": "/missing.md"}')],
        )

    def test_codex_denials_are_the_hook_blocks_of_its_log(self):
        with tempfile.TemporaryDirectory() as directory:
            log = pathlib.Path(directory) / "stderr.log"
            backend = agent.CodexBackend()
            self.assertEqual(backend.denials(log.with_name("events.jsonl"), log), [])
            log.write_text(
                "2026-12-16T19:30:45.681478Z ERROR codex_core::tools::router: "
                "error=Command blocked by PreToolUse hook: This file was not read.\n"
                "Use a ranged read.\n"
                "2026-12-16T19:32:26.782954Z ERROR codex_core::tools::router: "
                "error=apply_patch verification failed: Failed to find expected lines\n",
                encoding="utf-8",
            )

            found = backend.denials(log.with_name("events.jsonl"), log)

        self.assertEqual(found, [agent.Refusal(
            "Command blocked by PreToolUse hook: This file was not read.\nUse a ranged read.")])

    def test_agy_finish_extracts_last_success_response(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            events = root / "events.jsonl"
            last_message = root / "last-message.md"
            agent.AgyBackend().finish(events, last_message)
            self.assertFalse(last_message.exists())

            events.write_text(
                "\n".join([
                    "{not json",
                    json.dumps({"event": "result", "result": {"status": "ERROR", "response": "bad"}}),
                ]) + "\n",
                encoding="utf-8",
            )
            agent.AgyBackend().finish(events, last_message)
            self.assertFalse(last_message.exists())

            events.write_text(
                "\n".join([
                    json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "first"}}),
                    json.dumps({"event": "result", "result": {"status": "ERROR", "response": "ignored"}}),
                    json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "final"}}),
                ]) + "\n",
                encoding="utf-8",
            )
            agent.AgyBackend().finish(str(events), str(last_message))
            self.assertEqual(last_message.read_text(encoding="utf-8"), "final")

    def test_codex_arguments_without_tier(self):
        argv, prompt_on_stdin = agent.CodexBackend().command(AgentRequest(
            "/work", "gpt-test", "high", "workspace-write", None, "/work/run.last-message.md", ""
        ))
        self.assertTrue(prompt_on_stdin)
        self.assertEqual(
            argv,
            [
                "codex",
                "exec",
                "--skip-git-repo-check",
                "-C",
                "/work",
                "-m",
                "gpt-test",
                "-c",
                'model_reasoning_effort="high"',
                "-s",
                "workspace-write",
                "--json",
                "-o",
                "/work/run.last-message.md",
                "-",
            ],
        )

    def test_codex_arguments_with_tier_and_non_default_sandbox(self):
        argv, prompt_on_stdin = agent.CodexBackend().command(AgentRequest(
            "/work", "gpt-test", "high", "read-only", "fast", "/work/run.last-message.md", ""
        ))
        self.assertTrue(prompt_on_stdin)
        self.assertEqual(
            argv,
            [
                "codex",
                "exec",
                "-c",
                'service_tier="fast"',
                "--skip-git-repo-check",
                "-C",
                "/work",
                "-m",
                "gpt-test",
                "-c",
                'model_reasoning_effort="high"',
                "-s",
                "read-only",
                "--json",
                "-o",
                "/work/run.last-message.md",
                "-",
            ],
        )

    def test_get_backend_returns_registered_class_or_none(self):
        self.assertIs(agent.get_backend("agy"), agent.AgyBackend)
        self.assertIs(agent.get_backend("codex"), agent.CodexBackend)
        self.assertIs(agent.get_backend("claude"), agent.ClaudeBackend)
        self.assertIsNone(agent.get_backend("unknown"))

    def test_backend_quota_text_matches_bash_extraction(self):
        backend = agent.CodexBackend()
        with tempfile.TemporaryDirectory() as directory:
            self.check_quota_cases(backend, pathlib.Path(directory) / "quota.events.jsonl")

    def check_quota_cases(self, backend, events):
        cases = (
            ('{"message":"You\'ve hit your usage limit. try again at 2026-10-23 10:00 UTC"}\n',
             "2026-10-23 10:00 UTC"),
            ('{"message":"You’ve hit your usage limit. try again at tomorrow \\"later\\""}\n',
             'tomorrow \\"later\\"'),
            ('{"message":"You’ve hit your usage limit. Please wait"}\n',
             "You’ve hit your usage limit. Please wait"),
        )
        for content, expected in cases:
            with self.subTest(content=content):
                events.write_text(content, encoding="utf-8")
                self.assertEqual(backend.quota_text(str(events)), expected)

    def test_backend_quota_text_ignores_the_phrase_inside_other_events(self):
        backend = agent.CodexBackend()
        with tempfile.TemporaryDirectory() as directory:
            events = pathlib.Path(directory) / "events.jsonl"
            quoted = {"type": "item.completed", "item": {"aggregated_output": "You've hit your usage limit. try again at tomorrow"}}
            failed = {"type": "turn.failed", "error": {"message": "You've hit your usage limit. try again at 5:44 PM."}}
            events.write_text(json.dumps(quoted) + "\n" + json.dumps(failed) + "\n", encoding="utf-8")
            self.assertEqual(backend.quota_text(str(events)), "5:44 PM.")
            events.write_text(json.dumps(quoted) + "\n", encoding="utf-8")
            self.assertIsNone(backend.quota_text(str(events)))

    def test_backend_quota_text_uses_first_matching_line_and_returns_none_without_match(self):
        backend = agent.CodexBackend()
        with tempfile.TemporaryDirectory() as directory:
            events = pathlib.Path(directory) / "quota.events.jsonl"
            events.write_text(
                '{"message":"hit your usage limit; try again at first"}\n'
                '{"message":"hit your usage limit; try again at second"}\n',
                encoding="utf-8",
            )
            self.assertEqual(backend.quota_text(str(events)), "first")
            events.write_text('{"message":"other event"}\n', encoding="utf-8")
            self.assertIsNone(backend.quota_text(str(events)))


class CodexTierTests(unittest.TestCase):
    def test_codex_keeps_the_account_tier_unless_one_is_asked(self):
        for environment, expected in (
            ({}, None),
            ({"PLAN_CODEX_TIER": ""}, None),
            ({"PLAN_CODEX_TIER": "fast"}, "fast"),
        ):
            with self.subTest(environment=environment), mock.patch.dict(os.environ, environment, clear=True):
                self.assertEqual(unit_review.codex_tier(), expected)


if __name__ == "__main__":
    unittest.main()
