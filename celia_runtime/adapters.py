"""Decoupled EnvironmentAdapters for Browser, Linux, Windows, PowerShell & Python.

Design guarantees (ADR 0001 & ADR 0008):
  - Adapters never receive host secret environment variables (sanitized env).
  - Unavailable OS/binaries return ``unavailable_reason`` -> ``StepStatus.UNAVAILABLE``,
    never a fabricated ``VERIFIED`` outcome.
  - Untrusted web content is tagged ``untrusted_page_data: True``.
"""

from __future__ import annotations

from collections.abc import Mapping
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from typing import Any
import urllib.error
import urllib.request

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import UnsafeValueError, validate_endpoint

from .contracts import (
    AdapterOutcome,
    EnvironmentCapabilities,
    EnvironmentKind,
    ExecutionTarget,
    PermissionLevel,
    SandboxPathError,
    TaskStep,
    resolve_confined_path,
)
from .manager import EnvironmentManager
from .os_sandbox import run_python_in_os_sandbox

_MAX_OUTPUT_BYTES = 20_000
_MAX_HTML_BYTES = 65_536
_REPO_ROOT = Path(__file__).resolve().parent.parent

_SAFE_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "SYSTEMDRIVE",
    "PATHEXT",
    "LANG",
)


def _sanitized_env(
    extra: Mapping[str, str] | None = None,
    *,
    confined_dir: Path | None = None,
) -> dict[str, str]:
    """Construct a child-process environment stripped of host credentials and host HOME."""
    env: dict[str, str] = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for key in _SAFE_ENV_KEYS:
        val = os.environ.get(key)
        if val:
            env[key] = val
    if confined_dir is not None:
        ws_str = str(confined_dir.resolve())
        env.update({"HOME": ws_str, "USERPROFILE": ws_str, "TEMP": ws_str, "TMP": ws_str, "TMPDIR": ws_str})
    if extra:
        for k, v in extra.items():
            upper = k.upper()
            if "SECRET" in upper or "TOKEN" in upper or "API_KEY" in upper or "HMAC" in upper:
                continue
            env[k] = v
    return env


