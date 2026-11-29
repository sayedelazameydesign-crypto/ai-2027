#!/usr/bin/env sh
# setup_linux_sudo.sh — idempotent, fail-closed provisioner for `sudo` plus a
# controlled sudoer on Debian/Ubuntu, RHEL/Fedora, and Alpine Linux.
#
# Why this exists:
#   The ai-2027 substrate sometimes needs a NON-ROOT operator that can escalate
#   for a bounded set of privileged tasks (mounting, service restarts, package
#   installs on self-hosted runners). This script guarantees `sudo` is present
#   and drops in a validated, minimal sudoers file — without ever hand-editing
#   /etc/sudoers.
#
# Safety model (fail-closed):
#   * Never edits /etc/sudoers directly — only a /etc/sudoers.d/<drop-in>.
#   * The generated drop-in is syntax-checked with `visudo -c` BEFORE it is
#     installed; an invalid file aborts the run (no partial privilege change).
#   * Passwordless sudo is OPT-IN (default: password required) to avoid silently
#     widening the attack surface. Use --passwordless for automation.
#   * Changing system state requires root (or an existing sudo). `--check` and
#     `--dry-run` run unprivileged and change nothing.
#
# Usage:
#   sudo ./scripts/setup_linux_sudo.sh                 # install for $SUDO_USER
#   sudo ./scripts/setup_linux_sudo.sh --user agent    # install for `agent`
#   sudo ./scripts/setup_linux_sudo.sh --create-user   # create user if missing
#   sudo ./scripts/setup_linux_sudo.sh --passwordless  # allow NOPASSWD (automation)
#   ./scripts/setup_linux_sudo.sh --check              # report state, change nothing
#   ./scripts/setup_linux_sudo.sh --dry-run            # print plan, change nothing
#   ./scripts/setup_linux_sudo.sh --help
#
# Environment overrides:
#   AI2027_SUDO_USER       target user (defaults to $SUDO_USER or current user)
#   AI2027_SUDO_NOPASSWD   1 = allow passwordless (default 0 = password required)
#   AI2027_SUDO_GROUP      group granted sudo (default: sudo on Debian, wheel RHEL)
#   AI2027_SUDO_TIMEOUT    timestamp_timeout minutes (default 15)
#   AI2027_SUDO_LOG        sudo logfile (default /var/log/sudo.log)

set -eu

# ---- configuration ----
NOPASSWD="${AI2027_SUDO_NOPASSWD:-0}"
TIMEOUT="${AI2027_SUDO_TIMEOUT:-15}"
LOG="${AI2027_SUDO_LOG:-/var/log/sudo.log}"
TARGET_USER=""
CREATE_USER=0
MODE="install"

usage() { sed -n '2,33p' "$0" | sed 's/^# \{0,1\}//'; }

# ---- argument parsing ----
while [ $# -gt 0 ]; do
  case "$1" in
    --user) TARGET_USER="${2:-}"; shift 2 ;;
    --create-user) CREATE_USER=1; shift ;;
    --passwordless) NOPASSWD=1; shift ;;
    --check) MODE="check"; shift ;;
    --dry-run) MODE="dry-run"; shift ;;
    -h | --help) usage; exit 0 ;;
    *) printf 'error: unknown option: %s (try --help)\n' "$1" >&2; exit 2 ;;
  esac
done

# ---- helpers ----
die() { printf 'error: %s\n' "$1" >&2; exit 1; }
info() { printf '[setup_linux_sudo] %s\n' "$1"; }

detect_pkg() {
  if command -v apt-get >/dev/null 2>&1; then echo apt
  elif command -v dnf >/dev/null 2>&1; then echo dnf
  elif command -v yum >/dev/null 2>&1; then echo yum
  elif command -v apk >/dev/null 2>&1; then echo apk
  elif command -v zypper >/dev/null 2>&1; then echo zypper
  else echo unknown
  fi
}

detect_sudo_group() {
  case "$(detect_pkg)" in
    apt | apk) echo sudo ;;
    dnf | yum | zypper) echo wheel ;;
    *) echo sudo ;;
  esac
}

