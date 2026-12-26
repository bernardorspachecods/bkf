from __future__ import annotations

import contextlib
import io
import importlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from validate_bundle import Validator

STATE_DIR = Path.home() / ".agent-hooks" / "state"
MAX_BLOCKS = 1
STATE_MAX_AGE = 14 * 24 * 3600
REASON_LIMIT = 2500
LOG_PREFIX = re.compile(r"^\s*([if])(-?)\s*:", re.IGNORECASE)
PASTE_TAG = re.compile(r"^[ \t]*</?pasted_content\b[^>\n]*>[ \t]*\n?|</?pasted_content\b[^>\n]*>", re.MULTILINE)
PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$|^\*\*\* Move to: (.+)$", re.MULTILINE)
EVENTS = {"record", "snapshot", "last", "log", "stop", "guard", "warnings", "tabname", "context", "comments", "merge", "orient", "pane", "prod"}
TITLE_TAIL_BYTES = 2_000_000
TAB_NAME_LIMIT = 80
STOP_HEADER = "BKF check failed for files changed in this session. Fix these before finishing:"
COMMENTS_PER_FILE = 10
COMMENTS_TOTAL = 20
COMMENTS_LIMIT = REASON_LIMIT // 2
CHECK_ERROR_LIMIT = 300


def _failure_message(event: str, exc: Exception) -> str:
    detail = " ".join(str(exc).split()) or "no details"
    message = f"bkf hook {event} failed: {type(exc).__name__}: {detail}"
    if len(message) > 300:
        message = message[:299] + "…"
    return message


def report_failure(event: str, exc: Exception, fields: dict | None = None) -> None:
    message = _failure_message(event, exc)
    payload = {"systemMessage": message}
    payload.update(fields or {})
    payload["systemMessage"] = message
    print(json.dumps(payload, ensure_ascii=False))
    print(message, file=sys.stderr)


def is_agy(data: dict) -> bool:
    return "hookEventName" in data or "conversationId" in data or "toolCall" in data


def _session_id(data: dict) -> str:
    raw = data.get("conversationId") if is_agy(data) else data.get("session_id")
    return raw if isinstance(raw, str) else ""


def _prompt(data: dict) -> object:
    return data.get("lastUserInput") if is_agy(data) else data.get("prompt")


def _transcript_path(data: dict) -> object:
    return data.get("transcriptPath") if is_agy(data) else data.get("transcript_path")


def _prompt_kind(prompt: object) -> str | None:
    if not isinstance(prompt, str):
        return None
    match = LOG_PREFIX.match(prompt)
    return match.group(1).lower() if match else None


def _probe(event: str) -> None:
    if event == "guard":
        importlib.import_module("private_guard")
        importlib.import_module("read_guard")
        importlib.import_module("launch_guard")
        importlib.import_module("git_guard")
        importlib.import_module("merge_guard")
        importlib.import_module("background_limit")
        importlib.import_module("verify_guard")
        importlib.import_module("stop_guard")
    elif event == "log":
        importlib.import_module("log_entry")
    elif event == "context":
        importlib.import_module("context_hook")
    elif event == "comments":
        importlib.import_module("comments_hook")
    elif event == "merge":
        importlib.import_module("merge_hook")
    elif event == "orient":
        importlib.import_module("orient")
    elif event == "pane":
        importlib.import_module("pane_state")
    elif event == "prod":
        importlib.import_module("bkf_prod")
    elif event == "stop":
        for module in ("generate_inventory", "validate_bundle", "bkf_common", "navigation_map", "background_limit"):
            importlib.import_module(module)
    elif event not in {"record", "snapshot", "last", "warnings", "tabname"}:
        raise ValueError(f"unknown event {event!r}")
    print(json.dumps({"probe": "ok"}, separators=(",", ":")))


def _denies(output: dict | None) -> bool:
    if output is None:
        return False
    return output.get("hookSpecificOutput", output).get("permissionDecision", output.get("decision")) == "deny"


def _state(session_id: str, suffix: str, state_dir: Path | None = None) -> Path:
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "unknown")
    return (state_dir or STATE_DIR) / f"{name}.{suffix}"


def _git(repo: Path, *args: str) -> bytes | None:
    try:
        result = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout


