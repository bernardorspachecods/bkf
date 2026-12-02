from __future__ import annotations

import html
import shutil
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from PIL import Image

import visual_diff
from visual_diff import Result

REPORT = "relatorio.html"
SUMMARY = "resumo.md"
IMAGES = "img"
SHOWN_FIRST_OPEN = 5
HIDDEN = ("igual", "residual")
SCALES = (1, 2, 3)
REST_ID = "sem-diferencas"

PAGE_STYLE = """
:root {
  --bg: #ffffff; --surface: #f5f6f8; --text: #1a1d21; --muted: #5b6370;
  --border: #d9dde3; --added: #0b6b2f; --removed: #a31d1d; --accent: #1f4fbf;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #14171b; --surface: #1d2127; --text: #e8eaed; --muted: #9aa3af;
    --border: #353b44; --added: #5fd38a; --removed: #ff8f8f; --accent: #8fb0ff;
  }
}
:root[data-theme="dark"] {
  --bg: #14171b; --surface: #1d2127; --text: #e8eaed; --muted: #9aa3af;
  --border: #353b44; --added: #5fd38a; --removed: #ff8f8f; --accent: #8fb0ff;
}
* { box-sizing: border-box; }
body { margin: 0; padding: 16px; background: var(--bg); color: var(--text); font: 15px/1.5 system-ui, sans-serif; }
main { max-width: 1400px; margin: 0 auto; }
h1 { font-size: 22px; margin: 0 0 8px; overflow-wrap: anywhere; }
h2 { font-size: 17px; margin: 24px 0 8px; }
p, li { overflow-wrap: anywhere; }
.muted { color: var(--muted); }
.totals { margin: 12px 0; font-weight: 600; }
details { border: 1px solid var(--border); border-radius: 8px; margin: 8px 0; background: var(--surface); }
summary { cursor: pointer; padding: 8px 12px; overflow-wrap: anywhere; }
.body { padding: 0 12px 12px; }
.nota { margin: 0 0 8px; color: var(--muted); }
.rest li { padding: 2px 0; }
.path { color: var(--muted); }
[id] { scroll-margin-top: 6rem; }
.indice { position: sticky; top: 0; z-index: 10; display: flex; flex-wrap: wrap; gap: 4px 14px; max-height: calc(3 * 1.4em + 2 * 4px + 12px); overflow-y: auto; margin: 0 -16px 8px; padding: 6px 16px; background: var(--bg); border-bottom: 1px solid var(--border); font-size: 13px; line-height: 1.4; }
.indice a { color: var(--muted); text-decoration: none; overflow-wrap: anywhere; }
.indice a:hover { color: var(--accent); }
"""

FIGURE_STYLE = """
.figuras-item { margin: 8px 0 16px; }
.figuras-item h3 { font-size: 14px; margin: 0 0 6px; overflow-wrap: anywhere; }
.figuras-par { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 8px; align-items: start; }
.figuras-coluna { margin: 0; min-width: 0; }
.figuras-coluna figcaption { font-size: 12px; color: var(--muted, #5b6370); margin-bottom: 4px; }
.figuras-caixa { max-height: 85vh; overflow: auto; border: 1px solid var(--border, #d9dde3); background: #fff; }
.figuras-caixa img { display: block; max-width: 100%; height: auto; }
.figuras-vazio { margin: 0; padding: 8px 0; font-size: 12px; color: var(--muted, #5b6370); }
.visor { position: fixed; inset: 0; z-index: 1000; display: flex; flex-direction: column; background: var(--bg, #fff); color: var(--text, #1a1d21); }
.visor[hidden] { display: none; }
.visor-cabecalho { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; padding: 8px 12px; border-bottom: 1px solid var(--border, #d9dde3); background: var(--surface, #f5f6f8); }
.visor-titulo { font-size: 14px; margin: 0; flex: 1 1 240px; overflow-wrap: anywhere; }
.visor-controlos { display: flex; gap: 6px; }
.visor-legenda { margin: 0; font-size: 12px; color: var(--muted, #5b6370); }
.visor-cabecalho button, .visor-cabecalho a { font: inherit; font-size: 13px; color: inherit; }
.visor-cabecalho button { background: var(--bg, #fff); border: 1px solid var(--border, #d9dde3); color: var(--text, #1a1d21); padding: 4px 10px; border-radius: 6px; cursor: pointer; }
.visor-controlos button[aria-current="true"] { background: var(--accent, #1f4fbf); border-color: var(--accent, #1f4fbf); color: #fff; font-weight: 600; }
.visor-area { flex: 1 1 auto; min-height: 0; overflow: auto; }
.visor-imagem { display: block; max-width: none; max-height: none; height: auto; }
"""

