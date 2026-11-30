"""Operate only this pre-prod Compose project without provisioning or deleting data.

Configuration checks and mocked command tests are not Docker/host acceptance.
No shell, cloud API, secret contents, implicit migration or destructive cleanup.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

BUNDLE = Path(__file__).resolve().parent
ROOT = BUNDLE.parents[1]
PROJECT = "ai2027-studio-preprod"
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
HOST = re.compile(
    r"(?=.{4,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*\Z"
)
FIELDS = frozenset(
    {"public_host", "acme_email", "auth_file", "data_dir", "tls_dir", "state_dir"}
)


def read_private_json(path: Path) -> dict:
    """Read bounded operator state/config without following symlinks or printing input."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        meta = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_mode & 0o077
            or meta.st_uid != os.geteuid()
            or meta.st_size > 16_384
        ):
            raise ValueError("Configuration/state must be private, owned and bounded.")
        data = json.loads(stream.read(16_385))
    if not isinstance(data, dict):
        raise ValueError("Expected an operator configuration object.")
    return data


def plain_path(value: str) -> Path:
    """Refuse implicit creation, symlink components, checkout state and filesystem root."""
    path = Path(value)
    if (
        not path.is_absolute()
        or path != path.resolve(strict=True)
        or path == Path("/")
        or path.is_relative_to(ROOT)
    ):
        raise ValueError(
            "Runtime paths must be existing, absolute and outside the checkout."
        )
    return path


def load_config(path: Path) -> dict[str, str]:
    """Validate public configuration and file metadata without reading any secrets."""
    data = read_private_json(path)
    if data.keys() != FIELDS or any(
        not isinstance(value, str) for value in data.values()
    ):
        raise ValueError("Unsupported configuration fields.")
    host = data["public_host"]
    if (
        not HOST.fullmatch(host)
        or host.endswith((".invalid", ".test", ".localhost"))
        or "trycloudflare.com" == host
        or host.endswith(".trycloudflare.com")
    ):
        raise ValueError("A stable public DNS hostname is required.")
    if not re.fullmatch(
        r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+", data["acme_email"]
    ):
        raise ValueError("A valid ACME contact email is required.")
    paths = {
        key: plain_path(data[key])
        for key in ("data_dir", "tls_dir", "state_dir", "auth_file")
    }
    for key in ("data_dir", "tls_dir", "state_dir"):
        meta = paths[key].stat()
        owner = os.geteuid() if key == "state_dir" else 10001
        if (
            not paths[key].is_dir()
            or meta.st_uid != owner
            or stat.S_IMODE(meta.st_mode) != 0o700
        ):
            raise ValueError(
                "Runtime directories require explicit ownership and mode 0700."
            )
    auth = paths["auth_file"].stat()
    if (
        not stat.S_ISREG(auth.st_mode)
        or auth.st_uid != 10001
        or stat.S_IMODE(auth.st_mode) != 0o400
        or auth.st_size > 16_384
    ):
        raise ValueError(
            "Auth file must belong to UID 10001 with mode 0400 and bounded size."
        )
    for key, left in paths.items():
        for other, right in paths.items():
            if key != other and (left == right or left.is_relative_to(right)):
                raise ValueError("Data, TLS, state and auth paths must be separate.")
    return data


def docker_env(config: dict[str, str], image: str) -> dict[str, str]:
    """Pass only public values; do not inherit Compose overrides or cloud credentials."""
    env = {key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}
    env.update(
        {
            "AI2027_STUDIO_IMAGE": image,
            "AI2027_PUBLIC_HOST": config["public_host"],
            "AI2027_ACME_EMAIL": config["acme_email"],
            "AI2027_AUTH_FILE": config["auth_file"],
            "AI2027_DATA_DIR": config["data_dir"],
            "AI2027_TLS_DIR": config["tls_dir"],
        }
    )
    return env


def run(command: list[str], env: dict[str, str]) -> str:
    """Run an explicit argv without a shell; retain diagnostics only in this process."""
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return result.stdout.strip()


