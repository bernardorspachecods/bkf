import hashlib
import json
import os
import shlex
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from enum import Enum
from fcntl import LOCK_EX, LOCK_NB, LOCK_SH, flock
from pathlib import Path
from typing import IO, Any

import bkf_store
from unit_errors import RunError

WAVE_NAMES_FILE = "units.txt"
_LOCK_FILE = "check.lock"
_CHECK_RECORD = "check"
_ENDED = "ended"
_INTEGRATED_SINCE_CHECK = "integrated-since-check"


class WaveState(Enum):
    UNCHECKED = "unchecked"
    RUNNING = "running"
    INTERRUPTED = "interrupted"
    RED = "red"
    GREEN = "green"


SETTLE_WAVE = {
    WaveState.UNCHECKED: "run {0}",
    WaveState.RUNNING: "wait for its check to end and, if it does not end green, run {0}",
    WaveState.INTERRUPTED: "run {0}",
    WaveState.RED: "fix what it found, then run {0}",
}


def unit_command(action: str, brief: Path, *flags: str, directory: str | None = None) -> str:
    command = ["bkf unit", action, shlex.quote(str(brief)), *flags]
    if directory is not None:
        command.extend(["--dir", shlex.quote(directory)])
    return " ".join(command)


def fix_while_ahead(check: str) -> str:
    return ("before the next wave is integrated, fix what the check or your review found: a small defect yourself in "
            "this checkout, anything else as a unit launched alone, which works in this checkout; then run {0} in a "
            "background Bash call; leave the units already running alone, unless the defect makes their work useless"
            .format(check))


def finish_integration(wave_name: str, briefs: list[Path], conflicted: Path | None, directory: str | None = None) -> str:
    command = ["bkf unit wave", *(shlex.quote(str(brief)) for brief in briefs)]
    if directory is not None:
        command.extend(["--dir", shlex.quote(directory)])
    rerun = "run " + " ".join([*command, "--name", wave_name])
    if conflicted is None:
        return rerun
    if (conflicted / "conflicts.txt").is_file():
        review = "git diff $(cat {0}/marked) -- $(cat {0}/conflicts.txt)".format(conflicted)
    else:
        review = "git diff $(cat {0}/marked) (git named no conflicted file)".format(conflicted)
    return ("resolve the markers keeping what both briefs ask, read {0} yourself against both briefs, then {1}"
            .format(review, rerun))


def _step(state: WaveState, unfinished: str | None, check: str, unbegun: list[str]) -> str:
    if unfinished is not None:
        return unfinished
    if state is WaveState.RED:
        return fix_while_ahead(check)
    begin = "its check is running" if state is WaveState.RUNNING else (
        "start {0} in a background Bash call".format(check))
    if unbegun:
        rest = ("review the units that handed back and, within any limit the plan sets, launch in a background Bash "
                "call every unit whose Receives this checkout already has, whatever its wave (not begun: {0}); end "
                "your turn only when neither is left".format(", ".join(unbegun)))
    else:
        rest = "review the units that handed back; no brief is left to launch; then end your turn"
    return ("{0}; it holds only the next integration, never a launch: {1}, and integrate what passed once this check "
            "is green".format(begin, rest))


def own_worktree_reason(state: WaveState | None, others: list[dict[str, Any]]) -> str | None:
    in_checkout = [unit["name"] for unit in others if not unit["worktree"]]
    if in_checkout:
        return "{0} still open in this checkout".format(", ".join(in_checkout))
    if state in (WaveState.UNCHECKED, WaveState.RUNNING, WaveState.INTERRUPTED):
        return "the wave integrated last is {0}, not green".format(state.value)
    if others and state is not WaveState.RED:
        return "{0} still open in a worktree".format(", ".join(unit["name"] for unit in others))
    return None


def worktree_owner(unit_dir: Path) -> Path:
    return unit_dir / "worktree-checkout"


LAUNCH_LOCK = "launch-lock"


def _launch_index(environ: Mapping[str, str]) -> Path:
    return bkf_store.store_dir(environ) / "launching"


