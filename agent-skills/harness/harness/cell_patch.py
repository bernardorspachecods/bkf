import os
import re
import subprocess

from harness.engine.run import RunError

_FORBIDDEN_MODES = {
    "120000": "symlink",
    "160000": "submodule",
}

_MODE_PREFIXES = (
    b"new file mode ",
    b"deleted file mode ",
    b"old mode ",
    b"new mode ",
)

_PATH_PREFIXES = (
    b"rename from ",
    b"rename to ",
    b"copy from ",
    b"copy to ",
)

_INDEX_LINE_RE = re.compile(rb"^index [0-9a-fA-F]+\.\.[0-9a-fA-F]+ ([0-9]+)$")

_C_ESCAPES = {
    ord("a"): 0x07,
    ord("b"): 0x08,
    ord("t"): 0x09,
    ord("n"): 0x0A,
    ord("v"): 0x0B,
    ord("f"): 0x0C,
    ord("r"): 0x0D,
    ord('"'): ord('"'),
    ord("\\"): ord("\\"),
}


def _unquote_c_bytes(raw: bytes) -> str:
    if not (raw.startswith(b'"') and raw.endswith(b'"')):
        return raw.decode("utf-8", errors="surrogateescape")
    inner = raw[1:-1]
    out = bytearray()
    i = 0
    length = len(inner)
    while i < length:
        byte = inner[i]
        if byte != ord("\\"):
            out.append(byte)
            i += 1
            continue
        i += 1
        if i >= length:
            raise RunError("invalid escape in quoted path")
        esc = inner[i]
        if esc in _C_ESCAPES:
            out.append(_C_ESCAPES[esc])
            i += 1
        elif ord("0") <= esc <= ord("7"):
            end = min(i + 3, length)
            j = i
            while j < end and ord("0") <= inner[j] <= ord("7"):
                j += 1
            out.append(int(inner[i:j], 8) & 0xFF)
            i = j
        else:
            raise RunError("invalid escape in quoted path")
    return out.decode("utf-8", errors="surrogateescape")


def _consume_quoted_token(data: bytes) -> tuple[bytes, bytes]:
    i = 1
    length = len(data)
    while i < length:
        byte = data[i]
        if byte == ord("\\"):
            i += 2
            continue
        if byte == ord('"'):
            return data[: i + 1], data[i + 1 :]
        i += 1
    raise RunError("unterminated quoted path in diff header")


def _strip_diff_prefix(path: str, prefix: str) -> str:
    if path.startswith(prefix):
        return path[len(prefix) :]
    return path


def _parse_diff_git_paths(rest: bytes) -> tuple[str, str]:
    if rest.startswith(b'"'):
        first_raw, tail = _consume_quoted_token(rest)
        if not tail.startswith(b" "):
            raise RunError("malformed diff --git header")
        second_raw = tail[1:]
    elif rest.endswith(b'"'):
        split_at = rest.find(b' "')
        if split_at == -1:
            raise RunError("malformed diff --git header")
        first_raw = rest[:split_at]
        second_raw = rest[split_at + 1 :]
    elif rest.startswith(b"a/"):
        matches = []
        pos = 0
        while True:
            idx = rest.find(b" b/", pos)
            if idx == -1:
                break
            matches.append(idx)
            pos = idx + 1
        if len(matches) == 1:
            idx = matches[0]
            first_raw, second_raw = rest[:idx], rest[idx + 1 :]
        elif len(matches) > 1:
            mid = len(rest) // 2
            if len(rest) % 2 == 1 and rest[mid : mid + 3] == b" b/" and rest[2:mid] == rest[mid + 3 :]:
                first_raw, second_raw = rest[:mid], rest[mid + 1 :]
            else:
                idx = matches[0]
                first_raw, second_raw = rest[:idx], rest[idx + 1 :]
        elif b" " in rest:
            first_raw, second_raw = rest.split(b" ", 1)
        else:
            raise RunError("malformed diff --git header")
    elif b" " in rest:
        first_raw, second_raw = rest.split(b" ", 1)
    else:
        raise RunError("malformed diff --git header")

    first = _strip_diff_prefix(_unquote_c_bytes(first_raw), "a/")
    second = _strip_diff_prefix(_unquote_c_bytes(second_raw), "b/")
    return first, second


