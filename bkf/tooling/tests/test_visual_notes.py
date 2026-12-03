from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
import visual_notes
from visual_notes import Block, Line


def valid(**extra: object) -> dict:
    data: dict = {"version": 1}
    data.update(extra)
    return data


class ParseTest(unittest.TestCase):
    def assertRejected(self, data: object, message: str) -> None:
        with self.assertRaises(ValueError) as caught:
            visual_notes.parse(data, "notas.json")
        self.assertEqual(str(caught.exception), f"notas.json: {message}")

    def test_version_is_required_and_must_be_one(self) -> None:
        self.assertRejected({}, "version must be 1")
        self.assertRejected({"version": 2}, "version must be 1")
        self.assertRejected({"version": "1"}, "version must be 1")
        self.assertRejected({"version": True}, "version must be 1")

    def test_unknown_top_level_key_is_rejected(self) -> None:
        self.assertRejected(valid(extra="x"), "unknown key 'extra'")

    def test_unknown_key_inside_image_and_block_is_rejected(self) -> None:
        self.assertRejected(
            valid(images={"a.png": {"title": "t", "zzz": 1}}),
            'images["a.png"]: unknown key \'zzz\'',
        )
        self.assertRejected(
            valid(blocks=[{"type": "text", "text": "a", "title": "x"}]),
            "blocks[0]: unknown key 'title'",
        )

    def test_unknown_block_type_is_rejected(self) -> None:
        self.assertRejected(
            valid(images={"a.png": {"blocks": [{"type": "x"}]}}),
            'images["a.png"].blocks[0].type: unknown type \'x\'',
        )

    def test_required_field_missing_is_rejected(self) -> None:
        self.assertRejected(valid(blocks=[{"type": "text"}]), "blocks[0]: missing 'text'")
        self.assertRejected(valid(blocks=[{"type": "list"}]), "blocks[0]: missing 'items'")
        self.assertRejected(valid(blocks=[{"type": "diff"}]), "blocks[0]: missing 'lines'")
        self.assertRejected(valid(blocks=[{"type": "warning"}]), "blocks[0]: missing 'text'")
        self.assertRejected(valid(blocks=[{"type": "pre"}]), "blocks[0]: missing 'text'")

    def test_tone_outside_the_list_is_rejected(self) -> None:
        self.assertRejected(
            valid(blocks=[{"type": "list", "items": [], "tone": "changed"}]),
            "blocks[0].tone: must be 'added' or 'removed'",
        )

    def test_sign_outside_the_list_is_rejected(self) -> None:
        self.assertRejected(
            valid(blocks=[{"type": "diff", "lines": [{"sign": "~", "text": "a"}]}]),
            "blocks[0].lines[0].sign: must be '+' or '-'",
        )

    def test_list_with_a_non_text_element_is_rejected(self) -> None:
        self.assertRejected(
            valid(blocks=[{"type": "list", "items": ["ok", 3]}]),
            "blocks[0].items[1]: must be text",
        )

    def test_old_format_is_rejected(self) -> None:
        self.assertRejected({"igual.png": "texto"}, "version must be 1")
        self.assertRejected(
            {"version": 1, "warnings": {"a.png": "texto"}},
            "warnings: must be a list of text",
        )

    def test_top_level_text_fields_must_be_text(self) -> None:
        self.assertRejected(valid(antes=3), "antes: must be text")
        self.assertRejected(valid(warnings=[1]), "warnings[0]: must be text")

    def test_each_optional_field_accepts_null(self) -> None:
        notes = visual_notes.parse(
            valid(
                antes=None,
                depois=None,
                warnings=None,
                blocks=None,
                images=None,
            ),
            "notas.json",
        )
        self.assertEqual(notes, visual_notes.Notes())

        notes = visual_notes.parse(
            valid(
                blocks=[
                    {"type": "pre", "text": "a", "title": None},
                    {"type": "list", "items": ["x"], "title": None, "tone": None},
                    {"type": "diff", "lines": [{"sign": "+", "text": "b", "where": None}], "title": None},
                ],
                images={"a.png": {"title": None, "blocks": None}},
            ),
            "notas.json",
        )
        self.assertEqual(notes.blocks[0], Block(type="pre", text="a"))
        self.assertEqual(notes.blocks[1], Block(type="list", items=("x",)))
        self.assertEqual(notes.blocks[2], Block(type="diff", lines=(Line(sign="+", text="b"),)))
        self.assertEqual(notes.images["a.png"].blocks, ())
        self.assertIsNone(notes.images["a.png"].title)

    def test_valid_notes_are_read_into_dataclasses(self) -> None:
        notes = visual_notes.parse(
            valid(
                antes="corrida A",
                depois="corrida B",
                warnings=["cuidado"],
                blocks=[{"type": "warning", "text": "geral"}],
                images={
                    "desktop/rota.png": {
                        "title": "Rota",
                        "blocks": [
                            {"type": "list", "items": ["um"], "title": "Ficou", "tone": "removed"},
                            {"type": "diff", "lines": [{"sign": "-", "text": "x", "where": "linha 3"}]},
                        ],
                    }
                },
            ),
            "notas.json",
        )
        self.assertEqual(notes.antes, "corrida A")
        self.assertEqual(notes.depois, "corrida B")
        self.assertEqual(notes.warnings, ("cuidado",))
        self.assertEqual(notes.blocks, (Block(type="warning", text="geral"),))
        image = notes.images["desktop/rota.png"]
        self.assertEqual(image.title, "Rota")
        self.assertEqual(image.blocks[0], Block(type="list", items=("um",), title="Ficou", tone="removed"))
        self.assertEqual(image.blocks[1].lines, (Line(sign="-", text="x", where="linha 3"),))

    def test_load_names_the_file_in_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "notas.json"
            broken.write_text("{", encoding="utf-8")
            with self.assertRaises(ValueError) as caught:
                visual_notes.load(broken)
            self.assertTrue(str(caught.exception).startswith(f"{broken}: "))

            broken.write_text(json.dumps({"version": 9}), encoding="utf-8")
            with self.assertRaises(ValueError) as caught:
                visual_notes.load(broken)
            self.assertEqual(str(caught.exception), f"{broken}: version must be 1")

            missing = Path(tmp) / "nao_existe.json"
            with self.assertRaises(ValueError) as caught:
                visual_notes.load(missing)
            self.assertTrue(str(caught.exception).startswith(f"{missing}: "))

    def test_load_reads_a_valid_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notas.json"
            path.write_text(json.dumps(valid(antes="a")), encoding="utf-8")
            self.assertEqual(visual_notes.load(path).antes, "a")