@contextmanager
def launch_lock(unit_dir: Path, checkout: str) -> Iterator[None]:
    owner = worktree_owner(unit_dir)
    launcher = owner.read_text(encoding="utf-8").rstrip("\n") if owner.is_file() else checkout
    lock = unit_dir.resolve() / LAUNCH_LOCK
    index = _launch_index(os.environ)
    link = index / hashlib.sha1(str(lock).encode()).hexdigest()
    with lock.open("a", encoding="utf-8") as handle:
        flock(handle, LOCK_EX)
        lock.write_text(f"{Path(launcher).resolve()}\n", encoding="utf-8")
        index.mkdir(parents=True, exist_ok=True)
        link.unlink(missing_ok=True)
        link.symlink_to(lock)
        try:
            yield
        finally:
            link.unlink(missing_ok=True)


def launching_units(environ: Mapping[str, str]) -> list[tuple[Path, Path]]:
    found = []
    for link in sorted(_launch_index(environ).glob("*")):
        try:
            with link.open(encoding="utf-8") as handle:
                try:
                    flock(handle, LOCK_SH | LOCK_NB)
                except BlockingIOError:
                    found.append((link.resolve().parent, Path(handle.read().rstrip("\n"))))
        except FileNotFoundError:
            continue
    return found


def wave_finished(units_dir: Path, names: list[str]) -> bool:
    return all((units_dir / name / "pre-integration").exists() and not worktree_owner(units_dir / name).is_file()
               for name in names)


def _unfinished_integration(wave_dir: Path, briefs: Path, directory: str | None) -> str | None:
    units_dir = wave_dir.parent
    names = (wave_dir / WAVE_NAMES_FILE).read_text(encoding="utf-8").splitlines()
    if wave_finished(units_dir, [name for name in names if not (units_dir / name / "discarded").exists()]):
        return None
    marked = [units_dir / name for name in names if (units_dir / name / "marked").is_file()]
    return finish_integration(wave_dir.name, [briefs / (name + ".md") for name in names],
                              marked[-1] if marked else None, directory)


def briefs_not_begun(units_dir: Path, briefs: Path) -> list[str]:
    return sorted(brief.stem for brief in briefs.glob("*.md") if not (units_dir / brief.stem).is_dir())


def step_ahead(wave_dir: Path, state: WaveState, briefs: Path, directory: str | None = None) -> str:
    return _step(state, _unfinished_integration(wave_dir, briefs, directory),
                 unit_command("check", briefs / (wave_dir.name + ".md"), "--apart", directory=directory),
                 briefs_not_begun(wave_dir.parent, briefs))


def is_wave_unit(unit_dir: Path) -> bool:
    return (Path(unit_dir) / WAVE_NAMES_FILE).is_file()


def latest_round(unit_dir: Path) -> tuple[int, Path | None]:
    rounds = Path(unit_dir) / "rounds"
    if not rounds.is_dir():
        return 0, None
    return max(((int(path.name), path) for path in rounds.iterdir() if path.is_dir() and path.name.isdecimal()),
               default=(0, None))


def record_check_start(round_dir: Path) -> None:
    (Path(round_dir) / _CHECK_RECORD).write_text("began\n", encoding="utf-8")


def record_check_end(round_dir: Path) -> None:
    (Path(round_dir) / _CHECK_RECORD).write_text(_ENDED + "\n", encoding="utf-8")


def integrated_since_check(unit_dir: Path) -> Path:
    return Path(unit_dir) / _INTEGRATED_SINCE_CHECK


