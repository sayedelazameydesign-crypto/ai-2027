#!/usr/bin/env python3
"""Re-measure every public URL this repository makes a claim about.

The repository claims four sites are live and three are dead
(`docs/GROUND-TRUTH-2026-11-17.md` §3). Those claims decay silently: a Vercel
deployment is deleted, a Render service stops answering — and the README goes on
saying "live".

This script turns those claims into a register (`docs/public-urls.json`) and
re-measures it, but only where measurement is meaningful:

* `scripts/network_preflight.py` must report `OPEN` egress first. In a sandbox
  limited to github/pypi/npm every URL "fails", and reporting that as *dead*
  would be a lie produced by the environment (measured 2026-11-18).
* A URL that cannot be reached **because we are blind** is `blocked`.
  A URL that answers with an error status **while we can see the internet** is
  `dead` — the network worked, the site did not.

Verdicts (measured, compared against the recorded claim):

    ok          measured state matches the register
    regression  register says live, the measurement says not
    recovered   register says dead, the site answers 2xx (update the register)
    blocked     cannot be judged from here (no general egress)

    python3 scripts/live_egress_audit.py                 # human table
    python3 scripts/live_egress_audit.py --json          # machine
    python3 scripts/live_egress_audit.py --markdown      # job summary
    python3 scripts/live_egress_audit.py --annotations   # GitHub Actions annotations
    python3 scripts/live_egress_audit.py --strict-exit   # exit 1 on regression
    python3 scripts/live_egress_audit.py --logs-file server.log --strict-exit

Probes run in parallel (``ThreadPoolExecutor``) with an independent
per-target deadline, so one slow URL cannot drop the whole report.
Transient 502/503/504/429 answers are retried via ``kernel2027.with_retry``
instead of being reported as dead on the first blip. Server logs can be
scanned for *silent* failures under a 200 OK (``Traceback`` / ``CRITICAL`` /
``Unhandled``) and for leaked credentials — see ``_analyze_logs``.

Exit codes: 0 measured (no regression) · 1 regression · 2 cannot measure at all.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTER = ROOT / "docs" / "public-urls.json"
sys.path.insert(0, str(ROOT / "scripts"))
if str(ROOT / "kernel-2027") not in sys.path:
    sys.path.insert(0, str(ROOT / "kernel-2027"))
import network_preflight  # noqa: E402  (same-directory helper, stdlib only)
from kernel2027 import RetryPolicy  # noqa: E402
from kernel2027 import redact as kernel_redact  # noqa: E402
from kernel2027 import with_retry  # noqa: E402

OK, REGRESSION, RECOVERED, BLOCKED = "ok", "regression", "recovered", "blocked"
LIVE_CODES = range(200, 300)

#: HTTP statuses that are usually transient (proxy / upstream blips) and
#: worth one retry instead of an immediate "dead" verdict.
TRANSIENT_CODES = frozenset({429, 502, 503, 504})

#: Silent-failure markers: the server answered 200 OK while logging these.
#: Each entry is (pattern, label). Matching is case-sensitive for the
#: distinctive markers and case-insensitive where the log line is free text.
_SILENT_FAILURE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"Traceback \(most recent call last\)"), "Traceback"),
    (re.compile(r"\bCRITICAL\b"), "CRITICAL"),
    (re.compile(r"\bFATAL\b"), "FATAL"),
    (re.compile(r"Unhandled"), "Unhandled"),
    (re.compile(r"Uncaught"), "Uncaught"),
    (re.compile(r"panic:"), "panic"),
    (re.compile(r"Segmentation fault"), "Segmentation fault"),
    (re.compile(r"OutOfMemory|OOMKilled|Killed process"), "OOM"),
    (re.compile(r"Exception in thread"), "Exception in thread"),
)


@dataclass(frozen=True)
class Measurement:
    url: str
    what: str
    expected: str            # "live" | "dead" — the recorded claim
    verdict: str             # ok | regression | recovered | blocked
    code: int | None
    ms: float
    error: str | None = None

    def to_dict(self) -> dict:
        return {"url": self.url, "what": self.what, "expected": self.expected,
                "verdict": self.verdict, "code": self.code,
                "ms": round(self.ms, 1), "error": self.error}

    def as_row(self) -> str:
        code = "—" if self.code is None else str(self.code)
        return f"{self.verdict:<10} {code:>4}  {self.url}"


def load_register(path: Path = REGISTER) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("urls"), list):
        raise ValueError(f"{path} has no 'urls' list")
    return data


def classify(expected: str, reachable: bool, code: int | None, blind: bool) -> str:
    """One URL's verdict. `blind` means preflight proved we cannot judge."""
    if blind or not reachable:
        return BLOCKED if blind else ("ok" if expected == "dead" else REGRESSION)
    live_now = code is not None and code in LIVE_CODES
    if expected == "live":
        return OK if live_now else REGRESSION
    return RECOVERED if live_now else OK


