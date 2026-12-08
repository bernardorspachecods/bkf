import json
import os
import time
from pathlib import Path

from unit_cell import cell_config
from unit_cell_template import open_cell
from unit_diffbase import snapshot_tree
from unit_gate import run_gate


def _receipt_dir(unit_dir):
    return Path(unit_dir) / "receipt"


def receipt_path(unit_dir):
    return _receipt_dir(unit_dir) / "receipt.json"


def receipt_gate_file(unit_dir):
    return _receipt_dir(unit_dir) / "gate" / "gate.md"


def forget_receipt(unit_dir):
    receipt_path(unit_dir).unlink(missing_ok=True)


def _base_tree(unit_dir):
    path = Path(unit_dir) / "base"
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8").strip() or None


def run_unit_gate(unit_dir, checkout, timeout, out, commands):
    base = _base_tree(unit_dir)
    if base is None or cell_config(checkout, base) is None:
        return run_gate(checkout, timeout, out, commands)
    tree = snapshot_tree(checkout)
    with open_cell(checkout, tree, base, out, prefix="bkf-gate") as (cell, tag):
        notes = [
            "The commands ran in cell {0} from template {1}, not on the host.".format(cell.name, tag),
            "The cell holds the tree of the checkout named above, uncommitted edits included.",
        ]

        def execute(command, seconds, log_path):
            started = time.monotonic()
            exit_code = cell.run_wait(command, log_path, seconds)
            elapsed = time.monotonic() - started
            return {
                "command": command,
                "exit_code": exit_code,
                "timed_out": exit_code == 124 and elapsed >= seconds,
                "seconds": elapsed,
                "log": os.path.basename(log_path),
            }

        return run_gate(checkout, timeout, out, commands, notes=notes, execute=execute)


def write_receipt(unit_dir, checkout, commands, timeout):
    forget_receipt(unit_dir)
    data = run_unit_gate(unit_dir, checkout, timeout, str(_receipt_dir(unit_dir) / "gate"), commands)
    receipt = {"tree": snapshot_tree(checkout), "commands": commands, "red": data["red"]}
    receipt_path(unit_dir).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return data


def receipt_passes(unit_dir, checkout, commands):
    try:
        receipt = json.loads(receipt_path(unit_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(receipt, dict):
        return False
    red = receipt.get("red")
    return (type(red) is int and red == 0 and receipt.get("commands") == commands
            and receipt.get("tree") == snapshot_tree(checkout))
