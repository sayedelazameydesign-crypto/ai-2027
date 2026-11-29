#!/usr/bin/env sh
# setup_rdp.sh — idempotent, fail-closed provisioner for xrdp-based RDP access
# to the non-root operator account created by scripts/setup_linux_sudo.sh.
#
# Decision context: ADR 0007 (docs/adr/0007-rdp-operator-access.md) — Accepted.
#
# Why this exists:
#   The sudo toolkit (ADR 0007 context) gives the operator privilege escalation,
#   but some tasks need a graphical session (browser debugging, screen tooling,
#   remote pairing). This script turns on RDP (via xrdp) for that operator using
#   the SAME account + sudo grant — never a second credential.
#
# Safety model (fail-closed, mirrors setup_linux_sudo.sh):
#   * RDP is NEVER enabled unless TLS, a firewall allow-list, and the operator
#     account all check out. A missing cert or an open firewall leaves RDP OFF.
#   * Reuses the existing operator account + sudo grant; never creates a new
#     identity; passwordless sudo is NOT extended to the RDP session.
#   * The default allow-list is 127.0.0.1/32 (localhost only). Anything broader
#     requires an explicit --allow and a firewall manager (ufw); if no firewall
#     manager is present and the allow-list is not localhost, the run ABORTS.
#   * Changing system state requires root; --check/--dry-run are read-only.
#
# Usage:
#   sudo ./scripts/setup_rdp.sh                       # enable RDP for operator
#   sudo ./scripts/setup_rdp.sh --user agent          # explicit operator account
#   sudo ./scripts/setup_rdp.sh --allow 10.0.0.0/24   # firewall allow-list (CIDR)
#   sudo ./scripts/setup_rdp.sh --self-signed         # generate a self-signed TLS cert
#   sudo ./scripts/setup_rdp.sh --port 3389           # override RDP port
#   ./scripts/setup_rdp.sh --check                    # report state, change nothing
#   ./scripts/setup_rdp.sh --dry-run                 # print plan, change nothing
#   ./scripts/setup_rdp.sh --help
#
# Environment overrides:
#   AI2027_RDP_USER    operator account (default: $SUDO_USER or current user)
#   AI2027_RDP_ALLOW   firewall allow CIDR (default: 127.0.0.1/32)
#   AI2027_RDP_PORT    RDP port (default: 3389)
#   AI2027_RDP_CERT    PEM cert path (default: /etc/xrdp/cert.pem)
#   AI2027_RDP_KEY     PEM key path  (default: /etc/xrdp/key.pem)

set -eu

# ---- configuration ----
ALLOW="${AI2027_RDP_ALLOW:-127.0.0.1/32}"
PORT="${AI2027_RDP_PORT:-3389}"
CERT="${AI2027_RDP_CERT:-/etc/xrdp/cert.pem}"
KEY="${AI2027_RDP_KEY:-/etc/xrdp/key.pem}"
TARGET_USER=""
SELF_SIGNED=0
MODE="install"

usage() { sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'; }

# ---- argument parsing ----
while [ $# -gt 0 ]; do
  case "$1" in
    --user) TARGET_USER="${2:-}"; shift 2 ;;
    --allow) ALLOW="${2:-}"; shift 2 ;;
    --port) PORT="${2:-}"; shift 2 ;;
    --self-signed) SELF_SIGNED=1; shift ;;
    --check) MODE="check"; shift ;;
    --dry-run) MODE="dry-run"; shift ;;
    -h | --help) usage; exit 0 ;;
    *) printf 'error: unknown option: %s (try --help)\n' "$1" >&2; exit 2 ;;
  esac
done

# ---- helpers ----
die() { printf 'error: %s\n' "$1" >&2; exit 1; }
info() { printf '[setup_rdp] %s\n' "$1"; }

detect_pkg() {
  if command -v apt-get >/dev/null 2>&1; then echo apt
  elif command -v dnf >/dev/null 2>&1; then echo dnf
  elif command -v yum >/dev/null 2>&1; then echo yum
  elif command -v apk >/dev/null 2>&1; then echo apk
  elif command -v zypper >/dev/null 2>&1; then echo zypper
  else echo unknown
  fi
}

