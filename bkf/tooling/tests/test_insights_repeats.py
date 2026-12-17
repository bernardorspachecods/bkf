import contextlib
import io
import unittest

import insights_repeats
import insights_store

AXES = {"alpha": (1, 0, 0), "beta": (0, 1, 0), "gamma": (0, 0, 1)}


class Embedder:

    def __init__(self):
        self.calls = []

    def __call__(self, texts):
        self.calls.append(list(texts))
        return [list(AXES[t.split()[0]]) for t in texts]


def prompt(word, n=0):
    return f"{word} please do this thing {n}"


def make_db(rows):
    con = insights_store.connect(":memory:")
    for i, (session, word, project) in enumerate(rows):
        con.execute(
            "INSERT INTO typed_prompts (ts, project, session_id, text, pasted) VALUES (?, ?, ?, ?, ?)",
            [f"2026-01-01T00:00:{i:02d}Z", project, session, prompt(word), False],
        )
    return con


def run(con, embed, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        run_id = insights_repeats.cluster(con, embed=embed, **kwargs)
    return run_id, out.getvalue()


def shape(con, run_id):
    return con.execute(
        "SELECT cluster_id, session_id, ts, round(similarity, 6) FROM cluster_members "
        "WHERE run_id = ? ORDER BY 1, 2, 3", [run_id]
    ).fetchall()


ROWS = [
    ("s1", "alpha", "p"), ("s2", "alpha", "q"), ("s3", "alpha", "p"), ("s3", "alpha", "p"),
    ("s1", "beta", "p"), ("s1", "beta", "p"), ("s2", "beta", "p"),
    ("s1", "gamma", "p"),
]


class RepeatsTest(unittest.TestCase):
    def test_same_input_gives_same_clusters(self):
        a, b = make_db(ROWS), make_db(ROWS)
        ra, _ = run(a, Embedder())
        rb, _ = run(b, Embedder())
        self.assertEqual(shape(a, ra), shape(b, rb))
        self.assertEqual(len(shape(a, ra)), 4)

    def test_cluster_from_too_few_sessions_is_dropped(self):
        con = make_db(ROWS)
        run_id, _ = run(con, Embedder(), min_sessions=3)
        rows = con.execute("SELECT prompts, sessions, projects FROM clusters WHERE run_id = ?",
                           [run_id]).fetchall()
        self.assertEqual(rows, [(4, 3, 2)])
        run_id, _ = run(con, Embedder(), min_sessions=2)
        self.assertEqual(con.execute("SELECT count(*) FROM clusters WHERE run_id = ?",
                                     [run_id]).fetchone()[0], 2)

    def test_threshold_decides_merging(self):
        con = make_db(ROWS)
        run_id, _ = run(con, lambda texts: [[1, 0.5 * (i % 2), 0] for i, _ in enumerate(texts)],
                        threshold=0.8, min_sessions=1)
        self.assertEqual(con.execute("SELECT count(*) FROM clusters WHERE run_id = ?",
                                     [run_id]).fetchone()[0], 1)

    def test_cached_vectors_are_not_embedded_again(self):
        con = make_db(ROWS)
        first = Embedder()
        _, out = run(con, first)
        self.assertEqual(sorted(sum(first.calls, [])), sorted({prompt(w) for w in AXES}))
        self.assertIn("3 new, 0 cached", out)
        second = Embedder()
        _, out = run(con, second)
        self.assertEqual(second.calls, [])
        self.assertIn("0 new, 3 cached", out)

    def test_two_runs_are_both_kept(self):
        con = make_db(ROWS)
        first, _ = run(con, Embedder())
        second, _ = run(con, Embedder())
        self.assertEqual((first, second), (1, 2))
        self.assertEqual(con.execute("SELECT count(*) FROM cluster_runs").fetchone()[0], 2)
        self.assertEqual(shape(con, first), shape(con, second))

    def test_prompts_sent_by_bkf_are_left_out(self):
        con = make_db([("s0", "alpha", "p"), ("s1", "beta", "p"), ("s2", "gamma", "p")])
        con.execute("UPDATE typed_prompts SET sent_by = 'send' WHERE text = ?", [prompt("beta")])
        embed = Embedder()
        run_id, _ = run(con, embed, min_sessions=1)
        self.assertEqual(sorted(embed.calls[0]), [prompt("alpha"), prompt("gamma")])
        self.assertEqual(con.execute("SELECT prompts FROM cluster_runs").fetchone()[0], 2)

    def test_short_and_slash_prompts_are_skipped(self):
        con = make_db([])
        for i, text in enumerate(["short", "/clear this long enough text", "  x  ", prompt("alpha")]):
            con.execute("INSERT INTO typed_prompts (ts, project, session_id, text, pasted) VALUES (?, 'p', ?, ?, false)",
                        [f"2026-01-01T00:00:0{i}Z", f"s{i}", text])
        embed = Embedder()
        run_id, _ = run(con, embed, min_sessions=1)
        self.assertEqual(embed.calls, [[prompt("alpha")]])
        self.assertEqual(con.execute("SELECT prompts FROM cluster_runs").fetchone()[0], 1)

    def test_placeholders_are_removed_before_filter_and_embedding(self):
        con = make_db([])
        texts = ["[Pasted text #4 +13 lines] [Image #2]", prompt("alpha"),
                 prompt("alpha") + " [Pasted text #1]", "[Image #3] " + prompt("alpha")]
        for i, text in enumerate(texts):
            con.execute("INSERT INTO typed_prompts (ts, project, session_id, text, pasted) VALUES (?, 'p', ?, ?, false)",
                        [f"2026-01-01T00:00:0{i}Z", f"s{i}", text])
        embed = Embedder()
        run_id, _ = run(con, embed, min_sessions=1)
        self.assertEqual(embed.calls, [[prompt("alpha")]])
        members = con.execute("SELECT session_id, ts FROM cluster_members WHERE run_id = ? "
                              "ORDER BY ts", [run_id]).fetchall()
        self.assertEqual(members, [(f"s{i}", f"2026-01-01T00:00:0{i}Z") for i in (1, 2, 3)])


if __name__ == "__main__":
    unittest.main()