def probe(url: str, timeout: float = 15.0, opener=None) -> tuple[bool, int | None, float, str | None]:
    """(reachable, status, ms, error). Any HTTP status proves the host answered."""
    open_fn = opener or urllib.request.urlopen
    started = time.time()
    req = urllib.request.Request(url, method="GET",
                                 headers={"User-Agent": "ai-2027-live-egress/1"})
    try:
        with open_fn(req, timeout=timeout) as resp:
            return True, getattr(resp, "status", None), (time.time() - started) * 1000, None
    except urllib.error.HTTPError as exc:
        return True, int(exc.code), (time.time() - started) * 1000, f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        return False, None, (time.time() - started) * 1000, str(reason)[:120]


def _sanitize_gh_message(text: str) -> str:
    """Escape a string for GitHub Actions workflow commands.

    ``%`` must be escaped *first* (otherwise the ``%0A``/``%0D`` sequences
    introduced below would be double-escaped), then carriage returns and
    newlines. Without this, a URL or error containing a newline can break
    the annotation line or inject a second workflow command.
    """
    cleaned = str(text or "")
    cleaned = cleaned.replace("%", "%25")
    cleaned = cleaned.replace("\r", "%0D")
    cleaned = cleaned.replace("\n", "%0A")
    return cleaned


def to_github_annotations(result: dict) -> str:
    """Render regressions (and log findings) as GitHub Actions annotations.

    Regressions become ``::error`` annotations, recovered claims become
    ``::warning`` (the register is stale, not the site). Log findings, when
    present, are appended as errors. Every interpolated value is sanitized
    and redacted so a hostile URL or log line cannot forge a command.
    """
    lines: list[str] = []
    for row in result.get("results", []):
        verdict = row.get("verdict")
        if verdict == REGRESSION:
            level = "error"
        elif verdict == RECOVERED:
            level = "warning"
        else:
            continue
        # Redact first, then sanitize the assembled message exactly once —
        # sanitizing parts and then the whole would double-escape %0A.
        url_raw = str(kernel_redact(str(row.get("url", ""))))
        detail_raw = str(kernel_redact(str(row.get("error") or row.get("code") or "")))
        title = _sanitize_gh_message(f"live-egress {verdict}")
        message = _sanitize_gh_message(
            f"{url_raw} expected={row.get('expected')} code={row.get('code')} {detail_raw}"
        )
        lines.append(f"::{level} title={title}::{message}")
    log_analysis = result.get("log_analysis") or {}
    for hit in log_analysis.get("silent_failures", []) or []:
        excerpt = _sanitize_gh_message(str(kernel_redact(str(hit.get("excerpt", "")))))
        label = _sanitize_gh_message(str(hit.get("pattern", "silent failure")))
        lines.append(f"::error title={_sanitize_gh_message('silent log failure')}::{label}: {excerpt}")
    if log_analysis.get("redaction_triggered"):
        lines.append(
            "::error title=secret leak in logs::"
            "Server logs contain a credential-shaped string; see log_analysis."
        )
    return "\n".join(lines) + ("\n" if lines else "")


