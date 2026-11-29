# Linux + sudo tooling

Reusable, fail-closed provisioning for a **non-root operator that can escalate
with `sudo`** on a Linux host. This is the "Linux and sudo tools" building block
for the `ai-2027` substrate: a script to set it up on any machine, an offline
test for it, and a container image that ships it pre-configured.

## What's here

| Path | Purpose |
|------|---------|
| `scripts/setup_linux_sudo.sh` | Idempotent provisioner: installs `sudo`, creates/grants a sudoer, drops in a validated sudoers file. Never edits `/etc/sudoers` by hand. |
| `scripts/test_setup_linux_sudo.py` | Offline (no-network) tests exercising `--dry-run`, `--check`, `--help`, and `visudo` validation. |
| `infra/linux-sudo/Dockerfile` | Debian 12 image with `sudo` pre-configured for a non-root `agent` user. |
| `infra/linux-sudo/sudoers.d/ai2027-operator` | Static example sudoers drop-in used by the Docker image. |

## Quick start (bare metal / VM)

Run as root (or via an existing sudo). The script detects apt/dnf/yum/apk/zypper,
installs `sudo` if missing, and writes a validated drop-in to
`/etc/sudoers.d/ai2027-<user>`.

```bash
# Install sudo for the user that invoked sudo (recommended)
sudo ./scripts/setup_linux_sudo.sh

# Install for a specific user, creating it if absent, passwordless for automation
sudo ./scripts/setup_linux_sudo.sh --user agent --create-user --passwordless

# Preview the plan + generated sudoers without changing anything
./scripts/setup_linux_sudo.sh --dry-run --user agent

# Report the current state (no root required)
./scripts/setup_linux_sudo.sh --check --user agent

# Verify afterwards
sudo -l -U agent
```

### Environment overrides

| Variable | Default | Meaning |
|----------|---------|---------|
| `AI2027_SUDO_USER` | `$SUDO_USER` / current user | Target sudoer. |
| `AI2027_SUDO_NOPASSWD` | `0` | `1` = allow passwordless sudo. |
| `AI2027_SUDO_GROUP` | `sudo` (Debian) / `wheel` (RHEL) | Group granted sudo. |
| `AI2027_SUDO_TIMEOUT` | `15` | `timestamp_timeout` in minutes. |
| `AI2027_SUDO_LOG` | `/var/log/sudo.log` | Sudo audit log path. |

## Safety model (fail-closed)

- **Never edits `/etc/sudoers` directly** — only a `/etc/sudoers.d/` drop-in.
- The generated drop-in is syntax-checked with **`visudo -c` before install**;
  an invalid file aborts the run, so privilege is never partially changed.
- **Passwordless sudo is opt-in** (`--passwordless` / `AI2027_SUDO_NOPASSWD=1`).
  The default requires a password to avoid silently widening the attack surface.
- Changing system state **requires root**; `--check` and `--dry-run` are
  read-only and run unprivileged.

## Container image

```bash
docker build -f infra/linux-sudo/Dockerfile -t ai2027-linux-sudo .
docker run --rm -it ai2027-linux-sudo sudo -l
```

The build fails if the sudoers drop-in does not pass `visudo -c`, so a broken
config never ships.

## Tests

```bash
python3 scripts/test_setup_linux_sudo.py -v
```

Exercises the real shell script (no network): help/usage, unknown-option
rejection, a valid JSON dry-run plan, password-required-by-default, and
`visudo` validation of the generated sudoers when `visudo` is present.
