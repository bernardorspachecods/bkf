#!/usr/bin/env bash
set -uo pipefail

here=$(cd "$(dirname "$0")" && pwd)
harness=$(cd "$here/../../../harness" && pwd)

exec env PYTHONPATH="$harness" python3 "$here/plan_unit.py" "$@"
