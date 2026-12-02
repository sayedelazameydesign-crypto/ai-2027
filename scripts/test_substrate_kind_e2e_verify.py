#!/usr/bin/env python3
"""Tests for scripts/substrate_kind_e2e_verify.py against real Agent Substrate servers."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
for candidate in (REPO_ROOT / "agent-substrate", REPO_ROOT / "scripts", REPO_ROOT / "kernel-2027"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from substrate.controller import Reconciler  # noqa: E402
from substrate.gateway import AgentGateway  # noqa: E402
from substrate.http_server import make_server as make_gateway_server  # noqa: E402
from substrate.kube import AgentRequestError, AlreadyExists, NotFound  # noqa: E402
from substrate.security import ActorTokenManager  # noqa: E402
from substrate_kind_e2e_verify import (  # noqa: E402
    VerificationFailure,
    load_bearer_from_file,
    main,
    validate_loopback_base_url,
    verify_substrate_gateway,
)

COUNTER_APP_PATH = REPO_ROOT / "agent-substrate" / "examples" / "counter" / "app.py"
_COUNTER_SPEC = importlib.util.spec_from_file_location("substrate_counter_app_e2e", COUNTER_APP_PATH)
assert _COUNTER_SPEC is not None and _COUNTER_SPEC.loader is not None
_COUNTER_MOD = importlib.util.module_from_spec(_COUNTER_SPEC)
_COUNTER_SPEC.loader.exec_module(_COUNTER_MOD)

FORBIDDEN_EXEC_KEYS = frozenset({"command", "shell", "script", "exec", "argv", "bash"})


class InMemoryClusterRuntime:
    """Binds Reconciler + AgentGateway to real loopback CounterStore actor servers."""

    def __init__(self, pvc_dir: pathlib.Path, *, corrupt_on_wake: bool = False) -> None:
        self.namespace = "agent-substrate"
        self._pvc_dir = pvc_dir
        self._corrupt_on_wake = corrupt_on_wake
        self._lock = threading.Lock()
        self._wake_generation = 0
        self.agents: dict[str, dict[str, Any]] = {
            "counter": {
                "apiVersion": "substrate.ai/v1alpha1",
                "kind": "Agent",
                "metadata": {
                    "name": "counter",
                    "namespace": "agent-substrate",
                    "uid": "uid-kind-e2e-1",
                    "generation": 1,
                },
                "spec": {
                    "image": "local/agent-substrate-counter:0.1.0",
                    "desiredState": "Running",
                    "runtimeClassName": "runc",
                    "workspaceStorage": "64Mi",
                    "idleTimeoutSeconds": 300,
                },
                "status": {},
            }
        }
        self.pvcs: dict[str, dict[str, Any]] = {}
        self.secrets: dict[str, dict[str, Any]] = {}
        self.pods: dict[str, dict[str, Any]] = {}
        self._actor_servers: dict[str, tuple[ThreadingHTTPServer, threading.Thread]] = {}

    def close_all_actors(self) -> None:
        with self._lock:
            entries = list(self._actor_servers.values())
            self._actor_servers.clear()
        for srv, thr in entries:
            srv.shutdown()
            srv.server_close()
            thr.join(timeout=2.0)

    def list_agents(self) -> list[dict[str, Any]]:
        with self._lock:
            return [copy.deepcopy(v) for v in self.agents.values()]

    def get_agent(self, name: str) -> dict[str, Any]:
        with self._lock:
            if name not in self.agents:
                raise NotFound("agent not found", 404)
            return copy.deepcopy(self.agents[name])

    def patch_agent(self, name: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if name not in self.agents:
                raise NotFound("agent not found", 404)
            self.agents[name]["spec"].update(copy.deepcopy(patch.get("spec", {})))
            self.agents[name]["metadata"]["generation"] += 1
            return copy.deepcopy(self.agents[name])

    def patch_agent_status(self, name: str, status: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if name not in self.agents:
                raise NotFound("agent not found", 404)
            self.agents[name].setdefault("status", {}).update(copy.deepcopy(status))
            return copy.deepcopy(self.agents[name])

    def get_pvc(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self.pvcs.get(name))

    def create_pvc(self, pvc: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            name = pvc["metadata"]["name"]
            if name in self.pvcs:
                raise AlreadyExists("pvc exists", 409)
            stored = copy.deepcopy(pvc)
            stored["status"] = {"phase": "Bound"}
            self.pvcs[name] = stored
            return copy.deepcopy(stored)

    def get_secret(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self.secrets.get(name))

    def create_secret(self, secret: dict[str, Any]) -> dict[str, Any]:
        import base64

        with self._lock:
            name = secret["metadata"]["name"]
            if name in self.secrets:
                raise AlreadyExists("secret exists", 409)
            stored = copy.deepcopy(secret)
            raw_str = stored.pop("stringData", {})
            stored["data"] = {
                k: base64.b64encode(v.encode("utf-8")).decode("ascii") for k, v in raw_str.items()
            }
            self.secrets[name] = stored
            return copy.deepcopy(stored)

    def patch_secret(self, name: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if name not in self.secrets:
                raise NotFound("secret not found", 404)
            self.secrets[name].update(copy.deepcopy(patch))
            return copy.deepcopy(self.secrets[name])

    def get_pod(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self.pods.get(name))

    def create_pod(self, pod: dict[str, Any]) -> dict[str, Any]:
        import base64

        with self._lock:
            name = pod["metadata"]["name"]
            if name in self.pods:
                raise AlreadyExists("pod exists", 409)
            secret_ref = pod["spec"]["containers"][0]["env"][1]["valueFrom"]["secretKeyRef"]["name"]
            actor_b64 = self.secrets[secret_ref]["data"]["token"]
            actor_cred = base64.b64decode(actor_b64).decode("utf-8")
            self._wake_generation += 1
            workspace_dir = self._pvc_dir
            if self._corrupt_on_wake and self._wake_generation >= 2:
                workspace_dir = self._pvc_dir / "ephemeral-lost-state"
            srv = ThreadingHTTPServer(("127.0.0.1", 0), _COUNTER_MOD.Handler)
            srv.daemon_threads = True
            srv.store = _COUNTER_MOD.CounterStore(workspace_dir)  # type: ignore[attr-defined]
            srv.actor_token = actor_cred  # type: ignore[attr-defined]
            thr = threading.Thread(target=srv.serve_forever, daemon=True)
            thr.start()
            self._actor_servers[name] = (srv, thr)
            stored = copy.deepcopy(pod)
            stored["status"] = {
                "phase": "Running",
                "podIP": "127.0.0.1",
                "actorPort": srv.server_port,
                "conditions": [{"type": "Ready", "status": "True"}],
            }
            self.pods[name] = stored
            return copy.deepcopy(stored)

    def delete_pod(self, name: str) -> None:
        with self._lock:
            self.pods.pop(name, None)
            entry = self._actor_servers.pop(name, None)
        if entry is not None:
            srv, thr = entry
            srv.shutdown()
            srv.server_close()
            thr.join(timeout=2.0)

    def post_to_pod(
        self,
        pod: dict[str, Any],
        endpoint: str,
        payload: dict[str, Any],
        *,
        actor_token: str,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        port = pod["status"]["actorPort"]
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{endpoint}",
            data=raw,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {actor_token}",
            },
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise AgentRequestError(f"actor HTTP {exc.code}") from None


def _collect_keys(obj: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            found.add(str(k))
            found.update(_collect_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            found.update(_collect_keys(item))
    return found


class SubstrateKindE2EVerifierTests(unittest.TestCase):
    def test_validate_loopback_base_url_rejects_non_loopback_and_paths(self) -> None:
        self.assertEqual(validate_loopback_base_url("http://127.0.0.1:18081/"), "http://127.0.0.1:18081")
        self.assertEqual(validate_loopback_base_url("http://localhost:8080"), "http://localhost:8080")
        for bad in (
            "http://10.0.0.4:8080",
            "https://example.com",
            "http://127.0.0.1:8080/v1",
            "http://user:pass@127.0.0.1:8080",
            "ftp://127.0.0.1:8080",
        ):
            with self.assertRaises(ValueError):
                validate_loopback_base_url(bad)

    def test_load_bearer_from_file_enforces_length_and_no_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            short_file = root / "short.txt"
            short_file.write_text("too-short\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_bearer_from_file(short_file)

            good_file = root / "good.txt"
            good_file.write_text("b" * 40 + "\n", encoding="utf-8")
            os.chmod(good_file, 0o600)
            self.assertEqual(load_bearer_from_file(good_file), "b" * 40)

            link_file = root / "link.txt"
            link_file.symlink_to(good_file)
            with self.assertRaises(ValueError):
                load_bearer_from_file(link_file)

    def test_full_8_check_lifecycle_succeeds_and_preserves_durable_pvc_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            pvc_dir = root / "pvc"
            auth_file = root / "bearer.txt"
            out_file = root / "report.json"
            api_cred = "ephemeral-gateway-cred-" + ("k" * 24)
            auth_file.write_text(api_cred + "\n", encoding="utf-8")
            os.chmod(auth_file, 0o600)

            cluster = InMemoryClusterRuntime(pvc_dir)
            actor_mgr = ActorTokenManager("ephemeral-actor-master-" + ("m" * 24))
            reconciler = Reconciler(cluster, actor_mgr)  # type: ignore[arg-type]
            gateway = AgentGateway(
                cluster,  # type: ignore[arg-type]
                actor_mgr,
                wake_timeout=10.0,
                poll_interval=0.05,
            )
            stop_evt = threading.Event()

            def loop() -> None:
                while not stop_evt.is_set():
                    reconciler.reconcile_all()
                    stop_evt.wait(0.05)

            rec_thread = threading.Thread(target=loop, daemon=True)
            rec_thread.start()
            gw_server = make_gateway_server(("127.0.0.1", 0), gateway, cluster, api_cred)  # type: ignore[arg-type]
            gw_thread = threading.Thread(target=gw_server.serve_forever, daemon=True)
            gw_thread.start()
            try:
                rc = main(
                    [
                        "--base-url",
                        f"http://127.0.0.1:{gw_server.server_port}",
                        "--agent",
                        "counter",
                        "--auth-file",
                        str(auth_file),
                        "--timeout",
                        "10",
                        "--out",
                        str(out_file),
                    ]
                )
                self.assertEqual(rc, 0)
                report = json.loads(out_file.read_text(encoding="utf-8"))
                self.assertTrue(report["ok"])
                self.assertEqual(report["checks_passed"], 8)
                self.assertEqual(report["checks_total"], 8)
                self.assertEqual(report["durable_counter_final_value"], 12)
                self.assertEqual(report["proof_level"], "RUNTIME")
                self.assertFalse(report["production_claim"])
                self.assertTrue(_collect_keys(report).isdisjoint(FORBIDDEN_EXEC_KEYS))
                self.assertNotIn(api_cred, out_file.read_text(encoding="utf-8"))
            finally:
                stop_evt.set()
                gw_server.shutdown()
                gw_server.server_close()
                gw_thread.join(timeout=2.0)
                rec_thread.join(timeout=2.0)
                cluster.close_all_actors()

    def test_lost_pvc_state_on_wake_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pvc_dir = pathlib.Path(tmp) / "pvc"
            api_cred = "ephemeral-gateway-cred-" + ("z" * 24)
            cluster = InMemoryClusterRuntime(pvc_dir, corrupt_on_wake=True)
            actor_mgr = ActorTokenManager("ephemeral-actor-master-" + ("n" * 24))
            reconciler = Reconciler(cluster, actor_mgr)  # type: ignore[arg-type]
            gateway = AgentGateway(
                cluster,  # type: ignore[arg-type]
                actor_mgr,
                wake_timeout=10.0,
                poll_interval=0.05,
            )
            stop_evt = threading.Event()

            def loop() -> None:
                while not stop_evt.is_set():
                    reconciler.reconcile_all()
                    stop_evt.wait(0.05)

            rec_thread = threading.Thread(target=loop, daemon=True)
            rec_thread.start()
            gw_server = make_gateway_server(("127.0.0.1", 0), gateway, cluster, api_cred)  # type: ignore[arg-type]
            gw_thread = threading.Thread(target=gw_server.serve_forever, daemon=True)
            gw_thread.start()
            try:
                with self.assertRaises(VerificationFailure) as ctx:
                    verify_substrate_gateway(
                        f"http://127.0.0.1:{gw_server.server_port}",
                        agent_name="counter",
                        bearer=api_cred,
                        timeout_s=10.0,
                        poll_interval_s=0.05,
                    )
                self.assertIn("actor_wake_and_pvc_durability", str(ctx.exception))
            finally:
                stop_evt.set()
                gw_server.shutdown()
                gw_server.server_close()
                gw_thread.join(timeout=2.0)
                rec_thread.join(timeout=2.0)
                cluster.close_all_actors()


if __name__ == "__main__":
    unittest.main()
