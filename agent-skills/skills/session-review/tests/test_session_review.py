"""Tests for session_review.py. All records are made up and written to a temporary folder."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "session_review.py"
_spec = importlib.util.spec_from_file_location("session_review", SCRIPT)
sr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sr)


def usage(inp=0, out=0, read=0, cc=0, cc1h=None):
    data = {
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": cc,
    }
    if cc1h is not None:
        data["cache_creation"] = {"ephemeral_1h_input_tokens": cc1h}
    return data


def assistant(req, blocks, u=None, model="claude-test", msg_id=None):
    message = {"id": msg_id or "msg-" + str(req), "model": model, "content": blocks}
    if u is not None:
        message["usage"] = u
    return {"type": "assistant", "requestId": req, "message": message}


def turn(n, *blocks, inp=10):
    return assistant("req%d" % n, list(blocks), usage(inp=inp, out=1))


def text(value):
    return {"type": "text", "text": value}


def tool(tool_id, name, data):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": data}


def typed(value, origin="human", **extra):
    record = {"type": "user", "origin": {"kind": origin}, "message": {"role": "user", "content": value}}
    record.update(extra)
    return record


def result(tool_id, content, is_error=False):
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": content, "is_error": is_error}
    return {"type": "user", "message": {"role": "user", "content": [block]}}


def compact(pre, post, trigger="auto"):
    return {
        "type": "system",
        "subtype": "compact_boundary",
        "compactMetadata": {"preTokens": pre, "postTokens": post, "trigger": trigger},
    }


def write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for record in records:
            fh.write(record if isinstance(record, str) else json.dumps(record))
            fh.write("\n")


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "projects"
        self.root.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def session(self, sid, records, project="-proj", subs=None, meta=None, mtime=None):
        folder = self.root / project
        main = folder / (sid + ".jsonl")
        if records is not None:
            write(main, records)
        for name, recs in (subs or {}).items():
            write(folder / sid / "subagents" / (name + ".jsonl"), recs)
        for name, data in (meta or {}).items():
            meta_path = folder / sid / "subagents" / (name + ".meta.json")
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            meta_path.write_text(json.dumps(data), encoding="utf-8")
        if mtime is not None:
            for path in [main] + [p for p in (folder / sid / "subagents").glob("*.jsonl")]:
                if path.exists():
                    os.utime(path, (mtime, mtime))
        return main

    def load(self, sid, project="-proj", keep_trail=False):
        return sr.load_session(sr.discover(self.root)[(project, sid)], keep_trail=keep_trail)

    def shown(self, sid, name, project="-proj"):
        found = [s for s in sr.signals(self.load(sid, project)) if s.name == name]
        return found[0].shown

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args, "--root", str(self.root)],
            capture_output=True,
            text=True,
        )


class CountingTests(Fixture):
    def test_repeated_request_is_counted_once_and_all_its_blocks_are_read(self):
        path = self.session(
            "s1",
            [
                assistant("r1", [text("hello")], usage(inp=100, out=10)),
                assistant("r1", [tool("t1", "Bash", {"command": "ls"})], usage(inp=100, out=10)),
            ],
        )
        scan = sr.scan_file(path, main=True, keep_trail=True)
        self.assertEqual(len(scan.requests), 1)
        self.assertAlmostEqual(scan.weight, 150)
        self.assertEqual([c.tool for c in scan.tool_calls], ["Bash"])
        kinds = [event["kind"] for event in scan.trail]
        self.assertEqual(kinds, ["text", "tool"])

    def test_message_id_is_used_when_request_id_is_missing(self):
        records = [
            {"type": "assistant", "message": {"id": "m1", "model": "x", "content": [text("a")], "usage": usage(inp=5)}},
            {"type": "assistant", "message": {"id": "m1", "model": "x", "content": [text("b")], "usage": usage(inp=5)}},
        ]
        path = self.session("s1", records)
        self.assertEqual(len(sr.scan_file(path, main=True).requests), 1)

    def test_synthetic_records_are_skipped(self):
        path = self.session("s1", [assistant("r1", [text("x")], usage(inp=999), model="<synthetic>")])
        self.assertEqual(sr.scan_file(path, main=True).requests, [])

    def test_cache_writes_split_five_minutes_and_one_hour(self):
        path = self.session("s1", [assistant("r1", [], usage(inp=0, out=2, read=10, cc=100, cc1h=40))])
        scan = sr.scan_file(path, main=True)
        self.assertAlmostEqual(scan.weight, 60 * 1.25 + 40 * 2 + 10 * 0.1 + 2 * 5)
        self.assertEqual(scan.requests[0].context, 110)

    def test_five_minute_part_is_never_negative(self):
        path = self.session("s1", [assistant("r1", [], usage(cc=10, cc1h=50))])
        self.assertAlmostEqual(sr.scan_file(path, main=True).weight, 100)

    def test_bad_half_line_is_skipped_and_counted(self):
        path = self.session("s1", [turn(1, text("ok")), '{"type": "assistant", "requ'])
        scan = sr.scan_file(path, main=True)
        self.assertEqual(scan.bad_lines, 1)
        self.assertEqual(len(scan.requests), 1)


class TypedMessageTests(Fixture):
    def test_typed_messages_count_and_injected_ones_do_not(self):
        path = self.session(
            "s1",
            [
                typed("please fix it"),
                typed("<command-name>/x</command-name>", origin=None),
                typed("meta text", isMeta=True),
                typed("[Request interrupted by user]", origin=None),
                typed("done", origin="task-notification"),
                typed("summary", isCompactSummary=True, origin=None),
                turn(1, text("ok")),
            ],
        )
        scan = sr.scan_file(path, main=True, keep_trail=True)
        self.assertEqual(len(scan.typed), 1)
        self.assertEqual(len(scan.interruptions), 1)
        labels = [event["label"] for event in scan.trail if event["kind"] == "user"]
        self.assertEqual(labels, ["USER", "INTERRUPTED", "TASK-NOTIFICATION", "COMPACT-SUMMARY"])

    def test_user_messages_in_subagent_files_are_not_typed(self):
        self.session("s1", [], subs={"agent-a": [typed("hi"), turn(1, text("x"))]})
        sub = self.root / "-proj" / "s1" / "subagents" / "agent-a.jsonl"
        self.assertEqual(sr.scan_file(sub, main=False).typed, [])

    def test_trail_user_message_belongs_to_the_request_it_starts(self):
        path = self.session("s1", [turn(1, text("a")), typed("next question"), turn(2, text("b"))])
        scan = sr.scan_file(path, main=True, keep_trail=True)
        user = [event for event in scan.trail if event["kind"] == "user"][0]
        self.assertEqual(user["req"], 2)


class DiscoveryTests(Fixture):
    def test_subagents_are_grouped_with_their_main_file(self):
        self.session(
            "s1",
            [turn(1, text("a"), inp=1000)],
            subs={"agent-a": [turn(1, text("b"), inp=2000)], "agent-b": [turn(1, text("c"), inp=3000)]},
        )
        sessions = sr.discover(self.root)
        self.assertEqual(list(sessions), [("-proj", "s1")])
        loaded = self.load("s1")
        self.assertIsNotNone(loaded.main)
        self.assertEqual(len(loaded.subs), 2)
        self.assertAlmostEqual(loaded.weight, 1000 + 2000 + 3000 + 3 * 5)

    def test_subagent_folder_without_main_file_is_a_session(self):
        self.session("s1", None, subs={"agent-a": [turn(1, text("b"), inp=500)]}, meta={"agent-a": {"description": "d"}})
        loaded = self.load("s1")
        self.assertIsNone(loaded.main)
        self.assertEqual(len(loaded.subs), 1)

    def test_subagent_without_meta_still_counts(self):
        self.session("s1", [turn(1, text("a"))], subs={"agent-a": [turn(1, text("b"))]})
        loaded = self.load("s1")
        self.assertEqual(loaded.meta, [{}])

    def test_period_is_decided_by_any_file_of_the_session(self):
        old = time.time() - 30 * 86400
        recent = time.time() - 60
        self.session("old-main", [turn(1, text("a"))], mtime=old)
        self.session("recent-sub", [turn(1, text("a"))], subs={"agent-a": [turn(1, text("b"))]}, mtime=old)
        sub = self.root / "-proj" / "recent-sub" / "subagents" / "agent-a.jsonl"
        os.utime(sub, (recent, recent))
        chosen = {s.session.sid for s in sr.load_selected(self.root, 14, None, time.time())}
        self.assertEqual(chosen, {"recent-sub"})

    def test_project_filter_keeps_matching_folders(self):
        self.session("s1", [turn(1, text("a"))], project="-alpha")
        self.session("s2", [turn(1, text("a"))], project="-beta")
        chosen = {s.session.sid for s in sr.load_selected(self.root, 14, "alpha", time.time())}
        self.assertEqual(chosen, {"s1"})


class SignalThresholdTests(Fixture):
    def test_long_context_is_above_200000_only(self):
        self.session("at", [turn(1, text("a"), inp=200000)])
        self.session("over", [turn(1, text("a"), inp=200001)])
        self.assertFalse(self.shown("at", "long-context"))
        self.assertTrue(self.shown("over", "long-context"))

    def test_prefix_is_above_40000_only(self):
        self.session("at", [turn(1, text("a"), inp=40000)])
        self.session("over", [turn(1, text("a"), inp=40001)])
        self.assertFalse(self.shown("at", "prefix"))
        self.assertTrue(self.shown("over", "prefix"))

    def test_big_results_are_over_20000_characters(self):
        self.session("at", [turn(1, tool("t1", "Bash", {"command": "x"})), result("t1", "x" * 20000)])
        self.session("over", [turn(1, tool("t1", "Bash", {"command": "x"})), result("t1", "x" * 20001)])
        self.assertFalse(self.shown("at", "big-results"))
        self.assertTrue(self.shown("over", "big-results"))

    def test_rereads_need_the_minimum_count(self):
        reads = lambda n: [turn(i + 1, tool("r%d" % i, "Read", {"file_path": "/a"})) for i in range(n)]
        # n reads of one file give n - 1 rereads.
        self.session("under", reads(sr.REREADS_MIN))
        self.session("at", reads(sr.REREADS_MIN + 1))
        self.assertFalse(self.shown("under", "rereads"))
        self.assertTrue(self.shown("at", "rereads"))

    def test_repeated_errors_need_a_run_of_three(self):
        def failures(n):
            records = []
            for i in range(n):
                records.append(turn(i + 1, tool("e%d" % i, "Bash", {"command": "false"})))
                records.append(result("e%d" % i, "boom", is_error=True))
            return records

        self.session("short", failures(sr.ERROR_RUN_MIN - 1))
        self.session("run", failures(sr.ERROR_RUN_MIN))
        self.assertFalse(self.shown("short", "repeated-errors"))
        self.assertTrue(self.shown("run", "repeated-errors"))

    def test_interruptions_show_from_one(self):
        self.session("none", [turn(1, text("a"))])
        self.session("one", [turn(1, text("a")), typed("[Request interrupted by user]", origin=None)])
        self.assertFalse(self.shown("none", "interruptions"))
        self.assertTrue(self.shown("one", "interruptions"))

    def test_user_messages_always_shown(self):
        self.session("s1", [turn(1, text("a"))])
        self.assertTrue(self.shown("s1", "user-messages"))


class RereadTests(Fixture):
    def reread_count(self, records):
        self.session("s1", records)
        return len(self.load("s1").main.rereads)

    def test_same_read_twice_is_a_reread(self):
        self.assertEqual(self.reread_count([turn(1, tool("a", "Read", {"file_path": "/x"})), turn(2, tool("b", "Read", {"file_path": "/x"}))]), 1)

    def test_an_edit_to_the_file_resets_it(self):
        records = [
            turn(1, tool("a", "Read", {"file_path": "/x"})),
            turn(2, tool("e", "Edit", {"file_path": "/x"})),
            turn(3, tool("b", "Read", {"file_path": "/x"})),
        ]
        self.assertEqual(self.reread_count(records), 0)

    def test_a_write_to_another_file_does_not_reset_it(self):
        records = [
            turn(1, tool("a", "Read", {"file_path": "/x"})),
            turn(2, tool("e", "Write", {"file_path": "/y"})),
            turn(3, tool("b", "Read", {"file_path": "/x"})),
        ]
        self.assertEqual(self.reread_count(records), 1)

    def test_a_compaction_resets_it(self):
        records = [
            turn(1, tool("a", "Read", {"file_path": "/x"})),
            compact(100, 50),
            turn(2, tool("b", "Read", {"file_path": "/x"})),
        ]
        self.assertEqual(self.reread_count(records), 0)

    def test_a_read_with_other_input_is_not_a_reread(self):
        records = [
            turn(1, tool("a", "Read", {"file_path": "/x"})),
            turn(2, tool("b", "Read", {"file_path": "/x", "offset": 100})),
        ]
        self.assertEqual(self.reread_count(records), 0)


class DigestTests(Fixture):
    def digest(self, sid, max_chars=40000):
        return sr.digest(self.root, sid, max_chars)

    def test_digest_never_exceeds_the_limit(self):
        records = [typed("x" * 600) for _ in range(30)] + [turn(i + 1, text("y" * 300)) for i in range(30)]
        self.session("s1", records)
        for limit in (1, 50, 200, 500, 1000, 40000):
            self.assertLessEqual(len(self.digest("s1", limit)), limit, limit)

    def test_default_limit_fits_in_one_bash_result(self):
        self.session("s1", [typed("x" * 600) for _ in range(200)] + [turn(1, text("a"))])
        proc = self.cli("digest", "s1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(len(proc.stdout), 30000)
        self.assertGreater(len(proc.stdout), 20000)

    def test_tool_output_is_never_printed(self):
        self.session("s1", [turn(1, tool("t1", "Read", {"file_path": "/x"})), result("t1", "SECRETMARK line of output")])
        out = self.digest("s1")
        self.assertNotIn("SECRETMARK", out)
        self.assertIn("TOOL Read", out)

    def test_first_200_characters_of_an_error_are_printed(self):
        error_text = "ERRSTART" + "p" * 300 + "ERRLATE"
        self.session("s1", [turn(1, tool("t1", "Bash", {"command": "make"})), result("t1", error_text, is_error=True)])
        out = self.digest("s1")
        self.assertIn("ERRSTART", out)
        self.assertNotIn("ERRLATE", out)

    def test_trail_keeps_start_and_end_when_it_does_not_fit(self):
        records = [typed("FIRSTLINE " + "a" * 200)] + [typed("middle %03d " % i + "b" * 200) for i in range(60)] + [typed("LASTLINE " + "c" * 200)]
        self.session("s1", records)
        out = self.digest("s1", 2000)
        self.assertLessEqual(len(out), 2000)
        self.assertIn("FIRSTLINE", out)
        self.assertIn("LASTLINE", out)
        self.assertRegex(out, r"(?m)^\.\.\. R0: USER \d+ \.\.\.$")
        self.assertNotIn("middle 030", out)

    def test_trail_shows_compactions_with_sizes(self):
        self.session("s1", [turn(1, text("a")), compact(150000, 20000, "manual")])
        out = self.digest("s1")
        self.assertIn("150000 -> 20000", out)

    def test_subagent_without_meta_is_described_as_such(self):
        self.session("s1", [turn(1, text("a"))], subs={"agent-a": [turn(1, text("b"))]})
        self.assertIn("(no meta file)", self.digest("s1"))

    def test_session_with_only_subagent_files_is_digested(self):
        self.session("s1", None, subs={"agent-a": [turn(1, tool("t1", "Bash", {"command": "ls"}), inp=50)]})
        out = self.digest("s1")
        self.assertIn("no main file", out)
        self.assertIn("(no main file: the trail is not available)", out)
        self.assertIn("sub:agent-a", out)
        proc = self.cli("rank")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("(no main file)", proc.stdout)

    def test_ambiguous_and_unknown_ids_are_errors(self):
        self.session("abc-1", [turn(1, text("a"))])
        self.session("abc-2", [turn(1, text("a"))], project="-other")
        with self.assertRaises(sr.SessionError):
            self.digest("abc")
        with self.assertRaises(sr.SessionError):
            self.digest("zzz")
        proc = self.cli("digest", "zzz")
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(proc.stderr.strip())


class RankTests(Fixture):
    def test_rank_prints_counts_total_and_table(self):
        self.session("s1", [typed("first question"), turn(1, text("a"), inp=1000)])
        self.session("s2", [turn(1, text("a"), inp=3000)])
        proc = self.cli("rank", "--days", "14")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertIn("2 sessions (2 files)", lines[0])
        table = [line for line in lines if line.startswith("|")]
        self.assertTrue(table[0].startswith("| Session"))
        self.assertIn("s2", table[2])
        self.assertIn("s1", table[3])

    def test_rank_reports_unparseable_lines_only_when_there_are_some(self):
        self.session("s1", [turn(1, text("a")), '{"broken'])
        self.assertIn("1 unparseable", self.cli("rank").stdout.splitlines()[0])
        self.session("s2", [turn(1, text("a"))])
        proc = self.cli("rank", "--project", "nomatch")
        self.assertNotIn("unparseable", proc.stdout.splitlines()[0])

    def test_title_is_last_custom_then_last_ai_then_first_typed(self):
        self.session("custom", [{"type": "ai-title", "aiTitle": "ai"}, {"type": "custom-title", "customTitle": "mine"}, turn(1, text("a"))])
        self.session("ai", [{"type": "ai-title", "aiTitle": "old"}, {"type": "ai-title", "aiTitle": "new"}, turn(1, text("a"))])
        self.session("typed", [typed("x" * 80), turn(1, text("a"))])
        self.assertEqual(self.load("custom").main.custom_title, "mine")
        self.assertEqual(self.load("ai").main.ai_title, "new")
        self.assertEqual(self.load("typed").main.first_typed, "x" * 60)
        self.assertEqual(self.load("custom").title, "mine")
        self.assertEqual(self.load("ai").title, "new")
        self.assertEqual(self.load("typed").title, "x" * 60)


def busy_trail(turns=40):
    records = []
    for i in range(1, turns + 1):
        records.append(turn(i, text("step %d" % i), tool("t%d" % i, "Bash", {"command": "cmd %d" % i})))
        records.append(result("t%d" % i, "out %d" % i, is_error=(i == 15)))
        if i in (10, 20, 30):
            records.append(typed("ASK %d" % i))
    return records


def trail_of(fx, sid, budget):
    loaded = fx.load(sid, keep_trail=True)
    events = loaded.main.trail
    context = {r.num: r.context for r in loaded.main.requests}
    lines = [sr._event_line(event, context) for event in events]
    return events, lines, sr.select_trail(events, lines, budget)


def exact_size(events, lines, levels, upto):
    """Output size when every line of priority up to `upto` is kept, markers included."""
    keep = [level <= upto for level in levels]
    return sr._size(sr._render(events, lines, keep))


class TrailTests(Fixture):
    def test_trail_that_fits_whole_has_no_markers(self):
        self.session("s1", [typed("q"), turn(1, text("a"), tool("t1", "Bash", {"command": "ls"})), result("t1", "out")])
        _, lines, out = trail_of(self, "s1", 10000)
        self.assertEqual(out, lines)
        self.assertFalse(any(line.startswith("... R") for line in out))

    def test_user_lines_are_kept_before_ordinary_lines(self):
        self.session("s1", busy_trail())
        events, lines, _ = trail_of(self, "s1", 10**6)
        out = trail_of(self, "s1", 150)[2]
        self.assertFalse(any("ASSISTANT:" in line or "TOOL Bash" in line for line in out))
        full = trail_of(self, "s1", exact_size(events, lines, sr._priorities(events), 1))[2]
        for k in (10, 20, 30):
            self.assertTrue(any("USER: ASK %d" % k in line for line in full), k)

    def test_assistant_line_before_each_user_line_is_kept_with_it(self):
        self.session("s1", busy_trail())
        events, lines, _ = trail_of(self, "s1", 10**6)
        levels = sr._priorities(events)
        out = trail_of(self, "s1", exact_size(events, lines, levels, 2))[2]
        for k in (10, 20, 30):
            self.assertTrue(any(line.endswith("ASSISTANT: step %d" % k) for line in out), k)

    def test_failed_tool_call_is_kept_only_after_priorities_one_and_two(self):
        self.session("s1", busy_trail())
        events, lines, _ = trail_of(self, "s1", 10**6)
        levels = sr._priorities(events)
        out = trail_of(self, "s1", exact_size(events, lines, levels, 3))[2]
        self.assertTrue(any(line.endswith("ERROR: out 15") for line in out))
        out = trail_of(self, "s1", exact_size(events, lines, levels, 2) - 1)[2]
        self.assertFalse(any("ERROR: out 15" in line for line in out))

    def test_priority_that_does_not_fit_keeps_start_and_end_and_drops_lower(self):
        records = [turn(1, text("hello"))] + [typed("U%03d" % k) for k in range(60)]
        self.session("s1", records)
        out = trail_of(self, "s1", 400)[2]
        self.assertTrue(any("USER: U000" in line for line in out))
        self.assertTrue(any("USER: U059" in line for line in out))
        self.assertFalse(any("USER: U030" in line for line in out))
        self.assertFalse(any("hello" in line for line in out), "lower priority kept")

    def test_marker_names_each_kind_and_tool_left_out(self):
        self.session("s1", busy_trail())
        events, lines, _ = trail_of(self, "s1", 10**6)
        totals = {}
        for event in events:
            totals[sr._gap_kind(event)] = totals.get(sr._gap_kind(event), 0) + 1
        for budget in (600, 1500, 3000, 6000):
            out = trail_of(self, "s1", budget)[2]
            present = set(out)
            kept = {}
            for line, event in zip(lines, events):
                if line in present:
                    kept[sr._gap_kind(event)] = kept.get(sr._gap_kind(event), 0) + 1
            left = {}
            for line in out:
                if line.startswith("... R"):
                    body = line.split(": ", 1)[1][: -len(" ...")]
                    for part in body.split(", "):
                        name, count = part.rsplit(" ", 1)
                        left[name] = left.get(name, 0) + int(count)
            for key in totals:
                self.assertEqual(kept.get(key, 0) + left.get(key, 0), totals[key], (budget, key))

    def test_many_gaps_stay_within_the_budget(self):
        records = []
        for k in range(1, 301):
            records.append(typed("U%03d" % k))
            records.append(turn(k, tool("t%d" % k, "Read", {"file_path": "/f%d" % k})))
        self.session("s1", records)
        events, lines, _ = trail_of(self, "s1", 10**6)
        levels = sr._priorities(events)
        whole = trail_of(self, "s1", exact_size(events, lines, levels, 1))[2]
        self.assertEqual(sum(1 for line in whole if " USER: U" in line), 300)
        self.assertGreater(sum(1 for line in whole if line.startswith("... R")), 250)
        partial = trail_of(self, "s1", 12000)[2]
        self.assertLessEqual(sum(len(line) + 1 for line in partial), 12000)
        self.assertGreater(sum(1 for line in partial if line.startswith("... R")), 50)

    def test_thinning_keeps_order_and_budget_at_every_size(self):
        self.session("s1", busy_trail())
        events, lines, _ = trail_of(self, "s1", 10**6)
        levels = sr._priorities(events)
        for budget in range(150, 9000, 311):
            out = trail_of(self, "s1", budget)[2]
            if not out:
                continue
            self.assertLessEqual(sum(len(line) + 1 for line in out), budget, budget)
            present = set(out)
            kept = [i for i, line in enumerate(lines) if line in present]
            expected, previous = [], -1
            for i in kept:
                if i > previous + 1:
                    expected.append(sr._gap_marker(events, previous + 1, i - 1))
                expected.append(lines[i])
                previous = i
            if previous < len(lines) - 1:
                expected.append(sr._gap_marker(events, previous + 1, len(lines) - 1))
            self.assertEqual(out, expected, budget)
            dropped = [levels[i] for i in range(len(lines)) if i not in kept]
            if dropped:
                first_dropped = min(dropped)
                self.assertTrue(all(levels[i] <= first_dropped for i in kept), budget)

    def test_largest_results_include_subagents_labeled_as_evidence(self):
        self.session(
            "s1",
            [turn(1, tool("m1", "Read", {"file_path": "/small"})), result("m1", "x" * 50)],
            subs={"agent-a": [turn(1, tool("s1", "Bash", {"command": "make"})), result("s1", "y" * 30000)]},
        )
        out = sr.digest(self.root, "s1", 40000)
        section = out.split("## Largest tool results (whole session)\n", 1)[1].split("\n## Trail", 1)[0]
        self.assertTrue(section.startswith("- sub:agent-a R1 Bash make 30,000 chars"), section)


def one_call_each(calls, start=1):
    """One request per (tool name, input) pair, numbered from start."""
    return [turn(start + i, tool("c%d" % (start + i), name, data)) for i, (name, data) in enumerate(calls)]


def sleeps(start, n):
    return one_call_each([("Bash", {"command": "sleep 5"})] * n, start)


class WaitTests(Fixture):
    def signal_of(self, sid, name):
        return [s for s in sr.signals(self.load(sid)) if s.name == name][0]

    def repeated_in(self, records, subs=None):
        self.session("s1", records, subs=subs)
        return int(self.signal_of("s1", "wait-loops").value.split()[0])

    def test_each_kind_of_wait_repeats(self):
        kinds = [
            ("Monitor", {"description": "build"}),
            ("ScheduleWakeup", {"delaySeconds": 60}),
            ("Bash", {"command": "sleep 5"}),
            ("Bash", {"command": "pgrep -f server"}),
            ("Bash", {"command": "kill -0 123"}),
            ("Bash", {"command": "ps aux | grep node"}),
            ("Bash", {"command": "ps -ef"}),
            ("Bash", {"command": "bkf merge wait"}),
        ]
        for call in kinds:
            with self.subTest(call=call):
                self.assertEqual(self.repeated_in(one_call_each([call] * 3)), 2)

    def test_background_bash_is_not_a_wait(self):
        background = ("Bash", {"command": "sleep 5", "run_in_background": True})
        self.assertEqual(self.repeated_in(one_call_each([background, ("Bash", {"command": "make"}), background])), 0)

    def test_a_word_inside_a_longer_word_is_not_a_wait(self):
        calls = [("Bash", {"command": "echo sleeping"}), ("Bash", {"command": "echo nosleep_x"}), ("Bash", {"command": "echo pgrepped"})]
        self.assertEqual(self.repeated_in(one_call_each(calls)), 0)

    def test_the_same_command_as_the_previous_request_is_polling(self):
        make = ("Bash", {"command": "make test"})
        self.assertEqual(self.repeated_in(one_call_each([make] * 3)), 1)

    def test_alternating_different_commands_are_not_polling(self):
        calls = [("Bash", {"command": "make test"}), ("Bash", {"command": "make lint"}), ("Bash", {"command": "make test"})]
        self.assertEqual(self.repeated_in(one_call_each(calls)), 0)

    def test_request_with_a_wait_and_another_call_is_not_a_wait(self):
        records = [
            assistant("r1", [tool("a", "Bash", {"command": "sleep 5"}), tool("b", "Read", {"file_path": "/x"})], usage(inp=10, out=1)),
            turn(2, tool("c", "Bash", {"command": "sleep 5"})),
        ]
        self.assertEqual(self.repeated_in(records), 0)

    def test_text_only_request_ends_the_run(self):
        records = sleeps(1, 3) + [turn(4, text("thinking"))] + sleeps(5, 3)
        self.assertEqual(self.repeated_in(records), 4)

    def test_runs_in_two_files_are_never_joined(self):
        self.assertEqual(self.repeated_in(sleeps(1, 2), subs={"agent-a": sleeps(1, 2)}), 2)

    def test_request_in_two_records_is_one_request(self):
        records = [
            assistant("r1", [tool("a", "Bash", {"command": "sleep 5"})], usage(inp=10, out=1)),
            assistant("r1", [tool("b", "Bash", {"command": "pgrep x"})]),
            turn(2, tool("c", "Bash", {"command": "sleep 5"})),
        ]
        self.assertEqual(self.repeated_in(records), 1)

    def test_repeated_waits_show_from_ten(self):
        self.session("nine", sleeps(1, 10))
        self.session("ten", sleeps(1, 11))
        self.assertEqual(self.signal_of("nine", "wait-loops").value.split()[0], "9")
        self.assertFalse(self.shown("nine", "wait-loops"))
        self.assertEqual(self.signal_of("ten", "wait-loops").value.split()[0], "10")
        self.assertTrue(self.shown("ten", "wait-loops"))

    def test_evidence_lists_the_longest_runs_first(self):
        records = sleeps(1, 3) + [turn(4, text("pause"))] + sleeps(5, 5)
        self.session("s1", records, subs={"agent-a": sleeps(1, 2)})
        self.assertEqual(self.signal_of("s1", "wait-loops").evidence, ["R5 x5", "R1 x3", "sub:agent-a R1 x2"])

    def test_rank_summary_gives_wait_shares_over_every_session(self):
        self.session("waits", sleeps(1, 11))  # 11 requests of weight 15
        self.session("plain", [turn(1, text("a"))])  # weight 15
        first = self.cli("rank", "--top", "1").stdout.splitlines()[0]
        self.assertIn("; waits 91.7% of the weight, repeated waits 83.3%; showing the top 1.", first)


if __name__ == "__main__":
    unittest.main()
