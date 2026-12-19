import json
from pathlib import Path

from unit_diffbase import snapshot_tree
from unit_gate import run_gate


_CHANGED_DURING_GATE = (
    "The checkout changed while the gate ran, so these results do not vouch for it: "
    "run the gate again once nothing edits the checkout."
)


def _receipt_dir(unit_dir):
    return Path(unit_dir) / "receipt"


def receipt_path(unit_dir):
    return _receipt_dir(unit_dir) / "receipt.json"


def receipt_gate_file(unit_dir):
    return _receipt_dir(unit_dir) / "gate" / "gate.md"


def forget_receipt(unit_dir):
    receipt_path(unit_dir).unlink(missing_ok=True)


def write_receipt(unit_dir, checkout, commands, timeout):
    forget_receipt(unit_dir)
    tree = snapshot_tree(checkout)
    data = run_gate(checkout, timeout, str(_receipt_dir(unit_dir) / "gate"), commands,
                    after_commands=lambda: _CHANGED_DURING_GATE if snapshot_tree(checkout) != tree else None)
    receipt = {"tree": tree, "commands": commands, "red": data["red"]}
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


def gate_state(unit_dir, checkout, commands):
    try:
        receipt = json.loads(receipt_path(unit_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "not run"
    if not isinstance(receipt, dict):
        return "not run"
    if receipt_passes(unit_dir, checkout, commands):
        return "green"
    if receipt.get("commands") != commands or receipt.get("tree") != snapshot_tree(checkout):
        return "stale"
    return "red"
