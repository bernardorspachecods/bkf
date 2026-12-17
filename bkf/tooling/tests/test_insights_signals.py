import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

import insights_signals
import insights_store


class SignalsTests(unittest.TestCase):
    def setUp(self):
        self.con = insights_store.connect(":memory:")
        self.addCleanup(self.con.close)
        self.seq = 0

    def session(self, sid="s1", agent="", project="/work/proj", started="2026-01-01T00:00:00Z",
                title="t", compactions=0):
        row = {c: None for c in insights_store.columns("sessions")}
        row.update(session_id=sid, agent_id=agent, project=project, started_at=started, title=title,
                   compactions=compactions)
        marks = ", ".join("?" for _ in row)
        self.con.execute(f"INSERT INTO sessions VALUES ({marks})", list(row.values()))

    def msg(self, text, sid="s1", agent="", kind="prompt", origin="human"):
        self.seq += 1
        self.con.execute(
            "INSERT INTO messages VALUES (?, ?, ?, 't', 1, 'user', ?, ?, ?)",
            [sid, agent, self.seq, kind, origin, text],
        )
        return self.seq

    def call(self, tool="Bash", arg="a", sid="s1", agent="", error=False, denial=None, input_json=None):
        self.seq += 1
        self.con.execute(
            "INSERT INTO tool_calls VALUES (?, ?, ?, 't', ?, ?, ?, ?, ?, 0, ?, '', ?)",
            [sid, agent, self.seq, self.seq, f"u{self.seq}", tool, arg, input_json or arg, error, denial],
        )
        return self.seq

    def scores(self):
        rows = self.con.execute(
            "SELECT session_id, agent_id, name, value, evidence FROM scores ORDER BY 1, 2, 3"
        ).fetchall()
        return {(s, a, n): (v, e) for s, a, n, v, e in rows}

    def value(self, name, sid="s1", agent=""):
        return self.scores().get((sid, agent, name), (0, ""))[0]

    def test_message_signals(self):
        self.session()
        self.msg("first prompt, no, wrong")
        interrupt = self.msg("[Request interrupted by user]", kind="interrupt", origin=None)
        wrong = self.msg("Não, errado")
        self.msg("nao entendi nada")
        self.msg("sim pff")
        self.msg("nope", origin="task")
        insights_signals.compute(self.con)
        self.assertEqual(self.scores()[("s1", "", "interrupts")], (1, str(interrupt)))
        self.assertEqual(self.value("corrections"), 2)
        self.assertEqual(self.scores()[("s1", "", "corrections")][1].split(",")[0], str(wrong))
        self.assertEqual(self.value("not_understood"), 1)
        self.assertEqual(self.value("go_aheads"), 1)

    def test_sent_prompts_are_not_human_signals(self):
        self.session()
        self.msg("first prompt")
        sent = ["no, wrong, do it again", "explica isso", "sim pff"]
        for text in sent:
            self.msg(text)
        self.msg("  no, wrong, do it again \n")
        self.msg("sim")
        self.con.executemany(
            "INSERT INTO sent_prompts VALUES (?, 'send', 't')",
            [(insights_store.text_hash(t),) for t in sent],
        )
        insights_signals.compute(self.con)
        self.assertEqual(self.value("corrections"), 0)
        self.assertEqual(self.value("not_understood"), 0)
        self.assertEqual(self.value("go_aheads"), 1)

    def test_correction_matching(self):
        yes = ["No, do it", "nope", "that's not it", "isto está errado", "eu nao disse", "já te disse",
               "ja te disse", "para de fazer isso", "porque é que fizeste", "why did you do that",
               "tell me again", "eu disse que não", "Don’t touch it", "outra vez?"]
        no = ["notable work", "looks good", "go ahead", "paragraph", "nothing"]
        for text in yes:
            self.assertTrue(insights_signals.is_correction(text), text)
        for text in no:
            self.assertFalse(insights_signals.is_correction(text), text)
        for text in ["não percebi", "nao percebi", "Explica isso", "what do you mean?", "i dont understand"]:
            self.assertTrue(insights_signals.is_not_understood(text), text)
        self.assertFalse(insights_signals.is_not_understood("perfeito"))

    def test_go_ahead_matcher(self):
        for text in ["sim", "sim pff", "sim go", "yes please", "concordo sim", "feito", "Avança!", "avanca"]:
            self.assertTrue(insights_signals.is_go_ahead(text), text)
        for text in ["", "sim mas não", "yes, but fix x", "..."]:
            self.assertFalse(insights_signals.is_go_ahead(text), text)

    def test_first_prompt_and_agents_are_not_corrections(self):
        self.session()
        self.msg("no, start differently")
        self.msg("hmm", origin="task", kind="prompt")
        self.msg("no, wrong", agent="a1")
        insights_signals.compute(self.con)
        self.assertEqual(self.value("corrections"), 0)
        self.assertEqual(self.value("corrections", agent="a1"), 0)

    def test_denials(self):
        self.session()
        a = self.call(denial="user-rejected")
        self.call(denial="hook")
        self.call(denial="permission")
        self.call()
        insights_signals.compute(self.con)
        self.assertEqual(self.scores()[("s1", "", "user_rejections")], (1, str(a)))
        self.assertEqual(self.value("guard_denials"), 2)

    def test_error_loops(self):
        self.session()
        for _ in range(3):
            self.call(arg="x", error=True)
        self.call(arg="x")
        for _ in range(2):
            self.call(arg="x", error=True)
        for arg in "wxyz":
            self.call(arg=arg, error=True)
        for _ in range(4):
            self.call(arg="z", error=True)
        for _ in range(3):
            self.call(tool="Read", arg="z", error=True)
        insights_signals.compute(self.con)
        self.assertEqual(self.value("error_loops"), 3)

    def test_rereads(self):
        self.session()
        read = lambda p, o="": self.call("Read", p, input_json=json.dumps({"file_path": p, "offset": o}))
        read("/a")
        read("/a")
        read("/a", 5)
        read("/a")
        self.call("Edit", "/a")
        read("/a")
        read("/b")
        self.call("Write", "/c")
        read("/b")
        insights_signals.compute(self.con)
        self.assertEqual(self.value("rereads"), 3)

    def test_compactions_and_zero_rows(self):
        self.session(compactions=2)
        self.session(sid="s2")
        insights_signals.compute(self.con)
        self.assertEqual(self.scores(), {("s1", "", "compactions"): (2, "")})

    def test_evidence_limited_and_per_agent(self):
        self.session()
        self.session(agent="a1")
        for _ in range(7):
            self.msg("x", kind="interrupt", origin=None)
        self.call("Read", "/a", agent="a1")
        self.call("Read", "/a", agent="a1")
        insights_signals.compute(self.con)
        self.assertEqual(self.scores()[("s1", "", "interrupts")][0], 7)
        self.assertEqual(len(self.scores()[("s1", "", "interrupts")][1].split(",")), 5)
        self.assertEqual(self.value("rereads", agent="a1"), 1)

    def test_second_run_replaces(self):
        self.session()
        self.msg("first")
        self.msg("stop")
        insights_signals.compute(self.con)
        self.con.execute(
            "INSERT INTO scores VALUES ('s1', '', 'quality', 3, 'judge', 1, '', 't')"
        )
        before = self.scores()
        insights_signals.compute(self.con)
        after = self.scores()
        self.assertEqual(before, after)
        self.assertEqual(self.con.execute("SELECT count(*) FROM scores").fetchone()[0], 2)
        self.msg("wrong")
        insights_signals.compute(self.con)
        self.assertEqual(self.value("corrections"), 2)

    def test_flagged(self):
        now = datetime.now(timezone.utc)
        recent = (now - timedelta(days=1)).isoformat()
        old = (now - timedelta(days=30)).isoformat()
        self.session("a", project="/w/alpha", started=recent, title="x" * 80)
        self.session("a", agent="ag", project="/w/alpha", started=recent)
        self.session("b", project="/w/beta", started=recent)
        self.session("c", project="/w/alpha", started=old)
        self.session("d", project="/w/alpha", started=recent)
        self.msg("first", sid="a")
        self.msg("stop", sid="a")
        self.call(denial="user-rejected", sid="a", agent="ag")
        self.call("Bash", denial="hook", sid="d")
        self.msg("[Request interrupted]", sid="b", kind="interrupt", origin=None)
        self.msg("[Request interrupted]", sid="b", kind="interrupt", origin=None)
        self.msg("[Request interrupted]", sid="b", kind="interrupt", origin=None)
        self.msg("[Request interrupted]", sid="c", kind="interrupt", origin=None)
        self.msg("sim", sid="d")
        insights_signals.compute(self.con)
        rows = insights_signals.flagged(self.con)
        self.assertEqual([r["session_id"] for r in rows], ["b", "a", "c"])
        self.assertEqual(rows[0]["signals"], {"interrupts": 3})
        self.assertEqual(rows[1]["signals"], {"corrections": 1, "user_rejections": 1})
        self.assertEqual(rows[1]["project"], "alpha")
        self.assertEqual(len(rows[1]["title"]), 60)
        self.assertEqual(rows[1]["date"], recent[:10])
        self.assertEqual([r["session_id"] for r in insights_signals.flagged(self.con, days=7)], ["b", "a"])
        self.assertEqual([r["session_id"] for r in insights_signals.flagged(self.con, project="alpha")], ["a", "c"])
        self.assertEqual([r["session_id"] for r in insights_signals.flagged(self.con, top=1)], ["b"])
        line = insights_signals.format_flagged(rows[1])
        self.assertIn("corrections=1 user_rejections=1", line)