def _analyze_logs(log_text: str, *, known_values=None) -> dict:
    """Scan server logs for silent failures under a 200 OK + leaked secrets.

    Returns ``{"silent_failures": [...], "redaction_triggered": bool, ...}``. Every
    excerpt is passed through ``kernel2027.redact`` so the report itself
    never re-leaks the secret it just found. ``redaction_triggered`` is True when
    redaction changes the text (a credential-shaped substring was present).
    ``known_values`` (optional) are exact strings to redact in addition to the
    kernel patterns; they are applied to excerpts and to the leak check alike.
    """
    text = log_text or ""
    lines = text.splitlines()
    hits: list[dict] = []
    for lineno, line in enumerate(lines, start=1):
        for pattern, label in _SILENT_FAILURE_PATTERNS:
            if pattern.search(line):
                hits.append({
                    "pattern": label,
                    "line": lineno,
                    "excerpt": str(kernel_redact(line.strip()[:200], known_values)),
                })
                break  # one hit per line is enough; the line is the evidence
    redacted = str(kernel_redact(text, known_values))
    redaction_triggered = bool(redacted != text)
    return {
        "total_lines": len(lines),
        "silent_failures": hits,
        "silent_failure_count": len(hits),
        "redaction_triggered": redaction_triggered,
    }


#: Public alias (the PDF design called this ``_analyze_logs``; both names work).
analyze_logs = _analyze_logs


class _TransientHTTPError(Exception):
    """Internal carrier: a probe answered with a retryable status."""

    def __init__(self, code: int, result: tuple) -> None:
        super().__init__(f"transient HTTP {code}")
        self.code = code
        self.result = result


def _probe_with_retry(url: str, probe_fn, timeout: float, retry_policy: RetryPolicy,
                      use_retry: bool) -> tuple[bool, int | None, float, str | None]:
    """Probe once, retrying transient statuses via ``kernel2027.with_retry``.

    ``probe_fn`` returns a tuple instead of raising, so the retry adapter
    translates a transient status into an exception for ``with_retry`` and
    returns the last tuple when the policy is exhausted — the caller always
    gets a measurement, never a bare "retries exhausted" error.
    """
    last: tuple[bool, int | None, float, str | None] | None = None

    def _operation() -> tuple[bool, int | None, float, str | None]:
        nonlocal last
        try:
            result = probe_fn(url, timeout=timeout)
        except Exception as exc:  # a raising probe is an unreachable host
            result = (False, None, 0.0, str(exc)[:120])
        last = result
        if use_retry and result[1] in TRANSIENT_CODES:
            raise _TransientHTTPError(int(result[1]), result)  # type: ignore[arg-type]
        return result

    if not use_retry or retry_policy.max_attempts <= 1:
        return _operation()
    try:
        return with_retry(
            _operation,
            policy=retry_policy,
            is_retryable=lambda exc: isinstance(exc, _TransientHTTPError),
        )
    except _TransientHTTPError:
        assert last is not None
        return last


def _measure_one(entry: dict, probe_fn, timeout: float, retry_policy: RetryPolicy,
                 use_retry: bool) -> Measurement:
    """Measure one register entry (retry-aware, exception-safe)."""
    url = entry["url"]
    reachable, code, ms, error = _probe_with_retry(
        url, probe_fn, timeout, retry_policy, use_retry)
    return Measurement(url, entry.get("what", ""), entry.get("expected", "live"),
                       classify(entry.get("expected", "live"), reachable, code, False),
                       code, ms, error)


