#!/usr/bin/env bash
# Install ssh-drop on your laptop (the machine you run `ssh` from).
#
#   ./install.sh               install, and make `ssh` go through ssh-drop
#   ./install.sh --no-alias    install only; run `ssh-drop` yourself
#   ./install.sh --uninstall   remove ssh-drop and the alias
#
# Works from a clone of the repo, or piped from curl:
#   curl -fsSL https://raw.githubusercontent.com/ayeangad/ssh-drop/main/install.sh | bash
#
# Environment: SSH_DROP_PREFIX (install folder, default ~/.local/bin)
set -euo pipefail

REPO_RAW=${SSH_DROP_REPO_RAW:-https://raw.githubusercontent.com/ayeangad/ssh-drop/main}
BIN_DIR=${SSH_DROP_PREFIX:-$HOME/.local/bin}
MARK='# ssh-drop: drag files into remote ssh sessions'
ALIAS_LINE='alias ssh=ssh-drop'

ALIAS=1 UNINSTALL=0
for a in "$@"; do
  case "$a" in
    --no-alias) ALIAS=0 ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $a (try --help)" >&2; exit 2 ;;
  esac
done

rcfiles() { for rc in "$HOME/.zshrc" "$HOME/.bashrc"; do [ -f "$rc" ] && echo "$rc"; done; return 0; }

drop_alias() {  # remove our marker + alias lines from a shell rc file, keep the rest
  local tmp; tmp=$(mktemp)
  awk -v m="$MARK" -v a="$ALIAS_LINE" '$0==m || $0==a {next} {print}' "$1" > "$tmp"
  cat "$tmp" > "$1"; rm -f "$tmp"
}

if [ "$UNINSTALL" = 1 ]; then
  rm -f "$BIN_DIR/ssh-drop"
  for rc in $(rcfiles); do drop_alias "$rc"; done
  echo "removed $BIN_DIR/ssh-drop and the ssh alias. Open a new shell."
  exit 0
fi

case "$(uname -s)" in
  Darwin|Linux) ;;
  *) echo "ssh-drop supports macOS and Linux (on Windows, use WSL)" >&2; exit 1 ;;
esac
command -v python3 >/dev/null || { echo "ssh-drop needs python3 (3.9 or newer)" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' \
  || { echo "ssh-drop needs python3 3.9 or newer (found $(python3 -V 2>&1))" >&2; exit 1; }
command -v ssh >/dev/null || { echo "ssh-drop needs an ssh client" >&2; exit 1; }

mkdir -p "$BIN_DIR"
SRC=""  # the clone we run from; empty when piped from curl
[ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ] && SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [ -n "$SRC" ] && [ -f "$SRC/ssh-drop" ]; then
  install -m 755 "$SRC/ssh-drop" "$BIN_DIR/ssh-drop"
else
  tmp=$(mktemp)
  curl -fsSL "$REPO_RAW/ssh-drop" -o "$tmp"
  install -m 755 "$tmp" "$BIN_DIR/ssh-drop"
  rm -f "$tmp"
fi
echo "installed $BIN_DIR/ssh-drop"

if [ "$ALIAS" = 1 ]; then
  rcs=$(rcfiles)
  if [ -z "$rcs" ]; then
    rc="$HOME/.zshrc"; [ "${SHELL##*/}" = bash ] && rc="$HOME/.bashrc"
    touch "$rc"; rcs=$rc
  fi
  for rc in $rcs; do
    if grep -qx "$ALIAS_LINE" "$rc"; then
      echo "$rc already has the ssh alias"
    else
      printf '\n%s\n%s\n' "$MARK" "$ALIAS_LINE" >> "$rc"
      echo "added \`$ALIAS_LINE\` to $rc"
    fi
  done
  echo "open a new shell (or run: source <your rc file>), then just use ssh as usual"
else
  echo "run \`ssh-drop <host>\` in place of \`ssh <host>\`"
fi

case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "note: $BIN_DIR is not on your PATH; add it in your shell rc file" ;; esac
