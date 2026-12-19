import argparse
import contextlib
import io
import os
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
    implement = plan.PlanUnitTests.implement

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
        result = self.plan_unit("check", brief, "--dir", str(self.out))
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
        self.assertIn("next: bkf unit check {0}".format(wave_brief), result.stdout.splitlines())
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

    def start(self, name, gate=None):
        brief = self.make_brief(name, gate)
        result = self.plan_unit("worktree", brief, "--dir", str(self.out))
        self.assertEqual(result.returncode, 0, result.stderr)
        return brief, (self.out / name / "worktree").resolve()

    def review(self, brief, verdict="pass"):
        result = self.plan_unit("check", brief, "--dir", str(self.out))
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.plan_unit("verdict", brief, "--dir", str(self.out), verdict)
        self.assertEqual(result.returncode, 0, result.stderr)
        return brief

    def wave_brief_lines(self, number=1):
        wave_brief = (self.briefs / "wave-{0}.md".format(number)).resolve()
        return ["wave brief: {0}".format(wave_brief), "next: bkf unit check {0}".format(wave_brief)]

    def conflict_next(self, name, briefs, number=1):
        unit = (self.out / name).resolve()
        rerun = "bkf unit wave {0} --dir {1} --name wave-{2}".format(
            " ".join(str(Path(brief).resolve()) for brief in briefs), self.out, number)
        return ("next: resolve the markers keeping what both briefs ask, send git diff $(cat {0}/marked) -- "
                "$(cat {0}/conflicts.txt) to a reviewer who is not you, then run {1}").format(unit, rerun)

    def test_two_units_merge_different_lines_into_current_main_checkout(self):
        self.implement("first\n2\n3\n4\n5\n6\n7\n8\nlast\n")
        first, first_tree = self.start("first")
        last, last_tree = self.start("last")
        for tree, old, new in ((first_tree, "first", "unit one"), (last_tree, "last", "unit two")):
            path = tree / "seed.txt"
            path.write_text(path.read_text().replace(old, new))
        self.review(first)
        self.review(last)
        self.implement((self.repo / "seed.txt").read_text().replace("5\n", "main edit\n"))

        result = self.wave(first, last)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "integrated: 1 file(s)", "seed.txt",
            "integrated: 1 file(s)", "seed.txt",
        ] + self.wave_brief_lines())
        self.assertEqual(
            (self.repo / "seed.txt").read_text(), "unit one\n2\n3\n4\nmain edit\n6\n7\n8\nunit two\n"
        )
        for unit in ("first", "last"):
            self.assertFalse((self.out / unit / "marked").exists())
        before_last = (self.out / "last" / "pre-integration").read_text().strip()
        self.assertEqual(self.git("show", before_last + ":seed.txt").splitlines()[0], "unit one")

    def test_two_units_append_functions_with_the_files_blank_line_spacing(self):
        original = "def original():\n    pass\n\n\n"
        first_function = "def first():\n    pass\n"
        second_function = "def second():\n    pass\n"
        (self.repo / "text.py").write_text(original)
        first, first_tree = self.start("first")
        second, second_tree = self.start("second")
        (first_tree / "text.py").write_text(original + first_function)
        (second_tree / "text.py").write_text(original + second_function)
        self.review(first)
        self.review(second)

        result = self.wave(first, second)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "integrated: 1 file(s)", "text.py",
            "integrated: 1 file(s)", "text.py", "joined:", "text.py",
        ] + self.wave_brief_lines())
        self.assertEqual((self.repo / "text.py").read_text(), original + first_function + "\n\n" + second_function)
        self.assertEqual((self.out / "second" / "joined.txt").read_text(), "text.py\n")
        self.assertFalse((self.out / "second" / "conflicts.txt").exists())

    def test_conflict_preserves_index_and_keeps_the_pre_integration_tree_readable(self):
        brief, tree = self.start("change-seed")
        (tree / "seed.txt").write_text("from unit\n")
        (tree / "other.txt").write_text("also from unit\n")
        self.review(brief)
        self.implement("staged seed\n")
        self.git("add", "seed.txt")
        self.implement("from main\n")
        index = self.repo / ".git" / "index"
        index_before = index.read_bytes()
        head_before = self.git("rev-parse", "HEAD")

        result = self.wave(brief)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "conflicts:", "seed.txt", self.conflict_next("change-seed", [brief]),
        ])
        unit = self.out / "change-seed"
        self.assertEqual((unit / "conflicts.txt").read_text(), "seed.txt\n")
        conflicted = (self.repo / "seed.txt").read_text()
        self.assertRegex(conflicted, r"\A<<<<<<< main checkout\nfrom main\n\|{7} .*\nseed\n"
                         r"=======\nfrom unit\n>>>>>>> change-seed\n\Z")
        self.assertEqual((self.repo / "other.txt").read_text(), "also from unit\n")
        self.assertEqual(index.read_bytes(), index_before)
        self.assertEqual(self.git("rev-parse", "HEAD"), head_before)
        self.assertEqual(self.git("show", ":seed.txt"), "staged seed\n")

        marked = (unit / "marked").read_text().strip()
        self.assertNotEqual(marked, (unit / "pre-integration").read_text().strip())
        self.git("cat-file", "-e", marked + "^{tree}")
        self.implement("resolved seed\n")
        conflicts = (unit / "conflicts.txt").read_text().splitlines()
        patch = self.git("diff", marked, "--", *conflicts)
        changed = [line for line in patch.splitlines()
                   if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))]
        self.assertEqual(changed, ["-" + line for line in conflicted.splitlines()] + ["+resolved seed"])

    def test_later_wave_is_refused_while_a_file_it_would_write_has_markers(self):
        briefs = {}
        for name in ("first", "second", "third"):
            briefs[name], tree = self.start(name)
            (tree / "seed.txt").write_text(name + "\n")
        (tree / "also.txt").write_text("new file\n")
        for brief in briefs.values():
            self.review(brief)
        self.assertEqual(self.wave(briefs["first"], briefs["second"]).returncode, 1)
        seed = self.repo / "seed.txt"
        conflicted = seed.read_bytes()
        index = self.repo / ".git" / "index"
        index_before = index.read_bytes()
        head_before = self.git("rev-parse", "HEAD")
        unit_files = set((self.out / "third").iterdir())

        result = self.wave(briefs["third"])

        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("seed.txt", result.stderr)
        self.assertEqual(seed.read_bytes(), conflicted)
        self.assertFalse((self.repo / "also.txt").exists())
        self.assertEqual(index.read_bytes(), index_before)
        self.assertEqual(self.git("rev-parse", "HEAD"), head_before)
        self.assertEqual(set((self.out / "third").iterdir()), unit_files)
        self.assertFalse((self.out / "third" / "pre-integration").exists())
        self.assertEqual((self.briefs / "wave-2.md").read_text().splitlines()[0], "## Result")
        self.assertEqual((self.out / "wave-2" / "units.txt").read_text(), "third\n")

    def test_each_conflict_marker_is_found_only_in_the_checked_files(self):
        checkout = self.repo.resolve()
        (checkout / "nearby.txt").write_text("======= heading\nA line with <<<<<<< inside it\n")
        for marker in ("<<<<<<< main checkout\n", "||||||| base\n", "=======\n", ">>>>>>> earlier unit\n"):
            with self.subTest(marker=marker):
                self.implement(marker)

                with self.assertRaisesRegex(bkf_unit.RunError, "(?m)^seed.txt$"):
                    bkf_unit._check_integration_paths(checkout, ["nearby.txt", "seed.txt"])

                bkf_unit._check_integration_paths(checkout, ["nearby.txt"])
                self.assertEqual((checkout / "seed.txt").read_text(), marker)

    def test_only_files_the_integration_would_write_are_checked_for_markers(self):
        marker = "<<<<<<< main checkout\n"
        (self.repo / "nearby.txt").write_text("======= heading\nA line with <<<<<<< inside it\n")
        self.implement(marker)
        brief, tree = self.start("marker")
        (tree / "seed.txt").write_text("replacement\n")
        self.review(brief)

        blocked = self.wave(brief)
        self.assertEqual(blocked.returncode, 3, blocked.stdout)
        self.assertIn("seed.txt", blocked.stderr)
        self.assertEqual((self.repo / "seed.txt").read_text(), marker)

        (tree / "seed.txt").write_text(marker)
        (tree / "nearby.txt").write_text("new content\n")
        self.review(brief)
        integrated = self.wave(brief)
        self.assertEqual(integrated.returncode, 0, integrated.stderr)
        self.assertEqual((self.repo / "seed.txt").read_text(), marker)
        self.assertEqual((self.repo / "nearby.txt").read_text(), "new content\n")

    def test_joined_insertion_and_real_conflict_in_the_same_file(self):
        unchanged = "line two\nline three\nlast line\n\n"
        self.implement("original\n" + unchanged)
        brief, tree = self.start("mixed")
        self.implement("from main\n" + unchanged + "main insertion\n")
        (tree / "seed.txt").write_text("from unit\n" + unchanged + "unit insertion\n")
        self.review(brief)

        result = self.wave(brief)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "conflicts:", "seed.txt", "joined:", "seed.txt", self.conflict_next("mixed", [brief]),
        ])
        unit = self.out / "mixed"
        self.assertEqual((unit / "conflicts.txt").read_text(), "seed.txt\n")
        marked = (unit / "marked").read_text().strip()
        self.git("cat-file", "-e", marked + "^{tree}")
        self.assertEqual((unit / "joined.txt").read_text(), "seed.txt\n")
        self.assertEqual(
            (self.repo / "seed.txt").read_text(),
            "<<<<<<< main checkout\nfrom main\n||||||| base\noriginal\n=======\nfrom unit\n>>>>>>> mixed\n"
            + unchanged + "main insertion\n\nunit insertion\n",
        )

    def test_wave_adds_and_deletes_files(self):
        brief, tree = self.start("unit")
        contents = b"\x00\xff\x03"
        (tree / "new file.bin").write_bytes(contents)
        (tree / "seed.txt").unlink()
        self.review(brief)

        result = self.wave(brief)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "integrated: 2 file(s)", "new file.bin", "seed.txt",
        ] + self.wave_brief_lines())
        self.assertEqual((self.repo / "new file.bin").read_bytes(), contents)
        self.assertFalse((self.repo / "seed.txt").exists())
        self.assertEqual(self.git("show", ":seed.txt"), "seed\n")

    def test_wave_twice_on_the_same_briefs_is_refused(self):
        brief, tree = self.start("unit")
        (tree / "seed.txt").write_text("first edit\n")
        self.review(brief)
        first = self.wave(brief)
        self.assertEqual(first.returncode, 0, first.stderr)
        before = (self.out / "unit" / "pre-integration").read_bytes()

        again = self.wave(brief)

        self.assertEqual(again.returncode, 3, again.stdout)
        self.assertEqual(again.stdout, "")
        self.assertIn("wave refused, nothing written:\n  unit: already integrated", again.stderr)
        self.assertEqual((self.repo / "seed.txt").read_text(), "first edit\n")
        self.assertEqual((self.out / "unit" / "pre-integration").read_bytes(), before)
        self.assertFalse((self.briefs / "wave-2.md").exists())
        self.assertFalse((self.out / "wave-2").exists())

    def test_wave_refuses_a_unit_without_a_worktree(self):
        brief = self.make_brief("unit")
        not_begun = self.wave(brief)
        self.assertEqual(not_begun.returncode, 3)
        self.assertIn("  unit: no unit folder", not_begun.stderr)
        self.assertFalse((self.briefs / "wave-1.md").exists())
        self.assertFalse((self.out / "wave-1").exists())

        begun = self.plan_unit("begin", brief, "--dir", str(self.out))
        self.assertEqual(begun.returncode, 0, begun.stderr)
        in_place = self.wave(brief)
        self.assertEqual(in_place.returncode, 3)
        self.assertIn("  unit: no worktree", in_place.stderr)
        self.assertFalse((self.briefs / "wave-1.md").exists())
        self.assertFalse((self.out / "wave-1").exists())

    def test_apply_write_failure_rolls_back_main_and_allows_retry(self):
        directory = self.repo / "folder"
        directory.mkdir()
        (directory / "nested.txt").write_text("original nested\n")
        brief, tree = self.start("unit")
        (tree / "seed.txt").write_text("unit seed\n")
        (tree / "folder" / "nested.txt").write_text("unit nested\n")
        self.review(brief)
        directory.chmod(0o555)
        try:
            if os.access(directory, os.W_OK):
                self.skipTest("test user can write to a read-only directory")
            failed = self.wave(brief)
        finally:
            directory.chmod(0o755)
        self.assertEqual(failed.returncode, 3, failed.stdout)
        self.assertIn("git apply failed", failed.stderr)
        self.assertEqual((self.repo / "seed.txt").read_text(), "seed\n")
        self.assertEqual((directory / "nested.txt").read_text(), "original nested\n")
        self.assertFalse((self.out / "unit" / "pre-integration").exists())
        retried = self.wave(brief)
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertIn("wave brief: {0}".format((self.briefs / "wave-1.md").resolve()),
                      retried.stdout.splitlines())
        self.assertEqual((directory / "nested.txt").read_text(), "unit nested\n")


if __name__ == "__main__":
    unittest.main()