def compose(config: dict[str, str], image: str, args: list[str]) -> str:
    """Fix both Compose path and project so unrelated services are not managed."""
    return run(
        [
            *DOCKER,
            "compose",
            "--project-name",
            PROJECT,
            "--file",
            str(BUNDLE / "compose.json"),
            *args,
        ],
        docker_env(config, image),
    )


def image_id(value: str) -> str:
    """Require a local immutable Docker image ID, not a mutable tag or arbitrary option."""
    if not IMAGE_ID.fullmatch(value):
        raise ValueError("Expected a local sha256 Docker image ID.")
    return value


def write_state(path: Path, state: dict[str, str]) -> None:
    """Atomically replace only the small release record, never runtime files."""
    fd, name = tempfile.mkstemp(prefix=".release-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def operate(
    config: dict[str, str], action: str, *, image: str = "", approved: bool = False
) -> str:
    """Build/check/start/rollback/status/stop; public exposure always requires explicit approval."""
    state_path = Path(config["state_dir"]) / "release.json"
    if action == "check":
        return "Configuration metadata valid; Docker, cost, TLS and restore remain UNVERIFIED."
    if action == "build":
        env = docker_env(config, "unused")
        if run(["git", "status", "--porcelain"], env):
            raise ValueError("Build requires a clean committed checkout.")
        revision = run(["git", "rev-parse", "HEAD"], env)
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Cannot identify source revision.")
        tag = "ai2027-studio:preprod-" + revision
        run(
            [*DOCKER, "build", "--file", str(BUNDLE / "Dockerfile"), "--tag", tag, "."],
            env,
        )
        return image_id(
            run([*DOCKER, "image", "inspect", "--format", "{{.Id}}", tag], env)
        )
    state = read_private_json(state_path) if state_path.exists() else {}
    current = image_id(state["current"]) if "current" in state else ""
    if action in {"start", "rollback"}:
        if not approved:
            raise ValueError("Explicit public exposure approval is required.")
        chosen = (
            image_id(state.get("previous", ""))
            if action == "rollback"
            else image_id(image)
        )
        # Refuse reuse with a different data/TLS/auth mount; release state binds the host layout.
        if state and any(state.get(key) != config[key] for key in FIELDS):
            raise ValueError(
                "Release layout changed; manual restore/migration review required."
            )
        inspected = run(
            [*DOCKER, "image", "inspect", "--format", "{{.Id}}", chosen],
            docker_env(config, chosen),
        )
        if inspected != chosen:
            raise ValueError("Requested image is not present locally.")
        compose(config, chosen, ["up", "--detach", "--wait", "--wait-timeout", "120"])
        previous = current if current != chosen else state.get("previous", "")
        write_state(state_path, {**config, "current": chosen, "previous": previous})
        return "Compose startup completed; real browser, restore and live-model acceptance still required."
    if action not in {"status", "stop"} or not current:
        raise ValueError("No recorded release or unsupported action.")
    if any(state.get(key) != config[key] for key in FIELDS):
        raise ValueError("Release layout changed; refusing operation.")
    return compose(config, current, ["ps"] if action == "status" else ["stop"])


@contextmanager
def operation_lock(directory: Path) -> Iterator[None]:
    """Refuse concurrent CLI operations instead of racing release records and Compose."""
    fd = os.open(
        directory / ".operation.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        meta = os.fstat(fd)
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != os.geteuid()
            or meta.st_mode & 0o077
        ):
            raise ValueError("Unsafe operation lock.")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def main(argv: list[str] | None = None) -> int:
    """Accept no secret values on command lines, and print sanitized failures only."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("check", "build", "start", "rollback", "status", "stop")
    )
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--image", default="")
    parser.add_argument(
        "--approve-public-exposure",
        action="store_true",
        help="Operator confirms host cost/restore/security gates; not automatic proof.",
    )
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        with operation_lock(Path(config["state_dir"])):
            print(
                operate(
                    config,
                    args.action,
                    image=args.image,
                    approved=args.approve_public_exposure,
                )
            )
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
        print(
            "Operation refused/failed. Verify private config, ownership, local Docker and release gates. "
            "No automatic cleanup or data rollback was attempted.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