def _run_confined_process(
    argv: list[str],
    *,
    cwd: Path,
    timeout_s: float,
    extra_env: Mapping[str, str] | None = None,
) -> AdapterOutcome:
    """Run ``argv`` with stdin closed, sanitized env, timeout, and output cap."""
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd),
            env=_sanitized_env(extra_env, confined_dir=cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout_s,
            check=False,
            start_new_session=(os.name == "posix"),
        )
    except subprocess.TimeoutExpired:
        return AdapterOutcome(
            ok=False,
            exit_code=124,
            error=f"Process timed out after {timeout_s:.1f}s",
        )
    except OSError as exc:
        return AdapterOutcome(
            ok=False,
            exit_code=127,
            error=f"Failed to spawn process: {exc}",
        )

    stdout = completed.stdout[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
    stderr = completed.stderr[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
    ok = completed.returncode == 0
    return AdapterOutcome(
        ok=ok,
        exit_code=completed.returncode,
        stdout=stdout,
        stderr=stderr,
        error=None if ok else (stderr or f"Exited with status {completed.returncode}"),
    )


class _TitleAndLinksParser(HTMLParser):
    """Minimal stdlib HTML parser extracting document title and anchor hrefs."""

    def __init__(self) -> None:
        super().__init__()
        self._in_title = False
        self.title_parts: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower == "title":
            self._in_title = True
        elif lower == "a":
            for key, value in attrs:
                if key.lower() == "href" and value and len(self.links) < 25:
                    self.links.append(value)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)


class BrowserEnvironmentAdapter:
    """Browser inspection & automation contract (pairs with BrowserSkill / Playwright)."""

    @property
    def kind(self) -> EnvironmentKind:
        return EnvironmentKind.BROWSER

    def probe(self) -> EnvironmentCapabilities:
        bsk = shutil.which("bsk") is not None
        playwright = shutil.which("playwright") is not None
        return EnvironmentCapabilities(
            environment=self.kind,
            available=True,
            supported_targets=(
                ExecutionTarget.LOCAL_ON_DEMAND,
                ExecutionTarget.ISOLATED_SANDBOX,
            ),
            estimated_ram_mb=640,
            heavy=True,
            summary="HTTP/HTML read-only inspector active; interactive engines detected passively",
            details={
                "browserskill_cli": bsk,
                "playwright_cli": playwright,
                "untrusted_tagging": True,
            },
        )

    def execute(
        self,
        step: TaskStep,
        workspace_dir: Path,
        context_snapshot: Mapping[str, Any],
    ) -> AdapterOutcome:
        del workspace_dir, context_snapshot
        if step.operation == "inspect_url":
            raw_url = str(step.params.get("url", "")).strip()
            allow_local = bool(step.params.get("allow_localhost", False))
            try:
                safe_url = validate_endpoint(raw_url, allow_loopback_http=allow_local)
            except UnsafeValueError as exc:
                return AdapterOutcome(ok=False, exit_code=2, error=f"Blocked URL: {exc}")

            req = urllib.request.Request(
                safe_url,
                headers={"User-Agent": "CELIA-Runtime-Inspector/2027"},
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=step.timeout_s) as resp:
                    status_code = int(getattr(resp, "status", 200))
                    raw_bytes = resp.read(_MAX_HTML_BYTES)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                return AdapterOutcome(ok=False, exit_code=1, error=f"Fetch failed: {exc}")

            html_text = raw_bytes.decode("utf-8", errors="replace")
            parser = _TitleAndLinksParser()
            parser.feed(html_text)
            title = " ".join("".join(parser.title_parts).split())
            structured = {
                "url": safe_url,
                "http_status": status_code,
                "title": title,
                "links": parser.links,
                "bytes_read": len(raw_bytes),
                "untrusted_page_data": True,
            }
            return AdapterOutcome(
                ok=(200 <= status_code < 400),
                exit_code=0 if 200 <= status_code < 400 else 1,
                stdout=title or f"HTTP {status_code}",
                structured=structured,
                error=None if 200 <= status_code < 400 else f"HTTP status {status_code}",
            )

        if step.operation == "interactive_dom":
            if shutil.which("bsk") is None and shutil.which("playwright") is None:
                return AdapterOutcome(
                    ok=False,
                    exit_code=2,
                    unavailable_reason=(
                        "Neither BrowserSkill ('bsk') nor 'playwright' CLI is installed on this host"
                    ),
                )
            return AdapterOutcome(
                ok=False,
                exit_code=2,
                unavailable_reason="Interactive browser session requires paired local browser handoff",
            )

        return AdapterOutcome(ok=False, exit_code=2, error=f"Unknown browser operation: {step.operation!r}")


class LinuxEnvironmentAdapter:
    """POSIX Linux environment adapter (shell inspection & sandboxed commands)."""

    @property
    def kind(self) -> EnvironmentKind:
        return EnvironmentKind.LINUX

    def probe(self) -> EnvironmentCapabilities:
        sh_path = shutil.which("sh")
        available = os.name == "posix" and sh_path is not None
        return EnvironmentCapabilities(
            environment=self.kind,
            available=available,
            supported_targets=(
                ExecutionTarget.LOCAL_ON_DEMAND,
                ExecutionTarget.ISOLATED_SANDBOX,
            )
            if available
            else (),
            estimated_ram_mb=256,
            heavy=False,
            summary=(
                f"POSIX Linux active ({platform.system()} {platform.machine()})"
                if available
                else "Native POSIX shell unavailable on this host (use WSL2 or remote Linux worker)"
            ),
            details={
                "os_name": os.name,
                "sh_present": sh_path is not None,
                "git_present": shutil.which("git") is not None,
            },
        )

    def execute(
        self,
        step: TaskStep,
        workspace_dir: Path,
        context_snapshot: Mapping[str, Any],
    ) -> AdapterOutcome:
        caps = self.probe()
        if not caps.available:
            return AdapterOutcome(ok=False, exit_code=2, unavailable_reason=caps.summary)

        if step.operation == "inspect":
            uname = platform.uname()
            info = {
                "system": uname.system,
                "release": uname.release,
                "machine": uname.machine,
                "git_available": shutil.which("git") is not None,
                "docker_available": shutil.which("docker") is not None,
            }
            return AdapterOutcome(
                ok=True,
                exit_code=0,
                stdout=f"{uname.system} {uname.release} ({uname.machine})",
                structured=info,
            )

        if step.operation == "run_command":
            if step.required_level < PermissionLevel.SANDBOX_EXEC:
                return AdapterOutcome(
                    ok=False,
                    exit_code=2,
                    error="linux:run_command requires at least PermissionLevel.SANDBOX_EXEC",
                )
            raw_argv = step.params.get("argv")
            if not isinstance(raw_argv, (list, tuple)) or not raw_argv or not all(
                isinstance(x, str) and x for x in raw_argv
            ):
                return AdapterOutcome(ok=False, exit_code=2, error="params.argv must be a non-empty string list")
            ctx_path = workspace_dir / ".celia_context.json"
            ctx_path.write_text(json.dumps(dict(context_snapshot), ensure_ascii=False), encoding="utf-8")
            return _run_confined_process(
                list(raw_argv),
                cwd=workspace_dir,
                timeout_s=step.timeout_s,
                extra_env={"CELIA_CONTEXT_JSON": str(ctx_path)},
            )

        return AdapterOutcome(ok=False, exit_code=2, error=f"Unknown linux operation: {step.operation!r}")


class WindowsEnvironmentAdapter:
    """Windows host inspection and NTFS-confined workspace adapter."""

    @property
    def kind(self) -> EnvironmentKind:
        return EnvironmentKind.WINDOWS

    def probe(self) -> EnvironmentCapabilities:
        available = os.name == "nt"
        return EnvironmentCapabilities(
            environment=self.kind,
            available=available,
            supported_targets=(
                ExecutionTarget.LOCAL_ON_DEMAND,
                ExecutionTarget.ISOLATED_SANDBOX,
            )
            if available
            else (),
            estimated_ram_mb=256,
            heavy=False,
            summary=(
                f"Windows {platform.release()} ({platform.machine()}) active"
                if available
                else "Host is not running Windows (os.name != 'nt')"
            ),
            details={"os_name": os.name, "machine": platform.machine()},
        )

    def execute(
        self,
        step: TaskStep,
        workspace_dir: Path,
        context_snapshot: Mapping[str, Any],
    ) -> AdapterOutcome:
        del context_snapshot
        caps = self.probe()
        if not caps.available:
            return AdapterOutcome(ok=False, exit_code=2, unavailable_reason=caps.summary)

        if step.operation == "inspect":
            rel, ver, csd, ptype = platform.win32_ver()
            usage = shutil.disk_usage(workspace_dir)
            info = {
                "release": rel,
                "version": ver,
                "service_pack": csd,
                "os_type": ptype,
                "machine": platform.machine(),
                "free_disk_gb": round(usage.free / (1024**3), 2),
            }
            return AdapterOutcome(
                ok=True,
                exit_code=0,
                stdout=f"Windows {rel} ({ver}) {platform.machine()}",
                structured=info,
            )

        if step.operation == "list_workspace":
            entries = sorted(
                p.name for p in workspace_dir.iterdir() if not p.name.startswith(".celia_")
            )
            return AdapterOutcome(
                ok=True,
                exit_code=0,
                stdout="\n".join(entries),
                structured={"entries": entries},
            )

        if step.operation == "write_file":
            if step.required_level < PermissionLevel.APPROVED_WRITE:
                return AdapterOutcome(
                    ok=False,
                    exit_code=2,
                    error="windows:write_file requires PermissionLevel.APPROVED_WRITE",
                )
            try:
                dest = resolve_confined_path(workspace_dir, str(step.params.get("path", "")))
            except SandboxPathError as exc:
                return AdapterOutcome(ok=False, exit_code=2, error=str(exc))
            dest.parent.mkdir(parents=True, exist_ok=True)
            content = str(step.params.get("content", ""))
            dest.write_text(content, encoding="utf-8")
            return AdapterOutcome(
                ok=True,
                exit_code=0,
                stdout=f"Wrote {len(content)} chars",
                structured={"bytes_written": len(content.encode("utf-8"))},
            )

        return AdapterOutcome(ok=False, exit_code=2, error=f"Unknown windows operation: {step.operation!r}")


class PowerShellEnvironmentAdapter:
    """PowerShell 7 / Windows PowerShell 5.1 inspection & sandboxed automation."""

    @property
    def kind(self) -> EnvironmentKind:
        return EnvironmentKind.POWERSHELL

    @staticmethod
    def _find_shell() -> str | None:
        for candidate in ("pwsh", "powershell", "powershell.exe"):
            found = shutil.which(candidate)
            if found:
                return found
        return None

    def probe(self) -> EnvironmentCapabilities:
        exe = self._find_shell()
        available = exe is not None
        return EnvironmentCapabilities(
            environment=self.kind,
            available=available,
            supported_targets=(
                ExecutionTarget.LOCAL_ON_DEMAND,
                ExecutionTarget.ISOLATED_SANDBOX,
            )
            if available
            else (),
            estimated_ram_mb=384,
            heavy=True,
            summary=(
                f"PowerShell available ({Path(exe).name})"
                if exe
                else "PowerShell (pwsh / powershell.exe) is not installed on this host"
            ),
            details={"shell_name": Path(exe).name if exe else None},
        )

    def execute(
        self,
        step: TaskStep,
        workspace_dir: Path,
        context_snapshot: Mapping[str, Any],
    ) -> AdapterOutcome:
        del context_snapshot
        exe = self._find_shell()
        if exe is None:
            return AdapterOutcome(
                ok=False,
                exit_code=2,
                unavailable_reason="PowerShell (pwsh / powershell.exe) is not installed on this host",
            )

        if step.operation == "inspect":
            if bool(step.params.get("run_windows_bootstrap_check")) and os.name == "nt":
                checker = _REPO_ROOT / "scripts" / "setup_windows_environment.ps1"
                if checker.is_file():
                    cmd = [exe, "-NoProfile", "-NonInteractive"]
                    if Path(exe).stem.lower() == "powershell":
                        cmd.extend(["-ExecutionPolicy", "Bypass"])
                    cmd.extend(["-File", str(checker)])
                    outcome = _run_confined_process(cmd, cwd=workspace_dir, timeout_s=step.timeout_s)
                    try:
                        parsed = json.loads(outcome.stdout) if outcome.stdout else {}
                    except json.JSONDecodeError:
                        parsed = {}
                    return AdapterOutcome(
                        ok=outcome.ok or outcome.exit_code == 0,
                        exit_code=outcome.exit_code,
                        stdout=outcome.stdout,
                        stderr=outcome.stderr,
                        structured=parsed if isinstance(parsed, Mapping) else {},
                        error=outcome.error,
                    )

            outcome = _run_confined_process(
                [exe, "-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.ToString()"],
                cwd=workspace_dir,
                timeout_s=step.timeout_s,
            )
            return AdapterOutcome(
                ok=outcome.ok,
                exit_code=outcome.exit_code,
                stdout=outcome.stdout,
                stderr=outcome.stderr,
                structured={"ps_version": outcome.stdout},
                error=outcome.error,
            )

        if step.operation == "run_script":
            if step.required_level < PermissionLevel.SANDBOX_EXEC:
                return AdapterOutcome(
                    ok=False,
                    exit_code=2,
                    error="powershell:run_script requires at least PermissionLevel.SANDBOX_EXEC",
                )
            rel_name = str(step.params.get("script_path", "celia_step.ps1"))
            if not rel_name.endswith(".ps1"):
                return AdapterOutcome(ok=False, exit_code=2, error="script_path must end with .ps1")
            try:
                script_file = resolve_confined_path(workspace_dir, rel_name)
            except SandboxPathError as exc:
                return AdapterOutcome(ok=False, exit_code=2, error=str(exc))
            script_file.parent.mkdir(parents=True, exist_ok=True)
            script_file.write_text(str(step.params.get("script", "")), encoding="utf-8")
            cmd = [exe, "-NoProfile", "-NonInteractive"]
            if Path(exe).stem.lower() == "powershell":
                cmd.extend(["-ExecutionPolicy", "Bypass"])
            cmd.extend(["-File", str(script_file)])
            return _run_confined_process(cmd, cwd=workspace_dir, timeout_s=step.timeout_s)

        return AdapterOutcome(ok=False, exit_code=2, error=f"Unknown powershell operation: {step.operation!r}")


class PythonEnvironmentAdapter:
    """Isolated Python execution engine (`sys.executable -I -B`) with context handoff."""

    @property
    def kind(self) -> EnvironmentKind:
        return EnvironmentKind.PYTHON

    def probe(self) -> EnvironmentCapabilities:
        ver = platform.python_version()
        return EnvironmentCapabilities(
            environment=self.kind,
            available=True,
            supported_targets=(
                ExecutionTarget.LOCAL_ON_DEMAND,
                ExecutionTarget.ISOLATED_SANDBOX,
            ),
            estimated_ram_mb=192,
            heavy=False,
            summary=f"Python {ver} ({platform.python_implementation()}) active",
            details={"version": ver, "implementation": platform.python_implementation()},
        )

    def execute(
        self,
        step: TaskStep,
        workspace_dir: Path,
        context_snapshot: Mapping[str, Any],
    ) -> AdapterOutcome:
        if step.operation == "inspect":
            ver = platform.python_version()
            return AdapterOutcome(
                ok=True,
                exit_code=0,
                stdout=f"Python {ver}",
                structured={"python_version": ver, "platform": sys.platform},
            )

        if step.operation == "run_code":
            if step.required_level < PermissionLevel.SANDBOX_EXEC:
                return AdapterOutcome(
                    ok=False,
                    exit_code=2,
                    error="python:run_code requires at least PermissionLevel.SANDBOX_EXEC",
                )
            rel_name = str(step.params.get("script_path", "celia_step.py"))
            if not rel_name.endswith(".py"):
                return AdapterOutcome(ok=False, exit_code=2, error="script_path must end with .py")
            try:
                script_file = resolve_confined_path(workspace_dir, rel_name)
            except SandboxPathError as exc:
                return AdapterOutcome(ok=False, exit_code=2, error=str(exc))

            ws_real = workspace_dir.resolve()
            script_file.parent.mkdir(parents=True, exist_ok=True)
            script_file.write_text(str(step.params.get("code", "")), encoding="utf-8")
            ctx_path = ws_real / ".celia_context.json"
            ctx_path.write_text(json.dumps(dict(context_snapshot), ensure_ascii=False), encoding="utf-8")
            return run_python_in_os_sandbox(
                script_file=script_file.resolve(),
                workspace_dir=ws_real,
                timeout_s=step.timeout_s,
                extra_env={"CELIA_CONTEXT_JSON": str(ctx_path)},
            )

        if step.operation == "write_artifact":
            if step.required_level < PermissionLevel.APPROVED_WRITE:
                return AdapterOutcome(
                    ok=False,
                    exit_code=2,
                    error="python:write_artifact requires PermissionLevel.APPROVED_WRITE",
                )
            try:
                dest = resolve_confined_path(workspace_dir, str(step.params.get("path", "")))
            except SandboxPathError as exc:
                return AdapterOutcome(ok=False, exit_code=2, error=str(exc))
            dest.parent.mkdir(parents=True, exist_ok=True)
            text = str(step.params.get("content", ""))
            dest.write_text(text, encoding="utf-8")
            return AdapterOutcome(
                ok=True,
                exit_code=0,
                stdout=f"Wrote {dest.name}",
                structured={"bytes_written": len(text.encode("utf-8"))},
            )

        return AdapterOutcome(ok=False, exit_code=2, error=f"Unknown python operation: {step.operation!r}")


def register_default_adapters(manager: EnvironmentManager) -> EnvironmentManager:
    """Explicitly wire all five standard CELIA adapters into ``manager``."""
    manager.register_adapter(BrowserEnvironmentAdapter())
    manager.register_adapter(LinuxEnvironmentAdapter())
    manager.register_adapter(WindowsEnvironmentAdapter())
    manager.register_adapter(PowerShellEnvironmentAdapter())
    manager.register_adapter(PythonEnvironmentAdapter())
    return manager
