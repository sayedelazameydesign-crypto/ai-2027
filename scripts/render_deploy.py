#!/usr/bin/env python3
"""Deploy to Render — through this repository's own policy gate, not around it.

`RENDER_API_KEY` is now a repository secret. The risk that creates is not the key
itself: it is a workflow that can destroy production on a typo. So this wrapper
does not re-implement the Render client — it drives
`render_control_adapter/adapter.py`, which already enforces three rules in code:

* reads are automatic, **mutations need an approval token** (`deploy` and
  `create_service` are mutations);
* secret values are never returned or logged;
* a `200`/`201` on a create or deploy request does **not** mean the deploy
  worked — only `wait_for_deploy()` reaching a terminal status (plus
  `service_is_live()`) may set `verified: true`.

What this file adds on top:

1. the key comes from the environment only — never argv, never a URL;
2. **reachability first**: if `api.render.com` cannot be reached, the answer is
   `BLOCKED` (exit 3), not "the deploy failed". Previous sessions measured that
   this sandbox gets a TLS reset from Render while GitHub answers 200 — a wrapper
   that reported that as a failed deploy would be lying about a deploy that was
   never attempted;
3. **a deploy or initial blueprint creation needs the service's exact name as
   confirmation**. No confirmation ⇒ dry run ⇒ nothing is sent. This is the guard
   against "it deployed because someone pressed a button".

Exit codes
    0  verified live (or a dry run that changed nothing)
    1  attempted and failed (status in the report says why)
    2  no RENDER_API_KEY → SKIPPED, never reported as a failed deploy
    3  api.render.com unreachable → BLOCKED
    4  refused: missing or mismatched --confirm (nothing was sent)

    python3 scripts/render_deploy.py                      # plan, changes nothing
    python3 scripts/render_deploy.py --confirm ai-2027-live-agent
    python3 scripts/render_deploy.py --create-if-missing --confirm ai-2027-live-agent
    python3 scripts/render_deploy.py --service-id srv-123 --confirm ai-2027-live-agent --json

Stdlib only.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "render_control_adapter"))

DEFAULT_SERVICE_NAME = "ai-2027-live-agent"
DEFAULT_REPO_URL = "https://github.com/sayedelazameydesign-crypto/ai-2027"
DEFAULT_BRANCH = "main"
API_HOST = "https://api.render.com/"
OWNERS_URL = "https://api.render.com/v1/owners"

OK, FAILED, NO_KEY, BLOCKED, REFUSED = 0, 1, 2, 3, 4

#: Blueprint service specifications matching render.yaml (plus the static UI).
BLUEPRINT_SPECS: dict[str, dict] = {
    "ai-2027-live-agent": {
        "type": "web_service",
        "name": "ai-2027-live-agent",
        "repo": DEFAULT_REPO_URL,
        "branch": DEFAULT_BRANCH,
        "autoDeployTrigger": "commit",
        "envVars": [
            {"key": "AI2027_MAX_DISK_MB", "value": "256"},
            {"key": "AI2027_MAX_RUNS", "value": "5000"},
            {"key": "AI2027_WRITE_RATE_LIMIT", "value": "10"},
            {"key": "AI2027_WRITE_RATE_WINDOW_SECONDS", "value": "60"},
            {"key": "AI2027_READ_ONLY", "value": "1"},
        ],
        "serviceDetails": {
            "runtime": "python",
            "plan": "free",
            "region": "frankfurt",
            "healthCheckPath": "/api/health",
            "envSpecificDetails": {
                "buildCommand": "python3 -m compileall -q deployment/live_server.py",
                "startCommand": "python3 deployment/live_server.py",
            },
        },
    },
    "ai-2027-studio": {
        "type": "web_service",
        "name": "ai-2027-studio",
        "repo": DEFAULT_REPO_URL,
        "branch": DEFAULT_BRANCH,
        "autoDeployTrigger": "commit",
        "envVars": [
            {"key": "PYTHON_VERSION", "value": "3.12.8"},
            {"key": "AI2027_REQUIRE_AUTH", "value": "1"},
            {"key": "AI2027_API_TOKEN", "generateValue": True},
            {"key": "AI2027_READ_ONLY", "value": "1"},
            {"key": "AI2027_MAX_SPEND_USD", "value": "0"},
            {"key": "OPENROUTER_MODEL", "value": "openrouter/free"},
        ],
        "serviceDetails": {
            "runtime": "python",
            "plan": "free",
            "region": "frankfurt",
            "healthCheckPath": "/health",
            "envSpecificDetails": {
                "buildCommand": "pip install -e python-2027",
                "startCommand": "ai2027-py27 studio --host 0.0.0.0 --port $PORT",
            },
        },
    },
    "ai-2027-workspace-ui": {
        "type": "static_site",
        "name": "ai-2027-workspace-ui",
        "repo": DEFAULT_REPO_URL,
        "branch": DEFAULT_BRANCH,
        "autoDeployTrigger": "commit",
        "serviceDetails": {
            "buildCommand": "npm --prefix workspace-ui ci && npm --prefix workspace-ui run build",
            "publishPath": "workspace-ui/dist",
            "routes": [
                {
                    "type": "rewrite",
                    "source": "/api/*",
                    "destination": "https://ai-2027-live-agent.onrender.com/api/*",
                },
                {
                    "type": "rewrite",
                    "source": "/studio-api/*",
                    "destination": "https://ai-2027-studio.onrender.com/*",
                },
                {
                    "type": "rewrite",
                    "source": "/auth/*",
                    "destination": "https://ai-2027-studio.onrender.com/auth/*",
                },
                {
                    "type": "rewrite",
                    "source": "/*",
                    "destination": "/index.html",
                },
            ],
        },
    },
}


def credential_label(key: str) -> str:
    """Present or absent — never a prefix, never a hash of the key.

    A prefix (`rnd_…`) is key material in a log; a hash is a derivation CodeQL
    rightly refuses to see derived from a credential. Rotation needs neither: the
    deploy either verifies or it does not.
    """
    return f"present ({len(key)} chars)" if key else "(none)"


def scrub(text, key: str = "") -> str:
    """Provider errors can quote the token back; never store it verbatim."""
    if not text:
        return text
    out = str(text)
    if key:
        out = out.replace(key, "[redacted-key]")
    return out


def resolve_service(client, service_id: str | None, service_name: str) -> dict:
    """Find the service by id, else by exact name. Never guess a near-match.

    When the name misses, the error lists the names the credential CAN see.
    That single addition turns a dead-end ("not found") into a diagnosis:
    an empty list means the account has no services at all (blueprint never
    applied), a populated list means the configured name is wrong. Service
    names are not secrets — they are half of every public onrender.com URL.
    """
    if service_id:
        svc = client.get_service(service_id)
        url = (svc.get("serviceDetails") or {}).get("url")
        return {"id": service_id, "name": svc.get("name"),
                "suspended": svc.get("suspended"), "url": url}
    services = client.list_services(limit=100)
    for svc in services:
        if svc.get("name") == service_name:
            url = (svc.get("serviceDetails") or {}).get("url")
            return {"id": svc.get("id"), "name": svc.get("name"),
                    "suspended": svc.get("suspended"), "url": url}
    seen = sorted(str(s.get("name")) for s in services if s.get("name"))
    visible = ", ".join(repr(n) for n in seen) if seen else "NONE (account sees zero services)"
    raise LookupError(f"no Render service named {service_name!r} — "
                      f"pass --service-id or fix the name; visible to this key: {visible}")


def build_create_payload(service_name: str, owner_id: str) -> dict:
    """Return a fresh POST /v1/services payload for a known blueprint service."""
    if service_name not in BLUEPRINT_SPECS:
        known = ", ".join(sorted(BLUEPRINT_SPECS))
        raise KeyError(f"no blueprint spec for {service_name!r}; known specs: {known}")
    spec = copy.deepcopy(BLUEPRINT_SPECS[service_name])
    spec["ownerId"] = owner_id
    return spec


def plan(report: dict, service: dict, confirm: str | None) -> dict:
    """What would happen, and whether it is allowed to happen."""
    would_send = bool(confirm) and confirm == service.get("name")
    report["plan"] = {
        "service": service,
        "confirmation_required": service.get("name"),
        "confirmation_given": confirm or "",
        "allowed": would_send,
        "mutations_would_be_sent": would_send,
    }
    return report


def _provision_missing_service(client, adapter_mod, service_name: str,
                               key: str, report: dict) -> tuple[str | None, str | None]:
    """Create a missing blueprint service after confirmation passes."""
    owners = client.list_owners()
    owner_id = str((owners[0] if owners else {}).get("id") or "").strip()
    if not owner_id:
        report["status"] = "owner_not_found"
        report["error"] = "GET /v1/owners returned no workspace ownerId"
        return None, None

    payload = build_create_payload(service_name, owner_id)
    approval = client.approvals.mint(
        "create_service", service_name, reason="scripts/render_deploy.py --create-if-missing"
    )
    report["approval"] = {
        "operation": approval.operation,
        "single_use": approval.single_use,
        "expires_in_s": round(approval.expires_at - time.time(), 1),
    }
    try:
        created = client.create_service(payload, approval_token=approval.token)
        report["mutations_sent"] += 1
    except adapter_mod.ApiError as exc:
        # If the Render GitHub App webhook is not installed on the public repo yet,
        # Render may reject commit auto-deploy on creation; retry once with 'off'.
        if exc.status == 400 and payload.get("autoDeployTrigger") == "commit":
            payload["autoDeployTrigger"] = "off"
            retry_approval = client.approvals.mint(
                "create_service",
                service_name,
                reason="scripts/render_deploy.py --create-if-missing (autoDeployTrigger=off)",
            )
            created = client.create_service(payload, approval_token=retry_approval.token)
            report["mutations_sent"] += 1
        else:
            raise

    sid = created.get("service_id")
    svc_obj = created.get("service") or {}
    svc_url = (svc_obj.get("serviceDetails") or {}).get("url")
    report["created"] = True
    report["service"] = {
        "id": sid,
        "name": created.get("name") or service_name,
        "suspended": svc_obj.get("suspended", "not_suspended"),
        "url": svc_url,
    }
    if svc_url:
        report["service_url"] = svc_url
    return sid, created.get("deploy_id")


def run(env: dict | None = None, service_id: str | None = None,
        service_name: str = DEFAULT_SERVICE_NAME, confirm: str | None = None,
        wait: bool = True, timeout: float = 900.0, poll: float = 5.0,
        create_if_missing: bool = False,
        client=None, probe_fn=None, sleep=time.sleep) -> dict:
    """The whole deploy decision, as data. `main` only formats and exits."""
    env = os.environ if env is None else env
    key = (env.get("RENDER_API_KEY") or "").strip()
    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "credential": credential_label(key),
        "key_present": bool(key),
        "service_id": service_id or env.get("RENDER_SERVICE_ID") or None,
        "service_name": service_name,
        "ok": False,
        "status": "not_started",
        "verified": False,
        "mutations_sent": 0,
    }
    if not key:
        report["status"] = "skipped_no_key"
        return report

    import adapter
    import network_preflight

    if probe_fn is None:
        def probe_fn(url: str):
            return network_preflight.probe(url)

    reach = probe_fn(OWNERS_URL)
    reachable = bool(getattr(reach, "reachable", False))
    report["api_reachable"] = reachable
    if not reachable:
        report["status"] = "blocked_unreachable"
        report["blocked_by"] = str(getattr(reach, "error", "unreachable"))[:120]
        return report

    client = client or adapter.RenderClient(api_key=key)
    missing = False
    try:
        service = resolve_service(client, report["service_id"], service_name)
    except LookupError as exc:
        if not create_if_missing or report["service_id"]:
            report["status"] = "service_not_found"
            report["error"] = scrub(str(exc), key)
            return report
        if service_name not in BLUEPRINT_SPECS:
            known = ", ".join(sorted(BLUEPRINT_SPECS))
            report["status"] = "service_not_found"
            report["error"] = scrub(
                f"{exc}; --create-if-missing has no blueprint spec for {service_name!r} "
                f"(known: {known})",
                key,
            )
            return report
        missing = True
        service = {"id": None, "name": service_name, "would_create": True}
    except Exception as exc:                      # auth/rate-limit/etc.
        report["status"] = "lookup_failed"
        report["error"] = scrub(f"{type(exc).__name__}: {exc}", key)[:200]
        return report

    report["service"] = service
    if service.get("url"):
        report["service_url"] = service["url"]
    plan(report, service, confirm)
    if not report["plan"]["allowed"]:
        report["status"] = ("refused_confirmation_mismatch" if confirm
                            else "dry_run")
        return report

    deploy_id = None
    if missing:
        try:
            sid, deploy_id = _provision_missing_service(
                client, adapter, service_name, key, report
            )
        except Exception as exc:
            report["status"] = "service_create_failed"
            report["error"] = scrub(f"{type(exc).__name__}: {exc}", key)[:300]
            return report
        if not sid:
            return report
    else:
        sid = service["id"]

    if not deploy_id:
        approval = client.approvals.mint("deploy", sid, reason="scripts/render_deploy.py")
        report["approval"] = {
            "operation": approval.operation,
            "single_use": approval.single_use,
            "expires_in_s": round(approval.expires_at - time.time(), 1),
        }
        try:
            started = client.deploy(sid, approval_token=approval.token)
        except Exception as exc:
            report["status"] = "deploy_request_failed"
            report["error"] = scrub(f"{type(exc).__name__}: {exc}", key)[:200]
            return report
        report["mutations_sent"] += 1
        deploy_id = started.get("deploy_id")
        accepted_status = started.get("status")
    else:
        accepted_status = "created"

    # A 200/201 here proves only that Render accepted the request.
    report.update({"status": "accepted", "deploy_id": deploy_id,
                   "accepted_status": accepted_status, "verified": False})

    if not wait:
        return report

    if not deploy_id:
        # Rare fallback if POST /services returned 201 without deployId and
        # Render immediately queued an initial deploy: look up latest deploy.
        deploys = client.list_deploys(sid, limit=1)
        if deploys:
            deploy_id = deploys[0].get("id")
            report["deploy_id"] = deploy_id

    if not deploy_id:
        report["status"] = "deploy_not_verified"
        report["error"] = "no deploy_id returned by Render after service creation/deploy"
        return report

    final = client.wait_for_deploy(sid, deploy_id, timeout=timeout,
                                   poll=poll, sleep=sleep)
    report["deploy"] = {k: final.get(k) for k in ("status", "verified", "elapsed_s")}
    if not final.get("verified"):
        report["status"] = "deploy_not_verified"
        report["error"] = f"deploy ended as {final.get('status')!r}"
        return report

    live = client.service_is_live(sid, probes=2, sleep=sleep)
    probes = live.get("probes") or []
    if probes and probes[0].get("url"):
        report["service_url"] = probes[0]["url"]
    report["liveness"] = {"live": live.get("live"), "claim": live.get("claim")}
    report["verified"] = bool(final.get("verified")) and bool(live.get("live"))
    report["ok"] = report["verified"]
    report["status"] = "verified_live" if report["ok"] else "live_check_failed"
    return report


def main(argv: list[str] | None = None, env: dict | None = None, client=None,
         probe_fn=None, sleep=time.sleep) -> int:
    env = os.environ if env is None else env
    ap = argparse.ArgumentParser(description="Deploy to Render through the policy gate.")
    ap.add_argument("--service-id", default=None)
    ap.add_argument("--service-name", default=env.get("RENDER_SERVICE_NAME")
                    or DEFAULT_SERVICE_NAME)
    ap.add_argument("--confirm", default=None,
                    help="the service's exact name; without it this is a dry run")
    ap.add_argument("--create-if-missing", action="store_true",
                    help="create the service from BLUEPRINT_SPECS if absent on Render")
    ap.add_argument("--no-wait", action="store_true",
                    help="do not poll the deploy (accepts, verifies nothing)")
    ap.add_argument("--timeout", type=float, default=900.0)
    ap.add_argument("--poll", type=float, default=5.0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--report", type=Path, default=None,
                    help="write the JSON report here (contains no secrets)")
    args = ap.parse_args(argv)

    report = run(env=env, service_id=args.service_id, service_name=args.service_name,
                 confirm=args.confirm, wait=not args.no_wait, timeout=args.timeout,
                 poll=args.poll, create_if_missing=args.create_if_missing,
                 client=client, probe_fn=probe_fn, sleep=sleep)

    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(payload + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print("RENDER DEPLOY — one decision, gated and reported")
        print("=" * 66)
        print(f"  credential : {report['credential']}")
        print(f"  service    : {report.get('service', {}).get('name', args.service_name)}"
              f" ({report.get('service', {}).get('id', 'unresolved')})")
        if report.get("service_url"):
            print(f"  url        : {report['service_url']}")
        print(f"  status     : {report['status']}")
        print(f"  verified   : {report['verified']}  · mutations sent: {report['mutations_sent']}")
        if report.get("deploy_id"):
            print(f"  deploy     : {report['deploy_id']} → {report.get('deploy', {}).get('status')}")
        if report.get("error"):
            print(f"  reason     : {report['error']}")
        if report["status"] == "dry_run":
            print(f"  nothing was sent. To deploy: --confirm {args.service_name}")
        print("=" * 66)

    status = report["status"]
    if report["ok"] or status == "dry_run":
        return OK
    if status == "skipped_no_key":
        return NO_KEY
    if status == "blocked_unreachable":
        return BLOCKED
    if status in ("refused_confirmation_mismatch",):
        return REFUSED
    return FAILED


if __name__ == "__main__":
    raise SystemExit(main())