VIEWER_SCRIPT = """<script>
(function () {
  var visor, titulo, controlos, legenda, ficheiro, fechar, area, imagem;
  var imagens = [];
  var indice = 0;
  var escala = 1;
  var ancora = null;

  function elemento(tag, classe) {
    var el = document.createElement(tag);
    if (classe) el.className = classe;
    return el;
  }

  function monta() {
    visor = elemento("div", "visor");
    visor.setAttribute("role", "dialog");
    visor.setAttribute("aria-modal", "true");
    visor.hidden = true;
    titulo = elemento("h2", "visor-titulo");
    controlos = elemento("nav", "visor-controlos");
    controlos.setAttribute("aria-label", "Imagens do item");
    legenda = elemento("p", "visor-legenda");
    ficheiro = elemento("a", "visor-ficheiro");
    ficheiro.target = "_blank";
    ficheiro.rel = "noopener";
    ficheiro.textContent = "Abrir ficheiro";
    fechar = elemento("button", "visor-fechar");
    fechar.type = "button";
    fechar.textContent = "Fechar";
    fechar.addEventListener("click", fecha);
    var cabecalho = elemento("header", "visor-cabecalho");
    cabecalho.append(titulo, controlos, legenda, ficheiro, fechar);
    area = elemento("div", "visor-area");
    imagem = elemento("img", "visor-imagem");
    imagem.addEventListener("load", ajusta);
    area.append(imagem);
    visor.append(cabecalho, area);
    document.body.append(visor);
  }

  function ajusta() {
    if (imagem.naturalWidth) imagem.style.width = imagem.naturalWidth / escala + "px";
  }

  function mostra(n) {
    indice = n;
    var atual = imagens[n];
    imagem.alt = atual.legenda;
    imagem.src = atual.src;
    legenda.textContent = atual.legenda;
    ficheiro.href = atual.src;
    Array.prototype.forEach.call(controlos.children, function (botao, i) {
      if (i === n) botao.setAttribute("aria-current", "true");
      else botao.removeAttribute("aria-current");
    });
    ajusta();
  }

  function abre(link) {
    if (!visor) monta();
    var secao = link.closest(".figuras-item");
    escala = Number(secao.getAttribute("data-escala")) || 1;
    titulo.textContent = secao.getAttribute("data-rotulo") || "";
    ancora = link;
    var ligacoes = Array.prototype.slice.call(secao.querySelectorAll("a[data-ver]"));
    imagens = ligacoes.map(function (a) {
      return { src: a.getAttribute("href"), legenda: a.querySelector("img").alt };
    });
    controlos.textContent = "";
    imagens.forEach(function (imagemDoItem, i) {
      var botao = elemento("button", "visor-controlo");
      botao.type = "button";
      botao.textContent = imagemDoItem.legenda;
      botao.addEventListener("click", function () { mostra(i); });
      controlos.append(botao);
    });
    visor.hidden = false;
    area.scrollTop = 0;
    area.scrollLeft = 0;
    mostra(Math.max(0, ligacoes.indexOf(link)));
    document.addEventListener("keydown", teclas);
    fechar.focus();
  }

  function fecha() {
    visor.hidden = true;
    document.removeEventListener("keydown", teclas);
    if (ancora) ancora.focus();
  }

  function teclas(evento) {
    if (evento.key === "Escape") {
      evento.preventDefault();
      fecha();
    } else if (evento.key === "ArrowRight" || evento.key === "ArrowLeft") {
      evento.preventDefault();
      var proximo = evento.key === "ArrowRight" ? indice + 1 : indice - 1;
      if (proximo >= 0 && proximo < imagens.length) mostra(proximo);
    }
  }

  document.addEventListener("click", function (evento) {
    var ligacao = evento.target.closest ? evento.target.closest(".indice a") : null;
    if (!ligacao) return;
    var alvo = document.getElementById(ligacao.getAttribute("href").slice(1));
    if (alvo && alvo.tagName === "DETAILS") alvo.open = true;
  });

  document.addEventListener("click", function (evento) {
    if (evento.defaultPrevented || evento.button !== 0 || evento.metaKey || evento.ctrlKey || evento.shiftKey || evento.altKey) return;
    var link = evento.target.closest ? evento.target.closest("a[data-ver]") : null;
    if (!link) return;
    evento.preventDefault();
    abre(link);
  });

  function alinha(origem, outra, posicao, total, visivel) {
    var maximoOutra = outra[total] - outra[visivel];
    if (maximoOutra <= 0) return;
    var maximo = origem[total] - origem[visivel];
    var fracao = maximo > 0 ? origem[posicao] / maximo : 0;
    var destino = Math.round(fracao * maximoOutra);
    if (Math.abs(outra[posicao] - destino) > 1) outra[posicao] = destino;
  }

  document.addEventListener("scroll", function (evento) {
    var origem = evento.target;
    if (!origem.hasAttribute || !origem.hasAttribute("data-sincro")) return;
    var par = origem.closest(".figuras-par");
    if (!par) return;
    Array.prototype.forEach.call(par.querySelectorAll("[data-sincro]"), function (outra) {
      if (outra === origem) return;
      alinha(origem, outra, "scrollTop", "scrollHeight", "clientHeight");
      alinha(origem, outra, "scrollLeft", "scrollWidth", "clientWidth");
    });
  }, true);
})();
</script>"""


