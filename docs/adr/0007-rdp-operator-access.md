# ADR 0007 — Provide RDP (xrdp) access to the operator computer, gated behind the sudo security model

- **Status**: Accepted
- **Date**: 2026-11-29
- **Context**: The `ai-2027` substrate now ships a Linux + `sudo` provisioning
  toolkit (`scripts/setup_linux_sudo.sh`, PR #208) that creates a **non-root
  operator account** with a controlled, `visudo`-validated sudo grant. Some
  operator tasks need a graphical session — browser-based debugging, screen
  tooling, or remote pairing — which SSH alone does not provide. RDP (Remote
  Desktop Protocol) is the lowest-friction GUI remote-access path because
  Windows and macOS ship native RDP clients (no extra install), and `xrdp` is
  the mature open-source RDP server for Debian/Ubuntu operator hosts. This
  sandbox is network-restricted (no apt mirrors), so `xrdp` cannot be installed
  or validated here; this ADR records the decision for the **real self-hosted
  operator host**, not the dev sandbox.

## Decision

- Adopt **`xrdp`** on Debian/Ubuntu operator hosts as the sanctioned GUI
  remote-access server.
- RDP is bound to the **same operator account** created by the `sudo` toolkit
  (`setup_linux_sudo.sh`); it reuses that account's existing credential and
  sudo grant rather than introducing a second identity or password.
- Security gating mirrors the repository's fail-closed posture:
  1. **Encrypted transport** — `xrdp` serves over TLS with a valid certificate;
     plaintext `3389` is never exposed.
  2. **Network confinement** — the RDP port is reachable only from an
     allow-listed admin subnet / VPN, never from `0.0.0.0` publicly.
  3. **Authentication required** — RDP login authenticates against the operator
     account; **passwordless sudo is NOT extended to the RDP session** (the
     operator still authenticates to gain a desktop, then escalates per the
     sudoers drop-in).
  4. **Auditability** — session start/stop and privilege use are logged (reuse
     the `sudo` log path `/var/log/sudo.log` convention); an idle timeout
     disconnects stale sessions.
  5. **Reproducible setup** — installation/enablement is idempotent and performed
     by a setup script (extension of `setup_linux_sudo.sh` or a sibling
     `setup_rdp.sh`), with a `--check` mode that validates the xrdp config, the
     TLS cert, and the firewall rule offline.
- **Rejected alternatives**: VNC (weaker native auth/transport unless tunneled),
  commercial RDP gateways (cost + external dependency), and exposing `3389`
  publicly (unacceptable attack surface).

## Consequences

- The operator gains GUI access from standard RDP clients without extra
  software, on top of the already-provisioned `sudo` account.
- Attack surface grows relative to SSH-only access; it is mitigated by TLS +
  subnet allow-list + audit logging + reuse of the existing `sudo` security
  model, and remains fail-closed (missing cert or firewall rule ⇒ RDP stays
  disabled, never silently open).
- Accepted on 2026-11-29. It **cannot be validated inside the network-restricted
  sandbox** (no apt mirrors to install `xrdp`); the setup must be verified on
  the real host (xrdp config parse, TLS cert presence, firewall rule, and a
  successful authenticated login) before RDP is turned on for any non-localhost
  client. Until that real-host report exists, RDP remains *disabled* (fail-closed).
- Follow-up: ship `scripts/setup_rdp.sh` (idempotent, fail-closed installer that
  reuses the operator account from `scripts/setup_linux_sudo.sh`) and document
  the RDP setup in `infra/linux-sudo/README.md` alongside the sudo checks.
