from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

PIXEL_THRESHOLD = 25
WINDOW = 16
WINDOW_LIMIT = 8
PERCENT_LIMIT = 0.01
FADE_DIVISOR = 10
RED = (255, 0, 0)


@dataclass(frozen=True)
class Pair:
    path: str
    antes: bool
    depois: bool


@dataclass
class Result:
    path: str
    antes: bool
    depois: bool
    status: str
    changed: int | None
    total: int | None
    percent: float
    windowed: int | None
    size_antes: tuple[int, int] | None
    size_depois: tuple[int, int] | None
    diff: Image.Image | None


def pngs(folder: Path | str) -> list[str]:
    root = Path(folder)
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if not name.startswith(".")]
        for name in filenames:
            if name.startswith(".") or Path(name).suffix.lower() != ".png":
                continue
            found.append((Path(dirpath) / name).relative_to(root).as_posix())
    return sorted(found)


def pair(antes: list[str], depois: list[str]) -> list[Pair]:
    left, right = set(antes), set(depois)
    return [Pair(path, path in left, path in right) for path in sorted(left | right)]


def _size(file: Path) -> tuple[int, int]:
    with Image.open(file) as image:
        return image.size


def _load(file: Path) -> np.ndarray:
    with Image.open(file) as image:
        return np.asarray(image.convert("RGBA"), dtype=np.int16)


def _windowed(mask: np.ndarray) -> int:
    height, width = mask.shape
    size = min(WINDOW, width, height)
    table = np.zeros((height + 1, width + 1), dtype=np.int64)
    table[1:, 1:] = mask.astype(np.int64).cumsum(axis=0).cumsum(axis=1)
    rows, cols = height + 1 - size, width + 1 - size
    sums = (
        table[size:, size:]
        - table[:rows, size:]
        - table[size:, :cols]
        + table[:rows, :cols]
    )
    return int(sums.max())


def _diff_image(antes: np.ndarray, mask: np.ndarray) -> Image.Image:
    gray = np.asarray(Image.fromarray(antes.astype(np.uint8)).convert("L"), dtype=np.int16)
    faded = 255 - (255 - gray) // FADE_DIVISOR
    out = np.repeat(faded[:, :, None], 3, axis=2).astype(np.uint8)
    out[mask] = RED
    return Image.fromarray(out)


def compare(path: str, png_antes: Path | None, png_depois: Path | None) -> Result:
    antes_ok = png_antes is not None
    depois_ok = png_depois is not None
    size_antes = _size(png_antes) if antes_ok else None
    size_depois = _size(png_depois) if depois_ok else None
    if not (antes_ok and depois_ok):
        return Result(path, antes_ok, depois_ok, "ausente", None, None, 100.0, None, size_antes, size_depois, None)
    if size_antes != size_depois:
        return Result(path, True, True, "tamanho", None, None, 100.0, None, size_antes, size_depois, None)
    antes = _load(png_antes)
    depois = _load(png_depois)
    mask = np.abs(antes - depois).max(axis=2) > PIXEL_THRESHOLD
    total = size_antes[0] * size_antes[1]
    changed = int(mask.sum())
    if changed == 0:
        return Result(path, True, True, "igual", 0, total, 0.0, 0, size_antes, size_depois, None)
    percent = changed / total * 100
    windowed = _windowed(mask)
    if windowed >= WINDOW_LIMIT or percent >= PERCENT_LIMIT:
        status = "alterado"
    else:
        status = "residual"
    return Result(path, True, True, status, changed, total, percent, windowed, size_antes, size_depois, _diff_image(antes, mask))


def order(results: list[Result]) -> list[Result]:
    return sorted(results, key=lambda result: (-result.percent, result.path))


def totals(results: list[Result]) -> dict:
    return {
        "total": len(results),
        "alteradas": sum(result.status in ("alterado", "tamanho") for result in results),
        "so_antes": sum(result.status == "ausente" and result.antes for result in results),
        "so_depois": sum(result.status == "ausente" and result.depois for result in results),
        "iguais": sum(result.status in ("igual", "residual") for result in results),
    }


def totals_line(totals: dict) -> str:
    return (
        f"{totals['total']} imagem(ns): {totals['alteradas']} alterada(s), "
        f"{totals['so_antes']} só antes, {totals['so_depois']} só depois, "
        f"{totals['iguais']} igual(is)"
    )


def captures_line(n: int) -> str:
    return f"{n} imagem(ns) sem antes para comparar"


def format_percent(percent: float) -> str:
    if percent == 0:
        return "0%"
    if percent < 0.01:
        return "<0,01%"
    return f"{percent:.2f}%".replace(".", ",")


def label(result: Result) -> str:
    if result.status == "igual":
        return "sem diferenças"
    if result.status == "ausente":
        return "só antes" if result.antes else "só depois"
    if result.status == "tamanho":
        width_a, height_a = result.size_antes
        width_d, height_d = result.size_depois
        return f"tamanhos diferentes ({width_a}×{height_a} contra {width_d}×{height_d})"
    word = "alterados" if result.status == "alterado" else "residuais"
    count = f"{result.changed:,}".replace(",", " ")
    return (
        f"{count} px {word} ({format_percent(result.percent)}; "
        f"máx. {result.windowed} numa janela de {WINDOW}×{WINDOW})"
    )


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "-", text) or "relatorio"
