#!/usr/bin/env python3
"""Hermetic loopback HTTP unit tests for scripts/ollama_live_ci_verify.py."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import pathlib
import sys
import tempfile
import threading
from typing import Any
import unittest

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(_REPO_ROOT / "kernel-2027") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "kernel-2027"))

from kernel2027 import canonical_json, sha256_text  # noqa: E402
from scripts import ollama_live_ci_verify as verifier  # noqa: E402


class _LoopbackOllamaState:
    def __init__(self) -> None:
        self.include_embed_tag = True
        self.invert_similarity = False
        self.reject_think_flag = False


class _LoopbackOllamaHandler(BaseHTTPRequestHandler):
    state: _LoopbackOllamaState

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
        return

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/api/version":
            self._send_json(200, {"version": "0.40.19"})
            return
        if self.path == "/api/tags":
            models = [
                {
                    "name": "qwen3.5:0.8b",
                    "size": 612_000_000,
                    "details": {
                        "parameter_size": "0.8B",
                        "quantization_level": "Q4_K_M",
                        "family": "qwen35",
                    },
                }
            ]
            if self.state.include_embed_tag:
                models.append(
                    {
                        "name": "embeddinggemma:latest",
                        "size": 621_000_000,
                        "details": {
                            "parameter_size": "300M",
                            "quantization_level": "BF16",
                            "family": "gemma3",
                        },
                    }
                )
            self._send_json(200, {"models": models})
            return
        if self.path == "/api/ps":
            self._send_json(
                200,
                {
                    "models": [
                        {
                            "name": "qwen3.5:0.8b",
                            "size": 734_003_200,
                            "size_vram": 0,
                            "context_length": 2048,
                        }
                    ]
                },
            )
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or "0")
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

        if self.path == "/api/chat":
            if self.state.reject_think_flag and "think" in body:
                self._send_json(400, {"error": "think flag unsupported"})
                return
            if body.get("stream") is True:
                lines = [
                    json.dumps({"message": {"role": "assistant", "content": "STREAM "}, "done": False})
                    + "\n",
                    json.dumps({"message": {"role": "assistant", "content": "OK"}, "done": True})
                    + "\n",
                ]
                raw_stream = "".join(lines).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Content-Length", str(len(raw_stream)))
                self.end_headers()
                self.wfile.write(raw_stream)
                return

            if body.get("tools"):
                self._send_json(
                    200,
                    {
                        "model": body.get("model", "qwen3.5:0.8b"),
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "function": {
                                        "name": "workspace.list_files",
                                        "arguments": {"args_hint": "python-2027"},
                                    }
                                }
                            ],
                        },
                        "done": True,
                    },
                )
                return

            reply_json = json.dumps(
                {
                    "status": "ok",
                    "language": "ar-en",
                    "summary": "Local loopback Ollama schema verified",
                }
            )
            self._send_json(
                200,
                {
                    "model": body.get("model", "qwen3.5:0.8b"),
                    "message": {"role": "assistant", "content": reply_json},
                    "done": True,
                },
            )
            return

        if self.path == "/api/embed":
            inputs = body.get("input") or []
            vectors: list[list[float]] = []
            for text in inputs:
                lower = str(text).lower()
                is_policy = (
                    "policy" in lower
                    or "سياس" in lower
                    or "ollama" in lower
                    or "embed" in lower
                )
                if self.state.invert_similarity:
                    is_policy = not is_policy
                if is_policy and not self.state.invert_similarity:
                    vectors.append([0.92, 0.31, 0.21, 0.11, 0.05, 0.02])
                elif self.state.invert_similarity and len(vectors) == 1:
                    vectors.append([-0.92, -0.31, -0.21, -0.11, -0.05, -0.02])
                elif is_policy:
                    vectors.append([0.92, 0.31, 0.21, 0.11, 0.05, 0.02])
                else:
                    vectors.append([0.03, 0.04, 0.02, 0.96, 0.25, 0.10])
            self._send_json(200, {"embeddings": vectors})
            return

        self._send_json(404, {"error": "not found"})


class OllamaLiveCiVerifyTests(unittest.TestCase):
    def _start_server(self) -> tuple[str, _LoopbackOllamaState]:
        state = _LoopbackOllamaState()

        class BoundHandler(_LoopbackOllamaHandler):
            pass

        BoundHandler.state = state
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), BoundHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return f"http://127.0.0.1:{port}", state

    def test_rejects_non_loopback_or_credentialed_base_url(self) -> None:
        for bad in (
            "https://ollama.com",
            "http://10.0.0.5:11434",
            "http://user:secret@127.0.0.1:11434",
            "http://127.0.0.1:11434/api",
            "ftp://127.0.0.1:11434",
        ):
            with self.assertRaises(ValueError):
                verifier.validate_loopback_base_url(bad)

    def test_stdlib_live_verification_and_cli_report_integrity(self) -> None:
        base_url, state = self._start_server()
        state.reject_think_flag = True  # Also exercises fallback when think=false returns 400
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_file = pathlib.Path(tmp_dir) / "ollama-report.json"
            rc = verifier.main(["--base-url", base_url, "--out", str(out_file)])
            self.assertEqual(rc, 0)
            saved = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["capability_id"], "CAP-PY27-OLLAMA-LIVE-001")
            self.assertEqual(saved["proof_level"], "RUNTIME")
            self.assertFalse(saved["production_claim"])
            self.assertEqual(saved["check_count"], 5)
            self.assertEqual(saved["passed_count"], 5)
            recorded_sha = saved["sha256"]
            saved_copy = dict(saved)
            saved_copy["sha256"] = ""
            self.assertEqual(recorded_sha, sha256_text(canonical_json(saved_copy)))

    def test_fails_closed_when_model_missing_or_cosine_separation_invalid(self) -> None:
        base_url, state = self._start_server()
        state.include_embed_tag = False
        rc_missing = verifier.main(["--base-url", base_url])
        self.assertEqual(rc_missing, 1)

        state.include_embed_tag = True
        state.invert_similarity = True
        rc_bad_sim = verifier.main(["--base-url", base_url])
        self.assertEqual(rc_bad_sim, 1)

    def test_protocol_suite_when_ai2027_protocol_dependencies_present(self) -> None:
        py27_src = _REPO_ROOT / "python-2027" / "src"
        has_deps = (
            importlib.util.find_spec("pydantic") is not None
            and importlib.util.find_spec("httpx") is not None
            and py27_src.is_dir()
        )
        if not has_deps:
            return
        base_url, _ = self._start_server()
        report = verifier.run_verification(
            base_url=base_url,
            require_protocol=True,
        )
        self.assertTrue(report["protocol_suite_executed"])
        self.assertEqual(report["check_count"], 8)
        self.assertEqual(report["passed_count"], 8)


if __name__ == "__main__":
    unittest.main()