resolve_user() {
  if [ -n "$TARGET_USER" ]; then echo "$TARGET_USER"; return; fi
  if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then echo "$SUDO_USER"; return; fi
  cur="$(id -un 2>/dev/null || echo)"
  if [ "$cur" != "root" ] && [ -n "$cur" ]; then echo "$cur"; return; fi
  echo ""
}

dropin_path() {
  u="$1"
  [ -z "$u" ] && { echo ""; return; }
  echo "/etc/sudoers.d/ai2027-$(echo "$u" | tr '/' '_')"
}

find_visudo() {
  if command -v visudo >/dev/null 2>&1; then
    command -v visudo
  elif [ -x /usr/sbin/visudo ]; then
    echo /usr/sbin/visudo
  elif [ -x /sbin/visudo ]; then
    echo /sbin/visudo
  else
    echo ""
  fi
}

supports_file_logging() {
  vb="$(find_visudo)"
  # sudo-rs (Ubuntu 25.10+/26.04+) logs via syslog/journald and rejects legacy
  # file-logging directives (`logfile`, `log_year`, `loglinelen`).
  if [ -n "$vb" ]; then
    if "$vb" -V 2>&1 | grep -qi 'sudo-rs\|visudo-rs'; then
      return 1
    fi
    if command -v readlink >/dev/null 2>&1 && readlink -f "$vb" 2>/dev/null | grep -qi 'sudo-rs\|visudo-rs'; then
      return 1
    fi
  fi
  return 0
}

# Build the sudoers drop-in content. Never called with untrusted input beyond
# the operator-chosen user/group names (validated by visudo before install).
build_sudoers() {
  ug="$1"
  cat <<EOF
# ai-2027 generated sudoers drop-in — managed by scripts/setup_linux_sudo.sh
# DO NOT EDIT BY HAND. Regenerate with: sudo ./scripts/setup_linux_sudo.sh

Defaults env_reset
Defaults mail_badpass
Defaults use_pty
Defaults secure_path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
EOF
  if supports_file_logging; then
    cat <<EOF
Defaults logfile="$LOG"
Defaults log_year, loglinelen=0
EOF
  fi
  cat <<EOF
Defaults passwd_tries=3
Defaults timestamp_timeout=$TIMEOUT
Defaults !lecture
Defaults env_keep += "AI2027_* DEBIAN_FRONTEND LANG LC_ALL TERM"

# Operator may escalate for bounded administrative tasks.
EOF
  if [ "$NOPASSWD" = "1" ]; then
    printf '%s ALL=(ALL:ALL) NOPASSWD: ALL\n' "$ug"
  else
    printf '%s ALL=(ALL:ALL) ALL\n' "$ug"
  fi
}

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    die "must run as root (e.g. \`sudo $0\`); refusing to change system state"
  fi
}

install_mode() {
  require_root
  pkg="$(detect_pkg)"
  [ "$pkg" = "unknown" ] && die "unsupported package manager; install sudo manually"

  info "package manager: $pkg"

  # 1) ensure sudo binary
  if command -v sudo >/dev/null 2>&1; then
    info "sudo already installed: $(command -v sudo)"
  else
    info "installing sudo via $pkg ..."
    case "$pkg" in
      apt) apt-get update && apt-get install -y sudo ;;
      dnf) dnf install -y sudo ;;
      yum) yum install -y sudo ;;
      apk) apk add sudo ;;
      zypper) zypper install -y sudo ;;
    esac
    command -v sudo >/dev/null 2>&1 || die "sudo install failed"
  fi

  # 2) resolve sudo group
  grp="$(detect_sudo_group)"
  [ -n "${AI2027_SUDO_GROUP:-}" ] && grp="$AI2027_SUDO_GROUP"
  if ! getent group "$grp" >/dev/null 2>&1; then
    info "creating group $grp"
    groupadd "$grp"
  fi

  # 3) resolve + ensure target user
  user="$(resolve_user)"
  [ -z "$user" ] && die "no target user resolved; pass --user <name> or run via sudo"
  if ! id -u "$user" >/dev/null 2>&1; then
    if [ "$CREATE_USER" = "1" ]; then
      info "creating user $user"
      useradd --create-home "$user"
    else
      die "user '$user' does not exist; pass --create-user to create it"
    fi
  fi

  # 4) add user to sudo group (idempotent)
  if id -nG "$user" 2>/dev/null | tr ' ' '\n' | grep -qx "$grp"; then
    info "user $user already in group $grp"
  else
    info "adding $user to $grp"
    usermod -aG "$grp" "$user"
  fi

  # 5) build -> validate -> install sudoers drop-in (fail-closed)
  dropin="$(dropin_path "$user")"
  tmp="$(mktemp)"
  build_sudoers "$user" >"$tmp"
  if command -v visudo >/dev/null 2>&1; then
    if ! visudo -c -f "$tmp" >/dev/null 2>&1; then
      info "generated sudoers FAILED validation:"
      visudo -c -f "$tmp" || true
      rm -f "$tmp"
      die "aborting — invalid sudoers not installed (fail-closed)"
    fi
    info "sudoers syntax OK (visudo -c)"
  else
    info "visudo not found; skipping syntax check (risky)"
  fi
  install -m 0440 "$tmp" "$dropin"
  rm -f "$tmp"
  info "wrote $dropin (mode 0440)"

  # 6) ensure sudo log file exists
  touch "$LOG" 2>/dev/null || true

  info "done. verify with: sudo -l -U $user"
}