def _repo(cwd: str | Path) -> Path | None:
    found = _git(Path(cwd), "rev-parse", "--show-toplevel")
    if found is None:
        return None
    return Path(os.fsdecode(found.rstrip(b"\r\n"))).resolve()


def _snapshot(repo: Path) -> dict | None:
    status = _git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status is None:
        return None
    entries = status.split(b"\0")
    paths: list[str] = []
    index = 0
    while index < len(entries) and entries[index]:
        entry = entries[index]
        paths.append(os.fsdecode(entry[3:]))
        if entry[:2].find(b"R") >= 0 or entry[:2].find(b"C") >= 0:
            index += 1
            if index < len(entries) and entries[index]:
                paths.append(os.fsdecode(entries[index]))
        index += 1
    paths = list(dict.fromkeys(paths))
    if len(paths) > 2000:
        return None

    files: dict[str, str | None] = {}
    existing: list[str] = []
    for path in paths:
        target = repo / path
        if target.exists() or target.is_symlink():
            existing.append(path)
        else:
            files[path] = None
    if existing:
        hashes = _git(repo, "hash-object", "--", *existing)
        values = hashes.splitlines() if hashes is not None else []
        if hashes is None or len(values) != len(existing):
            return None
        files.update({path: os.fsdecode(value) for path, value in zip(existing, values)})
    head_output = _git(repo, "rev-parse", "HEAD")
    head = os.fsdecode(head_output.rstrip(b"\r\n")) if head_output is not None else None
    return {"repo": str(repo), "head": head, "files": files}


def _in_repo(path: Path, repo: Path) -> bool:
    directory = path if path.is_dir() else path.parent
    while not directory.is_dir() and directory != directory.parent:
        directory = directory.parent
    return _repo(directory) == repo


def snapshot(data: dict, state_dir: Path | None = None) -> None:
    target = _state(_session_id(data), "base.json", state_dir)
    if target.exists():
        return
    repo = _repo(data.get("cwd") or ".")
    current = _snapshot(repo) if repo is not None else None
    if current is None:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(current, sort_keys=True) + "\n")


def _baseline_paths(baseline: dict, current: dict, repo: Path) -> set[Path]:
    changed: set[Path] = set()
    before = baseline.get("files", {})
    after = current.get("files", {})
    for path in before.keys() | after.keys():
        if before.get(path, object()) != after.get(path, object()):
            changed.add(repo / path)
    if baseline.get("head") != current.get("head") and baseline.get("head"):
        output = _git(repo, "diff", "--name-only", "--no-renames", str(baseline["head"]), "HEAD")
        if output is not None:
            changed.update(repo / os.fsdecode(path) for path in output.splitlines() if path)
    return changed


def edited_paths(data: dict) -> list[str]:
    paths: list[str] = []
    tool_input = data.get("tool_input")
    if isinstance(tool_input, dict):
        paths.extend(tool_input[key] for key in ("file_path", "notebook_path") if isinstance(tool_input.get(key), str))
        patch = tool_input.get("command")
        if data.get("tool_name") == "apply_patch" and isinstance(patch, str):
            paths += [first or second for first, second in PATCH_FILE.findall(patch)]
    if is_agy(data):
        tool_call = data.get("toolCall")
        args = tool_call.get("args") if isinstance(tool_call, dict) else None
        if isinstance(args, dict):
            paths.extend(args[key] for key in ("Path", "TargetFile") if isinstance(args.get(key), str))
    return paths


def record(data: dict, state_dir: Path | None = None) -> None:
    cwd = Path(data.get("cwd") or ".")
    resolved = [str((cwd / path).resolve()) for path in edited_paths(data)]
    if not resolved:
        return
    target = _state(_session_id(data), "touched", state_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(resolved) + "\n")
    _prune(target.parent)


def _prune(directory: Path) -> None:
    cutoff = time.time() - STATE_MAX_AGE
    for stale in directory.glob("*"):
        if stale.is_file() and stale.stat().st_mtime < cutoff:
            stale.unlink(missing_ok=True)


