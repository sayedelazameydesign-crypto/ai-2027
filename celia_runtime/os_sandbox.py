"""OS-Level Sandbox Runner for Untrusted Python Execution (Phase 2.1).

Primary security boundaries are enforced by the host operating system kernel:
  - **Linux**:
    1. Kernel Landlock LSM (`landlock_create_ruleset` / `restrict_self`)
       confining VFS reads to immutable OS/Python runtime prefixes and VFS
       writes strictly to ``workspace_dir``.
    2. Kernel Seccomp-BPF (`PR_SET_NO_NEW_PRIVS` + `SECCOMP_MODE_FILTER`)
       blocking network (`socket`, `connect`, `bind`, `listen`, `accept`,
       `sendto`, `sendmsg`) and escape syscalls (`ptrace`, `mount`, `chroot`,
       `pivot_root`, `unshare`, `setns`, `bpf`, `kexec_load`).
    3. Unprivileged Linux User + Net + PID + IPC + UTS namespaces (`unshare`)
       plus `RLIMIT` caps and process-group `SIGKILL`.
  - **Windows** (`_win_sandbox.py`):
    1. Zero-capability Windows `AppContainer` + scoped NTFS `icacls`.
    2. Windows `Job Object` (`KILL_ON_JOB_CLOSE`, 256 MiB RAM, `ActiveProcessLimit=4`).
  - **Secondary Defense-in-Depth (non-primary)**:
    Optional `sys.addaudithook` inside the bootstrap entrypoint.

Fail-closed invariant: if OS-level isolation cannot be established, untrusted
execution is refused (`exit_code=126`) before synthesized code executes.
"""

from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys

from ._win_sandbox import run_windows_os_sandbox
from .contracts import AdapterOutcome

_MAX_OUTPUT_BYTES = 20_000
_SANDBOX_EXIT_UNAVAILABLE = 126
_LINUX_UNSHARE_PROBED: bool | None = None