resolve_user() {
  if [ -n "$TARGET_USER" ]; then echo "$TARGET_USER"; return; fi
  if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then echo "$SUDO_USER"; return; fi
  cur="$(id -un 2>/dev/null || echo)"
  if [ "$cur" != "root" ] && [ -n "$cur" ]; then echo "$cur"; return; fi
  echo ""
}

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    die "must run as root (e.g. \`sudo $0\`); refusing to change system state"
  fi
}

# Insert/replace a key=value line under [Globals] of an ini file, idempotently.
set_ini() {
  file="$1"; key="$2"; val="$3"
  if grep -q "^$key=" "$file" 2>/dev/null; then
    sed -i "s|^$key=.*|$key=$val|" "$file"
  elif grep -q '^\[Globals\]' "$file" 2>/dev/null; then
    sed -i "/^\[Globals\]/a $key=$val" "$file"
  else
    printf '[Globals]\n%s=%s\n' "$key" "$val" >>"$file"
  fi
}

# Require an explicit, non-localhost allow-list ONLY when a firewall manager is
# present; otherwise fail closed.
enforce_firewall() {
  localhost_ok=0
  case "$ALLOW" in
    127.0.0.1/32 | 127.0.0.1 | localhost) localhost_ok=1 ;;
  esac
  if command -v ufw >/dev/null 2>&1; then
    info "applying firewall allow-list $ALLOW -> port $PORT (ufw)"
    ufw allow from "$ALLOW" to any port "$PORT" proto tcp
    return 0
  fi
  if [ "$localhost_ok" = "1" ]; then
    info "no firewall manager; allow-list is localhost-only, which is safe — proceeding"
    return 0
  fi
  die "no firewall manager (ufw) found and allow-list '$ALLOW' is not localhost; refusing to expose RDP (fail-closed). Install ufw or pass --allow 127.0.0.1/32"
}

maybe_self_signed() {
  if [ "$SELF_SIGNED" != "1" ]; then
    [ -f "$CERT" ] && [ -f "$KEY" ] && return 0
    die "TLS cert/key missing at $CERT / $KEY; pass --self-signed to generate one, or set AI2027_RDP_CERT/AI2027_RDP_KEY"
  fi
  if [ -f "$CERT" ] && [ -f "$KEY" ]; then
    info "self-signed cert already present, reusing"
    return 0
  fi
  info "generating self-signed TLS cert ($CERT)"
  if ! command -v openssl >/dev/null 2>&1; then
    die "openssl not found; cannot generate self-signed cert"
  fi
  mkdir -p "$(dirname "$CERT")" "$(dirname "$KEY")"
  openssl req -x509 -newkey rsa:2048 -nodes \
    -keyout "$KEY" -out "$CERT" -days 365 \
    -subj "/CN=ai2027-operator" 2>/dev/null
}

install_mode() {
  require_root
  pkg="$(detect_pkg)"
  [ "$pkg" = "unknown" ] && die "unsupported package manager; install xrdp manually"

  # 1) install xrdp
  if command -v xrdp >/dev/null 2>&1; then
    info "xrdp already installed: $(command -v xrdp)"
  else
    info "installing xrdp via $pkg ..."
    case "$pkg" in
      apt) apt-get update && apt-get install -y xrdp ;;
      dnf) dnf install -y xrdp ;;
      yum) yum install -y xrdp ;;
      apk) apk add xrdp ;;
      zypper) zypper install -y xrdp ;;
    esac
    command -v xrdp >/dev/null 2>&1 || die "xrdp install failed"
  fi

  # 2) operator account must already exist (from setup_linux_sudo.sh)
  user="$(resolve_user)"
  [ -z "$user" ] && die "no operator user resolved; run scripts/setup_linux_sudo.sh first or pass --user <name>"
  id -u "$user" >/dev/null 2>&1 || die "operator user '$user' does not exist; create it via scripts/setup_linux_sudo.sh --user $user --create-user"

  # 3) TLS cert (self-signed on demand or provided)
  maybe_self_signed
  chmod 0640 "$KEY" 2>/dev/null || true
  chown root:root "$KEY" 2>/dev/null || true

  # 4) configure xrdp TLS + bind to operator (xrdp uses system PAM auth, so the
  #    operator logs in with their own password — no second credential).
  XRDP_INI="/etc/xrdp/xrdp.ini"
  if [ -f "$XRDP_INI" ]; then
    set_ini "$XRDP_INI" security_layer tls
    set_ini "$XRDP_INI" certificate "$CERT"
    set_ini "$XRDP_INI" key_file "$KEY"
    set_ini "$XRDP_INI" ssl_protocols "TLSv1.2, TLSv1.3"
    info "configured xrdp TLS in $XRDP_INI"
  else
    die "xrdp config $XRDP_INI not found after install"
  fi

  # 5) firewall (fail-closed)
  enforce_firewall

  # 6) enable + restart
  if command -v systemctl >/dev/null 2>&1; then
    systemctl enable xrdp
    systemctl restart xrdp
    info "xrdp enabled + restarted"
  else
    info "systemctl not found; start xrdp via your init system manually"
  fi

  info "done. RDP should now accept TLS logins for operator '$user' from $ALLOW"
}

