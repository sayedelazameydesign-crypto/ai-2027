#!/usr/bin/env python3
"""Live end-to-end verifier for Agent Substrate on an ephemeral local kind cluster.

Proves all 8 behavioral invariants against a running Agent Substrate gateway
bound on loopback (e.g. ``kubectl port-forward service/agent-substrate``):

  1. ``controller_healthz`` — ``GET /healthz`` returns ``200 {"status": "ok"}``.
  2. ``controller_readyz_k8s_rbac`` — ``GET /readyz`` returns ``200 {"status": "ready"}``
     (verifies in-cluster ServiceAccount RBAC + TLS against ``kube-apiserver``).
  3. ``gateway_unauthenticated_fail_closed`` — ``GET /v1/agents/<name>`` without
     ``Authorization`` returns ``401`` (fail-closed boundary).
  4. ``agent_reconciled_running`` — Reconciler provisions PVC, immutable actor
     Secret, and actor Pod until ``GET /v1/agents/<name>`` reaches ``Running``.
  5. ``actor_invoke_and_idempotency`` — ``POST /v1/agents/<name>/invoke`` increments
     counter by ``7`` and deduplicates an identical ``requestId`` replay.
  6. ``actor_checkpoint_and_suspend`` — ``POST /v1/agents/<name>/suspend`` triggers
     ``/checkpoint``, deletes actor Pod, and reaches ``phase == "Sleeping"``.
  7. ``actor_wake_and_pvc_durability`` — ``POST /v1/agents/<name>/invoke`` while
     ``Sleeping`` wakes a fresh actor Pod and reads durable PVC state (``7 + 5 = 12``).
  8. ``post_wake_running_state`` — ``GET /v1/agents/<name>`` confirms ``Running``
     and recorded ``lastActivityTime``.

Stdlib + ``kernel2027`` only. Never prints or persists credential values, and
never emits ``FORBIDDEN_EXEC_KEYS`` in JSON artifacts.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_REPO_ROOT / "kernel-2027") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "kernel-2027"))
from kernel2027 import canonical_json, redact, sha256_text  # noqa: E402

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class VerificationFailure(RuntimeError):
    """Raised when a live Agent Substrate check fails."""


def validate_loopback_base_url(base_url: str) -> str:
    """Accept only http(s) loopback URLs so bearer headers never leave loopback."""
    parsed = urllib.parse.urlsplit(base_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("base_url must be an explicit http(s) loopback origin")
    if parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError("base_url must target loopback (127.0.0.1, localhost, or ::1)")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("base_url must not include path, query, or fragment")
    if parsed.username or parsed.password:
        raise ValueError("base_url must not embed userinfo")
    return f"{parsed.scheme}://{parsed.netloc}"


def load_bearer_from_file(auth_file: pathlib.Path) -> str:
    """Read an ephemeral gateway credential file (>=32 chars) without logging it."""
    if not auth_file.is_file() or auth_file.is_symlink():
        raise ValueError("auth_file must be a regular non-symlink file")
    value = auth_file.read_text(encoding="utf-8").strip()
    if len(value) < 32:
        raise ValueError("gateway bearer credential must be at least 32 characters")
    return value


def _http_json(
    base_url: str,
    method: str,
    path: str,
    *,
    bearer: str | None = None,
    payload: dict[str, Any] | None = None,
    timeout_s: float = 15.0,
) -> tuple[int, dict[str, Any]]:
    data = None
    headers = {"Accept": "application/json", "Connection": "close"}
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    if payload is not None:
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            raw = resp.read(65536)
            status = int(resp.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read(65536) if exc.fp is not None else b""
        status = int(exc.code)
    parsed = json.loads(raw.decode("utf-8")) if raw else {}
    if not isinstance(parsed, dict):
        raise VerificationFailure(f"{method} {path} returned non-object JSON")
    return status, parsed


def _poll_until_phase(
    base_url: str,
    agent_name: str,
    *,
    bearer: str,
    target_phase: str,
    timeout_s: float,
    poll_interval_s: float = 0.5,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        try:
            status, body = _http_json(
                base_url,
                "GET",
                f"/v1/agents/{agent_name}",
                bearer=bearer,
                timeout_s=10.0,
            )
            if status == 200:
                last_body = body
                if body.get("phase") == target_phase:
                    return body
                if body.get("phase") in {"Failed", "CheckpointFailed"}:
                    reason = redact(str(body.get("reason") or "unspecified"))
                    raise VerificationFailure(
                        f"Agent entered terminal failure phase {body.get('phase')!r}: {reason}"
                    )
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            pass
        time.sleep(poll_interval_s)
    raise VerificationFailure(
        f"Timed out after {timeout_s:.1f}s waiting for phase={target_phase!r}; "
        f"last_phase={last_body.get('phase')!r}"
    )


def verify_substrate_gateway(
    base_url: str,
    *,
    agent_name: str,
    bearer: str,
    timeout_s: float = 90.0,
    poll_interval_s: float = 0.5,
) -> dict[str, Any]:
    """Execute all 8 runtime lifecycle checks and return a secret-free evidence dict."""
    origin = validate_loopback_base_url(base_url)
    if len(bearer) < 32:
        raise ValueError("gateway bearer credential must be at least 32 characters")

    checks: list[dict[str, Any]] = []

    def record(check_id: str, passed: bool, started_ns: int, detail: str) -> None:
        elapsed_ms = round((time.perf_counter_ns() - started_ns) / 1e6, 2)
        checks.append(
            {
                "check_id": check_id,
                "passed": passed,
                "latency_ms": elapsed_ms,
                "detail": redact(detail),
            }
        )
        if not passed:
            raise VerificationFailure(f"{check_id} failed: {redact(detail)}")

    # 1. /healthz
    t0 = time.perf_counter_ns()
    st_h, body_h = _http_json(origin, "GET", "/healthz", timeout_s=10.0)
    record(
        "controller_healthz",
        st_h == 200 and body_h.get("status") == "ok",
        t0,
        f"http_status={st_h}, status={body_h.get('status')!r}",
    )

    # 2. /readyz (in-cluster kube-apiserver + RBAC list_agents)
    t1 = time.perf_counter_ns()
    st_r, body_r = _http_json(origin, "GET", "/readyz", timeout_s=10.0)
    record(
        "controller_readyz_k8s_rbac",
        st_r == 200 and body_r.get("status") == "ready",
        t1,
        f"http_status={st_r}, status={body_r.get('status')!r}",
    )

    # 3. Unauthenticated request fail-closed (401)
    t2 = time.perf_counter_ns()
    st_u, body_u = _http_json(origin, "GET", f"/v1/agents/{agent_name}", timeout_s=10.0)
    record(
        "gateway_unauthenticated_fail_closed",
        st_u == 401 and body_u.get("error") == "authentication required",
        t2,
        f"http_status={st_u}, error={body_u.get('error')!r}",
    )

    # 4. Reconcile Agent -> Running
    t3 = time.perf_counter_ns()
    running_body = _poll_until_phase(
        origin,
        agent_name,
        bearer=bearer,
        target_phase="Running",
        timeout_s=timeout_s,
        poll_interval_s=poll_interval_s,
    )
    record(
        "agent_reconciled_running",
        running_body.get("phase") == "Running" and running_body.get("desiredState") == "Running",
        t3,
        f"phase={running_body.get('phase')!r}, desiredState={running_body.get('desiredState')!r}",
    )

    # 5. Invoke + idempotent replay
    t4 = time.perf_counter_ns()
    req1 = {"op": "increment", "requestId": "kind-e2e-req-1", "by": 7}
    st_i1, body_i1 = _http_json(
        origin,
        "POST",
        f"/v1/agents/{agent_name}/invoke",
        bearer=bearer,
        payload=req1,
        timeout_s=30.0,
    )
    st_dup, body_dup = _http_json(
        origin,
        "POST",
        f"/v1/agents/{agent_name}/invoke",
        bearer=bearer,
        payload=req1,
        timeout_s=30.0,
    )
    invoke_ok = (
        st_i1 == 200
        and body_i1.get("value") == 7
        and body_i1.get("duplicate") is False
        and st_dup == 200
        and body_dup.get("value") == 7
        and body_dup.get("duplicate") is True
    )
    record(
        "actor_invoke_and_idempotency",
        invoke_ok,
        t4,
        f"first=({st_i1}, value={body_i1.get('value')}, dup={body_i1.get('duplicate')}), "
        f"replay=({st_dup}, value={body_dup.get('value')}, dup={body_dup.get('duplicate')})",
    )

    # 6. Checkpoint + suspend -> Sleeping
    t5 = time.perf_counter_ns()
    st_s, body_s = _http_json(
        origin,
        "POST",
        f"/v1/agents/{agent_name}/suspend",
        bearer=bearer,
        payload={},
        timeout_s=20.0,
    )
    if st_s != 202 or body_s.get("desiredState") != "Sleeping":
        record(
            "actor_checkpoint_and_suspend",
            False,
            t5,
            f"suspend_http={st_s}, desiredState={body_s.get('desiredState')!r}",
        )
    sleep_body = _poll_until_phase(
        origin,
        agent_name,
        bearer=bearer,
        target_phase="Sleeping",
        timeout_s=timeout_s,
        poll_interval_s=poll_interval_s,
    )
    record(
        "actor_checkpoint_and_suspend",
        sleep_body.get("phase") == "Sleeping" and sleep_body.get("desiredState") == "Sleeping",
        t5,
        f"suspend_http={st_s}, phase={sleep_body.get('phase')!r}",
    )

    # 7. Auto-wake on invoke + durable PVC counter state (7 + 5 = 12)
    t6 = time.perf_counter_ns()
    req2 = {"op": "increment", "requestId": "kind-e2e-req-2", "by": 5}
    st_i2, body_i2 = _http_json(
        origin,
        "POST",
        f"/v1/agents/{agent_name}/invoke",
        bearer=bearer,
        payload=req2,
        timeout_s=max(30.0, timeout_s),
    )
    wake_ok = st_i2 == 200 and body_i2.get("value") == 12 and body_i2.get("duplicate") is False
    record(
        "actor_wake_and_pvc_durability",
        wake_ok,
        t6,
        f"wake_http={st_i2}, durable_value={body_i2.get('value')}, dup={body_i2.get('duplicate')}",
    )

    # 8. Post-wake status check
    t7 = time.perf_counter_ns()
    st_f, body_f = _http_json(
        origin,
        "GET",
        f"/v1/agents/{agent_name}",
        bearer=bearer,
        timeout_s=10.0,
    )
    final_ok = (
        st_f == 200
        and body_f.get("phase") == "Running"
        and body_f.get("desiredState") == "Running"
        and bool(body_f.get("lastActivityTime"))
    )
    record(
        "post_wake_running_state",
        final_ok,
        t7,
        f"http_status={st_f}, phase={body_f.get('phase')!r}, "
        f"has_last_activity={bool(body_f.get('lastActivityTime'))}",
    )

    core_report: dict[str, Any] = {
        "ok": True,
        "capability_id": "CAP-SUBSTRATE-K8S-LIVE-001",
        "proof_level": "RUNTIME",
        "production_claim": False,
        "cluster_surface": "kind_ephemeral_local_cluster",
        "gateway_origin": origin,
        "agent_name": agent_name,
        "checks_passed": len(checks),
        "checks_total": 8,
        "durable_counter_final_value": 12,
        "checks": checks,
    }
    digest = sha256_text(canonical_json(core_report))
    return {**core_report, "report_sha256": digest}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify live Agent Substrate gateway on kind.")
    parser.add_argument("--base-url", required=True, help="Loopback gateway URL")
    parser.add_argument("--agent", default="counter", help="Agent custom resource name")
    parser.add_argument("--auth-file", required=True, type=pathlib.Path, help="0600 bearer file")
    parser.add_argument("--timeout", type=float, default=90.0, help="Phase transition timeout (s)")
    parser.add_argument("--out", type=pathlib.Path, help="Optional JSON output file path")
    args = parser.parse_args(argv)

    bearer = load_bearer_from_file(args.auth_file)
    report = verify_substrate_gateway(
        args.base_url,
        agent_name=args.agent,
        bearer=bearer,
        timeout_s=args.timeout,
    )
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8")
    print(
        f"VERIFIED Agent Substrate runtime checks={report['checks_passed']}/{report['checks_total']} "
        f"durable_value={report['durable_counter_final_value']} sha256={report['report_sha256']}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (VerificationFailure, ValueError) as err:
        print(f"FAILED: {redact(str(err))}", file=sys.stderr)
        raise SystemExit(1)
