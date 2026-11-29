"""Windows OS-Kernel Sandbox Backend (`AppContainer` + `Job Object` + NTFS ACLs).

Enforces kernel-level untrusted Python confinement on Windows hosts:
  1. Zero-capability ``AppContainer`` token (`CapabilityCount = 0` -> zero
     inbound/outbound IPv4/IPv6/loopback sockets under Windows Filtering
     Platform, stripped user SID so host user files return `ERROR_ACCESS_DENIED`).
  2. Explicit scoped NTFS DACL via ``icacls`` granting `(OI)(CI)(F)` only on
     ``workspace_dir`` (revoked in ``finally``) and `(OI)(CI)(RX)` on the
     Python standard-library runtime prefix.
  3. Windows ``Job Object`` (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, 256 MiB
     per-process memory ceiling, `ActiveProcessLimit = 4`, and UI isolation).
"""

from __future__ import annotations

import atexit
from collections.abc import Callable, Mapping
import ctypes
import os
from pathlib import Path
import subprocess
import sys

from .contracts import AdapterOutcome

_MAX_OUTPUT_BYTES = 20_000
_SANDBOX_EXIT_UNAVAILABLE = 126
_WIN_PY_ROOTS_GRANTED: set[str] = set()
_WIN_PROFILE_REGISTERED: str | None = None


def _ensure_windows_appcontainer_profile() -> tuple[int, str]:
    """Create or derive per-process AppContainer SID on Windows and return (psid_int, sid_str)."""
    from ctypes import wintypes

    global _WIN_PROFILE_REGISTERED
    userenv = ctypes.windll.userenv  # type: ignore[attr-defined]
    advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    userenv.CreateAppContainerProfile.argtypes = [
        wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
    ]
    userenv.CreateAppContainerProfile.restype = ctypes.c_uint32
    userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [
        wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
    ]
    userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_uint32
    userenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
    userenv.DeleteAppContainerProfile.restype = ctypes.c_uint32
    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi32.FreeSid.argtypes = [ctypes.c_void_p]
    advapi32.FreeSid.restype = ctypes.c_void_p
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    profile_name = f"celia.runtime.sandbox.{os.getpid()}"
    psid = ctypes.c_void_p()
    hr = userenv.CreateAppContainerProfile(
        profile_name,
        "CELIA Sandbox",
        "CELIA 2027 Zero-Network OS Sandbox",
        None,
        0,
        ctypes.byref(psid),
    )
    if hr == 0 and _WIN_PROFILE_REGISTERED is None:
        _WIN_PROFILE_REGISTERED = profile_name
        atexit.register(lambda p=profile_name: userenv.DeleteAppContainerProfile(p))
    elif hr != 0:
        hr = userenv.DeriveAppContainerSidFromAppContainerName(profile_name, ctypes.byref(psid))
        if hr != 0 or not psid.value:
            raise OSError(f"AppContainer SID initialization failed (HRESULT=0x{hr:08X})")

    str_ptr = ctypes.c_void_p()
    if not advapi32.ConvertSidToStringSidW(psid, ctypes.byref(str_ptr)):
        advapi32.FreeSid(psid)
        raise OSError("ConvertSidToStringSidW failed")
    try:
        sid_str = ctypes.wstring_at(str_ptr.value)
    finally:
        kernel32.LocalFree(str_ptr)
    return int(psid.value), sid_str


