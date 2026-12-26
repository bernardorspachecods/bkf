if [ -n "${ZSH_VERSION-}" ]; then
  setopt NO_NOMATCH
fi

# ext: without a template, the mktemp of macOS ignores TMPDIR for a folder that a unit's sandbox refuses
mktemp() {
  local folder="${TMPDIR:-/tmp}"
  case "$*" in
    "" | -d) command mktemp "$@" "${folder%/}/tmp.XXXXXXXXXX" ;;
    *) command mktemp "$@" ;;
  esac
}
