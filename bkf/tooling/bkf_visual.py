from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import bkf_common
import bkf_help
import bkf_store
import visual_diff
import visual_notes
import visual_report


VERSION = 1
SIDES = ("antes", "depois")
SCALES = (1, 2, 3)
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
SCALE_FILE = ".scale"
REPORT_FOLDER = "report"
TOP_KEYS = frozenset({"version", "targets"})
TARGET_KEYS = frozenset({"capture", "scale"})


class VisualError(Exception):
    def __init__(self, message: str, status: int = 2) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Target:
    name: str
    capture: str
    scale: int


HAND_OVER = "next: hand over only the relatorio.html path above, never loose images, a PDF or a montage of your own"
FOLDER_MODE = "capture however the repository can and use the folder mode: bkf visual report --antes DIR --depois DIR"
PROCEDURE = (
    "Show a change people see: capture antes from the base, capture depois when the change is done, then report.\n"
    "Run the antes capture from a second worktree at the base (git worktree add --detach, then bkf prepare), so it "
    "does not hold up the first edit. The default folder is one per worktree, so give both captures and the report "
    "the same --dir.\n"
    "Hand over only the relatorio.html path the report prints.\n"
    f"When bkf.json turns visual off, {FOLDER_MODE}.\n"
    "An agent whose sandbox cannot write the state folder passes --dir inside its worktree."
)


def build_parser() -> argparse.ArgumentParser:
    parser = bkf_help.GroupParser(
        prog="bkf visual",
        description="Capture before and after screenshots and write the report of what changed.",
        epilog=PROCEDURE,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="{capture,report}")

    capture = commands.add_parser("capture", help="run the repository's capture commands")
    capture.add_argument("side", choices=SIDES, help="antes before the change, depois after it")
    capture.add_argument("--target", action="append", metavar="NAME", help="a target to capture (default: all)")
    capture.add_argument("--dir", metavar="DIR", help="the base folder of the captures")

    report = commands.add_parser("report", help="write the report of a target or of two folders")
    report.add_argument("--target", action="append", metavar="NAME", help="a target to report (default: all)")
    report.add_argument("--titulo", metavar="T", help="the report title (one target only)")
    report.add_argument("--notas", metavar="FILE", help="a notes file (JSON, version 1)")
    report.add_argument("--dir", metavar="DIR", help="the base folder of the captures")
    report.add_argument("--depois", metavar="DIR", help="compare this folder with --antes, with no declaration")
    report.add_argument("--antes", metavar="DIR", help="the folder before the change (folder mode)")
    report.add_argument("--escala", type=int, choices=SCALES, help="the scale of the folders (folder mode)")
    report.add_argument("--out", metavar="DIR", help="the output folder (folder mode)")
    return parser


def _git_root() -> Path:
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise VisualError("not inside a git repository")
    return Path(result.stdout.strip())


def _unknown(name: str, where: str, section: dict, allowed: frozenset[str]) -> None:
    extra = sorted(set(section) - allowed)
    if extra:
        raise VisualError(f"{name}: {where} has an unknown key: {extra[0]}; "
                          f"the keys are {', '.join(sorted(allowed))}")


def _target(name: str, key: str, spec: object) -> Target:
    if not NAME_RE.fullmatch(key):
        raise VisualError(f"{name}: visual.targets: target name {key!r} must match [a-z0-9][a-z0-9-]*")
    where = f"visual.targets.{key}"
    if not isinstance(spec, dict):
        raise VisualError(f"{name}: {where} must be an object")
    _unknown(name, where, spec, TARGET_KEYS)
    capture = spec.get("capture")
    if not isinstance(capture, str) or not capture.strip():
        raise VisualError(f"{name}: {where}.capture must be a non-empty string")
    scale = spec.get("scale", 1)
    if type(scale) is not int or scale not in SCALES:
        raise VisualError(f"{name}: {where}.scale must be 1, 2 or 3")
    return Target(key, capture, scale)


def _declared(root: Path) -> dict[str, Target]:
    name = bkf_common.DECLARATION_NAME
    path = root / name
    if not os.path.lexists(path):
        raise VisualError(f"{name}: no visual section in {root}")
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VisualError(f"{name} cannot be read as JSON: {exc}") from None
    if not isinstance(settings, dict):
        raise VisualError(f"{name} must hold a JSON object")
    if "visual" not in settings:
        raise VisualError(f"{name}: no visual section")
    try:
        reason = bkf_common.off_reason(settings, "visual")
        section = bkf_common.section(settings, "visual")
    except ValueError as exc:
        raise VisualError(str(exc)) from None
    if reason is not None:
        raise VisualError(f"{name}: the repository turned visual off: {reason}; {FOLDER_MODE}")
    if not isinstance(section, dict):
        raise VisualError(f"{name}: visual must be an object")
    _unknown(name, "visual", section, TOP_KEYS)
    version = section.get("version")
    if type(version) is not int or version != VERSION:
        raise VisualError(f"{name}: visual.version must be {VERSION}")
    targets = section.get("targets")
    if not isinstance(targets, dict) or not targets:
        raise VisualError(f"{name}: visual.targets must be a non-empty object")
    return {key: _target(name, key, spec) for key, spec in targets.items()}


def _selected(declared: dict[str, Target], names: list[str] | None) -> list[Target]:
    if not names:
        return list(declared.values())
    unknown = [name for name in names if name not in declared]
    if unknown:
        raise VisualError(f"no target named {unknown[0]!r} in visual.targets")
    return [declared[name] for name in dict.fromkeys(names)]