class DrawTest(unittest.TestCase):
    def test_text_and_warning_in_html_escape_the_content(self) -> None:
        blocks = (Block(type="text", text="<b>&"), Block(type="warning", text="<i>"))
        self.assertEqual(
            visual_notes.blocks_html(blocks),
            '<p class="nota">&lt;b&gt;&amp;</p>\n'
            '<p class="warn" role="alert"><strong>Aviso:</strong> &lt;i&gt;</p>',
        )

    def test_text_in_markdown_is_a_paragraph(self) -> None:
        self.assertEqual(visual_notes.blocks_markdown((Block(type="text", text="olá"),)), ["olá"])

    def test_pre_in_html_has_a_heading_only_with_a_title(self) -> None:
        self.assertEqual(
            visual_notes.blocks_html((Block(type="pre", text="a<"),)),
            "<pre>a&lt;</pre>",
        )
        self.assertEqual(
            visual_notes.blocks_html((Block(type="pre", text="a", title="Título"),)),
            "<h4>Título</h4>\n<pre>a</pre>",
        )

    def test_pre_in_markdown_uses_a_bold_title_and_a_fence(self) -> None:
        self.assertEqual(
            visual_notes.blocks_markdown((Block(type="pre", text="a\nb", title="T"),)),
            ["**T**", "```", "a", "b", "```"],
        )

    def test_list_in_html_marks_each_item_by_tone(self) -> None:
        self.assertEqual(
            visual_notes.blocks_html((Block(type="list", items=("a&", "b"), title="T", tone="added"),)),
            '<h4>T</h4>\n<ul><li class="add">a&amp;</li><li class="add">b</li></ul>',
        )
        self.assertEqual(
            visual_notes.blocks_html((Block(type="list", items=("c",), tone="removed"),)),
            '<ul><li class="del">c</li></ul>',
        )
        self.assertEqual(visual_notes.blocks_html((Block(type="list", items=("d",)),)), "<ul><li>d</li></ul>")

    def test_list_in_markdown_is_a_bullet_list(self) -> None:
        self.assertEqual(
            visual_notes.blocks_markdown((Block(type="list", items=("a", "b"), title="T"),)),
            ["**T**", "- a", "- b"],
        )

    def test_diff_in_html_shows_where_and_escapes(self) -> None:
        block = Block(
            type="diff",
            title="Mudou",
            lines=(Line(sign="+", text="<nova>", where="rota.py:4"), Line(sign="-", text="velha")),
        )
        self.assertEqual(
            visual_notes.blocks_html((block,)),
            '<h4>Mudou</h4>\n<pre><span class="add">+ &lt;nova&gt;</span>'
            ' <span class="path">em rota.py:4</span>\n'
            '<span class="del">- velha</span></pre>',
        )

    def test_diff_in_markdown_is_a_diff_fence(self) -> None:
        block = Block(
            type="diff",
            title="Mudou",
            lines=(Line(sign="+", text="nova", where="rota.py:4"), Line(sign="-", text="velha")),
        )
        self.assertEqual(
            visual_notes.blocks_markdown((block,)),
            ["**Mudou**", "```diff", "+ nova em rota.py:4", "- velha", "```"],
        )

    def test_markdown_fence_grows_past_backticks_in_the_content(self) -> None:
        lines = visual_notes.blocks_markdown((Block(type="pre", text="ola ``` mundo"),))
        self.assertEqual(lines, ["````", "ola ``` mundo", "````"])
        lines = visual_notes.blocks_markdown((Block(type="pre", text="x"),))
        self.assertEqual(lines, ["```", "x", "```"])

    def test_blocks_are_separated_by_a_blank_line_in_markdown(self) -> None:
        self.assertEqual(
            visual_notes.blocks_markdown((Block(type="text", text="a"), Block(type="text", text="b"))),
            ["a", "", "b"],
        )

    def test_warnings_draw_as_warning_blocks(self) -> None:
        self.assertEqual(
            visual_notes.warnings_html(["x<"]),
            '<p class="warn" role="alert"><strong>Aviso:</strong> x&lt;</p>',
        )
        self.assertEqual(visual_notes.warnings_markdown(["x"]), ["> **AVISO:** x"])
        self.assertEqual(visual_notes.warnings_html([]), "")

    def test_style_keeps_long_lines_inside_the_page(self) -> None:
        self.assertIn("white-space: pre-wrap", visual_notes.STYLE)
        self.assertIn("overflow-wrap: anywhere", visual_notes.STYLE)


if __name__ == "__main__":
    unittest.main()