@dataclass
class Report:
    path: Path
    results: list[Result]
    line: str


@dataclass(frozen=True)
class Shot:
    kind: str
    source: Path


def _escape(value: object) -> str:
    return html.escape(str(value), quote=True)


def _tail(folder: Path) -> str:
    return "/".join(Path(folder).parts[-2:])


def _default_title(antes: Path | None, depois: Path) -> str:
    if antes is None:
        return f"Capturas de {_tail(depois)}"
    return f"{_tail(antes)} -> {_tail(depois)}"


def _size(file: Path) -> tuple[int, int]:
    with Image.open(file) as image:
        return image.size


def _solo(depois: Path, path: str) -> Result:
    return Result(path, False, True, "ausente", None, None, 100.0, None, None, _size(depois / path), None)


def _label(result: Result, comparing: bool) -> str:
    if not comparing:
        return "sem antes para comparar"
    return visual_diff.label(result)


def _results(antes: Path | None, depois: Path) -> list[Result]:
    depois_pngs = visual_diff.pngs(depois)
    if antes is None:
        return [_solo(depois, path) for path in depois_pngs]
    pairs = visual_diff.pair(visual_diff.pngs(antes), depois_pngs)
    found = [
        visual_diff.compare(
            pair.path,
            antes / pair.path if pair.antes else None,
            depois / pair.path if pair.depois else None,
        )
        for pair in pairs
    ]
    return visual_diff.order(found)


def _line(antes: Path | None, results: list[Result]) -> str:
    if antes is None:
        return visual_diff.captures_line(len(results))
    return visual_diff.totals_line(visual_diff.totals(results))