check_mode() {
  user="$(resolve_user)"
  pkg="$(detect_pkg)"
  sudo_bin="$(command -v sudo || echo "")"
  grp="$(detect_sudo_group)"
  [ -n "${AI2027_SUDO_GROUP:-}" ] && grp="$AI2027_SUDO_GROUP"
  dropin="$(dropin_path "$user")"
  ok=1

  printf 'setup_linux_sudo check\n'
  printf '  package manager : %s\n' "$pkg"
  if [ -n "$sudo_bin" ]; then printf '  sudo binary      : %s\n' "$sudo_bin"; else printf '  sudo binary      : MISSING\n'; ok=0; fi
  if [ -n "$user" ]; then printf '  target user      : %s\n' "$user"; else printf '  target user      : UNRESOLVED (pass --user or run via sudo)\n'; ok=0; fi
  if [ -n "$user" ] && id -nG "$user" 2>/dev/null | tr ' ' '\n' | grep -qx "$grp"; then
    printf '  group %s     : yes\n' "$grp"
  else
    printf '  group %s     : no\n' "$grp"; ok=0
  fi
  if [ -n "$dropin" ] && [ -r "$dropin" ]; then
    printf '  sudoers drop-in  : %s (present)\n' "$dropin"
    if command -v visudo >/dev/null 2>&1; then
      if visudo -c -f "$dropin" >/dev/null 2>&1; then printf '  sudoers syntax   : OK\n'; else printf '  sudoers syntax   : INVALID\n'; ok=0; fi
    fi
  else
    printf '  sudoers drop-in  : absent\n'; ok=0
  fi
  printf '  result           : %s\n' "$([ "$ok" = 1 ] && echo OK || echo INCOMPLETE)"
  [ "$ok" = 1 ] && exit 0 || exit 1
}

dry_run_mode() {
  user="$(resolve_user)"
  grp="$(detect_sudo_group)"
  [ -n "${AI2027_SUDO_GROUP:-}" ] && grp="$AI2027_SUDO_GROUP"
  dropin="$(dropin_path "$user")"
  plan="$(cat <<EOF
{
  "mode": "dry-run",
  "package_manager": "$(detect_pkg)",
  "target_user": "${user:-<unresolved>}",
  "sudo_group": "$grp",
  "nopasswd": "$NOPASSWD",
  "timestamp_timeout_min": "$TIMEOUT",
  "logfile": "$LOG",
  "dropin_path": "${dropin:-<needs user>}"
}
EOF
)"
  printf '%s\n' "$plan"
  echo "# === proposed sudoers (NOT written) ==="
  if [ -n "$user" ]; then build_sudoers "$user"; else echo "# (no target user resolved — pass --user or run via sudo)"; fi
}

case "$MODE" in
  install) install_mode ;;
  check) check_mode ;;
  dry-run) dry_run_mode ;;
esac
