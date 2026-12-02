from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
import visual_diff
from visual_diff import Result


def white(width: int, height: int, mode: str = "RGB") -> Image.Image:
    color = (255, 255, 255, 255) if mode == "RGBA" else (255, 255, 255)
    return Image.new(mode, (width, height), color)


class VisualDiffTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def save(self, name: str, image: Image.Image) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path)
        return path

    def compare_pair(self, antes: Image.Image, depois: Image.Image) -> Result:
        return visual_diff.compare("p.png", self.save("antes.png", antes), self.save("depois.png", depois))

    def test_equal_images_are_igual(self) -> None:
        result = self.compare_pair(white(50, 50), white(50, 50))
        self.assertEqual(result.status, "igual")
        self.assertEqual(result.changed, 0)
        self.assertEqual(result.windowed, 0)
        self.assertEqual(result.percent, 0.0)
        self.assertIsNone(result.diff)
        self.assertEqual(visual_diff.label(result), "sem diferenças")

    def test_changed_block_is_alterado_and_red_in_diff(self) -> None:
        depois = white(500, 500)
        for x in range(100, 110):
            for y in range(100, 110):
                depois.putpixel((x, y), (0, 0, 0))
        result = self.compare_pair(white(500, 500), depois)
        self.assertEqual(result.status, "alterado")
        self.assertEqual(result.changed, 100)
        self.assertEqual(result.windowed, 100)
        self.assertAlmostEqual(result.percent, 0.04)
        self.assertEqual(result.diff.mode, "RGB")
        self.assertEqual(result.diff.getpixel((105, 105)), (255, 0, 0))
        self.assertNotEqual(result.diff.getpixel((300, 300)), (255, 0, 0))
        self.assertEqual(result.diff.getpixel((300, 300))[0], result.diff.getpixel((300, 300))[1])

    def test_scattered_pixels_are_residual(self) -> None:
        depois = white(500, 500)
        for x, y in [(10, 10), (200, 40), (400, 300), (60, 480), (330, 150)]:
            depois.putpixel((x, y), (0, 0, 0))
        result = self.compare_pair(white(500, 500), depois)
        self.assertEqual(result.status, "residual")
        self.assertEqual(result.changed, 5)
        self.assertEqual(result.windowed, 1)
        self.assertLess(result.percent, 0.01)
        self.assertIsNotNone(result.diff)
        self.assertEqual(visual_diff.label(result), "5 px residuais (<0,01%; máx. 1 numa janela de 16×16)")

    def test_small_image_uses_its_own_size_as_window(self) -> None:
        depois = white(10, 12)
        depois.putpixel((3, 4), (0, 0, 0))
        result = self.compare_pair(white(10, 12), depois)
        self.assertEqual(result.status, "alterado")
        self.assertEqual(result.total, 120)
        self.assertEqual(result.windowed, 1)

    def test_rgb_and_rgba_of_same_picture_are_igual(self) -> None:
        rgb = white(30, 20)
        rgb.putpixel((5, 5), (10, 20, 30))
        rgba = rgb.convert("RGBA")
        result = visual_diff.compare("p.png", self.save("a/rgb.png", rgb), self.save("b/rgba.png", rgba))
        self.assertEqual(result.status, "igual")

    def test_windowed_is_maximum_over_unaligned_windows(self) -> None:
        depois = white(40, 40)
        for x in range(8, 24):
            for y in range(8, 24):
                depois.putpixel((x, y), (0, 0, 0))
        result = self.compare_pair(white(40, 40), depois)
        self.assertEqual(result.changed, 256)
        self.assertEqual(result.windowed, 256)
        self.assertEqual(result.status, "alterado")

    def test_different_sizes_are_tamanho(self) -> None:
        result = self.compare_pair(white(10, 10), white(12, 10))
        self.assertEqual(result.status, "tamanho")
        self.assertEqual(result.percent, 100)
        self.assertIsNone(result.diff)
        self.assertEqual(result.size_antes, (10, 10))
        self.assertEqual(result.size_depois, (12, 10))
        self.assertEqual(visual_diff.label(result), "tamanhos diferentes (10×10 contra 12×10)")

    def test_one_side_missing_is_ausente(self) -> None:
        only_antes = visual_diff.compare("p.png", self.save("antes.png", white(20, 20)), None)
        self.assertEqual(only_antes.status, "ausente")
        self.assertTrue(only_antes.antes)
        self.assertFalse(only_antes.depois)
        self.assertEqual(only_antes.percent, 100)
        self.assertEqual(only_antes.size_antes, (20, 20))
        self.assertEqual(visual_diff.label(only_antes), "só antes")
        only_depois = visual_diff.compare("p.png", None, self.save("depois.png", white(20, 20)))
        self.assertFalse(only_depois.antes)
        self.assertTrue(only_depois.depois)
        self.assertEqual(visual_diff.label(only_depois), "só depois")

    def test_pngs_lists_subfolders_and_skips_hidden(self) -> None:
        for name in ["x.png", "sub/y.png", ".hidden.png", ".cache/z.png", "sub/.skip.png"]:
            self.save(name, white(2, 2))
        (self.root / "notes.txt").write_text("not an image")
        self.assertEqual(visual_diff.pngs(self.root), ["sub/y.png", "x.png"])

    def test_pair_unions_by_relative_path(self) -> None:
        pairs = visual_diff.pair(["b.png", "sub/c.png"], ["a.png", "b.png"])
        self.assertEqual(
            pairs,
            [
                visual_diff.Pair("a.png", False, True),
                visual_diff.Pair("b.png", True, True),
                visual_diff.Pair("sub/c.png", True, False),
            ],
        )

    def test_order_by_percent_then_path(self) -> None:
        def result(path: str, percent: float) -> Result:
            return Result(path, True, True, "alterado", 1, 1, percent, 1, (1, 1), (1, 1), None)

        ordered = visual_diff.order([result("b.png", 5.0), result("a.png", 5.0), result("c.png", 9.0)])
        self.assertEqual([item.path for item in ordered], ["c.png", "a.png", "b.png"])

    def test_totals_and_line(self) -> None:
        results = [
            Result("a.png", True, True, "alterado", 1, 1, 50.0, 1, (1, 1), (1, 1), None),
            Result("b.png", True, True, "tamanho", None, None, 100.0, None, (1, 1), (2, 2), None),
            Result("c.png", True, False, "ausente", None, None, 100.0, None, (1, 1), None, None),
            Result("d.png", False, True, "ausente", None, None, 100.0, None, None, (1, 1), None),
            Result("e.png", True, True, "igual", 0, 1, 0.0, 0, (1, 1), (1, 1), None),
            Result("f.png", True, True, "residual", 1, 1, 0.0, 1, (1, 1), (1, 1), None),
        ]
        totals = visual_diff.totals(results)
        self.assertEqual(
            totals,
            {"total": 6, "alteradas": 2, "so_antes": 1, "so_depois": 1, "iguais": 2},
        )
        self.assertEqual(
            visual_diff.totals_line(totals),
            "6 imagem(ns): 2 alterada(s), 1 só antes, 1 só depois, 2 igual(is)",
        )

    def test_captures_line(self) -> None:
        self.assertEqual(visual_diff.captures_line(3), "3 imagem(ns) sem antes para comparar")

    def test_format_percent(self) -> None:
        self.assertEqual(visual_diff.format_percent(0), "0%")
        self.assertEqual(visual_diff.format_percent(0.001), "<0,01%")
        self.assertEqual(visual_diff.format_percent(12.5), "12,50%")

    def test_label_groups_thousands_with_space(self) -> None:
        result = Result("a.png", True, True, "alterado", 12345, 250000, 4.938, 900, (500, 500), (500, 500), None)
        self.assertEqual(visual_diff.label(result), "12 345 px alterados (4,94%; máx. 900 numa janela de 16×16)")

    def test_slug(self) -> None:
        self.assertEqual(visual_diff.slug("sub dir/ação.v2"), "sub-dir-a--o-v2")
        self.assertEqual(visual_diff.slug(""), "relatorio")


if __name__ == "__main__":
    unittest.main()
