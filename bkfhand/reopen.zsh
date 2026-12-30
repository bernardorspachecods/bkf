zmodload zsh/system

function claude {
  emulate -L zsh
  setopt extendedglob
  # ext: Claude Code's shell snapshot carries this function into agents' non-interactive tool shells
  if [[ ! -o interactive || ! -t 0 || ! -t 1 ]] ||
     (( ${@[(I)(-[a-zA-Z]#p[a-zA-Z]#|--print|--bg|--background|--fork-session)]} )); then
    command claude "$@"
    return
  fi
  # ext: claude keeps an inherited entrypoint, and a tmux server can hand a headless one to the user's own pane
  local +x CLAUDE_CODE_ENTRYPOINT
  # ext: zsh expands a command's prefix assignments after forking, where this is claude's own pid
  local request shell=$sysparams[pid]
  request=$(command mktemp "${TMPDIR:-/tmp}/bkfhand-reopen.XXXXXX") || { command claude "$@"; return }
  BKFHAND_REOPEN_FILE=$request BKFHAND_REOPEN_SHELL=$shell command claude "$@"
  local code=$? id folder
  { IFS= read -r -d '' id && IFS= read -r -d '' folder } < $request
  command rm -f -- $request
  [[ -n $id && -n $folder ]] || return $code

  local -a carried
  local word i
  for (( i = 1; i <= $#; i++ )); do
    word=${@[i]}
    case $word in
      --) break ;;
      --dangerously-skip-permissions|--model=*|--effort=*|--permission-mode=*|--remote-control=*)
        carried+=($word) ;;
      --model|--effort|--permission-mode)
        carried+=($word "${@[++i]}") ;;
      --remote-control)
        carried+=($word)
        if (( i < $# )) && [[ ${@[i+1]} != -* ]]; then carried+=("${@[++i]}"); fi ;;
      --add-dir=*)
        carried+=(--add-dir=$(_bkfhand_from_here ${word#*=})) ;;
      --add-dir)
        carried+=($word)
        while (( i < $# )) && [[ ${@[i+1]} != -* ]]; do
          (( i++ ))
          carried+=("$(_bkfhand_from_here ${@[i]})")
        done ;;
    esac
  done
  ( builtin cd -q -- $folder && command bkf hand "${carried[@]}" --resume $id )
}

function _bkfhand_from_here {
  if [[ $1 == [/~]* ]]; then print -r -- $1; else print -r -- ${1:a}; fi
}