def _check_out(antes: Path | None, depois: Path, out: Path) -> None:
    target = out.resolve()
    for source in (antes, depois):
        if source is None:
            continue
        origin = source.resolve()
        if target == origin or target.is_relative_to(origin) or origin.is_relative_to(target):
            raise ValueError(f"a pasta de saída não pode cruzar a pasta de captura: {out}")
    if out.exists():
        if not out.is_dir():
            raise ValueError(f"a pasta de saída não é uma pasta: {out}")
        if any(out.iterdir()) and not (out / REPORT).is_file():
            raise ValueError(f"a pasta de saída não é um relatório anterior: {out}")


def _shots(antes: Path | None, depois: Path, result: Result) -> list[Shot]:
    shots = []
    if antes is None:
        return [Shot("depois", depois / result.path)]
    if result.antes:
        shots.append(Shot("antes", antes / result.path))
    if result.depois:
        shots.append(Shot("depois", depois / result.path))
    return shots


def _copy_name(result_path: str, kind: str) -> str:
    return (Path(result_path).with_suffix("").as_posix()) + f".{kind}.png"


def _write_images(out: Path, antes: Path | None, depois: Path, results: list[Result]) -> dict[str, list[tuple[str, str]]]:
    written: dict[str, list[tuple[str, str]]] = {}
    for result in results:
        if result.status in HIDDEN:
            continue
        items = []
        for shot in _shots(antes, depois, result):
            name = _copy_name(result.path, shot.kind)
            target = out / IMAGES / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(shot.source, target)
            items.append((shot.kind, f"{IMAGES}/{name}"))
        if result.diff is not None:
            name = _copy_name(result.path, "diff")
            target = out / IMAGES / name
            target.parent.mkdir(parents=True, exist_ok=True)
            result.diff.save(target)
            items.append(("diff", f"{IMAGES}/{name}"))
        written[result.path] = items
    return written


def _caption(kind: str) -> str:
    return {"antes": "Antes", "depois": "Depois", "diff": "Diff"}[kind]


def _href(path: str) -> str:
    return _escape(quote(path, safe="/"))


def _link(kind: str, href: str, hidden: bool = False, width: int | None = None) -> str:
    attributes = " hidden" if hidden else ""
    style = f' style="width: {width}px"' if width is not None else ""
    return (
        f'<a href="{_href(href)}" title="Abrir em tamanho real" data-ver{attributes}>'
        f'<img loading="lazy" alt="{_caption(kind)}" src="{_href(href)}"{style}></a>'
    )


def _figure(kind: str, href: str, width: int | None) -> str:
    caption = _caption(kind)
    return f'<figure class="figuras-coluna"><figcaption>{caption}</figcaption><div class="figuras-caixa" data-sincro>{_link(kind, href, width=width)}</div></figure>'


def _column(kind: str, href: str | None, width: int | None) -> str:
    if href is None:
        return f'<div class="figuras-coluna"><p class="figuras-vazio">sem {_caption(kind).lower()}</p></div>'
    return _figure(kind, href, width)


def _real_width(size: tuple[int, int] | None, scale: int) -> int | None:
    return None if size is None else size[0] // scale


def _grid(images: list[tuple[str, str]], result: Result, scale: int) -> str:
    by_kind = dict(images)
    antes = _column("antes", by_kind.get("antes"), _real_width(result.size_antes, scale))
    depois = _column("depois", by_kind.get("depois"), _real_width(result.size_depois, scale))
    pair = f'<div class="figuras-par">{antes}{depois}</div>'
    diff = _link("diff", by_kind["diff"], True) if "diff" in by_kind else ""
    return pair + diff


def _item_html(result: Result, label: str, note: str | None, images: list[tuple[str, str]], scale: int, index: int) -> str:
    title = f"{result.path} · {label}"
    opened = " open" if index < SHOWN_FIRST_OPEN else ""
    note_html = f'<p class="nota">{_escape(note)}</p>' if note else ""
    grid = _grid(images, result, scale)
    return (
        f'<details id="item-{index + 1}"{opened}>'
        f"<summary>{_escape(title)}</summary>"
        f'<div class="body">{note_html}'
        f'<section class="figuras-item" data-rotulo="{_escape(title)}" data-escala="{scale}">'
        f'<div class="figuras-grade">{grid}</div></section>'
        "</div></details>"
    )