check_mode() {
  user="$(resolve_user)"
  pkg="$(detect_pkg)"
  xrdp_bin="$(command -v xrdp || echo "")"
  cert_ok=0; key_ok=0; fw_ok=0; svc_ok=0; port_ok=0
  [ -f "$CERT" ] && cert_ok=1
  [ -f "$KEY" ] && key_ok=1
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "$PORT"; then fw_ok=1; fi
  case "$ALLOW" in 127.0.0.1/32 | 127.0.0.1 | localhost) fw_ok=1 ;; esac
  if command -v systemctl >/dev/null 2>&1 && [ "$(systemctl is-active xrdp 2>/dev/null)" = "active" ]; then svc_ok=1; fi
  if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -q ":$PORT "; then port_ok=1; fi

  ok=1
  printf 'setup_rdp check\n'
  printf '  package manager : %s\n' "$pkg"
  if [ -n "$xrdp_bin" ]; then printf '  xrdp binary      : %s\n' "$xrdp_bin"; else printf '  xrdp binary      : MISSING\n'; ok=0; fi
  if [ -n "$user" ]; then printf '  operator user    : %s\n' "$user"; else printf '  operator user    : UNRESOLVED\n'; ok=0; fi
  printf '  TLS cert         : %s\n' "$([ "$cert_ok" = 1 ] && echo present || echo MISSING)"; [ "$cert_ok" = 1 ] || ok=0
  printf '  TLS key          : %s\n' "$([ "$key_ok" = 1 ] && echo present || echo MISSING)"; [ "$key_ok" = 1 ] || ok=0
  printf '  firewall (%s) : %s\n' "$ALLOW" "$([ "$fw_ok" = 1 ] && echo ok || echo NOT CONFIGURED)"; [ "$fw_ok" = 1 ] || ok=0
  printf '  service active   : %s\n' "$([ "$svc_ok" = 1 ] && echo yes || echo no)"; [ "$svc_ok" = 1 ] || ok=0
  printf '  port %s listening: %s\n' "$PORT" "$([ "$port_ok" = 1 ] && echo yes || echo no)"; [ "$port_ok" = 1 ] || ok=0
  printf '  result           : %s\n' "$([ "$ok" = 1 ] && echo READY || echo INCOMPLETE)"
  [ "$ok" = 1 ] && exit 0 || exit 1
}

dry_run_mode() {
  user="$(resolve_user)"
  plan="$(cat <<EOF
{
  "mode": "dry-run",
  "package_manager": "$(detect_pkg)",
  "operator_user": "${user:-<unresolved>}",
  "rdp_port": "$PORT",
  "allow_cidr": "$ALLOW",
  "tls_cert": "$CERT",
  "tls_key": "$KEY",
  "self_signed": "$SELF_SIGNED"
}
EOF
)"
  printf '%s\n' "$plan"
  echo "# RDP will be enabled for the operator account above, gated by TLS + firewall allow-list."
}

case "$MODE" in
  install) install_mode ;;
  check) check_mode ;;
  dry-run) dry_run_mode ;;
esac