def last(data: dict, state_dir: Path | None = None) -> None:
    message = data.get("last_assistant_message")
    if (not isinstance(message, str) or not message.strip()) and is_agy(data):
        transcript = _transcript_path(data)
        message = _transcript_message(transcript) if isinstance(transcript, str) and transcript else None
    if not isinstance(message, str) or not message.strip():
        return
    target = _state(_session_id(data), "last", state_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(message, encoding="utf-8")
    _prune(target.parent)


def _full_planner_response(full_path: Path, step_index: object) -> str | None:
    try:
        lines = full_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    latest: str | None = None
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("type") != "PLANNER_RESPONSE":
            continue
        content = record.get("content")
        if not isinstance(content, str) or not content:
            continue
        if step_index is None:
            return content
        if record.get("step_index") == step_index:
            return content
        if latest is None:
            latest = content
    return latest


def _transcript_message(path: str) -> str | None:
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        if record.get("type") == "PLANNER_RESPONSE":
            content = record.get("content")
            if isinstance(content, str) and content:
                truncated = record.get("truncated_fields")
                if isinstance(truncated, list) and "content" in truncated:
                    full_content = _full_planner_response(Path(path).with_name("transcript_full.jsonl"), record.get("step_index"))
                    if full_content is not None:
                        return full_content
                return content
            continue
        if record.get("type") != "assistant":
            continue
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        pieces = [item["text"] for item in content if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str) and item["text"]]
        if pieces:
            return "\n\n".join(pieces)
    return None


def _log_context(data: dict, state_dir: Path | None) -> str | None:
    saved = _state(_session_id(data), "last", state_dir)
    try:
        value = saved.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        value = ""
    if value.strip():
        return value
    transcript = _transcript_path(data)
    return _transcript_message(transcript) if isinstance(transcript, str) and transcript else None


def log(data: dict, state_dir: Path | None = None) -> dict | None:
    prompt = _prompt(data)
    kind = _prompt_kind(prompt)
    if kind is None:
        return None
    match = LOG_PREFIX.match(prompt)
    text = PASTE_TAG.sub("", prompt[match.end():]).strip()
    if not text:
        return None
    from log_entry import display_path, write_entry

    cwd = Path(data.get("cwd") or ".").expanduser()
    context = None if match.group(2) else _log_context(data, state_dir)
    path = write_entry("idea" if kind == "i" else "feedback", text, cwd, context)
    rendered = display_path(path, cwd)
    label = "idea" if kind == "i" else "feedback"
    if is_agy(data):
        return {
            "injectSteps": [{
                "systemMessage": {
                    "systemMessage": "",
                    "metadata": {"user_markdown": f"Logged {label} in {rendered}"},
                }
            }],
            "terminationBehavior": "terminate",
        }
    return {"continue": False, "stopReason": f"Logged {label} in {rendered}"}


def pending_warnings(data: dict, state_dir: Path | None = None) -> dict | None:
    pending = _state(_session_id(data), "warnings", state_dir)
    if not pending.exists():
        return None
    notes = json.loads(pending.read_text(encoding="utf-8"))
    pending.unlink(missing_ok=True)
    if not isinstance(notes, list) or not notes or any(not isinstance(note, str) for note in notes):
        return None
    from navigation_map import GUIDANCE, WARNING_CODES

    context = "BKF warnings for files changed in this session. Fix them when the work allows:\n" + "\n".join(notes)
    if any(note.startswith(WARNING_CODES) for note in notes):
        context += "\n" + GUIDANCE
    if is_agy(data):
        return {
            "injectSteps": [{
                "systemMessage": {
                    "systemMessage": context,
                    "metadata": {"user_markdown": "BKF warnings given to the agent:\n" + "\n".join(notes)},
                }
            }]
        }
    return {
        "systemMessage": "BKF warnings given to the agent:\n" + "\n".join(notes),
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context},
    }


def orient_hook(data: dict) -> dict | None:
    import orient

    cwd = Path(data.get("cwd") or ".").expanduser().resolve()
    if data.get("hook_event_name") == "SubagentStart":
        from bkf_common import find_bundle_root

        if find_bundle_root(cwd) is None:
            return None
        return {"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": orient.document_rule()}}
    code, text = _run(orient.main, ["--cwd", str(cwd), "--debug"])
    if code != 0:
        raise RuntimeError(f"bkf orient exited with code {code}: {text}")
    if not text:
        return None
    if is_agy(data):
        return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


