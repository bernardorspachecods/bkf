#!/usr/bin/env bash
set -uo pipefail

here=$(cd "$(dirname "$0")" && pwd)
bkf_root=$(git -C "$here" rev-parse --show-toplevel)
real_home=$HOME
real_store=$real_home/.local/state/bkf
failed=0
CASE= WHY=

begin() { CASE=$1; WHY=; }
check() { local why=$1; shift; "$@" >/dev/null 2>&1 || WHY="${WHY:+$WHY; }$why"; }
eq() { [ "$1" = "$2" ] || WHY="${WHY:+$WHY; }$3 (got '$1', expected '$2')"; }
end() {
  if [ -z "$WHY" ]; then echo "PASS $CASE"; else echo "FAIL $CASE: $WHY"; failed=1; fi
}
skip() { echo "SKIP $1: $2"; }

missing=
command -v tmux >/dev/null || missing="tmux is not installed"
command -v uv >/dev/null || missing="${missing:+$missing; }uv is not installed"
py=
[ -z "$missing" ] && py="$(uv tool dir)/bkf-tooling/bin/python3"
if [ -n "$missing" ]; then bkf_missing=$missing; elif [ ! -x "$py" ]; then bkf_missing="the bkf tool environment is missing ($py)"; else bkf_missing=; fi
uv_tool_dir=$(uv tool dir 2>/dev/null)
tmux_ls_before=$(command tmux ls -F '#{session_name}' 2>&1 | sort)
real_store_snapshot() {
  { [ -d "$real_store/.merge" ] && find "$real_store/.merge" -mindepth 1 -maxdepth 1
    [ -d "$real_store/prepare" ] && find "$real_store/prepare" -mindepth 1 -maxdepth 2; } 2>/dev/null |
    sed "s|^$real_store/||" | sort
}
real_store_before=$(real_store_snapshot)

work=$(mktemp -d "${TMPDIR:-/tmp}/e2e-agent-cli.XXXXXX")
work=$(cd "$work" && pwd -P)
sock="e2e-agent-cli-$$"
cleanup() {
  command tmux -L "$sock" kill-server 2>/dev/null
  if [ -n "${E2E_KEEP:-}" ]; then echo "kept sandbox: $work" >&2; else rm -rf "$work"; fi
}
trap cleanup EXIT

export HOME=$work/home
mkdir -p "$HOME" "$work/bin" "$work/calls" "$work/behave" "$work/repos" "$work/state"
export UV_TOOL_DIR=$uv_tool_dir
export E2E=$work BKF_STATE_DIR=$work/store BKF_TMUX_SOCKET=$sock SHELL=/bin/sh
export XDG_STATE_HOME=$work/xdg-state
unset TMUX TMUX_PANE TERM_PROGRAM BKF_DELEGATED
export PATH=$work/bin:$PATH

if [ -z "$bkf_missing" ]; then
  cat >"$work/bin/bkf" <<SHIM
#!/usr/bin/env bash
PYTHONPATH="$bkf_root/bkf/tooling" exec "$py" -m bkf_cli "\$@"
SHIM
  chmod +x "$work/bin/bkf"
fi

cat >"$work/bin/claude" <<'FAKE'
#!/usr/bin/env bash
prefix=$(mktemp "$E2E/calls/claude.XXXXXX")
printf '%s\n' "$@" >"$prefix.args"
if [ "$#" -gt 0 ]; then printf '%s' "${!#}" >"$prefix.prompt"; fi
{
  printf 'pwd=%s\n' "$(pwd -P)"
  printf 'TMUX_PANE=%s\n' "${TMUX_PANE-unset}"
  printf 'BKF_DELEGATED=%s\n' "${BKF_DELEGATED-unset}"
} >"$prefix.env"
if [ -f "$E2E/behave/claude" ]; then bash "$E2E/behave/claude" "$prefix"; fi
FAKE
chmod +x "$work/bin/claude"

