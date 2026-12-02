"""Run inside an isolated test container: real local HTTP and fixture disk reuse.

This is not a Google login, hosted durability/restore, proxy/SSE or live LLM test.
The CI container has --network none and no host ports. Only dummy auth is mounted.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def main() -> None:
    """Run the actual launcher, deterministic task, then reload its data in a new container."""
    phase = sys.argv[1]
    if phase not in {"create", "reload"}:
        raise ValueError("Unknown smoke phase.")
    auth = json.loads(Path("/run/secrets/studio.json").read_text())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def api(
        path: str, payload: dict | None = None, *, authorized: bool = True
    ) -> bytes:
        headers = {"Host": "studio.example.test"}
        if authorized:
            headers["Authorization"] = "Bearer " + auth["AI2027_API_TOKEN"]
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            "http://127.0.0.1:8000" + path,
            headers=headers,
            data=json.dumps(payload).encode() if payload is not None else None,
        )
        with opener.open(request, timeout=30) as response:
            return response.read()

    server = subprocess.Popen(
        ["python", "/app/entrypoint.py"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                api("/health", authorized=False)
                break
            except (urllib.error.URLError, TimeoutError):
                if server.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(
                        "Container launcher did not become healthy."
                    ) from None
                time.sleep(0.2)
        subprocess.run(
            ["python", "/app/entrypoint.py", "--health"], check=True, timeout=5
        )
        root_html = api("/", authorized=False).decode()
        assert "CeliaPro" in root_html or "CELIA" in root_html
        assert (
            json.loads(api("/auth/session", authorized=False))["authenticated"] is False
        )
        try:
            api("/v1/studio/sessions", authorized=False)
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("Anonymous private API access was accepted.")
        status = json.loads(api("/v1/studio/status"))
        assert status["kernel_available"] is True
        assert status["memory"]["available"] is True
        assert status["budget"]["max_spend_usd"] == 0
        receipt = Path("/data/smoke-receipt.json")
        if phase == "create":
            created = json.loads(
                api("/v1/studio/sessions", {"title": "Container fixture"})
            )
            sid = created["session_id"]
            state = json.loads(
                api(
                    f"/v1/studio/sessions/{sid}/run",
                    {
                        "task": "Build SVG chart",
                        "max_steps": 4,
                        "preferred_provider": "deterministic",
                        "allow_remote": False,
                    },
                )
            )
            assert state["status"] == "completed"
            assert state["artifacts"]
            item = state["artifacts"][0]
            route = f"/v1/studio/sessions/{sid}/artifacts/" + urllib.parse.quote(
                item["path"], safe="/"
            )
            digest = hashlib.sha256(api(route)).hexdigest()
            assert digest == item["sha256"]
            receipt.write_text(
                json.dumps({"sid": sid, "route": route, "sha256": digest})
            )
        else:
            saved = json.loads(receipt.read_text())
            sessions = json.loads(api("/v1/studio/sessions"))
            assert any(session["session_id"] == saved["sid"] for session in sessions)
            assert hashlib.sha256(api(saved["route"])).hexdigest() == saved["sha256"]
        with sqlite3.connect(
            "file:/data/studio/memory.db?mode=ro", uri=True
        ) as database:
            assert database.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        print(
            f"PASS: isolated container fixture phase={phase}; no hosted/live-provider claim."
        )
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


if __name__ == "__main__":
    main()