def _run(main, argv: list[str]) -> tuple[int, str]:
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        try:
            code = main(argv)
        except SystemExit as exit_:
            code = exit_.code if isinstance(exit_.code, int) else 2
    return code, output.getvalue().strip()


def problems(roots: list[Path], validators: dict[Path, Validator] | None = None) -> list[str]:
    import generate_inventory
    import validate_bundle

    found: list[str] = []
    for root in roots:
        validator = validate_bundle.Validator(root)
        validator.validate()
        if validators is not None:
            validators[root] = validator
        code, text = _run(lambda _argv: validate_bundle.validate_one(root, validator), [])
        validation_failed = code == 1
        if code == 1:
            found.append(f"bkf validate {root}\n{text}")
        elif code != 0:
            raise RuntimeError(f"bkf validate {root} exited with code {code}: {text}")
        if validation_failed and "MAP_INVENTORY_STALE" not in text:
            continue
        code, text = _run(generate_inventory.main, [str(root), "--check"])
        if code == 1:
            found.append(f"bkf inventory {root} --check (stale; fix with `bkf inventory {root} --write`)\n{text}")
        elif code != 0:
            raise RuntimeError(f"bkf inventory {root} --check exited with code {code}: {text}")
    return found


def warnings(roots: list[Path], paths: set[Path], validators: dict[Path, Validator] | None = None) -> list[str]:
    from validate_bundle import Validator

    changed = {path.resolve() for path in paths}
    found: list[str] = []
    for root in roots:
        validator = (validators or {}).get(root)
        if validator is None:
            validator = Validator(root)
            validator.validate()
        found.extend(
            f"{finding.code} {finding.path}: {finding.message}"
            for finding in validator.findings
            if finding.severity == "WARNING" and (root / finding.path).resolve() in changed
        )
    return found


def _comment_relatives(repo: Path, paths: set[Path]) -> list[str]:
    relatives: set[str] = set()
    for path in paths:
        try:
            relatives.add(path.relative_to(repo).as_posix())
        except ValueError:
            continue
    return sorted(relatives)


def _comments_problem(repo: Path | None, paths: set[Path]) -> str | None:
    if repo is None:
        return None
    try:
        import bkf_comments
    except ModuleNotFoundError as exc:
        if exc.name == "bkf_comments":
            return None
        raise
    if not bkf_comments.enforced():
        return None
    relatives = _comment_relatives(repo, paths)
    if not relatives:
        return None
    try:
        findings = bkf_comments.find_comments(repo, relatives)
    except Exception as exc:
        return "BKF comments were not checked: " + " ".join(str(exc).split())[:CHECK_ERROR_LIMIT]
    if not findings:
        return None
    head = f"BKF comments: {bkf_comments.count_line(findings)}"
    rows = bkf_comments.listing(findings, COMMENTS_PER_FILE, COMMENTS_TOTAL)
    while rows and len("\n".join([head, *rows, bkf_comments.FIX_LINE])) > COMMENTS_LIMIT:
        rows.pop()
    return "\n".join([head, *rows, bkf_comments.FIX_LINE])


def _reason(bundle: list[str], comments: str | None) -> str:
    prefix = STOP_HEADER + "\n\n"
    tail = comments or ""
    room = REASON_LIMIT - len(prefix) - (len(tail) + 2 if tail else 0)
    body = "\n\n".join(bundle)[:max(room, 0)]
    return prefix + "\n\n".join(part for part in (body, tail) if part)