def _ensure_windows_python_rx_acl() -> None:
    """Grant ALL APPLICATION PACKAGES (*S-1-15-2-1) Read+Execute on sys.base_prefix once."""
    for raw_prefix in {str(Path(sys.base_prefix).resolve()), str(Path(sys.exec_prefix).resolve())}:
        if raw_prefix in _WIN_PY_ROOTS_GRANTED:
            continue
        res = subprocess.run(
            ["icacls", raw_prefix, "/grant", "*S-1-15-2-1:(OI)(CI)(RX)", "/T", "/C", "/Q"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30.0,
            check=False,
        )
        if res.returncode != 0:
            raise OSError(f"icacls RX grant on Python prefix failed (rc={res.returncode})")
        _WIN_PY_ROOTS_GRANTED.add(raw_prefix)


def run_windows_os_sandbox(
    *,
    script_file: Path,
    workspace_dir: Path,
    timeout_s: float,
    extra_env: Mapping[str, str] | None,
    bootstrap_code: str,
    env_builder: Callable[[Path, Mapping[str, str] | None], dict[str, str]],
    enable_secondary_audit_hook: bool = True,
) -> AdapterOutcome:
    """Spawn Python suspended inside a zero-network AppContainer + Windows Job Object."""
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    class SECURITY_CAPABILITIES(ctypes.Structure):
        _fields_ = [
            ("AppContainerSid", ctypes.c_void_p),
            ("Capabilities", ctypes.c_void_p),
            ("CapabilityCount", wintypes.DWORD),
            ("Reserved", wintypes.DWORD),
        ]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64), ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64), ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64), ("OtherTransferCount", ctypes.c_uint64),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]

    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    kernel32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t,
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p,
    ]
    kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    kernel32.DeleteProcThreadAttributeList.restype = None
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.c_void_p, ctypes.c_void_p,
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    ws_real = workspace_dir.resolve()
    bootstrap_file = ws_real / ".celia_os_bootstrap.py"
    stdout_file = ws_real / ".celia_stdout.tmp"
    stderr_file = ws_real / ".celia_stderr.tmp"
    bootstrap_file.write_text(bootstrap_code, encoding="utf-8")

    psid_val = 0
    sid_str = ""
    h_job = None
    h_in = None
    h_out = None
    h_err = None
    attr_buf = None
    attr_initialized = False
    proc_info = PROCESS_INFORMATION()

    try:
        _ensure_windows_python_rx_acl()
        psid_val, sid_str = _ensure_windows_appcontainer_profile()

        grant_res = subprocess.run(
            ["icacls", str(ws_real), "/grant", f"*{sid_str}:(OI)(CI)(F)", "/T", "/C", "/Q"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15.0,
            check=False,
        )
        if grant_res.returncode != 0:
            raise OSError(f"Failed to grant AppContainer ACL on workspace (rc={grant_res.returncode})")

        h_job = kernel32.CreateJobObjectW(None, None)
        if not h_job:
            raise OSError("CreateJobObjectW failed")

        ext_info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        ext_info.BasicLimitInformation.LimitFlags = 0x2000 | 0x0100 | 0x0008 | 0x0400
        ext_info.BasicLimitInformation.ActiveProcessLimit = 4
        ext_info.ProcessMemoryLimit = 256 * 1024 * 1024
        if not kernel32.SetInformationJobObject(
            h_job, 9, ctypes.byref(ext_info), ctypes.sizeof(ext_info)
        ):
            raise OSError("SetInformationJobObject(ExtendedLimit) failed")

        ui_info = JOBOBJECT_BASIC_UI_RESTRICTIONS(0x000000FF)
        kernel32.SetInformationJobObject(h_job, 4, ctypes.byref(ui_info), ctypes.sizeof(ui_info))

        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)
        invalid_handle = ctypes.c_void_p(-1).value
        h_in = kernel32.CreateFileW("NUL", 0x80000000, 3, ctypes.byref(sa), 3, 0, None)
        h_out = kernel32.CreateFileW(str(stdout_file), 0x40000000, 3, ctypes.byref(sa), 2, 0x100, None)
        h_err = kernel32.CreateFileW(str(stderr_file), 0x40000000, 3, ctypes.byref(sa), 2, 0x100, None)
        if invalid_handle in (h_in, h_out, h_err) or not h_in or not h_out or not h_err:
            raise OSError("CreateFileW for sandbox stdio handles failed")

        attr_size = ctypes.c_size_t(0)
        kernel32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(attr_size))
        attr_buf = ctypes.create_string_buffer(attr_size.value)
        if not kernel32.InitializeProcThreadAttributeList(attr_buf, 2, 0, ctypes.byref(attr_size)):
            raise OSError("InitializeProcThreadAttributeList failed")
        attr_initialized = True

        sec_caps = SECURITY_CAPABILITIES(ctypes.c_void_p(psid_val), None, 0, 0)
        # PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
        if not kernel32.UpdateProcThreadAttribute(
            attr_buf, 0, 0x00020009, ctypes.byref(sec_caps), ctypes.sizeof(sec_caps), None, None
        ):
            raise OSError("UpdateProcThreadAttribute(SECURITY_CAPABILITIES) failed")

        inherited_handles = (wintypes.HANDLE * 3)(h_in, h_out, h_err)
        # PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002 (mandatory for AppContainer handle inheritance)
        if not kernel32.UpdateProcThreadAttribute(
            attr_buf,
            0,
            0x00020002,
            ctypes.byref(inherited_handles),
            ctypes.sizeof(inherited_handles),
            None,
            None,
        ):
            raise OSError("UpdateProcThreadAttribute(HANDLE_LIST) failed")

        si_ex = STARTUPINFOEXW()
        si_ex.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
        si_ex.StartupInfo.dwFlags = 0x00000100
        si_ex.StartupInfo.hStdInput = h_in
        si_ex.StartupInfo.hStdOutput = h_out
        si_ex.StartupInfo.hStdError = h_err
        si_ex.lpAttributeList = ctypes.cast(attr_buf, ctypes.c_void_p)

        env_map = env_builder(ws_real, extra_env)
        env_map["CELIA_SANDBOX_WORKSPACE"] = str(ws_real)
        env_map["CELIA_SANDBOX_TARGET"] = str(script_file.resolve())
        env_map["CELIA_SANDBOX_OS_MODE"] = "windows"
        env_map["CELIA_SANDBOX_AUDIT_HOOK"] = "1" if enable_secondary_audit_hook else "0"
        sorted_env = sorted(env_map.items(), key=lambda kv: kv[0].upper())
        env_block_str = "".join(f"{k}={v}\0" for k, v in sorted_env) + "\0"
        env_buf = ctypes.create_unicode_buffer(env_block_str)
        cmd_line = subprocess.list2cmdline([sys.executable, "-I", "-B", str(bootstrap_file)])
        cmd_buf = ctypes.create_unicode_buffer(cmd_line)

        creation_flags = 0x00000004 | 0x00000400 | 0x00080000 | 0x08000000
        if not kernel32.CreateProcessW(
            sys.executable, ctypes.byref(cmd_buf), None, None, True,
            creation_flags, ctypes.byref(env_buf), str(ws_real),
            ctypes.byref(si_ex), ctypes.byref(proc_info),
        ):
            err_code = ctypes.get_last_error()
            raise OSError(f"CreateProcessW(AppContainer) failed (WinError={err_code})")

        if not kernel32.AssignProcessToJobObject(h_job, proc_info.hProcess):
            kernel32.TerminateJobObject(h_job, _SANDBOX_EXIT_UNAVAILABLE)
            raise OSError("AssignProcessToJobObject failed")

        if kernel32.ResumeThread(proc_info.hThread) == 0xFFFFFFFF:
            kernel32.TerminateJobObject(h_job, _SANDBOX_EXIT_UNAVAILABLE)
            raise OSError("ResumeThread failed")

        kernel32.CloseHandle(h_in); h_in = None
        kernel32.CloseHandle(h_out); h_out = None
        kernel32.CloseHandle(h_err); h_err = None

        timeout_ms = max(50, int(timeout_s * 1000))
        wait_rc = kernel32.WaitForSingleObject(proc_info.hProcess, timeout_ms)
        timed_out = wait_rc == 0x00000102
        if timed_out:
            kernel32.TerminateJobObject(h_job, 124)
            kernel32.WaitForSingleObject(proc_info.hProcess, 2000)

        exit_dword = wintypes.DWORD(1)
        kernel32.GetExitCodeProcess(proc_info.hProcess, ctypes.byref(exit_dword))
        rc = int(exit_dword.value)
    except OSError as exc:
        return AdapterOutcome(
            ok=False,
            exit_code=_SANDBOX_EXIT_UNAVAILABLE,
            error=f"Fail-closed: Windows AppContainer/JobObject sandbox refused startup: {exc}",
        )
    finally:
        for handle in (h_in, h_out, h_err, proc_info.hThread, proc_info.hProcess, h_job):
            if handle:
                kernel32.CloseHandle(handle)
        if attr_initialized and attr_buf is not None:
            kernel32.DeleteProcThreadAttributeList(attr_buf)
        if psid_val:
            advapi32.FreeSid(ctypes.c_void_p(psid_val))
        if sid_str and ws_real.exists():
            subprocess.run(
                ["icacls", str(ws_real), "/remove", f"*{sid_str}", "/Q"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10.0,
                check=False,
            )

    stdout = ""
    stderr = ""
    if stdout_file.is_file():
        stdout = stdout_file.read_bytes()[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
        stdout_file.unlink(missing_ok=True)
    if stderr_file.is_file():
        stderr = stderr_file.read_bytes()[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
        stderr_file.unlink(missing_ok=True)
    bootstrap_file.unlink(missing_ok=True)

    layers = ["windows_appcontainer_zero_net", "windows_job_object"]
    if enable_secondary_audit_hook:
        layers.append("audit_hook_secondary")
    if timed_out:
        return AdapterOutcome(
            ok=False,
            exit_code=124,
            stdout=stdout,
            stderr=stderr,
            structured={"isolation_layers": layers},
            error=f"OS sandbox timed out after {timeout_s:.1f}s (Job Object terminated)",
        )
    return AdapterOutcome(
        ok=(rc == 0),
        exit_code=rc,
        stdout=stdout,
        stderr=stderr,
        structured={"isolation_layers": layers},
        error=None if rc == 0 else f"Process exited with code {rc}",
    )
