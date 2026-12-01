"""Refuse unsafe container startup without implementing identity or persistence.

Stdlib-only launcher: secret-file transport, minimal child environment and the
existing protocol CLI. Never logs configuration values or accepts provider keys.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

AUTH_FILE = Path("/run/secrets/studio.json")
REQUIRED = frozenset(
    {
        "AI2027_OWNER_EMAIL",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "AI2027_CSRF_SECRET",
        "AI2027_API_TOKEN",
    }
)
OPTIONAL = frozenset({"AI2027_OWNER_GOOGLE_SUB"})
FIXED = {
    "AI2027_BROWSER_AUTH": "1",
    "AI2027_REQUIRE_AUTH": "1",
    "AI2027_READ_ONLY": "0",
    "AI2027_MAX_SPEND_USD": "0",
    "AI2027_ALLOW_UNKNOWN_COST": "0",
    "AI2027_UNKNOWN_COST_DAILY_LIMIT": "0",
    "AI2027_SESSION_LEASE": "enforce",
    "AI2027_WORKSPACE_DIST": "/app/workspace-ui/dist",
    "AI2027_TELEMETRY_DIR": "/data/studio/telemetry",
    "PYTHONUNBUFFERED": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONPATH": "/app/kernel-2027",
}
COMMAND = [
    "/app/python-2027/.venv/bin/ai2027-py27",
    "--root",
    "/app",
    "studio",
    "--studio-dir",
    "/data/studio",
    "--host",
    "0.0.0.0",
    "--port",
    "8000",
]


def public_origin(value: str) -> str:
    """Require a fixed HTTPS origin without echoing potentially sensitive input."""
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
        or value != "https://" + parsed.netloc
    ):
        raise ValueError("An exact HTTPS public origin is required.")
    return value


def load_auth(path: Path = AUTH_FILE) -> dict[str, str]:
    """Read an owned, private regular file through a no-follow descriptor."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        meta = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_nlink != 1
            or meta.st_mode & 0o077
            or meta.st_uid != os.geteuid()
            or meta.st_size > 16_384
        ):
            raise ValueError(
                "Auth file must be private, bounded and owned by the runtime user."
            )
        try:
            data = json.loads(stream.read(16_385))
        except (ValueError, UnicodeError) as exc:
            raise ValueError("Invalid auth configuration file.") from exc
    if (
        not isinstance(data, dict)
        or not REQUIRED <= data.keys()
        or data.keys() - REQUIRED - OPTIONAL
        or any(
            not isinstance(value, str)
            or not value
            or any(ord(char) < 32 for char in value)
            for value in data.values()
        )
    ):
        raise ValueError("Auth file has missing or unsupported fields.")
    # Detailed OIDC/token validation remains in BrowserConfig/load_api_token.
    return data


def child_environment(base: dict[str, str], auth: dict[str, str]) -> dict[str, str]:
    """Drop inherited provider/connector credentials, proxy overrides and cost switches."""
    env = {key: base[key] for key in ("PATH", "LANG", "LC_ALL") if key in base}
    env.update(FIXED)
    env["AI2027_PUBLIC_ORIGIN"] = public_origin(base.get("AI2027_PUBLIC_ORIGIN", ""))
    if not REQUIRED <= auth.keys() or auth.keys() - REQUIRED - OPTIONAL:
        raise ValueError("Unsupported auth configuration fields.")
    env.update(auth)
    return env


def health(origin: str) -> None:
    """Probe only private backend liveness with the configured Host, no secrets/proxy."""
    host = urlsplit(public_origin(origin)).netloc
    request = urllib.request.Request(
        "http://127.0.0.1:8000/health", headers={"Host": host}
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=3) as response:
        if response.status != 200:
            raise ValueError("Studio liveness failed.")


def main(argv: list[str] | None = None) -> int:
    """Fail before opening a listener, or exec one unprivileged protocol process."""
    args = sys.argv[1:] if argv is None else argv
    try:
        if args == ["--health"]:
            health(os.environ.get("AI2027_PUBLIC_ORIGIN", ""))
            return 0
        if args:
            raise ValueError("Unsupported launcher arguments.")
        if os.geteuid() != 10001 or not os.path.ismount("/data"):
            raise ValueError(
                "Runtime requires UID 10001 and a separately mounted data directory."
            )
        env = child_environment(dict(os.environ), load_auth())
        # Refuse a read-only/misowned data mount before server/store construction.
        with tempfile.TemporaryFile(dir="/data") as probe:
            probe.write(b"studio-write-probe")
            probe.flush()
            os.fsync(probe.fileno())
        os.execve(COMMAND[0], COMMAND, env)
    except (OSError, ValueError):
        # Avoid exception text: OS/JSON errors can include paths or supplied contents.
        print(
            "Studio launch/health check refused; verify private configuration and data mount.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