def stop(data: dict, state_dir: Path | None = None) -> dict | None:
    from bkf_common import find_bundle_root

    agy = is_agy(data)
    if agy:
        termination_reason = data.get("terminationReason")
        if isinstance(termination_reason, str) and termination_reason and termination_reason != "NO_TOOL_CALL":
            return None

    session_id = _session_id(data)
    touched = _state(session_id, "touched", state_dir)
    blocks = _state(session_id, "blocks", state_dir)
    baseline_path = _state(session_id, "base.json", state_dir)
    baseline: dict | None = None
    if baseline_path.exists():
        candidate = json.loads(baseline_path.read_text(encoding="utf-8"))
        if not isinstance(candidate, dict) or not isinstance(candidate.get("files"), dict):
            raise ValueError(f"invalid git snapshot: {baseline_path}")
        baseline = candidate
    if not touched.exists() and baseline is None:
        return None

    paths = {Path(line) for line in touched.read_text(encoding="utf-8").splitlines() if line} if touched.exists() else set()
    current: dict | None = None
    current_repo = _repo(data.get("cwd") or ".")
    if current_repo is not None:
        paths = {path for path in paths if _in_repo(path, current_repo)}
    if baseline is not None and current_repo is not None:
        current = _snapshot(current_repo)
        if current is not None and str(current_repo) == baseline.get("repo"):
            paths.update(_baseline_paths(baseline, current, current_repo))
    roots = sorted({root for path in paths if (root := find_bundle_root(path)) is not None})
    validators: dict[Path, Validator] = {}
    found = problems(roots, validators) if roots else []
    comments = _comments_problem(current_repo, paths)

    count = int(blocks.read_text()) if blocks.exists() else 0
    exhausted = count >= MAX_BLOCKS or (agy and data.get("continuationActive") is True)
    if (not found and comments is None) or exhausted:
        if current_repo is not None:
            fresh = current if current is not None and current.get("repo") == str(current_repo) else _snapshot(current_repo)
            if fresh is not None:
                baseline_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = baseline_path.with_name(baseline_path.name + ".tmp")
                temporary.write_text(json.dumps(fresh, sort_keys=True) + "\n", encoding="utf-8")
                temporary.replace(baseline_path)
        touched.unlink(missing_ok=True)
        blocks.unlink(missing_ok=True)
        notes = warnings(roots, paths, validators) if roots else []
        shown = _state(session_id, "warned", state_dir)
        seen = set(shown.read_text(encoding="utf-8").split("\n")) if shown.exists() else set()
        fresh_notes = [note for note in notes if note not in seen]
        if fresh_notes:
            shown.parent.mkdir(parents=True, exist_ok=True)
            with shown.open("a", encoding="utf-8") as handle:
                handle.write("\n".join(fresh_notes) + "\n")
        notes = fresh_notes
        if notes:
            pending = _state(session_id, "warnings", state_dir)
            pending.parent.mkdir(parents=True, exist_ok=True)
            pending.write_text(json.dumps(notes, ensure_ascii=False) + "\n", encoding="utf-8")
            _prune(pending.parent)
        return None

    blocks.write_text(str(count + 1))
    return {"decision": "continue" if agy else "block", "reason": _reason(found, comments)}


def background(data: dict, state_dir: Path | None = None) -> dict | None:
    if is_agy(data):
        return None
    import background_limit

    warned = _state(_session_id(data), "background", state_dir)
    output = background_limit.stop_check(data, warned)
    if output is not None:
        _prune(warned.parent)
    return output


def session_title(transcript: Path) -> str | None:
    try:
        with transcript.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - TITLE_TAIL_BYTES))
            lines = handle.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    found: dict[str, str] = {}
    for line in lines:
        for kind, key in (("custom-title", "customTitle"), ("ai-title", "aiTitle")):
            if f'"{kind}"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("type") == kind and isinstance(entry.get(key), str):
                found[kind] = entry[key]
    title = " ".join((found.get("custom-title") or found.get("ai-title") or "").split())
    return title[:TAB_NAME_LIMIT] or None


def tab_name(data: dict) -> None:
    pane = os.environ.get("TMUX_PANE")
    transcript = data.get("transcript_path")
    if not pane or not isinstance(transcript, str):
        return
    title = session_title(Path(transcript))
    if title is None:
        return
    current = subprocess.run(["tmux", "display-message", "-p", "-t", pane, "#{window_name}"], capture_output=True, text=True)
    if current.returncode == 0 and current.stdout.strip() != title:
        subprocess.run(["tmux", "rename-window", "-t", pane, title], capture_output=True)


