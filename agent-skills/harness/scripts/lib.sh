die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

valid_name() { [[ $1 =~ ^[A-Za-z0-9._-]+$ && $1 != . && $1 != .. ]]; }

harness() { PYTHONPATH="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" python3 -m harness "$@"; }

agent_run() {
  local -a args=(agent run --dir "$1" --prompt "$2" --out-prefix "$3" --model "$model" --effort "$effort" --sandbox "${4:-workspace-write}")
  [ -z "${PLAN_CODEX_TIER:-}" ] || args+=(--tier "$PLAN_CODEX_TIER")
  if [ -n "${HARNESS_BRIDGE_BASE_FILE:-}" ]; then
    args+=(--bridge-base-file "$HARNESS_BRIDGE_BASE_FILE" --bridge-log "$HARNESS_BRIDGE_LOG" --bridge-unit "$HARNESS_BRIDGE_UNIT")
    [ -z "${HARNESS_BRIDGE_RECEIPT_DIR:-}" ] || args+=(--bridge-receipt-dir "$HARNESS_BRIDGE_RECEIPT_DIR")
    [ -z "${HARNESS_BRIDGE_GATE_BRIEF:-}" ] || args+=(--bridge-gate-brief "$HARNESS_BRIDGE_GATE_BRIEF")
  fi
  harness "${args[@]}"
}

inject_rules() { harness inject "$1"; }
