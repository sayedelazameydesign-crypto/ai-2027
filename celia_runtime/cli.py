"""CLI entrypoint for CELIA Multi-Environment Runtime (`python3 -m celia_runtime`)."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import sys
import threading
from typing import Any

from .adapters import register_default_adapters
from .contracts import EnvironmentKind, ExecutionTarget, PermissionLevel, StepStatus, TaskStep
from .manager import EnvironmentManager, build_default_memory_profile
from .orchestrator import TaskOrchestrator, TaskPlan
from .permissions import PermissionGateway


class _LoopbackDemoHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = (
            b"<!doctype html><html><head><title>CELIA 2027 Local Project Fixture</title></head>"
            b"<body><a href='/health'>health</a></body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        del format, args


def _cmd_probe(ram_mb: int | None, as_json: bool) -> int:
    profile = build_default_memory_profile(ram_mb)
    manager = register_default_adapters(EnvironmentManager(memory_profile=profile))
    snapshot = manager.snapshot_status()
    if as_json:
        print(json.dumps(snapshot, indent=2, ensure_ascii=False))
    else:
        mp = snapshot["memory_profile"]
        print(
            f"CELIA Runtime Probe · RAM={mp['host_ram_mb']} MiB "
            f"(budget={mp['available_budget_mb']} MiB, max_heavy={mp['max_heavy_concurrent']})"
        )
        for name, env_data in snapshot["environments"].items():
            state = "READY" if env_data["available"] else "UNAVAILABLE"
            print(f"  [{state:11}] {name:11} · {env_data['summary']}")
    return 0


def _cmd_verify_multi_env(as_json: bool) -> int:
    profile = build_default_memory_profile(4096)
    manager = register_default_adapters(EnvironmentManager(memory_profile=profile))
    gateway = PermissionGateway(auto_ceiling=PermissionLevel.SANDBOX_EXEC)
    orchestrator = TaskOrchestrator(manager=manager, permissions=gateway)

    server = HTTPServer(("127.0.0.1", 0), _LoopbackDemoHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        plan = TaskPlan(
            task_id="celia-multi-env-smoke",
            goal="Inspect local web project, probe host OS shells, and synthesize verified Python report",
            steps=(
                TaskStep(
                    step_id="s1_browser_inspect",
                    environment=EnvironmentKind.BROWSER,
                    operation="inspect_url",
                    params={"url": f"http://127.0.0.1:{port}", "allow_localhost": True},
                    required_level=PermissionLevel.READ_ONLY,
                ),
                TaskStep(
                    step_id="s2_linux_inspect",
                    environment=EnvironmentKind.LINUX,
                    operation="inspect",
                    required_level=PermissionLevel.READ_ONLY,
                    continue_on_unavailable=True,
                ),
                TaskStep(
                    step_id="s3_powershell_inspect",
                    environment=EnvironmentKind.POWERSHELL,
                    operation="inspect",
                    params={"run_windows_bootstrap_check": True},
                    required_level=PermissionLevel.READ_ONLY,
                    continue_on_unavailable=True,
                ),
                TaskStep(
                    step_id="s4_windows_inspect",
                    environment=EnvironmentKind.WINDOWS,
                    operation="inspect",
                    required_level=PermissionLevel.READ_ONLY,
                    continue_on_unavailable=True,
                ),
                TaskStep(
                    step_id="s5_python_synthesize",
                    environment=EnvironmentKind.PYTHON,
                    operation="run_code",
                    required_level=PermissionLevel.SANDBOX_EXEC,
                    preferred_target=ExecutionTarget.ISOLATED_SANDBOX,
                    expected_artifacts=("summary.json",),
                    params={
                        "script_path": "synthesize.py",
                        "code": (
                            "import json, os\n"
                            "from pathlib import Path\n"
                            "ctx = json.loads(Path(os.environ['CELIA_CONTEXT_JSON']).read_text(encoding='utf-8'))\n"
                            "title = ctx['step_outputs']['s1_browser_inspect']['structured']['title']\n"
                            "out = {'page_title': title, 'envs_verified': ctx['environments_used']}\n"
                            "Path('summary.json').write_text(json.dumps(out, indent=2), encoding='utf-8')\n"
                            "print(title)\n"
                        ),
                    },
                ),
            ),
        )
        report = orchestrator.run_plan(plan)
    finally:
        server.shutdown()
        server.server_close()

    payload = report.to_dict()
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(
            f"Task {report.task_id}: {report.overall_status.value.upper()} · "
            f"ledger_verified={report.ledger_verified} ({report.ledger_rows} rows)"
        )
        for rec in report.receipts:
            print(f"  - {rec.step_id} [{rec.environment.value}] -> {rec.status.value}")

    if report.overall_status != StepStatus.VERIFIED or not report.ledger_verified:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CELIA Multi-Environment Runtime CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_probe = sub.add_parser("probe", help="Inspect the five environment adapters passively")
    p_probe.add_argument("--ram-mb", type=int, default=None, help="Override detected host RAM (MiB)")
    p_probe.add_argument("--json", action="store_true", help="Emit JSON output")

    p_verify = sub.add_parser(
        "verify-multi-env",
        help="Execute a hermetic 5-environment smoke workflow with independent SHA-256 verification",
    )
    p_verify.add_argument("--json", action="store_true", help="Emit JSON output")

    args = parser.parse_args(argv)
    if args.command == "probe":
        return _cmd_probe(args.ram_mb, args.json)
    return _cmd_verify_multi_env(args.json)


if __name__ == "__main__":
    sys.exit(main())