def prod_hook(data: dict) -> dict | None:
    import bkf_prod

    cwd = Path(data.get("cwd") or ".").expanduser().resolve()
    top = _repo(cwd)
    delegated = bool(os.environ.get("BKF_DELEGATED"))
    prod, texts, contexts = None, [], []
    try:
        prod = bkf_prod.committed(top) if top is not None else None
    except bkf_prod.ProdError as error:
        text = f"`bkf prod` cannot read the Production declaration at HEAD:\n- {error}"
        texts.append(text)
        contexts.append(text if delegated else
                        f"{text}\nTell the user at once, quoting this line; the declaration is theirs to fix.")
    found = bkf_prod.audit_findings(top, prod, bkf_prod._cli, os.environ, Path.home())
    if found:
        lines = "\n".join(f"- {item}" for item in found)
        text = f"Left open on this Mac, where an agent can use it:\n{lines}"
        texts.append(text)
        tell = "" if delegated else " Tell the user at once, quoting this list, and ask them to close each one."
        contexts.append(f"{text}\nDo not use any of these paths.{tell} The fix in each line is for the user to run.")
    if not texts:
        return None
    text, context = "\n".join(texts), "\n".join(contexts)
    if is_agy(data):
        return {"injectSteps": [{"systemMessage": {"systemMessage": context}}]}
    return {"systemMessage": text, "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}


def main(argv: list[str]) -> int:
    event = argv[0] if argv else ""
    if event not in EVENTS:
        report_failure(event or "unknown", ValueError(f"unknown event {event!r}"))
        return 0
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return 0
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("hook input must be a JSON object")
    except Exception as exc:
        report_failure(event, exc)
        return 0

    if data.get("hook_event_name") == "BKFProbe" and data.get("probe") is True:
        try:
            _probe(event)
        except Exception as exc:
            report_failure(event, exc)
        return 0

    if event == "merge":
        try:
            import merge_hook

            merge_hook.run(os.environ, io.StringIO(raw))
        except Exception:
            pass
        if is_agy(data):
            print("{}")
        return 0

    kind = _prompt_kind(_prompt(data)) if event == "log" else None
    try:
        output = None
        if event == "record":
            record(data)
        elif event == "snapshot":
            snapshot(data)
        elif event == "last":
            last(data)
        elif event == "log":
            output = log(data)
        elif event == "warnings":
            output = pending_warnings(data)
        elif event == "orient":
            output = orient_hook(data)
        elif event == "prod":
            output = prod_hook(data)
        elif event == "tabname":
            import session_number

            name = session_number.session_name(data)
            if name is not None:
                session_number.rename_window(name)
                output = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": name}}
            else:
                tab_name(data)
        elif event == "stop":
            output = stop(data) or background(data)
        elif event == "context":
            from context_hook import handle

            output = handle(data)
        elif event == "pane":
            import pane_state

            pane_state.handle(data)
        elif event == "comments":
            from comments_hook import handle as comments_handle

            output = comments_handle(data)
        elif event == "guard":
            import background_limit
            import git_guard
            import merge_guard
            import private_guard
            import stop_guard
            import verify_guard
            from launch_guard import check
            from read_guard import guard

            private = private_guard.check(data)
            read = None if private else guard(data)
            other = read or stop_guard.check(data) or check(data) or merge_guard.check(data) or git_guard.check(data) or background_limit.guard(data) or verify_guard.check(data)
            output = other if private is None or _denies(other) and not _denies(private) else private
    except Exception as exc:
        if event == "stop":
            exc = RuntimeError(f"validation did not run: {exc}")
        if event == "log" and kind is not None:
            reason = " ".join(str(exc).split()) or "no details"
            if is_agy(data):
                print(
                    json.dumps(
                        {
                            "injectSteps": [{"errorMessage": {"userMessage": f"Not logged: {reason}"}}],
                            "terminationBehavior": "terminate",
                        },
                        ensure_ascii=False,
                    )
                )
                print(_failure_message(event, exc), file=sys.stderr)
            else:
                report_failure(event, exc, {"continue": False, "stopReason": f"Not logged: {reason}"})
        else:
            report_failure(event, exc)
        return 0
    if output is not None:
        print(json.dumps(output, ensure_ascii=False))
    elif is_agy(data) and event != "guard" and data.get("hookEventName") != "PreToolUse":
        print("{}")
    return 0
