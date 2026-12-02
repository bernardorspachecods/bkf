#!/usr/bin/env bash
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=/dev/null
. "$here/../../../harness/scripts/lib.sh"

name=${1:?task name}
brief=${2:?brief file}
base=${3:-HEAD}
model=${4:-gpt-6-luna}
effort=${5:-high}
export HARNESS_BACKEND=codex

repo=$(git rev-parse --show-toplevel)
base=$(git -C "$repo" rev-parse "$base")
common_dir=$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir)
repo_name=$(basename "$(dirname "$common_dir")")
runs="${DELEGATE_RUNS_DIR:-$HOME/.delegate-runs}/${repo_name}/${name}"

progress() { printf '[delegate] %s · %s\n' "$name" "$*" >&2 || true; }

if [[ -e "$runs/base" && -z "${DELEGATE_RERUN:-}" ]]; then
  printf 'Error: run folder already exists: %s\nSet DELEGATE_RERUN=1 to relaunch it.\n' "$runs" >&2
  exit 1
fi

mkdir -p "$runs"
cp "$brief" "$runs/brief.md"
roles=$(cd "$here/../roles" && pwd)
cat >>"$runs/brief.md" <<ROLE

---
## Role
Open and follow the role guide: $roles/agentic-work-implementation.md (read-only). It says how to work inside the brief and what to verify before you hand over.
ROLE

if [ -n "${DELEGATE_IN_PLACE:-}" ]; then
  worktree="$repo"
  base=$(git -C "$repo" stash create || true)
  base=${base:-$(git -C "$repo" rev-parse HEAD)}
  echo "$base" >"$runs/base"
  git -C "$repo" status --short >"$runs/status-before.txt"
else
  echo "$base" >"$runs/base"
  worktree="$runs/worktree"
  created=
  if [ ! -d "$worktree" ]; then
    if git -C "$repo" show-ref --verify --quiet "refs/heads/delegate/$name"; then
      git -C "$repo" worktree add "$worktree" "delegate/$name" >"$runs/worktree.log" 2>&1 || {
        printf 'Error: the delegate worktree could not be made; see %s/worktree.log\n' "$runs" >&2
        printf '%s\n' "$runs"
        exit 1
      }
    else
      git -C "$repo" worktree add -b "delegate/$name" "$worktree" "$base" >"$runs/worktree.log" 2>&1 || {
        printf 'Error: the delegate worktree could not be made; see %s/worktree.log\n' "$runs" >&2
        printf '%s\n' "$runs"
        exit 1
      }
    fi
    created=1
  fi
  if [ -n "$created" ] && ! harness prepare --run "$runs" --repo "$repo" --tree "$worktree" >"$runs/prepare.log" 2>&1; then
    printf 'Error: preparing the delegate worktree failed; see %s/prepare.log\n' "$runs" >&2
    printf '%s\n' "$runs"
    exit 1
  fi
fi

unset HARNESS_BRIDGE_BASE_FILE HARNESS_BRIDGE_LOG HARNESS_BRIDGE_UNIT HARNESS_BRIDGE_RECEIPT_DIR HARNESS_BRIDGE_GATE_BRIEF
pnpm_bridge=
if PYTHONPATH="$here/../../../harness" python3 - "$repo" "$base" 2>/dev/null <<'PY'
import json, subprocess, sys
from harness.engine.declaration import declaration_name
repo, base = sys.argv[1], sys.argv[2]
def exists(name):
    return subprocess.run(["git", "-C", repo, "cat-file", "-e", base + ":" + name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
name = declaration_name(exists)
if name is None:
    sys.exit(1)
try:
    value = json.loads(subprocess.run(["git", "-C", repo, "show", base + ":" + name], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout)
except ValueError:
    sys.exit(1)
sys.exit(0 if isinstance(value, dict) and isinstance(value.get("bridge"), dict) else 1)
PY
then
  pnpm_bridge=1
fi
gate_receipt=
if [ -n "${DELEGATE_UNIT_DIR:-}" ] && PYTHONPATH="$here/../../../harness" python3 -c 'import sys; from harness.gate import gate_commands; sys.exit(0 if gate_commands([sys.argv[1]]) else 1)' "$runs/brief.md"; then
  gate_receipt=1
fi
if [ -n "$pnpm_bridge" ] || [ -n "$gate_receipt" ]; then
  export HARNESS_BRIDGE_BASE_FILE="$runs/base"
  export HARNESS_BRIDGE_LOG="$runs/porteiro.log"
  export HARNESS_BRIDGE_UNIT="$name"
fi
if [ -n "$gate_receipt" ]; then
  export HARNESS_BRIDGE_RECEIPT_DIR="$DELEGATE_UNIT_DIR"
  export HARNESS_BRIDGE_GATE_BRIEF="$runs/brief.md"
  cat >>"$runs/brief.md" <<'GATE'

## Gate receipt

Run the unit's whole gate with `.plan-porteiro/ponte gate` as your last step, after your final edit.
It runs outside your sandbox and writes the proof the reviewer uses instead of running the gate again.
Any edit after it makes that proof stale, so run it again then.
GATE
fi
if [ -n "$pnpm_bridge" ]; then
  cat >>"$runs/brief.md" <<'BRIDGE'

## Command bridge

Some commands cannot run in your sandbox, such as those that need a local database or the network.
Ask for them with `.plan-porteiro/ponte pnpm <script> [args...]`; it runs outside the sandbox and returns output and exit code.
Only pnpm scripts listed in the repository's `bkf.json` are allowed, and a script you changed is refused.
Pass arguments, not shell syntax.
Run the checks named in the brief this way before you finish, and fix what fails.
BRIDGE
fi

rm -f "$runs/exit"
if [ -n "${DELEGATE_IN_PLACE:-}" ]; then
  progress "a correr (no lugar)"
else
  progress "a correr (em worktree)"
fi

set +e
agent_run "$worktree" "$runs/brief.md" "$runs/run" workspace-write
code=$?
set -e
echo "$code" >"$runs/exit"
for f in events.jsonl stderr.log last-message.md; do
  [ ! -e "$runs/run.$f" ] || mv "$runs/run.$f" "$runs/$f"
done

if [ -n "${DELEGATE_IN_PLACE:-}" ]; then
  git -C "$worktree" diff --stat "$base" >"$runs/diffstat.txt" 2>&1 || true
  git -C "$worktree" status --short >"$runs/status-after.txt"
else
  git -C "$worktree" add -N . >/dev/null 2>&1 || true
  git -C "$worktree" diff --stat "$base" >"$runs/diffstat.txt" 2>&1 || true
fi

if [ "$code" -eq 0 ]; then
  if [ -n "${DELEGATE_IN_PLACE:-}" ]; then
    changed=$( {
      git -C "$worktree" diff --name-only -z "$base" || true
      git -C "$worktree" ls-files --others --exclude-standard -z || true
    } | tr -cd '\000' | wc -c | tr -d '[:space:]') || changed=0
  else
    changed=$(git -C "$worktree" diff --name-only -z "$base" | tr -cd '\000' | wc -c | tr -d '[:space:]') || changed=0
  fi
  progress "concluído · $changed ficheiros"
else
  progress "falhou · exit=$code"
fi

echo "$runs"
exit "$code"