python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import plan_test_support as p; sys.stdout.write(p._FAKE_CODEX)' \
  "$bkf_root/agent-skills/skills/agentic-work/tests" >"$work/bin/codex" 2>"$work/codex-fake.err" || true
chmod +x "$work/bin/codex"

behave() { printf '%s\n' "$2" >"$E2E/behave/$1"; }
unbehave() { rm -f "$E2E/behave/$1"; }
clear_calls() { rm -f "$work"/calls/*; }
first_call() { ls "$work"/calls/claude.*.env 2>/dev/null | head -1 | sed 's/\.env$//'; }
has_call() { [ -n "$(first_call)" ]; }
env_field() { sed -n "s/^$2=//p" "$1.env"; }
json_field() { python3 -c 'import json,sys; v=json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."):
    v = None if v is None else v.get(k)
print("" if v is None else v)' "$1" "$2"; }

t() { command tmux -L "$sock" "$@"; }
wait_for() {
  local secs=$1 i
  shift
  for ((i = 0; i < secs * 10; i++)); do "$@" && return 0; sleep 0.1; done
  "$@"
}

mkrepo() {
  local dir=$work/repos/$1
  mkdir -p "$dir"
  printf 'seed\n' >"$dir/seed.txt"
  git init -q -b main "$dir"
  git -C "$dir" add -A
  git -C "$dir" -c user.email=e2e@example.invalid -c user.name=e2e commit -q -m init
  printf '%s\n' "$dir"
}

spawn() {
  local name=$1 dir=$2 text=$3 file kv
  shift 3
  mkdir -p "$work/run"
  file=$work/run/$name.sh
  printf '%s\n' "$text" >"$file"
  local -a envs=()
  for kv in "$@"; do envs+=(-e "$kv"); done
  t new-window -d -P -F '#{window_id}' -t main: -n "$name" -c "$dir" ${envs[@]+"${envs[@]}"} "sh '$file'; sleep 600"
}
window_index() { t list-windows -t main -F '#{window_index} #{window_name}' | awk -v n="$1" '{name=substr($0, index($0, " ")+1)} name==n {print $1}'; }
window_id_named() { t list-windows -t main -F '#{window_id} #{window_name}' | awk -v n="$1" '{name=substr($0, index($0, " ")+1)} name==n {print $1}'; }

case_handoff() {
  begin "handoff from inside tmux"
  local repo prompt out win prefix
  repo=$(mkrepo handoff)
  prompt=$work/handoff-prompt.md
  printf 'Handoff line one.\nLine two: "quoted" text, a $ sign that stays literal.\n' >"$prompt"
  clear_calls
  behave claude 'while [ ! -e "$E2E/release-handoff" ]; do sleep 0.1; done'
  out=$work/out-handoff
  win=$(spawn caller-handoff "$repo" "bkf launch claude --dir '$repo' --prompt-file '$prompt' --title 'handoff e2e' >'$out.stdout' 2>'$out.stderr'; echo \$? >'$out.rc'")
  wait_for 30 test -s "$out.rc"
  eq "$(cat "$out.rc" 2>/dev/null)" 0 "bkf launch from the window exits 0"
  check "the window named by the title exists" test -n "$(window_id_named 'handoff e2e')"
  wait_for 10 has_call
  eq "$(window_index 'handoff e2e')" "$(( $(window_index caller-handoff) + 1 ))" "the window is placed right after the caller"
  prefix=$(first_call)
  eq "$(cat "$prefix.prompt" 2>/dev/null)" "$(cat "$prompt")" "the agent got the whole prompt"
  eq "$(env_field "$prefix" BKF_DELEGATED)" unset "a handoff session is not delegated"
  eq "$(env_field "$prefix" pwd)" "$repo" "the agent starts in the folder it was given"
  touch "$work/release-handoff"
  unbehave claude
  end
}

case_app_style() {
  begin "app-style launch from outside tmux"
  local repo session window expected_session prompt json_out expected prefix
  repo=$(mkrepo app-style)
  prompt=$work/app-prompt.md
  printf 'Build the thing.\n' >"$prompt"
  clear_calls
  unbehave claude
  json_out=$work/app.json
  env -u TMUX -u TMUX_PANE -u TERM_PROGRAM bkf launch claude --dir "$repo" --no-attach --json --size 120x40 \
    --mode implement --role reviewer --other 'haiku (low)' --title 'App style' --prompt-file "$prompt" \
    >"$json_out" 2>"$work/app.err"
  eq "$?" 0 "the launch exits 0 ($(cat "$work/app.err" | head -1))"
  eq "$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(all(k in d for k in ("session", "window", "needs_attach")))' "$json_out")" True \
    "the JSON has session, window and needs_attach"
  session=$(json_field "$json_out" session)
  window=$(json_field "$json_out" window)
  expected_session=$(python3 -c 'import hashlib, os, re, sys
repo = sys.argv[1]
slug = re.sub(r"[^a-z0-9]+", "-", os.path.basename(repo).lower()).strip("-")[:41].rstrip("-") or "repo"
print(slug + "-" + hashlib.sha1(repo.encode()).hexdigest()[:6])' "$repo")
  eq "$session" "$expected_session" "the session is <slug>-<hash6> of the repository"
  eq "$(bkf launch --session-name --dir "$repo")" "$session" "--session-name prints the same session"
  eq "$(t list-windows -t "=$session" 2>/dev/null | wc -l | tr -d ' ')" 1 "the session has exactly one window"
  eq "$(t display-message -p -t "$window" '#{window_width}x#{window_height}' 2>/dev/null)" 120x40 "the window has the requested size"
  eq "$(t display-message -p -t "$window" '#{window_name}' 2>/dev/null)" "App style" "the window is named by the title"
  wait_for 10 has_call
  prefix=$(first_call)
  eq "$(env_field "$prefix" pwd)" "$(cd "$repo" && pwd -P)" "the agent runs in the folder it was given"
  expected=$(printf 'w: Task: App style\n\nBuild the thing.\n\nYou are the reviewer. Implementer: haiku (low): send the implementation to it and review its result.\n')
  eq "$(cat "$prefix.prompt" 2>/dev/null)" "$expected" "the agent got the composed prompt"
  end
}

case_delegate() {
  begin "delegate run"
  local repo prompt
  repo=$(mkrepo delegate)
  prompt=$work/delegate-brief.md
  printf 'Change seed.txt by appending a line.\n' >"$prompt"
  mkdir -p "$work/state/delegate-ok" "$work/state/delegate-fail"
  (
    cd "$repo" && DELEGATE_RUNS_DIR=$work/delegate-runs FAKE_STATE=$work/state/delegate-ok \
      FAKE_IMPLS='{"1":"echo change >> seed.txt"}' FAKE_REVIEW_VERDICTS='["pass"]' \
      bash "$bkf_root/agent-skills/skills/agentic-work/scripts/delegate-run.sh" edit-ok "$prompt" >"$work/delegate-ok.out" 2>&1
  )
  eq "$?" 0 "delegate-run exits 0 for a passing agent"
  (
    cd "$repo" && DELEGATE_RUNS_DIR=$work/delegate-runs FAKE_STATE=$work/state/delegate-fail \
      FAKE_IMPLS='{"1":"exit 3"}' FAKE_REVIEW_VERDICTS='["pass"]' \
      bash "$bkf_root/agent-skills/skills/agentic-work/scripts/delegate-run.sh" edit-fail "$prompt" >"$work/delegate-fail.out" 2>&1
  )
  eq "$?" 3 "delegate-run exits with the agent's status 3"
  end
}

case_merge_queue() {
  begin "merge queue"
  local repo wt_a wt_b win_a win_b pane_a pane_b
  repo=$(mkrepo merge)
  wt_a=$work/wt/merge-a
  wt_b=$work/wt/merge-b
  mkdir -p "$work/wt"
  git -C "$repo" worktree add -q -b merge-a "$wt_a" main
  git -C "$repo" worktree add -q -b merge-b "$wt_b" main
  check "both worktrees exist" test -d "$wt_a" -a -d "$wt_b"
  win_a=$(t new-window -d -P -F '#{window_id}' -t main: -n "merge a" -c "$wt_a" "sleep 3600")
  win_b=$(t new-window -d -P -F '#{window_id}' -t main: -n "merge b" -c "$wt_b" "sleep 3600")
  pane_a=$(t display-message -p -t "$win_a" '#{pane_id}')
  pane_b=$(t display-message -p -t "$win_b" '#{pane_id}')
  printf 'a\n' >"$wt_a/feature-a.txt"
  git -C "$wt_a" add feature-a.txt
  git -C "$wt_a" -c user.email=e2e@example.invalid -c user.name=e2e commit -q -m a
  printf 'b\n' >"$wt_b/feature-b.txt"
  git -C "$wt_b" add feature-b.txt
  git -C "$wt_b" -c user.email=e2e@example.invalid -c user.name=e2e commit -q -m b
  (cd "$wt_a" && TMUX_PANE=$pane_a bkf merge enter >"$work/mq-a-enter.out" 2>&1)
  eq "$?" 0 "session a enters the queue ($(head -1 "$work/mq-a-enter.out"))"
  (cd "$wt_b" && TMUX_PANE=$pane_b bkf merge enter >"$work/mq-b-enter.out" 2>&1)
  eq "$?" 0 "session b enters behind a"
  eq "$(bkf merge status --repo "$repo" --json | python3 -c 'import json,sys
d = json.load(sys.stdin); e = d["queues"][0]["entries"]
print(d["schema"] == 2 and [x["branch"] for x in e] == ["merge-a", "merge-b"] and [x["window"] for x in e] == sys.argv[1:])' "$win_a" "$win_b")" True \
    "status --json is schema 2 and lists the branches and their windows in order"
  eq "$(bkf merge status --repo "$repo" --worktree "$wt_b" --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["place"]["state"])')" waiting \
    "b waits behind a"
  (cd "$wt_b" && TMUX_PANE=$pane_b bkf merge wait --timeout 0 >/dev/null 2>&1)
  eq "$?" 75 "b does not get the turn while a holds it"
  (cd "$wt_a" && TMUX_PANE=$pane_a bkf merge wait --timeout 5 >/dev/null 2>&1)
  eq "$?" 0 "a gets the turn at once"
  (cd "$wt_a" && TMUX_PANE=$pane_a bkf merge verify >/dev/null 2>&1 && TMUX_PANE=$pane_a bkf merge land >"$work/mq-a-land.out" 2>&1)
  eq "$?" 0 "a verifies and lands ($(tail -1 "$work/mq-a-land.out"))"
  (cd "$wt_b" && TMUX_PANE=$pane_b bkf merge wait --timeout 5 >/dev/null 2>&1)
  eq "$?" 0 "b gets the turn when a has landed"
  (cd "$wt_b" && git merge -q main -m "merge main into b" && TMUX_PANE=$pane_b bkf merge verify >/dev/null 2>&1 \
    && TMUX_PANE=$pane_b bkf merge land >"$work/mq-b-land.out" 2>&1)
  eq "$?" 0 "b merges main, verifies and lands"
  eq "$(git -C "$repo" show main:feature-a.txt 2>/dev/null)" a "a's change is on main"
  eq "$(git -C "$repo" show main:feature-b.txt 2>/dev/null)" b "b's change is on main"
  eq "$(bkf merge status --repo "$repo" --worktree "$wt_b" --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["place"]["in_queue"])')" False \
    "b is no longer in the queue"
  eq "$(bkf merge status --repo "$repo" --json | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["queues"][0]["entries"]))')" 0 \
    "the queue is empty"
  end
}

case_plan() {
  begin "plan run"
  local repo plan_dir plan_runs
  repo=$(mkrepo plan)
  plan_dir=$work/plan
  mkdir -p "$plan_dir" "$work/guides" "$work/state/plan"
  printf 'Goal\n' >"$plan_dir/goal.md"
  printf 'guide\n' >"$work/guides/agentic-work-implementation.md"
  printf 'guide\n' >"$work/guides/agentic-work-review.md"
  printf '## Result\nImplement it.\n' >"$plan_dir/unit.md"
  printf 'unit.md\n' >"$plan_dir/plan.txt"
  plan_runs=$work/plan-runs
  (
    cd "$repo" && PLAN_RUNS_DIR=$plan_runs PLAN_GUIDES=$work/guides FAKE_STATE=$work/state/plan \
      FAKE_IMPLS='{}' FAKE_REVIEW_VERDICTS='["pass"]' HARNESS_BACKEND=codex \
      bash "$bkf_root/agent-skills/skills/agentic-work/scripts/plan-run.sh" start --in-place sample \
      "$plan_dir/goal.md" "$plan_dir/plan.txt" >"$work/plan.out" 2>"$work/plan.err"
  )
  eq "$?" 0 "plan-run exits 0 ($(head -1 "$work/plan.err"))"
  end
}

suite() {
  local name=$1 log
  log=$work/suite-$(echo "$name" | tr -c 'a-z0-9' '-').log
  shift
  if (cd "$bkf_root" && "$@") >"$log" 2>&1; then
    echo "PASS $name"
  else
    echo "FAIL $name: exit $? (last line: $(tail -n 1 "$log" | tr -d '\r'))"
    failed=1
  fi
}

case_no_leftovers() {
  begin "no leftovers"
  local tmux_ls_after real_store_after new_entries
  t kill-server 2>/dev/null
  check "the throwaway tmux server is gone" bash -c '! command tmux -L "$1" ls >/dev/null 2>&1' _ "$sock"
  tmux_ls_after=$(command tmux ls -F '#{session_name}' 2>&1 | sort)
  eq "$tmux_ls_after" "$tmux_ls_before" "the user's default tmux server has no new session"
  real_store_after=$(real_store_snapshot)
  new_entries=$(comm -13 <(printf '%s\n' "$real_store_before") <(printf '%s\n' "$real_store_after"))
  eq "$new_entries" "" "the real store gains no entry in .merge or prepare"
  end
}

if [ -n "$bkf_missing" ]; then
  for c in "handoff from inside tmux" "app-style launch from outside tmux" \
    "delegate run" "merge queue" "plan run"; do
    skip "$c" "$bkf_missing"
  done
  skip "bkf suites" "$bkf_missing"
else
  t new-session -d -s main -n boot "sleep 3600"
  case_handoff
  case_app_style
  case_delegate
  case_merge_queue
  case_plan

  suite "bkf tooling tests" env PYTHONPATH=bkf/tooling "$py" -m unittest discover -s bkf/tooling/tests
  suite "harness tests" env PYTHONPATH=agent-skills/harness python3 -m unittest discover -s agent-skills/harness/tests
  suite "harness inject shell test" bash agent-skills/harness/tests/test-inject.sh
  suite "agentic-work tests" env PYTHONPATH=agent-skills/harness python3 -m unittest discover -s agent-skills/skills/agentic-work/tests
  suite "agentic-work delegate shell test" bash agent-skills/skills/agentic-work/tests/test-delegate-run.sh
  suite "agentic-work plan gate shell test" bash agent-skills/skills/agentic-work/tests/test-plan-run-gate.sh
  suite "bkf skills check" bkf skills --check .
  suite "bkf validate" bkf validate .
fi

case_no_leftovers
exit "$failed"