def _build_confined_env(
    workspace_dir: Path,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Construct a secret-free environment whose HOME and TEMP point inside workspace_dir."""
    ws_str = str(workspace_dir)
    env: dict[str, str] = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "HOME": ws_str,
        "USERPROFILE": ws_str,
        "TMPDIR": ws_str,
        "TEMP": ws_str,
        "TMP": ws_str,
        "CELIA_SANDBOX_WORKSPACE": ws_str,
    }
    for safe_host_key in (
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "SYSTEMDRIVE",
        "PATHEXT",
        "LANG",
        "LOCALAPPDATA",
        "APPDATA",
        "ALLUSERSPROFILE",
        "PROGRAMDATA",
        "PUBLIC",
        "PROGRAMFILES",
        "COMMONPROGRAMFILES",
        "COMPUTERNAME",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "OS",
    ):
        val = os.environ.get(safe_host_key)
        if val:
            env[safe_host_key] = val
    if extra_env:
        for key, val in extra_env.items():
            upper = key.upper()
            if "SECRET" in upper or "TOKEN" in upper or "API_KEY" in upper or "HMAC" in upper:
                continue
            env[key] = val
    return env


def _probe_linux_unshare() -> bool:
    global _LINUX_UNSHARE_PROBED
    if _LINUX_UNSHARE_PROBED is not None:
        return _LINUX_UNSHARE_PROBED
    unshare_bin = shutil.which("unshare")
    if not unshare_bin:
        _LINUX_UNSHARE_PROBED = False
        return False
    try:
        probe = subprocess.run(
            [
                unshare_bin,
                "--user",
                "--map-root-user",
                "--net",
                "--pid",
                "--ipc",
                "--uts",
                "--fork",
                "true",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=3.0,
            check=False,
        )
        _LINUX_UNSHARE_PROBED = probe.returncode == 0
    except (OSError, subprocess.SubprocessError):
        _LINUX_UNSHARE_PROBED = False
    return _LINUX_UNSHARE_PROBED


_BOOTSTRAP_CODE = r'''
import ctypes
import errno
import os
import platform
import runpy
import struct
import sys

EXIT_SANDBOX_FAIL = 126
ws_real = os.path.realpath(os.environ["CELIA_SANDBOX_WORKSPACE"])
target_script = os.path.realpath(os.environ["CELIA_SANDBOX_TARGET"])
os_mode = os.environ.get("CELIA_SANDBOX_OS_MODE", "")

if not target_script.startswith(ws_real + os.sep):
    sys.stderr.write("Sandbox target escaped workspace\n")
    raise SystemExit(EXIT_SANDBOX_FAIL)

if os_mode == "linux":
    import resource

    try:
        mem_cap = 512 * 1024 * 1024
        fsize_cap = 32 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize_cap, fsize_cap))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        try:
            resource.setrlimit(resource.RLIMIT_AS, (mem_cap, mem_cap))
        except (ValueError, OSError):
            pass
    except Exception as exc:
        sys.stderr.write(f"RLIMIT setup failed: {exc}\n")
        raise SystemExit(EXIT_SANDBOX_FAIL)

    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    arch = platform.machine()
    if arch == "x86_64":
        audit_arch = 0xC000003E
        blocked_syscalls = (
            41, 42, 43, 44, 46, 49, 50, 53, 101, 155, 161, 165, 166,
            246, 272, 288, 298, 308, 310, 311, 321, 323,
        )
    elif arch in ("aarch64", "arm64"):
        audit_arch = 0xC00000B7
        blocked_syscalls = (
            39, 40, 41, 51, 97, 104, 117, 198, 199, 200, 201, 202,
            203, 206, 211, 241, 242, 268, 270, 271, 280, 282,
        )
    else:
        sys.stderr.write(f"Unsupported Linux arch for seccomp: {arch}\n")
        raise SystemExit(EXIT_SANDBOX_FAIL)

    # 1. Enforce Linux Kernel Landlock LSM (VFS confinement)
    SYS_landlock_create_ruleset = 444
    SYS_landlock_add_rule = 445
    SYS_landlock_restrict_self = 446

    class _RulesetAttr(ctypes.Structure):
        _fields_ = [("handled_access_fs", ctypes.c_uint64)]

    class _PathBeneathAttr(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    abi = libc.syscall(SYS_landlock_create_ruleset, None, 0, 1)
    if abi < 1:
        sys.stderr.write(f"Linux Landlock LSM unavailable (abi={abi}, errno={ctypes.get_errno()})\n")
        raise SystemExit(EXIT_SANDBOX_FAIL)

    access_abi1 = (1 << 13) - 1
    access_refer = (1 << 13) if abi >= 2 else 0
    access_truncate = (1 << 14) if abi >= 3 else 0
    handled_mask = access_abi1 | access_refer | access_truncate

    ro_dir_mask = (1 << 0) | (1 << 2) | (1 << 3)
    ro_file_mask = (1 << 0) | (1 << 2)
    rw_dir_mask = (
        ro_dir_mask | (1 << 1) | (1 << 4) | (1 << 5) | (1 << 7) | (1 << 8)
        | access_refer | access_truncate
    )

    r_attr = _RulesetAttr(handled_mask)
    ruleset_fd = libc.syscall(
        SYS_landlock_create_ruleset, ctypes.byref(r_attr), ctypes.sizeof(r_attr), 0
    )
    if ruleset_fd < 0:
        sys.stderr.write(f"landlock_create_ruleset failed (errno={ctypes.get_errno()})\n")
        raise SystemExit(EXIT_SANDBOX_FAIL)

    o_path = getattr(os, "O_PATH", 0o10000000) | getattr(os, "O_CLOEXEC", 0o2000000)
    ro_candidates = {
        "/usr", "/lib", "/lib64", "/bin", "/sbin",
        "/etc/ld.so.cache", "/etc/localtime", "/dev/null", "/dev/urandom",
        os.path.realpath(sys.base_prefix),
        os.path.realpath(sys.exec_prefix),
        os.path.dirname(os.path.realpath(sys.executable)),
    }
    for cand in sorted(ro_candidates):
        if not cand or not os.path.exists(cand):
            continue
        rp = os.path.realpath(cand)
        if rp == "/" or rp.startswith("/home") or rp.startswith("/tmp"):
            continue
        fd = os.open(rp, o_path)
        try:
            mask = ro_dir_mask if os.path.isdir(rp) else ro_file_mask
            pb = _PathBeneathAttr(mask, fd)
            if libc.syscall(SYS_landlock_add_rule, ruleset_fd, 1, ctypes.byref(pb), 0) != 0:
                sys.stderr.write(f"landlock_add_rule({rp}) failed (errno={ctypes.get_errno()})\n")
                raise SystemExit(EXIT_SANDBOX_FAIL)
        finally:
            os.close(fd)

    ws_fd = os.open(ws_real, o_path)
    try:
        pb_ws = _PathBeneathAttr(rw_dir_mask, ws_fd)
        if libc.syscall(SYS_landlock_add_rule, ruleset_fd, 1, ctypes.byref(pb_ws), 0) != 0:
            sys.stderr.write(f"landlock_add_rule(workspace) failed (errno={ctypes.get_errno()})\n")
            raise SystemExit(EXIT_SANDBOX_FAIL)
    finally:
        os.close(ws_fd)

    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        sys.stderr.write("prctl(PR_SET_NO_NEW_PRIVS) failed\n")
        raise SystemExit(EXIT_SANDBOX_FAIL)

    if libc.syscall(SYS_landlock_restrict_self, ruleset_fd, 0) != 0:
        sys.stderr.write(f"landlock_restrict_self failed (errno={ctypes.get_errno()})\n")
        raise SystemExit(EXIT_SANDBOX_FAIL)
    os.close(ruleset_fd)

    # 2. Enforce Linux Kernel Seccomp-BPF syscall filter
    def _stmt(code, k):
        return struct.pack("HBBI", code, 0, 0, k)

    def _jump(code, k, jt, jf):
        return struct.pack("HBBI", code, jt, jf, k)

    BPF_LD_W_ABS = 0x20
    BPF_JEQ_K = 0x15
    BPF_RET_K = 0x06
    SECCOMP_RET_ALLOW = 0x7FFF0000
    SECCOMP_RET_ERRNO = 0x00050000 | errno.EPERM

    insns = [
        _stmt(BPF_LD_W_ABS, 4),
        _jump(BPF_JEQ_K, audit_arch, 1, 0),
        _stmt(BPF_RET_K, SECCOMP_RET_ERRNO),
        _stmt(BPF_LD_W_ABS, 0),
    ]
    for nr in blocked_syscalls:
        insns.append(_jump(BPF_JEQ_K, nr, 0, 1))
        insns.append(_stmt(BPF_RET_K, SECCOMP_RET_ERRNO))
    insns.append(_stmt(BPF_RET_K, SECCOMP_RET_ALLOW))
    raw_bpf = b"".join(insns)

    class _SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_char_p)]

    prog = _SockFprog(len(raw_bpf) // 8, ctypes.c_char_p(raw_bpf))
    if libc.prctl(22, 2, ctypes.byref(prog), 0, 0) != 0:  # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
        sys.stderr.write(f"prctl(PR_SET_SECCOMP) failed (errno={ctypes.get_errno()})\n")
        raise SystemExit(EXIT_SANDBOX_FAIL)

# 3. Secondary Defense-in-Depth ONLY (never treated as OS boundary)
use_audit_hook = os.environ.get("CELIA_SANDBOX_AUDIT_HOOK", "1") == "1"
os.chdir(ws_real)
for _ws_var in ("HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA"):
    os.environ[_ws_var] = ws_real
for _k in ("CELIA_SANDBOX_TARGET", "CELIA_SANDBOX_OS_MODE", "CELIA_SANDBOX_AUDIT_HOOK"):
    os.environ.pop(_k, None)
sys.argv = [target_script]
sys.path = [ws_real] + [p for p in sys.path if p and not p.startswith(os.getcwd())]

if use_audit_hook:
    _ws_cmp = os.path.normcase(ws_real)
    _WS_PREFIX = _ws_cmp + os.sep
    _RO_STDLIB = (
        os.path.normcase(os.path.realpath(sys.base_prefix)) + os.sep,
        os.path.normcase(os.path.realpath(sys.exec_prefix)) + os.sep,
        os.path.normcase(os.path.abspath(sys.prefix)) + os.sep,
    )

    def _defense_in_depth_audit(event, args):
        if event.startswith(("socket.", "subprocess.", "os.system", "os.popen", "os.spawn", "os.exec", "os.fork", "ctypes.dlopen")):
            raise PermissionError(f"Audit hook blocked {event}")
        if event == "open" and args:
            target = args[0]
            mode = str(args[1] or "r") if len(args) > 1 else "r"
            if isinstance(target, (str, bytes, os.PathLike)):
                raw_p = os.fsdecode(target)
                cand_p = raw_p if os.path.isabs(raw_p) else os.path.join(os.getcwd(), raw_p)
                try:
                    resolved_p = os.path.realpath(cand_p)
                except OSError:
                    resolved_p = os.path.abspath(cand_p)
                rp = os.path.normcase(resolved_p)
                in_ws = (rp == _ws_cmp or rp.startswith(_WS_PREFIX))
                if any(flag in mode for flag in ("w", "a", "x", "+")) and not in_ws:
                    raise PermissionError(f"Audit hook blocked write outside sandbox: {raw_p}")
                if not in_ws and not rp.startswith(_RO_STDLIB) and not rp.startswith(("/usr/", "/lib/", "/lib64/")):
                    if os.name == "nt" and rp.startswith("c:\\windows\\"):
                        return
                    raise PermissionError(f"Audit hook blocked host file read: {raw_p}")

    sys.addaudithook(_defense_in_depth_audit)

runpy.run_path(target_script, run_name="__main__")
'''


def _run_linux_os_sandbox(
    *,
    script_file: Path,
    workspace_dir: Path,
    timeout_s: float,
    extra_env: Mapping[str, str] | None,
    enable_secondary_audit_hook: bool = True,
) -> AdapterOutcome:
    ws_real = workspace_dir.resolve()
    bootstrap_file = ws_real / ".celia_os_bootstrap.py"
    bootstrap_file.write_text(_BOOTSTRAP_CODE, encoding="utf-8")

    env = _build_confined_env(ws_real, extra_env)
    env["CELIA_SANDBOX_WORKSPACE"] = str(ws_real)
    env["CELIA_SANDBOX_TARGET"] = str(script_file.resolve())
    env["CELIA_SANDBOX_OS_MODE"] = "linux"
    env["CELIA_SANDBOX_AUDIT_HOOK"] = "1" if enable_secondary_audit_hook else "0"

    use_unshare = _probe_linux_unshare()
    cmd: list[str] = []
    layers = ["landlock_lsm", "seccomp_bpf", "rlimit", "process_group"]
    if enable_secondary_audit_hook:
        layers.append("audit_hook_secondary")
    if use_unshare:
        cmd.extend(
            [
                shutil.which("unshare") or "unshare",
                "--user",
                "--map-root-user",
                "--net",
                "--pid",
                "--ipc",
                "--uts",
                "--fork",
            ]
        )
        layers.insert(0, "linux_namespaces_user_net_pid")
    cmd.extend([sys.executable, "-I", "-B", str(bootstrap_file)])

    proc = subprocess.Popen(
        cmd,
        cwd=str(ws_real),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    timed_out = False
    try:
        raw_out, raw_err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        raw_out, raw_err = proc.communicate()
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        bootstrap_file.unlink(missing_ok=True)

    stdout = raw_out[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
    stderr = raw_err[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()

    if timed_out:
        return AdapterOutcome(
            ok=False,
            exit_code=124,
            stdout=stdout,
            stderr=stderr,
            structured={"isolation_layers": layers},
            error=f"OS sandbox timed out after {timeout_s:.1f}s (process group killed)",
        )

    rc = int(proc.returncode or 0)
    if rc == _SANDBOX_EXIT_UNAVAILABLE:
        return AdapterOutcome(
            ok=False,
            exit_code=rc,
            stdout=stdout,
            stderr=stderr,
            error=f"Fail-closed: Linux OS kernel sandbox refused startup: {stderr}",
        )

    return AdapterOutcome(
        ok=(rc == 0),
        exit_code=rc,
        stdout=stdout,
        stderr=stderr,
        structured={"isolation_layers": layers},
        error=None if rc == 0 else f"Process exited with code {rc}",
    )


def run_python_in_os_sandbox(
    *,
    script_file: Path,
    workspace_dir: Path,
    timeout_s: float,
    extra_env: Mapping[str, str] | None = None,
    enable_secondary_audit_hook: bool = True,
) -> AdapterOutcome:
    """Execute ``script_file`` inside an OS-kernel sandbox or fail closed."""
    if sys.platform.startswith("linux"):
        return _run_linux_os_sandbox(
            script_file=script_file,
            workspace_dir=workspace_dir,
            timeout_s=timeout_s,
            extra_env=extra_env,
            enable_secondary_audit_hook=enable_secondary_audit_hook,
        )
    if os.name == "nt":
        return run_windows_os_sandbox(
            script_file=script_file,
            workspace_dir=workspace_dir,
            timeout_s=timeout_s,
            extra_env=extra_env,
            bootstrap_code=_BOOTSTRAP_CODE,
            env_builder=_build_confined_env,
            enable_secondary_audit_hook=enable_secondary_audit_hook,
        )
    return AdapterOutcome(
        ok=False,
        exit_code=_SANDBOX_EXIT_UNAVAILABLE,
        unavailable_reason=f"OS-level Python sandbox is not verified on platform {sys.platform!r}",
        error=f"Fail-closed: OS-level sandbox unavailable on {sys.platform!r}",
    )