@contextmanager
def _no_check_starting(unit_dir: Path) -> Iterator[None]:
    descriptor = os.open(unit_dir, os.O_RDONLY)
    try:
        flock(descriptor, LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _take(handle: IO[str]) -> bool:
    try:
        flock(handle, LOCK_EX | LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def check_lock(unit_dir: Path) -> Iterator[None]:
    unit_dir = Path(unit_dir)
    with (unit_dir / _LOCK_FILE).open("a") as handle:
        with _no_check_starting(unit_dir):
            if not _take(handle):
                raise RunError("{0} is already being checked: wait for that check to end".format(unit_dir.name))
        yield


def _is_being_checked(unit_dir: Path) -> bool:
    try:
        handle = (unit_dir / _LOCK_FILE).open("r")
    except FileNotFoundError:
        return False
    with handle:
        return not _take(handle)


def _text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None


def _red_commands(round_dir: Path) -> int | None:
    text = _text(round_dir / "gate" / "gate.json")
    if text is None:
        return None
    try:
        return json.loads(text)["red"]
    except ValueError:
        return None


def _state_of_round_without_record(round_dir: Path, verdict: str | None) -> WaveState:
    red = _red_commands(round_dir)
    if red:
        return WaveState.RED
    if red is None and verdict is None:
        return WaveState.INTERRUPTED
    return WaveState.GREEN


def _ended_state(unit_dir: Path) -> WaveState:
    _, round_dir = latest_round(unit_dir)
    if round_dir is None or integrated_since_check(unit_dir).exists():
        return WaveState.UNCHECKED
    record = _text(round_dir / _CHECK_RECORD)
    if record not in (None, _ENDED):
        return WaveState.INTERRUPTED
    verdict = _text(round_dir / "verdict")
    if verdict in ("back", "escalate"):
        return WaveState.RED
    return _state_of_round_without_record(round_dir, verdict) if record is None else WaveState.GREEN


def wave_state(unit_dir: Path) -> WaveState:
    unit_dir = Path(unit_dir)
    with _no_check_starting(unit_dir):
        return WaveState.RUNNING if _is_being_checked(unit_dir) else _ended_state(unit_dir)


def _integration_time(wave_dir: Path) -> tuple[int, int] | None:
    names_file = wave_dir / WAVE_NAMES_FILE
    evidence = (wave_dir.parent / name / "pre-integration" for name in names_file.read_text("utf-8").splitlines())
    times = [path.stat().st_mtime_ns for path in evidence if path.exists()]
    if not times:
        return None
    later_wave_wins_a_shared_unit = names_file.stat().st_mtime_ns
    return max(times), later_wave_wins_a_shared_unit


def last_integrated_wave(units_dir: Path, excluding: str | None = None) -> Path | None:
    units_dir = Path(units_dir)
    if not units_dir.is_dir():
        return None
    waves = ((_integration_time(path), path) for path in units_dir.iterdir()
             if path.name != excluding and is_wave_unit(path))
    return max(((time, path) for time, path in waves if time is not None), default=(None, None))[1]


def unsettled_wave(units_dir: Path, excluding: str | None = None) -> tuple[Path, WaveState] | None:
    wave = last_integrated_wave(units_dir, excluding)
    if wave is None or (state := wave_state(wave)) is WaveState.GREEN:
        return None
    return wave, state


def unit_folders(units_dir: Path) -> list[Path]:
    if not units_dir.is_dir():
        return []
    return sorted(child for child in units_dir.iterdir() if child.is_dir())


def _receipt(unit: Path) -> str | None:
    try:
        data = json.loads((unit / "receipt" / "receipt.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    red = data.get("red") if isinstance(data, dict) else None
    if isinstance(red, bool) or not isinstance(red, int):
        return None
    if red == 0:
        return "pass"
    if red > 0:
        return "fail"
    return None


def _verdict(round_folder: Path | None) -> str | None:
    if round_folder is None:
        return None
    try:
        text = (round_folder / "verdict").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    return text or None


def _has_text(path: Path) -> bool:
    try:
        return bool(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False


def _changed_nothing(round_folder: Path | None) -> bool:
    if round_folder is None:
        return False
    try:
        return (round_folder / "diff.patch").stat().st_size == 0
    except FileNotFoundError:
        return False


def unit_report(unit: Path) -> dict[str, Any]:
    round_number, round_folder = latest_round(unit)
    return {
        "name": unit.name,
        "begun": (unit / "base").exists(),
        "worktree": worktree_owner(unit).exists(),
        "receipt": _receipt(unit),
        "round": round_number,
        "verdict": _verdict(round_folder),
        "changed_nothing": _changed_nothing(round_folder),
        "integrated": (unit / "pre-integration").exists(),
        "conflicts": _has_text(unit / "conflicts.txt"),
        "discarded": (unit / "discarded").exists(),
    }


def is_done(unit: dict[str, Any]) -> bool:
    return unit["integrated"] or (unit["verdict"] == "pass" and (unit["changed_nothing"] or not unit["worktree"]))


def open_units(units_dir: Path) -> list[dict[str, Any]]:
    reports = (unit_report(unit) for unit in unit_folders(units_dir) if not is_wave_unit(unit))
    return [report for report in reports if report["begun"] and not is_done(report) and not report["discarded"]]