def _index(shown: list, hidden: list) -> str:
    links = [
        f'<a href="#item-{number}">{number}. {_escape(item[0].path)}</a>'
        for number, item in enumerate(shown, 1)
    ]
    if hidden:
        links.append(f'<a href="#{REST_ID}">Sem diferenças ({len(hidden)})</a>')
    if len(links) < 2:
        return ""
    return f'<nav class="indice" aria-label="Índice">{"".join(links)}</nav>'


def _html(
    titulo: str,
    antes: Path | None,
    depois: Path,
    line: str,
    scale: int,
    shown: list[tuple[Result, str, str | None, list[tuple[str, str]]]],
    hidden: list[tuple[Result, str]],
    empty: str,
) -> str:
    folders = f"Antes: {_escape(antes)}<br>" if antes is not None else ""
    body = "".join(
        _item_html(result, label, note, images, scale, index)
        for index, (result, label, note, images) in enumerate(shown)
    )
    if not shown:
        body = f"<p>{empty}</p>"
    rest = ""
    if hidden:
        rows = "".join(
            f'<li>{_escape(result.path)}{" · " + _escape(label) if result.status == "residual" else ""}</li>'
            for result, label in hidden
        )
        rest = f'<h2 id="{REST_ID}">Sem diferenças ({len(hidden)})</h2><ul class="rest">{rows}</ul>'
    return (
        "<!doctype html>\n"
        '<html lang="pt-PT">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_escape(titulo)}</title>\n"
        f"<style>{PAGE_STYLE}{FIGURE_STYLE}</style>\n"
        "</head>\n"
        "<body>\n"
        "<main>\n"
        f"<h1>{_escape(titulo)}</h1>\n"
        f'<p class="muted">{folders}Depois: {_escape(depois)}<br>Escala de captura: {scale}x.</p>\n'
        f'<p class="totals">{_escape(line)}</p>\n'
        f"{_index(shown, hidden)}\n"
        f"{body}\n"
        f"{rest}\n"
        "</main>\n"
        f"{VIEWER_SCRIPT}\n"
        "</body>\n"
        "</html>\n"
    )


def _summary(titulo: str, line: str, results: list[Result], notes: dict[str, str], comparing: bool) -> str:
    lines = [f"# {titulo}", "", line]
    if results:
        lines.append("")
    for result in results:
        entry = f"- {result.path} · {_label(result, comparing)}"
        if result.path in notes:
            entry += f" · nota: {notes[result.path]}"
        lines.append(entry)
    return "\n".join(lines) + "\n"


def write_report(
    antes: Path | None,
    depois: Path,
    out: Path,
    *,
    titulo: str | None = None,
    escala: int = 1,
    notas: dict[str, str] | None = None,
) -> Report:
    if escala not in SCALES:
        raise ValueError(f"escala tem de ser 1, 2 ou 3: {escala}")
    antes = Path(antes) if antes is not None else None
    depois = Path(depois)
    out = Path(out)
    _check_out(antes, depois, out)
    notes = notas or {}
    comparing = antes is not None
    titulo = titulo if titulo is not None else _default_title(antes, depois)
    results = _results(antes, depois)
    line = _line(antes, results)

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    written = _write_images(out, antes, depois, results)

    shown = []
    hidden = []
    for result in results:
        if result.status in HIDDEN:
            hidden.append((result, _label(result, comparing)))
            continue
        shown.append((result, _label(result, comparing), notes.get(result.path), written[result.path]))
    empty = "Nenhuma diferença entre as duas pastas." if comparing else "Nenhuma imagem em depois."
    page = _html(titulo, antes, depois, line, escala, shown, hidden, empty)
    (out / REPORT).write_text(page, encoding="utf-8")
    (out / SUMMARY).write_text(_summary(titulo, line, results, notes, comparing), encoding="utf-8")
    return Report(out / REPORT, results, line)