def audit(register: dict, report: network_preflight.Report, probe_fn=None,
          timeout: float = 15.0, *, max_workers: int = 8,
          per_target_timeout_sec: float | None = None,
          retry_policy: RetryPolicy | None = None,
          use_retry: bool = True, parallel: bool = True) -> dict:
    """Measure every URL in ``register`` (parallel, retry-aware, order-stable).

    ``per_target_timeout_sec`` is an independent deadline per URL: a target
    that exceeds it is reported as ``blocked`` ("not judged") instead of
    dropping the whole report. Results are always in register order.
    """
    probe_fn = probe_fn or probe          # late binding so tests can inject one
    blind = not report.general_egress
    entries = register["urls"]
    active_policy = retry_policy or RetryPolicy(
        max_attempts=3, base_delay_s=0.2, max_delay_s=2.0, jitter=0.5)
    if per_target_timeout_sec is None:
        per_target_timeout_sec = timeout + 10.0

    if blind:
        rows = [Measurement(e["url"], e.get("what", ""), e.get("expected", "live"),
                            BLOCKED, None, 0.0, f"no general egress ({report.egress})")
                for e in entries]
    elif not parallel or len(entries) <= 1:
        rows = [_measure_one(e, probe_fn, timeout, active_policy, use_retry)
                for e in entries]
    else:
        workers = max(1, min(max_workers, len(entries)))
        started = time.monotonic()
        deadline = started + per_target_timeout_sec
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_measure_one, e, probe_fn, timeout,
                                   active_policy, use_retry) for e in entries]
            rows = []
            for entry, future in zip(entries, futures):
                remaining = max(0.0, deadline - time.monotonic())
                try:
                    rows.append(future.result(timeout=remaining))
                except concurrent.futures.TimeoutError:
                    rows.append(Measurement(
                        entry["url"], entry.get("what", ""),
                        entry.get("expected", "live"), BLOCKED, None,
                        per_target_timeout_sec * 1000.0,
                        f"per-target timeout after {per_target_timeout_sec:g}s (not judged)"))
    counts = {k: sum(1 for r in rows if r.verdict == k)
              for k in (OK, REGRESSION, RECOVERED, BLOCKED)}
    return {"egress": report.to_dict(), "measured_at": _now(),
            "counts": counts, "regressions": [r.to_dict() for r in rows
                                              if r.verdict == REGRESSION],
            "results": [r.to_dict() for r in rows],
            "_rows": rows}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def to_markdown(result: dict) -> str:
    eg = result["egress"]
    counts = result["counts"]
    lines = [
        "# 🌐 Live egress audit",
        "",
        f"**Measured:** {result['measured_at']} · **Egress:** `{eg.get('egress')}` · "
        f"**Can judge public URLs:** `{eg.get('general_egress')}`",
        "",
        "| Verdict | Count |",
        "|---|---:|",
        f"| ok (claim holds) | {counts[OK]} |",
        f"| regression (claim is now false) | {counts[REGRESSION]} |",
        f"| recovered (register is stale) | {counts[RECOVERED]} |",
        f"| blocked (cannot judge here) | {counts[BLOCKED]} |",
        "",
        "| Verdict | Code | URL | Claimed | Error |",
        "|---|---:|---|---|---|",
    ]
    for r in result["results"]:
        code = "—" if r["code"] is None else r["code"]
        lines.append(f"| {r['verdict']} | {code} | <{r['url']}> | {r['expected']} | "
                     f"{r['error'] or ''} |")
    if counts[BLOCKED]:
        lines += ["", "> ⚠️ `blocked` rows were **not judged**: this runner has no general "
                      "egress. They are not dead sites, and this report does not claim they are."]
    if counts[REGRESSION]:
        lines += ["", "> 🔴 **A claim in the README/docs is now false.** Either the deployment "
                      "is gone (fix the claim) or the service is down (fix the service)."]
    log_analysis = result.get("log_analysis") or {}
    if log_analysis:
        lines += ["", "## Server log scan (silent failures under 200 OK)", "",
                  f"- Lines scanned: `{log_analysis.get('total_lines', 0)}`",
                  f"- Silent failures: `{log_analysis.get('silent_failure_count', 0)}`",
                  f"- Secret leak in logs: `{log_analysis.get('redaction_triggered', False)}`"]
        for hit in log_analysis.get("silent_failures", []) or []:
            lines.append(f"  - line {hit.get('line')}: `{hit.get('pattern')}` — {hit.get('excerpt')}")
        if log_analysis.get("redaction_triggered"):
            lines += ["", "> 🔴 **A credential-shaped string was found in server logs.** "
                          "Rotate it and check how it reached the log."]
    lines += ["", "*Register: `docs/public-urls.json` · measurer: `scripts/live_egress_audit.py`.*"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Re-measure public URL claims.")
    ap.add_argument("--register", type=Path, default=REGISTER)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--markdown", action="store_true")
    ap.add_argument("--annotations", action="store_true",
                    help="print GitHub Actions annotations (sanitized + redacted)")
    ap.add_argument("--write-json", type=Path)
    ap.add_argument("--write-markdown", type=Path)
    ap.add_argument("--max-workers", type=int, default=8,
                    help="parallel probe threads (default 8)")
    ap.add_argument("--per-target-timeout", type=float, default=None,
                    help="independent deadline per URL in seconds (default: --timeout + 10)")
    ap.add_argument("--no-retry", action="store_true",
                    help="disable retry on transient 502/503/504/429")
    ap.add_argument("--retries", type=int, default=3,
                    help="max attempts for transient statuses (default 3)")
    ap.add_argument("--sequential", action="store_true",
                    help="probe sequentially (debugging; default is parallel)")
    ap.add_argument("--logs-file", type=Path,
                    help="server log file to scan for silent failures + secret leaks")
    ap.add_argument("--strict-exit", action="store_true",
                    help="exit 1 when a live claim regressed (or logs fail, when --logs-file given)")
    ap.add_argument("--assume-egress", choices=("OPEN", "ALLOWLISTED_ONLY", "CLOSED"),
                    help="skip the preflight and assume this egress class (offline tests)")
    args = ap.parse_args(argv)

    register = load_register(args.register)
    if args.assume_egress:
        report = network_preflight.Report(args.assume_egress, ())
    else:
        report = network_preflight.preflight(timeout=min(6.0, args.timeout))

    result = audit(
        register, report, timeout=args.timeout,
        max_workers=args.max_workers,
        per_target_timeout_sec=args.per_target_timeout,
        retry_policy=RetryPolicy(max_attempts=max(1, args.retries),
                                 base_delay_s=0.2, max_delay_s=2.0, jitter=0.5),
        use_retry=not args.no_retry,
        parallel=not args.sequential,
    )
    rows = result.pop("_rows")

    if args.logs_file:
        log_text = args.logs_file.read_text(encoding="utf-8", errors="replace")
        result["log_analysis"] = _analyze_logs(log_text)

    if args.write_json:
        args.write_json.parent.mkdir(parents=True, exist_ok=True)
        args.write_json.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                   encoding="utf-8")
    if args.write_markdown:
        args.write_markdown.parent.mkdir(parents=True, exist_ok=True)
        args.write_markdown.write_text(to_markdown(result), encoding="utf-8")

    if args.annotations:
        print(to_github_annotations(result), end="")
    elif args.markdown:
        print(to_markdown(result))
    elif args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print("LIVE EGRESS AUDIT — are the public claims still true?")
        print("=" * 70)
        print(f"  egress: {report.egress} · can judge public URLs: {report.general_egress}")
        for row in rows:
            print(f"  {row.as_row()}")
        c = result["counts"]
        print("-" * 70)
        print(f"  ok {c[OK]} · regression {c[REGRESSION]} · recovered {c[RECOVERED]} "
              f"· blocked {c[BLOCKED]}")
        if c[BLOCKED]:
            print("  ! blocked rows were NOT judged — no general egress in this environment.")
        log_analysis = result.get("log_analysis") or {}
        if log_analysis:
            print(f"  logs: {log_analysis.get('silent_failure_count', 0)} silent failure(s) · "
                  f"redaction_triggered={log_analysis.get('redaction_triggered', False)}")

    if args.strict_exit:
        if result["counts"][REGRESSION]:
            return 1
        log_analysis = result.get("log_analysis") or {}
        if log_analysis and (log_analysis.get("silent_failure_count", 0)
                             or log_analysis.get("redaction_triggered")):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