def _base(args: argparse.Namespace, environ: Mapping[str, str]) -> Path:
    if args.dir is not None:
        return Path(args.dir).absolute()
    try:
        root = _git_root()
    except VisualError:
        raise VisualError("not inside a git repository: pass --dir DIR or --out DIR") from None
    return bkf_store.store_dir(environ) / "visual" / bkf_store.repo_key(str(root.resolve()))


def _capture_target(root: Path, base: Path, side: str, target: Target, environ: Mapping[str, str]) -> tuple[int, Path]:
    folder = base / side / target.name
    try:
        if folder.is_symlink() or folder.is_file():
            folder.unlink()
        elif folder.is_dir():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
    except OSError as exc:
        raise VisualError(f"cannot write {folder}: {exc.strerror}; pass --dir inside your worktree", 1) from None
    environment = {**environ, "BKF_VISUAL_DIR": str(folder), "BKF_VISUAL_SIDE": side}
    completed = subprocess.run(["bash", "-c", target.capture], cwd=root, env=environment, check=False)
    if completed.returncode != 0:
        raise VisualError(f"the capture exited with status {completed.returncode}", 1)
    count = len(visual_diff.pngs(folder))
    if count == 0:
        raise VisualError(f"the capture wrote no PNG in {folder}", 1)
    (folder / SCALE_FILE).write_text(f"{target.scale}\n", encoding="utf-8")
    return count, folder


def _capture(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    root = _git_root()
    targets = _selected(_declared(root), args.target)
    base = _base(args, environ)
    status = 0
    for target in targets:
        try:
            count, folder = _capture_target(root, base, args.side, target, environ)
        except VisualError as exc:
            print(f"bkf visual: {target.name}: {exc}", file=sys.stderr)
            status = 1
            continue
        print(f"{target.name}: {count} imagem(ns) em {folder}")
    if status == 0:
        print(f"next: {_next_step(args.side, base, args.target)}")
    return status


def _next_step(side: str, base: Path, targets: list[str] | None) -> str:
    chosen = "".join(f" --target {name}" for name in dict.fromkeys(targets or []))
    if side == "antes":
        return f"make the change, then bkf visual capture depois --dir {base}{chosen}"
    return f"bkf visual report --dir {base}{chosen}"


def _scale(folder: Path) -> int:
    path = folder / SCALE_FILE
    if not path.is_file():
        return 1
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except ValueError:
        raise VisualError(f"{path} does not hold a scale", 1) from None


def _repo_name(root: Path) -> str:
    main = bkf_store.git_repo(root)
    if main is None:
        raise VisualError("cannot find the main checkout of the repository", 1)
    return Path(main).name


def _report_targets(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    root = _git_root()
    chosen = _selected(_declared(root), args.target)
    if (args.titulo is not None or args.notas is not None) and len(chosen) != 1:
        raise VisualError("--titulo and --notas need exactly one --target")
    notes = visual_notes.load(args.notas) if args.notas is not None else None
    base = _base(args, environ)
    repo = _repo_name(root)
    status = 0
    for target in chosen:
        depois = base / "depois" / target.name
        if not depois.is_dir():
            print(f"bkf visual: {target.name}: no depois capture in {depois}", file=sys.stderr)
            status = 1
            continue
        antes = base / "antes" / target.name
        titulo = args.titulo if args.titulo is not None else f"{repo} · {target.name}"
        report = visual_report.write_report(
            antes if antes.is_dir() else None,
            depois,
            base / REPORT_FOLDER / target.name,
            titulo=titulo,
            escala=_scale(depois),
            notas=notes,
        )
        print(report.line)
        print(f"Relatório em {report.path}")
    if status == 0:
        print(HAND_OVER)
    return status


def _folder(path: Path, option: str) -> None:
    if not path.is_dir():
        raise VisualError(f"{option} is not a folder: {path}")


def _folder_name(folders: list[Path]) -> str:
    return "__".join(visual_diff.slug("/".join(folder.parts[-2:])) for folder in folders)


def _report_folder(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    depois = Path(args.depois).absolute()
    antes = Path(args.antes).absolute() if args.antes is not None else None
    _folder(depois, "--depois")
    if antes is not None:
        _folder(antes, "--antes")
    notes = visual_notes.load(args.notas) if args.notas is not None else None
    if args.out is not None:
        out = Path(args.out).absolute()
    else:
        base = _base(args, environ)
        folders = [folder for folder in (antes, depois) if folder is not None]
        name = visual_diff.slug(args.titulo) if args.titulo is not None else _folder_name(folders)
        out = base / REPORT_FOLDER / name
    report = visual_report.write_report(
        antes,
        depois,
        out,
        titulo=args.titulo,
        escala=1 if args.escala is None else args.escala,
        notas=notes,
    )
    print(report.line)
    print(f"Relatório em {report.path}")
    print(HAND_OVER)
    return 0


def _report(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    if args.depois is None:
        if args.antes is not None or args.out is not None or args.escala is not None:
            raise VisualError("--antes, --out and --escala need --depois")
        return _report_targets(args, environ)
    if args.target is not None:
        raise VisualError("--target cannot be used with --depois")
    return _report_folder(args, environ)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    try:
        if args.command == "capture":
            return _capture(args, os.environ)
        return _report(args, os.environ)
    except VisualError as exc:
        print(f"bkf visual: {exc}", file=sys.stderr)
        return exc.status
    except ValueError as exc:
        print(f"bkf visual: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
