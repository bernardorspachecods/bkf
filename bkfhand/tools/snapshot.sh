#!/usr/bin/env bash
set -euo pipefail
if [ $# -lt 1 ]; then
  echo "usage: snapshot.sh OUT_DIR [FOLDER]" >&2
  echo "Writes OUT_DIR/claude-prompt.md and OUT_DIR/bkfhand-prompt.md: what claude and bkfhand send before the first reply in FOLDER (default: the current folder)." >&2
  exit 2
fi
tools="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
out="$(mkdir -p "$1" && cd "$1" && pwd)"
folder="$(cd "${2:-.}" && pwd)"
work="$(mktemp -d)"
trap 'kill "$server" 2>/dev/null || true; rm -rf "$work"' EXIT
port="$(python3 -I -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"

for name in claude bkfhand; do
  mkdir -p "$work/$name"
  python3 -I "$tools/capture.py" "$port" "$work/$name" >/dev/null 2>&1 &
  server=$!
  sleep 1
  (cd "$folder" && ANTHROPIC_BASE_URL="http://127.0.0.1:$port" python3 -I "$tools/pty_drive.py" "$name")
  kill "$server"
  wait "$server" 2>/dev/null || true
  python3 -I "$tools/render.py" "$work/$name" "$out/$name-prompt.md" "$name: what the model receives at session start" "$folder"
done
