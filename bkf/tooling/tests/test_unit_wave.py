import argparse
import contextlib
import io
import unittest
from pathlib import Path

import bkf_unit
import test_unit_plan as plan


class WaveTests(unittest.TestCase):
    def setUp(self):
        plan.PlanUnitTests.setUp(self)
        self.briefs = self.out.parent / "briefs"
        self.briefs.mkdir()

    plan_unit = plan.PlanUnitTests.plan_unit
    git = plan.PlanUnitTests.git

    def make_brief(self, name, gate=None):
        text = "## Result\nChange {0}.\n".format(name)
        if gate:
            text += "\n```gate\n{0}\n```\n".format(gate)
        path = self.briefs / (name + ".md")
        path.write_text(text, encoding="utf-8")
        return str(path)

    def unit(self, name, path, text, verdict="pass", gate=None):
        brief = self.make_brief(name, gate)
        result = self.plan_unit("worktree", brief, "--dir", str(self.out))
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.out / name / "worktree" / path).write_text(text, encoding="utf-8")
        result = self.plan_unit("check", brief, "--dir", str(self.out), "--gate-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.plan_unit("verdict", brief, "--dir", str(self.out), verdict)
        self.assertEqual(result.returncode, 0, result.stderr)
        return brief

    def wave(self, *briefs, extra=()):
        return self.plan_unit("wave", *briefs, "--dir", str(self.out), *extra)

    def test_refuses_every_unit_that_is_not_ready_and_writes_nothing(self):
        ready = self.unit("ready", "a.txt", "a\n")
        back = self.unit("back", "b.txt", "b\n", verdict="back")
        missing = self.make_brief("missing")

        result = self.wave(ready, back, missing)

        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("  back: verdict is back, not pass", result.stderr)
        self.assertIn("  missing: no unit folder", result.stderr)
        self.assertNotIn("  ready:", result.stderr)
        self.assertEqual(sorted(path.name for path in self.briefs.iterdir()), ["back.md", "missing.md", "ready.md"])
        self.assertFalse((self.out / "wave-1").exists())
        self.assertFalse((self.repo / "a.txt").exists())
        self.assertTrue((self.out / "ready" / "worktree").is_dir())

    def test_refuses_unit_flag(self):
        ready = self.unit("ready", "a.txt", "a\n")

        result = self.wave(ready, extra=("--unit", "other"))

        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("--unit does not apply to wave", result.stderr)
        self.assertFalse((self.out / "wave-1").exists())

    def test_clean_two_unit_wave_integrates_both_and_removes_their_worktrees(self):
        first = self.unit("u1", "a.txt", "a\n", gate="test -f a.txt\ntest -f seed.txt")
        second = self.unit("u2", "b.txt", "b\n", gate="test -f seed.txt\ntest -f b.txt")

        result = self.wave(first, second)

        self.assertEqual(result.returncode, 0, result.stderr)
        wave_brief = (self.briefs / "wave-1.md").resolve()
        self.assertIn("integrated: 1 file(s)", result.stdout.splitlines())
        self.assertIn("wave brief: {0}".format(wave_brief), result.stdout.splitlines())
        self.assertIn("next: bkf unit check {0} --gate-only".format(wave_brief), result.stdout.splitlines())
        text = wave_brief.read_text(encoding="utf-8")
        self.assertIn("## Result\n- u1\n- u2\n", text)
        self.assertIn("## Gate\n```gate\ntest -f a.txt\ntest -f seed.txt\ntest -f b.txt\n```\n", text)
        self.assertEqual(text.count("test -f seed.txt"), 1)
        self.assertEqual((self.repo / "a.txt").read_text(), "a\n")
        self.assertEqual((self.repo / "b.txt").read_text(), "b\n")
        for name in ("u1", "u2"):
            self.assertFalse((self.out / name / "worktree").exists())
            self.assertFalse((self.out / name / "worktree-checkout").exists())
            self.assertTrue((self.out / name / "brief.md").is_file())
        self.assertEqual((self.out / "wave-1" / "units.txt").read_text(), "u1\nu2\n")
        self.assertTrue((self.out / "wave-1" / "brief.md").is_file())

    def test_stops_at_the_first_conflicting_unit_and_keeps_the_rest_for_later(self):
        first = self.unit("u1", "seed.txt", "from one\n")
        second = self.unit("u2", "seed.txt", "from two\n")
        third = self.unit("u3", "c.txt", "c\n")

        result = self.wave(first, second, third)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("conflicts:", result.stdout.splitlines())
        self.assertIn("seed.txt", result.stdout.splitlines())
        self.assertFalse((self.repo / "c.txt").exists())
        self.assertTrue((self.out / "u1" / "worktree").is_dir())
        self.assertTrue((self.out / "u2" / "worktree").is_dir())
        self.assertTrue((self.out / "u3" / "worktree").is_dir())

    def test_numbers_the_wave_after_the_highest_wave_brief_and_defaults_the_folders(self):
        (self.briefs / "wave-1.md").write_text("old\n", encoding="utf-8")
        (self.briefs / "wave-3.md").write_text("old\n", encoding="utf-8")
        (self.briefs / "wave-x.md").write_text("old\n", encoding="utf-8")
        ready = self.unit("ready", "a.txt", "a\n")

        result = self.plan_unit("wave", ready)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.briefs / "wave-4.md").is_file())
        self.assertEqual((self.out / "wave-4" / "units.txt").read_text(), "ready\n")
        self.assertEqual((self.briefs / "wave-1.md").read_text(), "old\n")

    def test_refuses_an_existing_wave_brief_name(self):
        (self.briefs / "wave-1.md").write_text("old\n", encoding="utf-8")
        ready = self.unit("ready", "a.txt", "a\n")

        result = self.wave(ready, extra=("--name", "wave-1"))

        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("wave brief already exists", result.stderr)
        self.assertEqual((self.briefs / "wave-1.md").read_text(), "old\n")
        self.assertFalse((self.repo / "a.txt").exists())

    def test_fresh_wave_refuses_a_unit_already_integrated_before_writing_anything(self):
        ready = self.unit("ready", "a.txt", "a\n")
        (self.out / "ready" / "pre-integration").write_text("old\n", encoding="utf-8")

        result = self.wave(ready)

        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("  ready: already integrated", result.stderr)
        self.assertFalse((self.briefs / "wave-1.md").exists())
        self.assertFalse((self.out / "wave-1").exists())
        self.assertFalse((self.repo / "a.txt").exists())

    def stop_at_conflict(self):
        first = self.unit("u1", "seed.txt", "from one\n")
        second = self.unit("u2", "seed.txt", "from two\n")
        third = self.unit("u3", "c.txt", "c\n")
        result = self.wave(first, second, third)
        self.assertEqual(result.returncode, 1, result.stderr)
        return first, second, third, result

    def test_conflict_stop_prints_the_rerun_command(self):
        first, second, third, result = self.stop_at_conflict()

        unit = (self.out / "u2").resolve()
        rerun = "bkf unit wave {0} {1} {2} --dir {3} --name wave-1".format(
            (self.briefs / "u1.md").resolve(), (self.briefs / "u2.md").resolve(),
            (self.briefs / "u3.md").resolve(), self.out,
        )
        self.assertEqual(result.stdout.splitlines()[-1], (
            "next: resolve the markers keeping what both briefs ask, send git diff $(cat {0}/marked) -- "
            "$(cat {0}/conflicts.txt) to a reviewer who is not you, then run {1}"
        ).format(unit, rerun))

    def test_conflict_stop_without_conflicts_list_drops_the_path_filter(self):
        unit = self.out / "u1"
        unit.mkdir(parents=True)
        args = argparse.Namespace(brief=[self.make_brief("u1")], dir=str(self.out), dir_given=False)
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            code = bkf_unit._wave_conflict(args, "wave-1", unit)

        self.assertEqual(code, bkf_unit.BACK)
        line = output.getvalue().splitlines()[-1]
        self.assertIn("send git diff $(cat {0}/marked) (git named no conflicted file) to".format(unit), line)
        self.assertNotIn("conflicts.txt", line)

    def test_rerun_after_resolving_integrates_the_rest_without_rewriting_the_brief(self):
        first, second, third, result = self.stop_at_conflict()
        wave_unit = self.out / "wave-1"
        base = (wave_unit / "base").read_bytes()
        brief = (self.briefs / "wave-1.md").read_bytes()
        (self.repo / "seed.txt").write_text("resolved\n", encoding="utf-8")

        result = self.wave(first, second, third, extra=("--name", "wave-1"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("wave brief: {0}".format((self.briefs / "wave-1.md").resolve()), result.stdout.splitlines())
        self.assertEqual((self.repo / "seed.txt").read_text(), "resolved\n")
        self.assertEqual((self.repo / "c.txt").read_text(), "c\n")
        self.assertEqual((wave_unit / "base").read_bytes(), base)
        self.assertEqual((self.briefs / "wave-1.md").read_bytes(), brief)
        for name in ("u1", "u2", "u3"):
            self.assertFalse((self.out / name / "worktree").exists())
            self.assertFalse((self.out / name / "worktree-checkout").exists())

    def test_rerun_without_name_reuses_the_unfinished_wave(self):
        first, second, third, result = self.stop_at_conflict()
        (self.repo / "seed.txt").write_text("resolved\n", encoding="utf-8")

        result = self.plan_unit("wave", first, second, third, "--dir", str(self.out))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.repo / "c.txt").read_text(), "c\n")
        self.assertFalse((self.briefs / "wave-2.md").exists())
        self.assertFalse((self.out / "wave-2").exists())

    def test_rerun_with_markers_still_present_is_refused_and_keeps_the_worktrees(self):
        first, second, third, result = self.stop_at_conflict()
        seed = (self.repo / "seed.txt").read_bytes()

        result = self.wave(first, second, third, extra=("--name", "wave-1"))

        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("seed.txt", result.stderr)
        self.assertEqual((self.repo / "seed.txt").read_bytes(), seed)
        self.assertFalse((self.repo / "c.txt").exists())
        for name in ("u2", "u3"):
            self.assertTrue((self.out / name / "worktree").is_dir())

    def test_mismatched_name_is_refused(self):
        first = self.unit("u1", "a.txt", "a\n")
        second = self.unit("u2", "b.txt", "b\n")
        third = self.unit("u3", "c.txt", "c\n")
        (self.briefs / "wave-1.md").write_text("old\n", encoding="utf-8")
        (self.out / "wave-1").mkdir()
        (self.out / "wave-1" / "units.txt").write_text("u1\nu2\n", encoding="utf-8")

        result = self.wave(first, second, third, extra=("--name", "wave-1"))

        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("wave brief already exists", result.stderr)
        self.assertEqual((self.out / "wave-1" / "units.txt").read_text(), "u1\nu2\n")
        self.assertEqual((self.briefs / "wave-1.md").read_text(), "old\n")
        self.assertFalse((self.out / "u3" / "pre-integration").exists())
        self.assertFalse((self.repo / "a.txt").exists())
        self.assertFalse((self.repo / "c.txt").exists())


if __name__ == "__main__":
    unittest.main()