class SignalsOnDiskTests(unittest.TestCase):
    def test_rerun_on_saved_file(self):
        path = Path(tempfile.mkdtemp()) / "insights.duckdb"
        con = insights_store.connect(str(path))
        con.execute("INSERT INTO sessions (session_id, agent_id, compactions) VALUES ('s1', '', 2), ('s2', '', 1)")
        insights_signals.compute(con)
        con.execute("INSERT INTO scores VALUES ('s1', '', 'quality', 4, 'human', 1, '', 't')")
        first = con.execute("SELECT * FROM scores WHERE source = 'signal' ORDER BY 1, 3").fetchall()
        con.close()

        con = insights_store.connect(str(path))
        self.addCleanup(con.close)
        insights_signals.compute(con)
        again = con.execute("SELECT session_id, name, value FROM scores WHERE source = 'signal' ORDER BY 1, 2").fetchall()
        self.assertEqual(again, [("s1", "compactions", 2), ("s2", "compactions", 1)])
        self.assertEqual(len(first), 2)
        con.execute("UPDATE sessions SET compactions = 0 WHERE session_id = 's2'")
        insights_signals.compute(con)
        names = con.execute("SELECT session_id, name, source FROM scores ORDER BY 1, 2, 3").fetchall()
        self.assertEqual(names, [("s1", "compactions", "signal"), ("s1", "quality", "human")])


if __name__ == "__main__":
    unittest.main()