def _check_path_safety(path: str) -> list[str]:
    reasons = []
    if not path:
        reasons.append("empty path")
        return reasons
    if path.startswith("/") or os.path.isabs(path):
        reasons.append("absolute path")
    parts = path.split("/")
    if any(part == ".." for part in parts):
        reasons.append("contains '..' component")
    if any(part.lower() == ".git" for part in parts):
        reasons.append("targets .git directory")
    return reasons


def _parse_patch_headers(patch: bytes) -> tuple[set[str], list[tuple[str, str]]]:
    paths: set[str] = set()
    mode_errors: list[tuple[str, str]] = []
    current_paths: list[str] = []
    in_header = False

    for raw_line in patch.split(b"\n"):
        line = raw_line.rstrip(b"\r")
        if line.startswith(b"diff --git "):
            first, second = _parse_diff_git_paths(line[len(b"diff --git ") :])
            current_paths = [first] if first == second else [first, second]
            paths.update(current_paths)
            in_header = True
            continue

        if not in_header:
            continue

        if line.startswith(b"@@ ") or line == b"GIT binary patch" or line.startswith(b"--- ") or line.startswith(b"+++ "):
            in_header = False
            continue

        matched_path = False
        for prefix in _PATH_PREFIXES:
            if line.startswith(prefix):
                path = _unquote_c_bytes(line[len(prefix) :])
                paths.add(path)
                if path not in current_paths:
                    current_paths.append(path)
                matched_path = True
                break
        if matched_path:
            continue

        mode = None
        for prefix in _MODE_PREFIXES:
            if line.startswith(prefix):
                mode = line[len(prefix) :].decode("ascii", errors="replace").strip()
                break
        if mode is None:
            index_match = _INDEX_LINE_RE.match(line)
            if index_match:
                mode = index_match.group(1).decode("ascii", errors="replace")

        if mode in _FORBIDDEN_MODES:
            target = current_paths[-1] if current_paths else "<unknown>"
            mode_errors.append((target, f"forbidden mode {mode} ({_FORBIDDEN_MODES[mode]})"))

    return paths, mode_errors


def _run_git_apply(checkout: str, args: list[str], patch: bytes) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(checkout), "apply", *args],
        input=patch,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _parse_numstat_z(output: bytes) -> set[str]:
    paths: set[str] = set()
    tokens = output.split(b"\x00")
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if not token:
            continue
        parts = token.split(b"\t", 2)
        if len(parts) < 3:
            continue
        path_bytes = parts[2]
        if path_bytes:
            paths.add(path_bytes.decode("utf-8", errors="surrogateescape"))
        else:
            if i + 1 < len(tokens):
                old_path = tokens[i].decode("utf-8", errors="surrogateescape")
                new_path = tokens[i + 1].decode("utf-8", errors="surrogateescape")
                if old_path:
                    paths.add(old_path)
                if new_path:
                    paths.add(new_path)
                i += 2
    return paths


def apply_patch(checkout: str, patch: bytes) -> list[str]:
    if not patch or not patch.strip():
        return []

    header_paths, mode_errors = _parse_patch_headers(patch)
    numstat_result = _run_git_apply(checkout, ["--numstat", "-z"], patch)
    numstat_paths: set[str] = set()
    if numstat_result.returncode == 0:
        numstat_paths = _parse_numstat_z(numstat_result.stdout)

    all_paths = header_paths | numstat_paths
    refusals: list[str] = []

    for path in sorted(all_paths):
        for reason in _check_path_safety(path):
            refusals.append(f"{path}: {reason}")

    for path, reason in mode_errors:
        refusals.append(f"{path}: {reason}")

    if numstat_result.returncode == 0:
        for path in sorted(numstat_paths - header_paths):
            refusals.append(f"{path}: present in numstat but missing from diff headers")
    elif not refusals:
        stderr = numstat_result.stderr.decode("utf-8", errors="replace").strip()
        raise RunError(f"cannot inspect patch: {stderr}")

    if refusals:
        raise RunError("refused patch:\n" + "\n".join(refusals))

    check_result = _run_git_apply(checkout, ["--check", "--binary"], patch)
    if check_result.returncode != 0:
        stderr = check_result.stderr.decode("utf-8", errors="replace").strip()
        raise RunError(f"patch check failed: {stderr}")

    apply_result = _run_git_apply(checkout, ["--binary"], patch)
    if apply_result.returncode != 0:
        stderr = apply_result.stderr.decode("utf-8", errors="replace").strip()
        raise RunError(f"patch apply failed: {stderr}")

    return sorted(all_paths)
