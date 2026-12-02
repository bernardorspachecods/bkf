from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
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
            "- a.png · sem antes para comparar\n- b/c.png · sem antes para comparar\n",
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
        report = visual_report.write_report(
            self.antes, self.depois, self.out, notas={"a<x>.png": "ver <script>"}
        )
        page = self.read(report.path)
        self.assertIn("ver &lt;script&gt;", page)
        self.assertIn("a&lt;x&gt;.png", page)
        self.assertNotIn("a<x>.png", page)
        summary = self.read(self.out / "resumo.md")
        self.assertIn("- a<x>.png · ", summary)
        self.assertTrue(summary.endswith("· nota: ver <script>\n"))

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

    def test_summary_lists_every_item(self) -> None:
        self.build_pair()
        visual_report.write_report(self.antes, self.depois, self.out)
        summary = self.read(self.out / "resumo.md")
        lines = summary.splitlines()
        self.assertEqual(lines[0], "# caps/antes -> caps/depois")
        self.assertEqual(lines[1], "")
        self.assertTrue(lines[2].startswith("5 imagem(ns)"))
        self.assertEqual(lines[3], "")
        items = [line for line in lines if line.startswith("- ")]
        self.assertEqual(len(items), 5)
        self.assertTrue(items[0].startswith("- mudou.png · "))
        self.assertEqual(items[2], "- so_depois.png · só depois")
        self.assertTrue(items[3].startswith("- sub/residual.png · "))
        self.assertEqual(items[-1], "- igual.png · sem diferenças")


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


if __name__ == "__main__":
    unittest.main()
