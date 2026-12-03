from __future__ import annotations

import html
import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
import visual_notes
import visual_report


def paint(folder: Path, name: str, width: int = 40, height: int = 30, color=(255, 255, 255)) -> None:
    target = folder / name
    target.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), color).save(target)


class VisualReportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.antes = self.root / "caps" / "antes"
        self.depois = self.root / "caps" / "depois"
        self.out = self.root / "saida"
        self.antes.mkdir(parents=True)
        self.depois.mkdir(parents=True)

    def build_pair(self) -> None:
        paint(self.antes, "igual.png")
        paint(self.depois, "igual.png")
        paint(self.antes, "mudou.png")
        paint(self.depois, "mudou.png", color=(0, 0, 0))
        paint(self.antes, "so_antes.png")
        paint(self.depois, "so_depois.png")
        paint(self.antes, "sub/residual.png", width=200, height=200)
        residual = Image.new("RGB", (200, 200), (255, 255, 255))
        for x in range(0, 60, 20):
            residual.putpixel((x, 0), (0, 0, 0))
        (self.depois / "sub").mkdir(parents=True, exist_ok=True)
        residual.save(self.depois / "sub" / "residual.png")

    def read(self, path: Path) -> str:
        return path.read_text(encoding="utf-8")

    def test_comparison_writes_images_and_summary(self) -> None:
        paint(self.antes, "igual.png")
        paint(self.depois, "igual.png")
        paint(self.antes, "mudou.png")
        paint(self.depois, "mudou.png", color=(0, 0, 0))
        report = visual_report.write_report(self.antes, self.depois, self.out)
        self.assertEqual(report.path, self.out / "relatorio.html")
        names = sorted(path.relative_to(self.out / "img").as_posix() for path in (self.out / "img").rglob("*.png"))
        self.assertEqual(names, ["mudou.antes.png", "mudou.depois.png", "mudou.diff.png"])
        self.assertIn("igual.png", [result.path for result in report.results])

    def test_item_order_and_one_sided_labels(self) -> None:
        self.build_pair()
        report = visual_report.write_report(self.antes, self.depois, self.out)
        page = self.read(report.path)
        self.assertLess(page.index("mudou.png"), page.index("so_antes.png"))
        self.assertLess(page.index("so_antes.png"), page.index("so_depois.png"))
        self.assertIn("só antes", page)
        self.assertIn("só depois", page)
        self.assertNotIn("img/igual", page)
        self.assertFalse((self.out / "img" / "igual.antes.png").exists())
        self.assertFalse((self.out / "img" / "igual.diff.png").exists())
        self.assertTrue((self.out / "img" / "so_antes.antes.png").exists())
        self.assertFalse((self.out / "img" / "so_antes.depois.png").exists())
        self.assertFalse((self.out / "img" / "sub" / "residual.antes.png").exists())
        self.assertIn("sub/residual.png", page)

    def test_without_antes(self) -> None:
        paint(self.depois, "a.png")
        paint(self.depois, "b/c.png")
        report = visual_report.write_report(None, self.depois, self.out)
        page = self.read(report.path)
        self.assertEqual(report.line, "2 imagem(ns) sem antes para comparar")
        self.assertEqual(page.count("· sem antes para comparar</summary>"), 2)
        self.assertTrue((self.out / "img" / "a.depois.png").exists())
        self.assertTrue((self.out / "img" / "b" / "c.depois.png").exists())
        self.assertEqual(report.results[0].path, "a.png")
        self.assertIn("Capturas de caps/depois", page)
        self.assertEqual(
            self.read(self.out / "resumo.md"),
            "# Capturas de caps/depois\n\n2 imagem(ns) sem antes para comparar\n\n"
            "## a.png · sem antes para comparar\n\n## b/c.png · sem antes para comparar\n",
        )

    def test_default_titles(self) -> None:
        self.build_pair()
        visual_report.write_report(self.antes, self.depois, self.out)
        summary = self.read(self.out / "resumo.md")
        self.assertTrue(summary.startswith("# caps/antes -> caps/depois\n"))

    def test_explicit_title_is_escaped(self) -> None:
        paint(self.depois, "a.png")
        visual_report.write_report(None, self.depois, self.out, titulo="Teste <b>")
        page = self.read(self.out / "relatorio.html")
        self.assertIn("<title>Teste &lt;b&gt;</title>", page)
        self.assertIn("<h1>Teste &lt;b&gt;</h1>", page)

    def test_notes_and_escaping(self) -> None:
        paint(self.antes, "a<x>.png")
        paint(self.depois, "a<x>.png", color=(0, 0, 0))
        notas = visual_notes.parse(
            {"version": 1, "images": {"a<x>.png": {"title": "Ecrã <b>", "blocks": [{"type": "text", "text": "ver <script>"}]}}},
            "notas.json",
        )
        report = visual_report.write_report(self.antes, self.depois, self.out, notas=notas)
        page = self.read(report.path)
        self.assertIn("ver &lt;script&gt;", page)
        self.assertIn("Ecrã &lt;b&gt;", page)
        self.assertNotIn("a<x>.png", page)
        self.assertNotIn("a&lt;x&gt;.png", page)
        summary = self.read(self.out / "resumo.md")
        self.assertIn("## Ecrã <b> · ", summary)
        self.assertNotIn("a<x>.png", summary)

    def test_scale_and_single_script(self) -> None:
        self.build_pair()
        report = visual_report.write_report(self.antes, self.depois, self.out, escala=2)
        page = self.read(report.path)
        self.assertIn('data-escala="2"', page)
        self.assertIn("Escala de captura: 2x.", page)
        self.assertEqual(page.count("<script"), 1)
        for forbidden in ("http:", "https:", "<link ", "@import"):
            self.assertNotIn(forbidden, page)
        self.assertIn('lang="pt-PT"', page)
        self.assertIn('loading="lazy"', page)

    def test_invalid_scale(self) -> None:
        paint(self.depois, "a.png")
        with self.assertRaises(ValueError):
            visual_report.write_report(None, self.depois, self.out, escala=4)

    def test_scale_three_accepted(self) -> None:
        paint(self.depois, "a.png")
        report = visual_report.write_report(None, self.depois, self.out, escala=3)
        self.assertIn("Escala de captura: 3x.", self.read(report.path))

    def test_side_by_side_width_is_real_size(self) -> None:
        paint(self.antes, "tela.png", width=1206, height=2622)
        paint(self.depois, "tela.png", width=1206, height=2622, color=(0, 0, 0))
        report = visual_report.write_report(self.antes, self.depois, self.out, escala=3)
        self.assertIn('style="width: 402px"', self.read(report.path))
        flat = self.root / "flat"
        report = visual_report.write_report(self.antes, self.depois, flat, escala=1)
        self.assertIn('style="width: 1206px"', self.read(report.path))

    def test_empty_messages(self) -> None:
        report = visual_report.write_report(None, self.depois, self.out)
        self.assertIn("Nenhuma imagem em depois.", self.read(report.path))
        paint(self.antes, "a.png")
        paint(self.depois, "a.png")
        report = visual_report.write_report(self.antes, self.depois, self.out)
        page = self.read(report.path)
        self.assertIn("Nenhuma diferença entre as duas pastas.", page)
        self.assertIn("Sem diferenças (1)", page)

    def test_refuses_out_inside_inputs(self) -> None:
        self.build_pair()
        before = sorted(path.as_posix() for path in self.root.rglob("*"))
        for out in (self.depois / "novo", self.antes, self.root / "caps"):
            with self.assertRaises(ValueError):
                visual_report.write_report(self.antes, self.depois, out)
        self.assertEqual(sorted(path.as_posix() for path in self.root.rglob("*")), before)

    def test_refuses_non_report_folder(self) -> None:
        self.build_pair()
        self.out.mkdir()
        (self.out / "outro.txt").write_text("nao apagar", encoding="utf-8")
        with self.assertRaises(ValueError):
            visual_report.write_report(self.antes, self.depois, self.out)
        self.assertEqual(self.read(self.out / "outro.txt"), "nao apagar")
        self.assertFalse((self.out / "relatorio.html").exists())

    def test_replaces_existing_report(self) -> None:
        paint(self.depois, "a.png")
        visual_report.write_report(None, self.depois, self.out)
        (self.out / "velho.txt").write_text("antigo", encoding="utf-8")
        visual_report.write_report(None, self.depois, self.out)
        self.assertFalse((self.out / "velho.txt").exists())
        self.assertTrue((self.out / "relatorio.html").is_file())

    def test_summary_has_a_section_per_shown_image_and_lists_only_residuals(self) -> None:
        self.build_pair()
        visual_report.write_report(self.antes, self.depois, self.out)
        summary = self.read(self.out / "resumo.md")
        lines = summary.splitlines()
        self.assertEqual(lines[0], "# caps/antes -> caps/depois")
        self.assertEqual(lines[1], "")
        self.assertTrue(lines[2].startswith("5 imagem(ns)"))
        headings = [line for line in lines if line.startswith("## ")]
        self.assertTrue(headings[0].startswith("## mudou.png · "))
        self.assertEqual(headings[1], "## so_antes.png · só antes")
        self.assertEqual(headings[2], "## so_depois.png · só depois")
        self.assertEqual(len(headings), 4)
        self.assertTrue(headings[3].startswith("## Sem diferenças (2)"))
        self.assertNotIn("igual.png", summary)
        self.assertTrue(lines[-1].startswith("- sub/residual.png · "))

    def test_summary_without_hidden_images_has_no_rest_section(self) -> None:
        paint(self.antes, "mudou.png")
        paint(self.depois, "mudou.png", color=(0, 0, 0))
        visual_report.write_report(self.antes, self.depois, self.out)
        summary = self.read(self.out / "resumo.md")
        self.assertNotIn("Sem diferenças", summary)
        self.assertEqual(summary.count("## "), 1)

    def test_summary_shows_warnings_top_blocks_and_image_blocks_in_order(self) -> None:
        paint(self.antes, "mudou.png")
        paint(self.depois, "mudou.png", color=(0, 0, 0))
        notas = visual_notes.parse(
            {
                "version": 1,
                "warnings": ["cuidado"],
                "blocks": [{"type": "text", "text": "topo"}],
                "images": {"mudou.png": {"title": "Ecrã", "blocks": [{"type": "text", "text": "dentro"}]}},
            },
            "n",
        )
        visual_report.write_report(self.antes, self.depois, self.out, notas=notas)
        summary = self.read(self.out / "resumo.md")
        self.assertLess(summary.index("# caps/antes -> caps/depois"), summary.index("> **AVISO:** cuidado"))
        self.assertIn("> **AVISO:** cuidado\n\n", summary)
        self.assertLess(summary.index("> **AVISO:** cuidado"), summary.index("topo"))
        self.assertLess(summary.index("topo"), summary.index("## Ecrã · "))
        self.assertLess(summary.index("## Ecrã · "), summary.index("dentro"))

    def test_identical_image_with_a_block_gets_a_section_and_is_not_rest(self) -> None:
        paint(self.antes, "igual.png")
        paint(self.depois, "igual.png")
        notas = visual_notes.parse({"version": 1, "images": {"igual.png": {"blocks": [{"type": "text", "text": "ok"}]}}}, "n")
        visual_report.write_report(self.antes, self.depois, self.out, notas=notas)
        summary = self.read(self.out / "resumo.md")
        self.assertIn("## igual.png · sem diferenças\n\nok\n", summary)
        self.assertNotIn("Sem diferenças (", summary)

    def test_identical_images_are_counted_and_not_listed(self) -> None:
        paint(self.antes, "a.png")
        paint(self.depois, "a.png")
        paint(self.antes, "b.png")
        paint(self.depois, "b.png")
        visual_report.write_report(self.antes, self.depois, self.out)
        summary = self.read(self.out / "resumo.md")
        self.assertIn("## Sem diferenças (2)", summary)
        self.assertNotIn("a.png", summary)
        self.assertNotIn("b.png", summary)
        self.assertNotIn("\n- ", summary)

    def test_summary_without_antes_has_sections_only_for_depois(self) -> None:
        paint(self.depois, "tela.png")
        visual_report.write_report(None, self.depois, self.out)
        summary = self.read(self.out / "resumo.md")
        self.assertEqual(summary.splitlines()[0], "# Capturas de caps/depois")
        self.assertIn("## tela.png · sem antes para comparar", summary)
        self.assertNotIn("Sem diferenças", summary)


    def test_index_links_each_item_and_rest(self) -> None:
        self.build_pair()
        report = visual_report.write_report(self.antes, self.depois, self.out)
        page = self.read(report.path)
        nav = page[page.index('<nav class="indice"'):page.index("</nav>")]
        links = [part.split('"', 1)[0] for part in nav.split('<a href="#')[1:]]
        self.assertEqual(links, ["item-1", "item-2", "item-3", "sem-diferencas"])
        self.assertIn("1. mudou.png</a>", nav)
        self.assertIn("2. so_antes.png</a>", nav)
        self.assertIn("3. so_depois.png</a>", nav)
        self.assertIn("Sem diferenças (2)</a>", nav)
        for number in range(1, 4):
            self.assertEqual(page.count(f'id="item-{number}"'), 1)
        self.assertEqual(page.count('id="sem-diferencas"'), 1)
        self.assertLess(page.index('<p class="totals">'), page.index('<nav class="indice"'))
        self.assertLess(page.index('<nav class="indice"'), page.index('id="item-1"'))

    def test_index_without_rest_link(self) -> None:
        paint(self.antes, "a.png")
        paint(self.depois, "a.png", color=(0, 0, 0))
        paint(self.antes, "b.png")
        paint(self.depois, "b.png", color=(0, 0, 0))
        report = visual_report.write_report(self.antes, self.depois, self.out)
        page = self.read(report.path)
        self.assertIn('<a href="#item-2">2. b.png</a>', page)
        self.assertNotIn("Sem diferenças", page[page.index('<nav class="indice"'):page.index("</nav>")])
        self.assertNotIn('id="sem-diferencas"', page)

    def test_no_index_with_fewer_than_two_links(self) -> None:
        paint(self.depois, "a.png")
        report = visual_report.write_report(None, self.depois, self.out)
        self.assertNotIn('class="indice"', self.read(report.path))

    def test_index_escapes_path(self) -> None:
        paint(self.antes, "a<x>.png")
        paint(self.depois, "a<x>.png", color=(0, 0, 0))
        paint(self.antes, "b.png")
        paint(self.depois, "b.png", color=(0, 0, 0))
        report = visual_report.write_report(self.antes, self.depois, self.out)
        page = self.read(report.path)
        self.assertIn("1. a&lt;x&gt;.png</a>", page)
        self.assertNotIn("1. a<x>.png", page)

    def test_pair_is_side_by_side_and_diff_is_hidden_in_the_item(self) -> None:
        paint(self.antes, "mudou.png")
        paint(self.depois, "mudou.png", color=(0, 0, 0))
        report = visual_report.write_report(self.antes, self.depois, self.out)
        page = self.read(report.path)
        pair = page.index('<div class="figuras-par">')
        antes = page.index("Antes</figcaption>")
        depois = page.index("Depois</figcaption>")
        diff = page.index('<a href="img/mudou.diff.png" title="Abrir em tamanho real" data-ver hidden>')
        self.assertLess(pair, antes)
        self.assertLess(antes, depois)
        self.assertLess(depois, diff)
        self.assertLess(diff, page.index("</section>"))
        self.assertNotIn('<figure class="figuras-diff">', page)
        self.assertNotIn("Diff</figcaption>", page)
        self.assertIn('alt="Diff"', page[diff:page.index("</section>")])
        self.assertEqual(page.count('class="figuras-caixa" data-sincro'), 2)
        self.assertEqual(page.count("<script"), 1)
        self.assertTrue((self.out / "img" / "mudou.diff.png").exists())

    def test_one_sided_items_keep_both_columns(self) -> None:
        self.build_pair()
        report = visual_report.write_report(self.antes, self.depois, self.out)
        page = self.read(report.path)
        self.assertIn('<p class="figuras-vazio">sem depois</p>', page)
        self.assertIn('<p class="figuras-vazio">sem antes</p>', page)
        self.assertEqual(page.count('class="figuras-par"'), 3)
        self.assertEqual(page.count('class="figuras-caixa" data-sincro'), 4)

    def test_every_image_is_a_viewer_link_in_its_item(self) -> None:
        self.build_pair()
        report = visual_report.write_report(self.antes, self.depois, self.out)
        page = self.read(report.path)
        sections = page.split('<section class="figuras-item"')[1:]
        self.assertEqual(len(sections), 3)
        for section in sections:
            body = section[:section.index("</section>")]
            self.assertEqual(body.count("<img "), body.count("<a href="))
            self.assertEqual(body.count("<a href="), body.count("data-ver"))


    def read_results(self, out: Path) -> dict:
        return json.loads(self.read(out / "resultados.json"))

    def test_results_json_lists_each_image_in_report_order(self) -> None:
        self.build_pair()
        report = visual_report.write_report(self.antes, self.depois, self.out)
        page = self.read(report.path)
        data = self.read_results(self.out)
        self.assertEqual(data["version"], 1)
        self.assertEqual([entry["path"] for entry in data["images"]], [result.path for result in report.results])
        by_path = {entry["path"]: entry for entry in data["images"]}
        self.assertEqual(by_path["igual.png"]["status"], "igual")
        self.assertEqual(by_path["mudou.png"]["status"], "alterado")
        self.assertEqual(by_path["so_antes.png"]["status"], "ausente")
        self.assertEqual(by_path["so_depois.png"]["status"], "ausente")
        self.assertEqual(by_path["sub/residual.png"]["status"], "residual")
        for entry in data["images"]:
            if entry["status"] not in ("igual", "residual"):
                self.assertIn(html.escape(entry["label"]), page)
        changed = by_path["mudou.png"]
        self.assertIsInstance(changed["changed"], int)
        self.assertIsInstance(changed["percent"], float)
        self.assertEqual(changed["size_antes"], [40, 30])
        self.assertEqual(changed["size_depois"], [40, 30])
        self.assertEqual(
            changed["files"],
            {"antes": "img/mudou.antes.png", "depois": "img/mudou.depois.png", "diff": "img/mudou.diff.png"},
        )
        for entry in data["images"]:
            for path in entry["files"].values():
                if path is not None:
                    self.assertTrue((self.out / path).is_file(), path)

    def test_results_json_null_fields_for_one_sided_and_hidden(self) -> None:
        self.build_pair()
        visual_report.write_report(self.antes, self.depois, self.out)
        by_path = {entry["path"]: entry for entry in self.read_results(self.out)["images"]}
        self.assertEqual(by_path["so_antes.png"]["size_depois"], None)
        self.assertEqual(by_path["so_antes.png"]["files"], {"antes": "img/so_antes.antes.png", "depois": None, "diff": None})
        self.assertEqual(by_path["so_depois.png"]["files"], {"antes": None, "depois": "img/so_depois.depois.png", "diff": None})
        self.assertEqual(by_path["igual.png"]["files"], {"antes": None, "depois": None, "diff": None})
        self.assertEqual(by_path["sub/residual.png"]["files"], {"antes": None, "depois": None, "diff": None})
        self.assertIsInstance(by_path["sub/residual.png"]["windowed"], int)

    def test_results_json_without_antes(self) -> None:
        paint(self.depois, "a.png")
        paint(self.depois, "b/c.png", width=50, height=20)
        report = visual_report.write_report(None, self.depois, self.out)
        data = self.read_results(self.out)
        self.assertEqual(len(data["images"]), 2)
        entry = data["images"][1]
        self.assertEqual(entry["path"], "b/c.png")
        self.assertEqual(entry["label"], "sem antes para comparar")
        self.assertIsNone(entry["size_antes"])
        self.assertEqual(entry["size_depois"], [50, 20])
        self.assertIsNone(entry["changed"])
        self.assertIsNone(entry["total"])
        self.assertIsNone(entry["windowed"])
        self.assertEqual(entry["files"], {"antes": None, "depois": "img/b/c.depois.png", "diff": None})
        self.assertTrue((self.out / entry["files"]["depois"]).is_file())
        self.assertIn(html.escape(entry["label"]), report.path.read_text(encoding="utf-8"))

    def test_without_antes_width_is_real_size(self) -> None:
        paint(self.depois, "tela.png", width=1206, height=2622)
        report = visual_report.write_report(None, self.depois, self.out, escala=3)
        self.assertIn('style="width: 402px"', self.read(report.path))


    def test_identical_image_with_a_block_shows_both_figures_and_copies(self) -> None:
        paint(self.antes, "igual.png")
        paint(self.depois, "igual.png")
        notas = visual_notes.parse({"version": 1, "images": {"igual.png": {"blocks": [{"type": "text", "text": "ok"}]}}}, "n")
        report = visual_report.write_report(self.antes, self.depois, self.out, notas=notas)
        page = self.read(report.path)
        self.assertIn('<details id="item-1"', page)
        self.assertIn('href="img/igual.antes.png"', page)
        self.assertIn('href="img/igual.depois.png"', page)
        self.assertTrue((self.out / "img" / "igual.antes.png").is_file())
        self.assertTrue((self.out / "img" / "igual.depois.png").is_file())
        entry = self.read_results(self.out)["images"][0]
        self.assertEqual(entry["status"], "igual")
        self.assertEqual(entry["files"], {"antes": "img/igual.antes.png", "depois": "img/igual.depois.png", "diff": None})

    def test_identical_image_with_only_a_title_stays_hidden_without_copies(self) -> None:
        paint(self.antes, "igual.png")
        paint(self.depois, "igual.png")
        notas = visual_notes.parse({"version": 1, "images": {"igual.png": {"title": "Página inicial"}}}, "n")
        report = visual_report.write_report(self.antes, self.depois, self.out, notas=notas)
        page = self.read(report.path)
        self.assertNotIn("<details", page)
        self.assertIn("Sem diferenças (1)", page)
        self.assertIn("<li>Página inicial</li>", page)
        self.assertFalse((self.out / "img").exists())
        entry = self.read_results(self.out)["images"][0]
        self.assertEqual(entry["files"], {"antes": None, "depois": None, "diff": None})

    def test_title_replaces_the_path_in_summary_index_and_rest(self) -> None:
        self.build_pair()
        notas = visual_notes.parse(
            {"version": 1, "images": {"mudou.png": {"title": "Login <b>"}, "igual.png": {"title": "Início"}}}, "n"
        )
        report = visual_report.write_report(self.antes, self.depois, self.out, notas=notas)
        page = self.read(report.path)
        self.assertIn("<summary>Login &lt;b&gt; · ", page)
        self.assertIn('data-rotulo="Login &lt;b&gt; · ', page)
        self.assertIn("1. Login &lt;b&gt;</a>", page)
        self.assertIn("<li>Início</li>", page)
        self.assertNotIn("<li>igual.png</li>", page)
        summary = self.read(self.out / "resumo.md")
        self.assertIn("## Login <b> · ", summary)
        self.assertNotIn("Início", summary)
        self.assertIn("## Sem diferenças (2)", summary)

    def test_note_blocks_come_after_the_figures(self) -> None:
        paint(self.antes, "mudou.png")
        paint(self.depois, "mudou.png", color=(0, 0, 0))
        notas = visual_notes.parse(
            {"version": 1, "images": {"mudou.png": {"blocks": [{"type": "text", "text": "depois-das-figuras"}]}}}, "n"
        )
        report = visual_report.write_report(self.antes, self.depois, self.out, notas=notas)
        page = self.read(report.path)
        self.assertLess(page.index('class="figuras-grade"'), page.index("depois-das-figuras"))
        self.assertLess(page.index("depois-das-figuras"), page.index("</details>"))

    def test_warnings_follow_the_heading_and_top_blocks_follow_the_totals(self) -> None:
        self.build_pair()
        notas = visual_notes.parse({"version": 1, "warnings": ["aviso-x"], "blocks": [{"type": "text", "text": "topo-y"}]}, "n")
        report = visual_report.write_report(self.antes, self.depois, self.out, notas=notas)
        page = self.read(report.path)
        self.assertIn('role="alert"', page)
        self.assertLess(page.index("<h1>"), page.index("aviso-x"))
        self.assertLess(page.index("aviso-x"), page.index('class="muted"'))
        self.assertLess(page.index('class="totals"'), page.index("topo-y"))
        self.assertLess(page.index("topo-y"), page.index('<nav class="indice"'))

    def test_antes_and_depois_notes_replace_the_folder_paths(self) -> None:
        self.build_pair()
        notas = visual_notes.parse({"version": 1, "antes": "Corrida A", "depois": "Corrida B"}, "n")
        report = visual_report.write_report(self.antes, self.depois, self.out, notas=notas)
        page = self.read(report.path)
        self.assertIn("Antes: Corrida A<br>", page)
        self.assertIn("Depois: Corrida B<br>", page)
        self.assertNotIn(str(self.antes), page)
        self.assertNotIn(str(self.depois), page)

    def test_note_for_a_path_outside_the_folders_is_an_error(self) -> None:
        paint(self.depois, "a.png")
        notas = visual_notes.parse({"version": 1, "images": {"nao-existe.png": {"title": "x"}}}, "n")
        with self.assertRaisesRegex(ValueError, "nao-existe.png"):
            visual_report.write_report(None, self.depois, self.out, notas=notas)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
