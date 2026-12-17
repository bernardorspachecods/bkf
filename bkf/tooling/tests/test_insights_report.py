import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import bkf_insights
import insights_repeats
import insights_report
import insights_signals
import insights_store

NOW = datetime(2026, 6, 30, 12, 0, tzinfo=timezone.utc)
ALPHA, BETA, PROBE = "/w/alpha", "/w/beta", "/w/probe-run"
LONG = "word " * 80
SECRET = "SECRET-TOOL-PAYLOAD"


def cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def section(text, title):
    start = text.index(f"## {title}\n")
    end = text.find("\n## ", start + 1)
    return text[start:end if end >= 0 else len(text)]


def rows_of(text, title, kind="Human signals"):
    body = section(text, title)
    if kind:
        start = body.index(f"### {kind}\n")
        end = body.find("\n### ", start + 1)
        body = body[start:end if end >= 0 else len(body)]
    lines = [l for l in body.splitlines() if l.startswith("|")]
    headers = cells(lines[0])
    return [dict(zip(headers, cells(l))) for l in lines[2:]]


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.con = insights_store.connect(":memory:")
        self.addCleanup(self.con.close)
        self.seq = 0
        self.build_database()

    def session(self, sid, project, started, agent="", ended=None):
        row = {c: None for c in insights_store.columns("sessions")}
        row.update(session_id=sid, agent_id=agent, project=project, started_at=started,
                   ended_at=ended or started, title=f"title {sid}")
        self.con.execute("INSERT INTO sessions VALUES (%s)" % ", ".join("?" for _ in row), list(row.values()))

    def prompt(self, sid, project, ts, text):
        self.con.execute("INSERT INTO typed_prompts (ts, project, session_id, text, pasted) VALUES (?, ?, ?, ?, false)", [ts, project, sid, text])

    def score(self, sid, name, value, agent=""):
        self.con.execute("INSERT INTO scores VALUES (?, ?, ?, ?, 'signal', ?, '', 't')",
                         [sid, agent, name, value, insights_signals.SIGNALS_VERSION])

    def member(self, cluster, sid, ts, similarity):
        self.con.execute("INSERT INTO cluster_members VALUES (1, ?, ?, ?, ?)", [cluster, sid, ts, similarity])

    def build_database(self):
        for sid, project, started in [
            ("a1", ALPHA, "2026-05-01T10:00:00Z"), ("a2", ALPHA, "2026-06-10T10:00:00Z"),
            ("a3", ALPHA, "2026-06-11T10:00:00Z"), ("a4", ALPHA, "2026-01-01T10:00:00Z"),
            ("b1", BETA, "2026-05-05T10:00:00Z"), ("b2", BETA, "2026-05-06T10:00:00Z"),
            ("p1", PROBE, "2026-05-07T10:00:00Z"),
        ]:
            self.session(sid, project, started)
        self.session("a1", ALPHA, "2026-05-01T10:05:00Z", agent="x1")
        self.session("a1", ALPHA, "2026-05-01T10:06:00Z", agent="x2")
        self.session("a3", ALPHA, "2026-06-11T10:05:00Z", agent="x3", ended="2026-06-30T09:00:00Z")
        self.con.execute("INSERT INTO sources VALUES ('/x/bad.jsonl', 1, 1.0, 2, 't'), ('/x/ok.jsonl', 1, 1.0, 0, 't')")
        self.con.execute("INSERT INTO tool_calls VALUES ('a1', '', 1, 't', 1, 'u', 'Bash', ?, ?, 1, false, ?, NULL)",
                         [SECRET, SECRET, SECRET])
        self.con.execute("INSERT INTO messages VALUES ('a1', '', 1, 't', 1, 'user', 'prompt', 'human', ?)", [SECRET])

        self.prompt("a1", ALPHA, "2026-05-01T10:01:00+00:00", "alpha fix the build please")
        self.prompt("a1", ALPHA, "2026-05-01T10:02:00+00:00", "Yes")
        self.prompt("a2", ALPHA, "2026-06-10T10:01:00+00:00", "alpha fix the build again\nsecond line")
        self.prompt("a2", ALPHA, "2026-06-10T10:02:00+00:00", "/review the diff")
        self.prompt("a2", ALPHA, "2026-06-10T10:03:00+00:00", "/Users/x/file.txt look at this")
        self.prompt("a4", ALPHA, "2026-01-02T10:00:00+00:00", "yes")
        self.prompt("b1", BETA, "2026-05-05T10:01:00+00:00", "yes")
        self.prompt("b1", BETA, "2026-05-05T10:02:00+00:00", "/review")
        self.prompt("b1", BETA, "2026-05-05T10:03:00+00:00", "/clear")
        self.prompt("b1", BETA, "2026-05-05T10:04:00+00:00", "alpha fix the build now")
        self.prompt("b1", BETA, "2026-05-05T10:05:00+00:00", "beta " + LONG)
        self.prompt("p1", PROBE, "2026-05-07T10:01:00+00:00", "yes")
        self.prompt("p1", PROBE, "2026-05-07T10:02:00+00:00", "alpha fix the build probe")

        for sid, name, value, agent in [
            ("a1", "interrupts", 2, ""), ("a1", "go_aheads", 1, ""), ("a1", "guard_denials", 1, "x1"),
            ("a2", "interrupts", 1, ""), ("a2", "corrections", 1, ""),
            ("a3", "interrupts", 5, ""), ("a3", "guard_denials", 3, ""), ("a3", "error_loops", 1, "x3"),
            ("p1", "interrupts", 9, ""), ("a4", "interrupts", 7, ""),
        ]:
            self.score(sid, name, value, agent)

        self.con.execute("INSERT INTO cluster_runs VALUES (1, 't', 'm', 0.8, 3, 99)")
        self.con.execute("INSERT INTO cluster_runs VALUES (2, 't', 'm', 0.7, 2, 77)")
        self.con.execute("INSERT INTO cluster_members VALUES (1, 1, 'b2', 't', 1.0)")
        for cluster, sid, ts, sim in [
            (1, "a1", "2026-05-01T10:01:00+00:00", 0.90), (1, "a2", "2026-06-10T10:01:00+00:00", 0.95),
            (1, "b1", "2026-05-05T10:04:00+00:00", 0.99), (1, "p1", "2026-05-07T10:02:00+00:00", 1.0),
            (1, "a1", "2026-05-01T10:02:00+00:00", 0.50),
            (2, "b1", "2026-05-05T10:05:00+00:00", 0.80), (2, "a4", "2026-01-02T10:00:00+00:00", 0.99),
        ]:
            self.con.execute("INSERT INTO cluster_members VALUES (2, ?, ?, ?, ?)", [cluster, sid, ts, sim])
        self.con.execute("INSERT INTO clusters VALUES (2, 1, 5, 4, 3, 'a', 'b'), (2, 2, 2, 2, 2, 'a', 'b')")

    def build(self, **options):
        options.setdefault("min_sessions", 1)
        return insights_report.build(self.con, "/db/insights.duckdb", now=NOW, **options)

    def test_header(self):
        text = self.build(exclude=["probe"])
        head = text.split("\n## ")[0]
        self.assertIn("/db/insights.duckdb", head)
        self.assertIn("Sessions in the period: 2026-05-01T10:00:00Z to 2026-06-11T10:00:00Z", head)
        self.assertIn("Typed prompts in the period: 2026-05-01T10:01:00+00:00 to 2026-06-10T10:03:00+00:00", head)
        self.assertIn("sessions 10,", head)
        self.assertIn("typed_prompts 13", head)
        self.assertIn("Files with bad lines: /x/bad.jsonl (2)", head)
        self.assertNotIn("ok.jsonl", head)
        self.assertIn("Excluded projects containing: probe", head)

    def test_prompts_sent_by_bkf_are_counted_in_the_header_only(self):
        before = self.build(exclude=["probe"])
        self.prompt("a2", ALPHA, "2026-06-10T10:09:00+00:00", "sent by bkf, no wrong")
        self.prompt("a2", ALPHA, "2026-06-10T10:09:01+00:00", "sent by bkf, again")
        self.prompt("a2", ALPHA, "2025-01-01T10:09:00+00:00", "sent long ago")
        self.con.execute("UPDATE typed_prompts SET sent_by = 'launch' WHERE text LIKE 'sent %'")
        self.con.execute("UPDATE typed_prompts SET sent_by = 'send' WHERE text = 'sent by bkf, again'")
        after = self.build(exclude=["probe"])
        self.assertIn("Prompts sent by bkf in the period: 2,", after.split("\n## ")[0])
        self.assertIn("Prompts sent by bkf in the period: 0,", before.split("\n## ")[0])
        counted = lambda text: {r["project"]: r["prompts"] for r in rows_of(text, "Projects")}
        self.assertEqual(counted(after), counted(before))
        self.assertEqual(section(after, "Go-aheads and slash commands"),
                         section(before, "Go-aheads and slash commands"))

    def test_projects_counts_and_rates(self):
        text = self.build(exclude=["probe"])
        human = {r["project"]: r for r in rows_of(text, "Projects")}
        agent = {r["project"]: r for r in rows_of(text, "Projects", "Agent signals")}
        self.assertEqual(set(human), {"alpha", "beta"})
        alpha = human["alpha"]
        self.assertEqual([alpha[k] for k in ("sessions", "interactive", "prompts")], ["3", "2", "5"])
        self.assertEqual(alpha["interrupts/10i"], "15.0")
        self.assertEqual(alpha["corrections/10i"], "5.0")
        self.assertEqual(alpha["go_aheads/10i"], "5.0")
        self.assertEqual(alpha["not_understood/10i"], "0.0")
        self.assertEqual(alpha["user_rejections/10i"], "0.0")
        self.assertNotIn("guard_denials/10i", alpha)
        self.assertEqual(agent["alpha"]["subagents"], "3")
        self.assertEqual(agent["alpha"]["guard_denials/10s"], "13.3")
        self.assertEqual(agent["alpha"]["error_loops/10s"], "3.3")
        self.assertEqual(agent["alpha"]["rereads/10s"], "0.0")
        self.assertEqual(agent["alpha"]["compactions/10s"], "0.0")
        self.assertNotIn("interrupts/10s", agent["alpha"])
        self.assertEqual([human["beta"][k] for k in ("sessions", "interactive", "prompts")], ["2", "1", "5"])
        self.assertEqual(human["beta"]["interrupts/10i"], "0.0")
        self.assertEqual((agent["beta"]["subagents"], agent["beta"]["guard_denials/10s"]), ("0", "0.0"))

    def test_rate_is_dash_without_interactive_sessions(self):
        self.con.execute("DELETE FROM typed_prompts WHERE project = ?", [BETA])
        text = self.build(exclude=["probe"])
        rows = {r["project"]: r for r in rows_of(text, "Projects")}
        self.assertEqual(rows["beta"]["interactive"], "0")
        self.assertEqual(rows["beta"]["interrupts/10i"], "-")
        agent = {r["project"]: r for r in rows_of(text, "Projects", "Agent signals")}
        self.assertEqual(agent["beta"]["guard_denials/10s"], "0.0")

    def test_days_bound_sessions_and_prompts(self):
        rows = {r["project"]: r for r in rows_of(self.build(exclude=["probe"], days=30), "Projects")}
        self.assertEqual(set(rows), {"alpha"})
        self.assertEqual([rows["alpha"][k] for k in ("sessions", "interactive", "prompts")], ["2", "1", "3"])
        wide = {r["project"]: r for r in rows_of(self.build(exclude=["probe"], days=365), "Projects")}
        self.assertEqual(wide["alpha"]["sessions"], "4")
        self.assertEqual(wide["alpha"]["prompts"], "6")

    def test_split_gives_two_rows_per_project_in_both_tables(self):
        text = self.build(exclude=["probe"], split=date(2026, 6, 1))
        human = {(r["project"], r["period"]): r for r in rows_of(text, "Projects")}
        agent = {(r["project"], r["period"]): r for r in rows_of(text, "Projects", "Agent signals")}
        keys = {("alpha", "before"), ("alpha", "from"), ("beta", "before")}
        self.assertEqual((set(human), set(agent)), (keys, keys))
        before, after = human[("alpha", "before")], human[("alpha", "from")]
        self.assertEqual([before[k] for k in ("sessions", "interactive", "prompts")], ["1", "1", "2"])
        self.assertEqual([after[k] for k in ("sessions", "interactive", "prompts")], ["2", "1", "3"])
        self.assertEqual(before["interrupts/10i"], "20.0")
        self.assertEqual(after["interrupts/10i"], "10.0")
        self.assertEqual(agent[("alpha", "before")]["subagents"], "2")
        self.assertEqual(agent[("alpha", "from")]["subagents"], "1")
        self.assertEqual(agent[("alpha", "from")]["guard_denials/10s"], "15.0")
        self.assertIn("Split at: 2026-06-01", self.build(split=date(2026, 6, 1)))

    def test_without_split_there_is_no_period_column(self):
        text = self.build(exclude=["probe"])
        for kind in ("Human signals", "Agent signals"):
            self.assertNotIn("period", rows_of(text, "Projects", kind)[0])

    def add_projects(self, *paths, sessions=1):
        for path in paths:
            for n in range(sessions):
                self.session(f"{path}-{n}", path, "2026-06-12T10:00:00Z")

    def test_projects_are_named_by_last_folder_and_by_two_on_collision(self):
        self.add_projects("/a/shared", "/b/shared")
        names = {r["project"] for r in rows_of(self.build(exclude=["probe"]), "Projects")}
        self.assertEqual(names, {"alpha", "beta", "a/shared", "b/shared"})
        self.assertNotIn("/w/", self.build(exclude=["probe"]).split("\n## ", 1)[1])

    def test_unknown_project_is_its_own_row_and_header_counts_sources(self):
        self.add_projects("/x/one")
        self.con.execute("INSERT INTO typed_prompts (ts, project, session_id, text, pasted, source) "
                         "VALUES ('2026-06-12T10:00:00+00:00', '', 'zz', 'lost', false, 'codex')")
        text = self.build(exclude=["probe"], min_sessions=3)
        rows = {r["project"]: r for r in rows_of(text, "Projects")}
        self.assertEqual(rows["(unknown project)"]["prompts"], "1")
        self.assertFalse([n for n in rows if n.startswith("(other") and "unknown" in n])
        head = text.split("\n## ")[0]
        self.assertRegex(head, r"Typed prompts per source in the period: claude-code \d+, codex 1")

    def test_small_projects_fold_into_one_row_with_their_count(self):
        self.add_projects("/x/one", "/x/two", "/x/three")
        text = self.build(exclude=["probe"], min_sessions=3)
        for kind in ("Human signals", "Agent signals"):
            rows = {r["project"]: r for r in rows_of(text, "Projects", kind)}
            self.assertEqual(set(rows), {"alpha", "(other: 4 projects)"})
        other = {r["project"]: r for r in rows_of(text, "Projects")}["(other: 4 projects)"]
        self.assertEqual((other["sessions"], other["prompts"]), ("5", "5"))
        self.assertEqual(rows_of(text, "Projects")[-1]["project"], "(other: 4 projects)")
        self.assertNotIn("beta", section(text, "Projects"))

    def test_other_sections_list_folded_projects_as_other(self):
        text = self.build(exclude=["probe"], min_sessions=3)
        self.assertEqual(set(rows_of(text, "Projects")[i]["project"] for i in (0, 1)),
                         {"alpha", "(other: 1 projects)"})
        repeated = section(text, "Repeated prompts")
        self.assertIn("### alpha", repeated)
        self.assertIn("### (other)", repeated)
        self.assertNotIn("### beta", repeated)
        go = section(text, "Go-aheads and slash commands").split("### Slash commands")[0]
        self.assertIn("(other) 1, alpha 1", go)

    def test_prompt_counts_for_the_project_of_its_session(self):
        self.prompt("a2", "/elsewhere/stray", "2026-06-10T10:04:00+00:00", "one more")
        self.prompt("ghost", "/elsewhere/stray", "2026-06-10T10:05:00+00:00", "unarchived")
        rows = {r["project"]: r for r in rows_of(self.build(exclude=["probe"], min_sessions=0), "Projects")}
        self.assertEqual(rows["alpha"]["prompts"], "6")
        self.assertEqual(rows["stray"]["prompts"], "1")
        self.assertEqual(rows["stray"]["sessions"], "0")

    def test_prompt_of_an_excluded_session_project_is_dropped(self):
        self.prompt("p1", "/w/alpha", "2026-05-07T10:03:00+00:00", "misfiled")
        text = self.build(exclude=["probe"])
        self.assertNotIn("misfiled", text)
        self.assertEqual({r["project"]: r for r in rows_of(text, "Projects")}["alpha"]["prompts"], "5")

    def test_exclusion_drops_projects_everywhere(self):
        everything = self.build()
        self.assertIn("probe-run", everything)
        text = self.build(exclude=["probe"])
        self.assertNotIn("probe", text.split("\n## ", 1)[1].lower())

    def test_repeated_prompts_from_latest_run(self):
        text = self.build(exclude=["probe"])
        repeated = section(text, "Repeated prompts")
        self.assertIn("Clustering run 2: threshold 0.7, at least 2 sessions, 77 prompts", repeated)
        general = repeated.split("\n### ")[0]
        lines = [l for l in general.splitlines() if l.startswith("- ")]
        self.assertEqual(lines[0], "- 3 sessions, 4 prompts, 2 projects, 2026-05-01 to 2026-06-10")
        self.assertEqual(lines[1], "- 1 sessions, 1 prompts, 1 projects, 2026-05-05 to 2026-05-05")
        examples = [l.strip()[2:] for l in general.splitlines() if l.startswith("  - ")]
        self.assertEqual(examples[:3], [
            "alpha fix the build now", "alpha fix the build again second line", "alpha fix the build please"])
        self.assertEqual(len(examples), 4)

    def test_repeated_prompts_per_project(self):
        repeated = section(self.build(exclude=["probe"]), "Repeated prompts")
        by_project = dict(part.split("\n", 1) for part in repeated.split("\n### ")[1:])
        self.assertEqual(set(by_project), {"alpha", "beta"})
        alpha = [l for l in by_project["alpha"].splitlines() if l.startswith("- ")]
        self.assertEqual(alpha, ["- 2 sessions, 3 prompts, 1 projects, 2026-05-01 to 2026-06-10"])
        beta = [l for l in by_project["beta"].splitlines() if l.startswith("- ")]
        self.assertEqual(beta, [
            "- 1 sessions, 1 prompts, 1 projects, 2026-05-05 to 2026-05-05",
            "- 1 sessions, 1 prompts, 1 projects, 2026-05-05 to 2026-05-05",
        ])

    def test_top_limits_clusters_and_per_project_stops_at_five(self):
        repeated = section(self.build(exclude=["probe"], top=1), "Repeated prompts")
        general = repeated.split("\n### ")[0]
        self.assertEqual(len([l for l in general.splitlines() if l.startswith("- ")]), 1)
        for cluster in range(3, 10):
            self.con.execute("INSERT INTO cluster_members VALUES (2, ?, 'b2', ?, 0.5)",
                             [cluster, f"2026-05-06T10:00:0{cluster % 10}+00:00"])
            self.prompt("b2", BETA, f"2026-05-06T10:00:0{cluster % 10}+00:00", f"gamma prompt {cluster}")
        beta = section(self.build(exclude=["probe"]), "Repeated prompts").split("### beta")[1]
        self.assertEqual(len([l for l in beta.splitlines() if l.startswith("- ")]), 5)

    def test_example_is_clipped_to_200_characters_on_one_line(self):
        repeated = section(self.build(exclude=["probe"]), "Repeated prompts")
        second = [l for l in repeated.splitlines() if l.startswith("  - beta")]
        self.assertEqual(len(second), 2)
        text = second[0].strip()[2:]
        self.assertEqual(len(text), 200)
        self.assertTrue(text.endswith("…"))
        self.assertTrue(text.startswith("beta word word"))

    def test_without_a_clustering_run(self):
        self.con.execute("DELETE FROM cluster_runs")
        self.assertIn("No clustering run yet", section(self.build(), "Repeated prompts"))

    def test_go_aheads_and_slash_commands(self):
        text = self.build(exclude=["probe"])
        commands = section(text, "Go-aheads and slash commands")
        go, slash = commands.split("### Slash commands")
        go_rows = [cells(l) for l in go.splitlines() if l.startswith("|")][2:]
        self.assertEqual(go_rows, [["yes", "2", "alpha 1, beta 1"]])
        slash_rows = [cells(l) for l in slash.splitlines() if l.startswith("|")][2:]
        self.assertEqual(slash_rows, [
            ["/review", "2", "alpha 1, beta 1"], ["/clear", "1", "beta 1"]])
        self.assertNotIn("/Users", commands)
        wide = [cells(l) for l in section(self.build(days=365, exclude=["probe"]), "Go-aheads and slash commands")
                .split("### Slash commands")[0].splitlines() if l.startswith("|")][2:]
        self.assertEqual(wide, [["yes", "3", "alpha 2, beta 1"]])

    def test_flagged_sessions_honor_top_days_and_exclusion(self):
        flagged = section(self.build(exclude=["probe"]), "Flagged sessions")
        lines = [l for l in flagged.splitlines() if l.startswith("- ")]
        self.assertEqual(len(lines), 3)
        self.assertIn("a3", lines[0])
        self.assertIn("interrupts=5", lines[0])
        self.assertIn("a1", lines[1])
        self.assertIn("a2", lines[2])
        self.assertNotIn("a4", flagged)
        self.assertNotIn("p1", flagged)
        two = section(self.build(exclude=["probe"], top=2), "Flagged sessions")
        self.assertEqual(len([l for l in two.splitlines() if l.startswith("- ")]), 2)
        self.assertIn("p1", section(self.build(), "Flagged sessions"))

    def test_report_never_carries_tool_inputs_or_results_or_message_text(self):
        self.assertNotIn(SECRET, self.build())

    def test_write_puts_report_in_the_store(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BKF_STATE_DIR": tmp}):
            path = insights_report.write(self.con, "/db", now=NOW, exclude=["probe"])
            self.assertEqual(path, Path(tmp) / "insights" / "reports" / "2026-06-30.md")
            self.assertEqual(path.read_text(), insights_report.build(self.con, "/db", now=NOW, exclude=["probe"]))


def jl(*records):
    return "\n".join(json.dumps(r) for r in records)


class RunTests(unittest.TestCase):
    def test_run_goes_from_transcripts_to_report_with_a_fake_embedder(self):
        recent = datetime.now(timezone.utc) - timedelta(days=5)
        stamp = lambda minutes: (recent + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            root, state, db = tmp / "claude", tmp / "state", tmp / "x.duckdb"
            history = []
            for n in range(3):
                sid = f"s{n}"
                folder = root / "projects" / "-w-alpha"
                folder.mkdir(parents=True, exist_ok=True)
                prompt = f"alpha please fix the build {n}"
                (folder / f"{sid}.jsonl").write_text(jl(
                    {"type": "user", "timestamp": stamp(n), "sessionId": sid, "cwd": "/w/alpha",
                     "message": {"content": prompt}},
                    {"type": "assistant", "requestId": f"r{n}", "timestamp": stamp(n + 1),
                     "message": {"model": "m", "usage": {}, "content": [
                         {"type": "tool_use", "id": f"t{n}", "name": "Bash", "input": {"command": SECRET}}]}},
                    {"type": "user", "timestamp": stamp(n + 2), "sessionId": sid, "message": {"content": [
                        {"type": "tool_result", "tool_use_id": f"t{n}", "content": SECRET}]}},
                    {"type": "user", "timestamp": stamp(n + 3), "sessionId": sid,
                     "message": {"content": "[Request interrupted by user]"}},
                ))
                history.append({"timestamp": int((recent + timedelta(minutes=n)).timestamp() * 1000),
                                "project": "/w/alpha", "sessionId": sid, "display": prompt})
            (root / "history.jsonl").write_text(jl(*history))
            embed = mock.Mock(side_effect=lambda texts: [[1.0, 0.0] for _ in texts])
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"BKF_STATE_DIR": str(state)}), \
                    mock.patch.object(insights_repeats, "embed_texts", embed), \
                    contextlib.redirect_stdout(out):
                status = bkf_insights.main(
                    ["run", "--root", str(root), "--codex-root", str(root / "codex"), "--db", str(db),
                     "--split", recent.date().isoformat(), "--min-sessions", "1"])
            self.assertEqual(status, 0)
            printed = Path(out.getvalue().strip().splitlines()[-1])
            self.assertEqual(printed.parent, state / "insights" / "reports")
            text = printed.read_text()
        self.assertEqual(sum(len(c.args[0]) for c in embed.call_args_list), 3)
        self.assertIn(str(db), text)
        row = rows_of(text, "Projects")[0]
        self.assertEqual(
            (row["project"], row["period"], row["sessions"], row["interactive"], row["prompts"]),
            ("alpha", "from", "3", "3", "3"))
        self.assertEqual(row["interrupts/10i"], "10.0")
        self.assertIn("- 3 sessions, 3 prompts, 1 projects", section(text, "Repeated prompts"))
        self.assertIn("alpha please fix the build", section(text, "Repeated prompts"))
        self.assertIn("interrupts=1", section(text, "Flagged sessions"))
        self.assertNotIn(SECRET, text)


if __name__ == "__main__":
    unittest.main()
