from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import bkf_store
import bkf_visual
import visual_notes
import visual_report


SNAP = (
    "import os; from pathlib import Path; "
    "from PIL import Image; "
    "d = os.environ['BKF_VISUAL_DIR']; s = os.environ['BKF_VISUAL_SIDE']; "
    "Image.new('RGB', (4, 4), (255, 0, 0)).save(os.path.join(d, 'shot.png')); "
    "Path(d, 'side.txt').write_text(s + ' ' + os.getcwd())"
)


def snap() -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(SNAP)}"


NOTES_V1 = {"version": 1, "images": {"shot.png": {"blocks": [{"type": "text", "text": "nota de teste"}]}}}


def paint(folder: Path, name: str, color: tuple[int, int, int] = (255, 255, 255)) -> None:
    target = folder / name
    target.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 30), color).save(target)


class BKFVisualTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.state = self.root / "state"
        self.repo = self.root / "repo"
        self.base = self.root / "base"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

        environment = patch.dict(os.environ, {"BKF_STATE_DIR": str(self.state)})
        environment.start()
        self.addCleanup(environment.stop)

        previous = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, previous)

    def declare(self, visual: object, name: str = "bkf.json") -> None:
        (self.repo / name).write_text(json.dumps({"visual": visual}) + "\n", encoding="utf-8")

    def two_targets(self) -> None:
        self.declare({
            "version": 1,
            "targets": {"pagina": {"capture": snap()}, "banner": {"capture": snap(), "scale": 2}},
        })

    def run_visual(self, *arguments: str) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = bkf_visual.main(list(arguments))
        return status, stdout.getvalue(), stderr.getvalue()

    def capture_both(self) -> None:
        for side in ("antes", "depois"):
            status, _, error = self.run_visual("capture", side, "--dir", str(self.base))
            self.assertEqual((status, error), (0, ""))

    def test_capture_writes_each_target_with_side_and_scale(self) -> None:
        self.two_targets()
        stale = self.base / "antes" / "pagina" / "velho.png"
        paint(stale.parent, "velho.png")

        status, out, error = self.run_visual("capture", "antes", "--dir", str(self.base))

        self.assertEqual((status, error), (0, ""))
        pagina = self.base / "antes" / "pagina"
        banner = self.base / "antes" / "banner"
        self.assertEqual(out.splitlines(), [
            f"pagina: 1 imagem(ns) em {pagina}",
            f"banner: 1 imagem(ns) em {banner}",
            f"next: make the change, then bkf visual capture depois --dir {self.base}",
        ])
        self.assertFalse(stale.exists())
        self.assertTrue((pagina / "shot.png").is_file())
        self.assertEqual((pagina / "side.txt").read_text(encoding="utf-8"), f"antes {self.repo}")
        self.assertEqual((pagina / ".scale").read_text(encoding="utf-8").strip(), "1")
        self.assertEqual((banner / ".scale").read_text(encoding="utf-8").strip(), "2")

    def test_failed_and_empty_captures_do_not_stop_the_others(self) -> None:
        self.declare({
            "version": 1,
            "targets": {
                "quebra": {"capture": "exit 3"},
                "vazio": {"capture": "true"},
                "ok": {"capture": snap()},
            },
        })

        status, out, error = self.run_visual("capture", "antes", "--dir", str(self.base))

        self.assertEqual(status, 1)
        self.assertEqual(out.splitlines(), [f"ok: 1 imagem(ns) em {self.base / 'antes' / 'ok'}"])
        self.assertIn("bkf visual: quebra: the capture exited with status 3", error)
        self.assertIn("bkf visual: vazio: the capture wrote no PNG", error)
        self.assertTrue((self.base / "antes" / "ok" / "shot.png").is_file())

    def test_target_option_selects_targets_and_refuses_unknown_names(self) -> None:
        self.two_targets()

        status, out, error = self.run_visual("capture", "depois", "--target", "banner", "--dir", str(self.base))
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(out.splitlines(), [
            f"banner: 1 imagem(ns) em {self.base / 'depois' / 'banner'}",
            f"next: bkf visual report --dir {self.base} --target banner",
        ])
        self.assertFalse((self.base / "depois" / "pagina").exists())

        for name in ("nada", "../fora"):
            with self.subTest(name=name):
                status, out, error = self.run_visual("capture", "antes", "--target", name, "--dir", str(self.base))
                self.assertEqual((status, out), (2, ""))
                self.assertIn(f"no target named {name!r}", error)

    def test_refuses_bad_declarations_naming_file_and_key(self) -> None:
        target = {"capture": "true"}
        cases = {
            "version 2": ('{"visual": {"version": 2, "targets": {"a": {"capture": "true"}}}}', "visual.version"),
            "version as text": ('{"visual": {"version": "1", "targets": {"a": {"capture": "true"}}}}', "visual.version"),
            "version as true": ('{"visual": {"version": true, "targets": {"a": {"capture": "true"}}}}', "visual.version"),
            "name with capitals": (json.dumps({"visual": {"version": 1, "targets": {"Pagina_X": target}}}), "'Pagina_X'"),
            "name with a path": (json.dumps({"visual": {"version": 1, "targets": {"../fora": target}}}), "'../fora'"),
            "unknown top key": (json.dumps({"visual": {"version": 1, "targets": {"a": target}, "extra": 1}}), "extra"),
            "unknown target key": (
                json.dumps({"visual": {"version": 1, "targets": {"a": {"capture": "true", "tamanho": 1}}}}),
                "tamanho",
            ),
            "scale 4": (
                json.dumps({"visual": {"version": 1, "targets": {"a": {"capture": "true", "scale": 4}}}}),
                "visual.targets.a.scale",
            ),
            "scale as text": (
                json.dumps({"visual": {"version": 1, "targets": {"a": {"capture": "true", "scale": "2"}}}}),
                "visual.targets.a.scale",
            ),
            "no targets": ('{"visual": {"version": 1, "targets": {}}}', "visual.targets"),
            "empty capture": (
                json.dumps({"visual": {"version": 1, "targets": {"a": {"capture": " "}}}}),
                "visual.targets.a.capture",
            ),
            "no visual section": ('{"outra": 1}', "no visual section"),
            "not JSON": ("{", "cannot be read as JSON"),
        }
        for label, (content, expected) in cases.items():
            with self.subTest(case=label):
                (self.repo / "bkf.json").write_text(content, encoding="utf-8")
                status, out, error = self.run_visual("capture", "antes", "--dir", str(self.base))
                self.assertEqual((status, out), (2, ""))
                self.assertIn("bkf.json", error)
                self.assertIn(expected, error)

    def test_missing_declaration_file_is_refused(self) -> None:
        status, out, error = self.run_visual("capture", "antes", "--dir", str(self.base))
        self.assertEqual((status, out), (2, ""))
        self.assertIn("bkf.json", error)
        self.assertIn("no visual section", error)

    def test_off_visual_section_is_refused_with_its_reason(self) -> None:
        self.declare({"off": "no screens"})

        status, out, error = self.run_visual("capture", "antes", "--dir", str(self.base))

        self.assertEqual((status, out), (2, ""))
        self.assertIn("the repository turned visual off: no screens", error)
        self.assertIn("bkf visual report --antes DIR --depois DIR", error)
        self.assertNotIn("no visual section", error)

    def test_malformed_off_visual_section_is_refused_with_the_reason_error(self) -> None:
        for value in ({"off": ""}, {"off": "no screens", "targets": {}}):
            with self.subTest(value=value):
                self.declare(value)

                status, out, error = self.run_visual("capture", "antes", "--dir", str(self.base))

                self.assertEqual((status, out), (2, ""))
                self.assertIn('visual must be {"off": "<reason>"} with a non-empty reason', error)

    def test_plan_run_file_alone_is_treated_as_undeclared(self) -> None:
        self.declare({"version": 1, "targets": {"pagina": {"capture": snap()}}}, name=".plan-run.json")

        status, out, error = self.run_visual("capture", "antes", "--dir", str(self.base))

        self.assertEqual((status, out), (2, ""))
        self.assertIn("bkf.json", error)
        self.assertIn("no visual section", error)

    def test_default_base_is_under_the_state_folder_and_differs_per_worktree(self) -> None:
        self.two_targets()
        git = ["git", "-C", str(self.repo), "-c", "user.name=bkf", "-c", "user.email=bkf@example.invalid"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
        worktree = self.root / "worktree"
        subprocess.run([*git, "worktree", "add", "-q", "--detach", str(worktree)], check=True)
        self.addCleanup(subprocess.run, ["git", "-C", str(self.repo), "worktree", "remove", "--force", str(worktree)], check=False)
        (worktree / "bkf.json").write_text((self.repo / "bkf.json").read_text(encoding="utf-8"), encoding="utf-8")

        bases = []
        for folder in (self.repo, worktree):
            os.chdir(folder)
            status, out, error = self.run_visual("capture", "antes")
            self.assertEqual((status, error), (0, ""))
            base = self.state / "visual" / bkf_store.repo_key(str(folder.resolve()))
            self.assertTrue((base / "antes" / "pagina" / "shot.png").is_file())
            bases.append(base)
        os.chdir(self.repo)

        self.assertNotEqual(bases[0], bases[1])

    def test_folder_mode_outside_a_git_repository_needs_out_or_dir(self) -> None:
        paint(self.root / "lado" / "depois", "tela.png")
        os.chdir(self.root)

        status, out, error = self.run_visual("report", "--depois", str(self.root / "lado" / "depois"))

        self.assertEqual((status, out), (2, ""))
        self.assertIn("--dir", error)
        self.assertIn("--out", error)

    def test_target_report_writes_files_with_scale_and_default_title(self) -> None:
        self.two_targets()
        self.capture_both()

        with patch("visual_report.write_report", wraps=visual_report.write_report) as spy:
            status, out, error = self.run_visual("report", "--dir", str(self.base))

        self.assertEqual((status, error), (0, ""))
        self.assertEqual(spy.call_count, 2)
        first, second = spy.call_args_list
        self.assertEqual(first.args, (self.base / "antes" / "pagina", self.base / "depois" / "pagina", self.base / "report" / "pagina"))
        self.assertEqual(first.kwargs["titulo"], "repo · pagina")
        self.assertEqual(first.kwargs["escala"], 1)
        self.assertEqual(second.kwargs["titulo"], "repo · banner")
        self.assertEqual(second.kwargs["escala"], 2)
        pagina = self.base / "report" / "pagina"
        self.assertTrue((pagina / "relatorio.html").is_file())
        self.assertTrue((pagina / "resumo.md").is_file())
        self.assertIn("repo · pagina", (pagina / "relatorio.html").read_text(encoding="utf-8"))
        lines = out.splitlines()
        self.assertEqual(lines[-1], bkf_visual.HAND_OVER)
        self.assertEqual(lines[1], f"Relatório em {pagina / 'relatorio.html'}")
        self.assertEqual(lines[3], f"Relatório em {self.base / 'report' / 'banner' / 'relatorio.html'}")

    def test_target_report_with_title_and_notes_for_one_target(self) -> None:
        self.two_targets()
        self.capture_both()
        notes = self.root / "notas.json"
        notes.write_text(json.dumps(NOTES_V1), encoding="utf-8")

        with patch("visual_report.write_report", wraps=visual_report.write_report) as spy:
            status, _, error = self.run_visual(
                "report", "--target", "pagina", "--titulo", "Tela inicial", "--notas", str(notes), "--dir", str(self.base),
            )

        self.assertEqual((status, error), (0, ""))
        self.assertEqual(spy.call_args.kwargs["titulo"], "Tela inicial")
        self.assertEqual(spy.call_args.kwargs["notas"], visual_notes.parse(NOTES_V1, "notas"))

    def test_title_and_notes_need_exactly_one_target(self) -> None:
        self.two_targets()
        self.capture_both()
        for arguments in (("--titulo", "T"), ("--notas", "x.json")):
            with self.subTest(arguments=arguments):
                status, out, error = self.run_visual("report", *arguments, "--dir", str(self.base))
                self.assertEqual((status, out), (2, ""))
                self.assertIn("exactly one --target", error)

    def test_report_of_a_target_without_depois_exits_one_and_keeps_the_others(self) -> None:
        self.two_targets()
        status, _, _ = self.run_visual("capture", "depois", "--target", "pagina", "--dir", str(self.base))
        self.assertEqual(status, 0)

        status, out, error = self.run_visual("report", "--dir", str(self.base))

        self.assertEqual(status, 1)
        self.assertNotIn("next:", out)
        self.assertIn("bkf visual: banner: no depois capture", error)
        self.assertTrue((self.base / "report" / "pagina" / "relatorio.html").is_file())
        self.assertFalse((self.base / "report" / "banner").exists())

    def test_folder_mode_with_out_and_without_antes(self) -> None:
        lado = self.root / "lado"
        paint(lado / "depois", "tela.png", (0, 0, 0))
        out = self.root / "saida"

        status, printed, error = self.run_visual("report", "--depois", str(lado / "depois"), "--out", str(out))

        self.assertEqual((status, error), (0, ""))
        self.assertTrue((out / "relatorio.html").is_file())
        self.assertEqual(printed.splitlines()[1], f"Relatório em {out / 'relatorio.html'}")
        self.assertEqual(printed.splitlines()[-1], bkf_visual.HAND_OVER)

        status, printed, error = self.run_visual("report", "--depois", str(lado / "depois"), "--dir", str(self.base))
        self.assertEqual((status, error), (0, ""))
        self.assertTrue((self.base / "report" / "lado-depois" / "relatorio.html").is_file())
        self.assertIn("1 imagem(ns) sem antes para comparar", printed)

    def test_folder_mode_names_the_report_from_both_folders_or_the_title(self) -> None:
        paint(self.root / "lado" / "antes", "tela.png", (255, 255, 255))
        paint(self.root / "lado" / "depois", "tela.png", (0, 0, 0))
        antes = str(self.root / "lado" / "antes")
        depois = str(self.root / "lado" / "depois")

        status, _, error = self.run_visual("report", "--depois", depois, "--antes", antes, "--dir", str(self.base))
        self.assertEqual((status, error), (0, ""))
        self.assertTrue((self.base / "report" / "lado-antes__lado-depois" / "relatorio.html").is_file())

        status, _, error = self.run_visual(
            "report", "--depois", depois, "--antes", antes, "--titulo", "Mapa 2", "--dir", str(self.base),
        )
        self.assertEqual((status, error), (0, ""))
        self.assertTrue((self.base / "report" / "Mapa-2" / "relatorio.html").is_file())

    def test_folder_mode_passes_scale_and_default_title(self) -> None:
        paint(self.root / "lado" / "depois", "tela.png")
        out = self.root / "saida"

        with patch("visual_report.write_report", wraps=visual_report.write_report) as spy:
            status, _, error = self.run_visual(
                "report", "--depois", str(self.root / "lado" / "depois"), "--escala", "2", "--out", str(out),
            )

        self.assertEqual((status, error), (0, ""))
        self.assertEqual(spy.call_args.kwargs["escala"], 2)
        self.assertIsNone(spy.call_args.kwargs["titulo"])

    def test_mode_conflicts_exit_two(self) -> None:
        self.two_targets()
        paint(self.root / "lado" / "depois", "tela.png")
        depois = str(self.root / "lado" / "depois")
        cases = (
            ("folder mode with --target", ("report", "--depois", depois, "--target", "pagina", "--out", str(self.root / "o"))),
            ("target mode with --escala", ("report", "--escala", "2", "--dir", str(self.base))),
            ("target mode with --antes", ("report", "--antes", depois, "--dir", str(self.base))),
            ("target mode with --out", ("report", "--out", str(self.root / "o"), "--dir", str(self.base))),
            ("scale 4", ("report", "--depois", depois, "--escala", "4", "--out", str(self.root / "o"))),
        )
        for label, arguments in cases:
            with self.subTest(case=label):
                status, out, _ = self.run_visual(*arguments)
                self.assertEqual((status, out), (2, ""))
        self.assertFalse((self.root / "o").exists())

    def test_bad_notes_file_exits_two_naming_the_file(self) -> None:
        paint(self.root / "lado" / "depois", "tela.png")
        depois = str(self.root / "lado" / "depois")
        for label, content in (("a list", "[\"a\"]"), ("text values", "{\"a\": 1}"), ("not JSON", "{")):
            notes = self.root / "notas.json"
            notes.write_text(content, encoding="utf-8")
            with self.subTest(case=label):
                status, out, error = self.run_visual(
                    "report", "--depois", depois, "--notas", str(notes), "--out", str(self.root / "o"),
                )
                self.assertEqual((status, out), (2, ""))
                self.assertIn(str(notes), error)
                self.assertFalse((self.root / "o").exists())

    def test_note_for_a_missing_path_exits_two_naming_the_path(self) -> None:
        paint(self.root / "lado" / "depois", "tela.png")
        notes = self.root / "notas.json"
        notes.write_text(json.dumps({"version": 1, "images": {"nao-existe.png": {"title": "x"}}}), encoding="utf-8")
        status, out, error = self.run_visual(
            "report", "--depois", str(self.root / "lado" / "depois"), "--notas", str(notes), "--out", str(self.root / "o"),
        )
        self.assertEqual((status, out), (2, ""))
        self.assertIn("nao-existe.png", error)
        self.assertFalse((self.root / "o").exists())

    def test_folder_mode_accepts_the_same_notes_file(self) -> None:
        paint(self.root / "lado" / "depois", "tela.png")
        folder_notes = {"version": 1, "images": {"tela.png": {"blocks": [{"type": "text", "text": "nota de teste"}]}}}
        notes = self.root / "notas.json"
        notes.write_text(json.dumps(folder_notes), encoding="utf-8")
        with patch("visual_report.write_report", wraps=visual_report.write_report) as spy:
            status, _, error = self.run_visual(
                "report", "--depois", str(self.root / "lado" / "depois"), "--notas", str(notes), "--out", str(self.root / "o"),
            )
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(spy.call_args.kwargs["notas"], visual_notes.parse(folder_notes, "notas"))

    def test_value_error_from_the_report_exits_two(self) -> None:
        paint(self.root / "lado" / "depois", "tela.png")
        with patch("visual_report.write_report", side_effect=ValueError("a pasta de saída não é uma pasta: x")):
            status, out, error = self.run_visual(
                "report", "--depois", str(self.root / "lado" / "depois"), "--out", str(self.root / "o"),
            )
        self.assertEqual((status, out), (2, ""))
        self.assertEqual(error, "bkf visual: a pasta de saída não é uma pasta: x\n")

    def test_help_holds_the_procedure(self) -> None:
        text = bkf_visual.build_parser().format_help()

        for phrase in ("capture antes", "second worktree", "the same --dir", "relatorio.html", "--antes DIR --depois DIR"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, " ".join(text.split()))

    def test_unwritable_capture_folder_names_the_way_out(self) -> None:
        self.two_targets()
        locked = self.root / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)

        status, out, error = self.run_visual("capture", "antes", "--dir", str(locked / "base"))

        self.assertEqual((status, out), (1, ""))
        self.assertIn("cannot write", error)
        self.assertIn("pass --dir inside your worktree", error)


if __name__ == "__main__":
    unittest.main()
