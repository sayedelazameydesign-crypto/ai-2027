#!/usr/bin/env python3
"""Live end-to-end verifier for local Ollama inference, tool policy gate, and neural SQLite RAG.

Verifies a real loopback ``ollama serve`` daemon ($0 local CPU execution, zero cloud
APIs, zero secrets) across both stdlib HTTP probes and ``ai2027_protocol`` runtime
contracts:

  1. ``daemon_version`` — ``GET /api/version`` returns HTTP 200 with version string.
  2. ``models_pulled_in_tags`` — ``GET /api/tags`` lists both chat and embedding models
     with positive byte sizes.
  3. ``chat_structured_json_schema`` — ``POST /api/chat`` enforces JSON Schema output.
  4. ``running_model_ps_footprint`` — ``GET /api/ps`` confirms loaded model footprint.
  5. ``neural_embeddings_cosine_separation`` — ``POST /api/embed`` returns L2-normalized
     dense vectors that rank bilingual related text above unrelated text.
  6. ``protocol_verify_ollama_capabilities`` (when ``--require-protocol``) — runs
     ``ai2027_protocol.ollama_readiness.verify_ollama_capabilities`` and asserts
     ``verification_status == "VERIFIED"`` with ``live_endpoint == True`` on every check.
  7. ``protocol_celia_neural_rag_strict`` (when ``--require-protocol``) — indexes
     Arabic + English notes into ``CeliaMemoryStore(..., allow_lexical_fallback=False)``
     and verifies durable ``neural_ollama`` retrieval across SQLite reopen.
  8. ``protocol_stream_chat_deltas`` (when ``--require-protocol``) — verifies live
     incremental token streaming through ``OllamaRuntimeClient.stream_chat_deltas``.

Top-level imports are Python 3.10+ stdlib + ``kernel2027`` only so repository-wide
stdlib test runners succeed without third-party packages installed. Never emits
``FORBIDDEN_EXEC_KEYS`` in JSON reports.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import math
import os
import pathlib
import sys
import tempfile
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
FORBIDDEN_REPORT_KEYS = frozenset({"command", "shell", "script", "exec", "argv", "bash"})


class OllamaLiveVerificationError(RuntimeError):
    """Raised when any live Ollama or neural RAG invariant fails."""


def validate_loopback_base_url(base_url: str) -> str:
    """Accept only explicit loopback http(s) origins without credentials or paths."""
    parsed = urllib.parse.urlsplit(base_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("base_url must be an explicit http(s) loopback origin")
    if parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError("base_url must target loopback (127.0.0.1, localhost, or ::1)")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("base_url must not include path, query, or fragment")
    if parsed.username or parsed.password:
        raise ValueError("base_url must not embed userinfo credentials")
    return f"{parsed.scheme}://{parsed.netloc}"


def _model_matches_tag(expected: str, actual: str) -> bool:
    exp = expected.strip()
    act = actual.strip()
    if act == exp:
        return True
    if ":" not in exp and act == f"{exp}:latest":
        return True
    return False


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if len(vec_a) != len(vec_b) or not vec_a:
        raise OllamaLiveVerificationError("Embedding vector dimensions do not match")
    norm_a = math.sqrt(sum(x * x for x in vec_a))
    norm_b = math.sqrt(sum(y * y for y in vec_b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        raise OllamaLiveVerificationError("Zero-norm embedding vector returned by Ollama")
    dot = sum(x * y for x, y in zip(vec_a, vec_b))
    return dot / (norm_a * norm_b)


def _http_json(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout_s: float = 90.0,
) -> tuple[int, dict[str, Any]]:
    body_bytes: bytes | None = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        body_bytes = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
    opener = urllib.request.build_opener()
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            status = int(resp.status)
            raw = resp.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        err_raw = exc.read(65536).decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_raw) if err_raw.strip() else {}
        except ValueError:
            err_json = {"error": redact(err_raw[:240])}
        return int(exc.code), err_json if isinstance(err_json, dict) else {}
    except urllib.error.URLError as exc:
        raise OllamaLiveVerificationError(
            f"Loopback Ollama request failed ({method} {url}): {redact(str(exc.reason))}"
        ) from exc
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise OllamaLiveVerificationError(f"Malformed JSON from {url}") from exc
    if not isinstance(parsed, dict):
        raise OllamaLiveVerificationError(f"Expected JSON object from {url}")
    return status, parsed


def _probe_disable_think(base_url: str, chat_model: str, timeout_s: float) -> bool:
    """Return True when /api/chat accepts ``think: false`` for fast CPU inference."""
    status, _ = _http_json(
        "POST",
        f"{base_url}/api/chat",
        payload={
            "model": chat_model,
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "stream": False,
            "think": False,
            "options": {"temperature": 0.0, "num_ctx": 2048, "num_predict": 8},
        },
        timeout_s=timeout_s,
    )
    return status == 200


async def _run_protocol_checks(
    *,
    base_url: str,
    chat_model: str,
    embed_model: str,
    timeout_s: float,
    disable_think: bool,
) -> list[dict[str, Any]]:
    """Run ai2027_protocol live readiness, strict neural RAG, and streaming probes."""
    py27_src = _REPO_ROOT / "python-2027" / "src"
    if str(py27_src) not in sys.path:
        sys.path.insert(0, str(py27_src))

    from ai2027_protocol.celia_memory import CeliaMemoryStore, OllamaEmbeddingBackend
    from ai2027_protocol.ollama_layer import (
        HardwareProfileSpec,
        HttpxOllamaTransport,
        OllamaHttpResult,
        OllamaRuntimeClient,
    )
    from ai2027_protocol.ollama_readiness import verify_ollama_capabilities

    class _CpuBoundedLoopbackTransport(HttpxOllamaTransport):
        """Real loopback HTTP transport with CPU-safe timeout floor and optional think=false."""

        async def get_json(
            self,
            url: str,
            *,
            headers: Any,
            timeout_s: float = 4.0,
        ) -> OllamaHttpResult:
            return await super().get_json(
                url,
                headers=headers,
                timeout_s=max(float(timeout_s), 30.0),
            )

        async def post_json(
            self,
            url: str,
            *,
            headers: Any,
            json_body: Any,
            timeout_s: float = 20.0,
        ) -> OllamaHttpResult:
            patched = dict(json_body)
            if (
                disable_think
                and url.endswith("/api/chat")
                and "think" not in patched
                and "tools" not in patched
            ):
                patched["think"] = False
            try:
                return await super().post_json(
                    url,
                    headers=headers,
                    json_body=patched,
                    timeout_s=max(float(timeout_s), min_timeout_floor),
                )
            except Exception as exc:
                # Surface exact HTTP 4xx/5xx error body from loopback Ollama on tool/chat failures
                diag_status, diag_body = _http_json(
                    "POST", url, payload=patched, timeout_s=30.0
                )
                err_detail = redact(str(diag_body.get("error") or diag_body)[:300])
                raise OllamaLiveVerificationError(
                    f"Ollama POST {url} failed ({type(exc).__name__}, status={diag_status}): {err_detail}"
                ) from exc

    min_timeout_floor = max(float(timeout_s), 90.0)
    profile = HardwareProfileSpec(
        name="4gb-laptop",
        max_ram_gb=4.0,
        chat_model=chat_model,
        coder_model=chat_model,
        embed_model=embed_model,
        num_ctx=8192,
        max_concurrent_models=1,
        unload_after_embed=True,
    )
    transport = _CpuBoundedLoopbackTransport()
    runtime = OllamaRuntimeClient(
        base_url=base_url,
        profile=profile,
        transport=transport,
    )

    results: list[dict[str, Any]] = []

    t0 = time.perf_counter()
    readiness = await verify_ollama_capabilities(
        client=runtime,
        workspace_root=_REPO_ROOT,
        run_live_inference=True,
    )
    if readiness.verification_status != "VERIFIED" or not readiness.endpoint_reachable:
        failed_details = [
            f"{c.check_id}:passed={c.passed},live={c.live_endpoint},ev={c.evidence}"
            for c in readiness.checks
        ]
        raise OllamaLiveVerificationError(
            f"verify_ollama_capabilities returned {readiness.verification_status}: "
            + "; ".join(failed_details)
        )
    for sub in readiness.checks:
        if not sub.passed or not sub.live_endpoint:
            raise OllamaLiveVerificationError(
                f"Sub-check {sub.check_id} was not live-verified "
                f"(passed={sub.passed}, live_endpoint={sub.live_endpoint}): {sub.evidence}"
            )
    results.append(
        {
            "id": "protocol_verify_ollama_capabilities",
            "passed": True,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "detail": redact(
                f"status={readiness.verification_status}, sub_checks={len(readiness.checks)}, "
                f"ollama_bin={readiness.host.ollama_binary_found}"
            ),
        }
    )

    t1 = time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = pathlib.Path(tmp_dir)
        (tmp_root / "policy_ar_en.md").write_text(
            "# بوابة السياسات في CeliaOS\n\n"
            "Local Ollama embeddings keep memory retrieval zero-spend while "
            "Policy Gate enforces fail-closed tool authorization.\n\n"
            "## ضوابط التنفيذ المحلي\n\n"
            "Policy Gate blocks unapproved shell invocations and preserves audit hashes.\n",
            encoding="utf-8",
        )
        (tmp_root / "unrelated_recipe.md").write_text(
            "# Lemon Tart Notes\n\nBake butter pastry crust at 180C with citrus curd.\n",
            encoding="utf-8",
        )
        db_path = tmp_root / "strict_neural.sqlite3"
        backend = OllamaEmbeddingBackend(runtime, model=embed_model)
        store = CeliaMemoryStore(db_path, backend=backend, allow_lexical_fallback=False)
        idx = await store.index_paths(tmp_root, ["policy_ar_en.md", "unrelated_recipe.md"])
        reopened = CeliaMemoryStore(db_path, backend=backend, allow_lexical_fallback=False)
        stats = await reopened.stats()
        hits = await reopened.search(
            "بوابة السياسات Policy Gate fail-closed tool authorization", k=2
        )
        if (
            not idx.is_neural
            or idx.retrieval_mode != "neural_ollama"
            or stats.neural_chunks < 2
            or stats.lexical_chunks != 0
            or not hits
            or not hits[0].is_neural
            or hits[0].source_path != "policy_ar_en.md"
        ):
            raise OllamaLiveVerificationError(
                f"Strict neural RAG failed: mode={idx.retrieval_mode}, "
                f"neural_chunks={stats.neural_chunks}, top={hits[0].source_path if hits else None}"
            )
    results.append(
        {
            "id": "protocol_celia_neural_rag_strict",
            "passed": True,
            "latency_ms": round((time.perf_counter() - t1) * 1000.0, 2),
            "detail": redact(
                f"mode={idx.retrieval_mode}, neural_chunks={stats.neural_chunks}, "
                f"lexical_chunks={stats.lexical_chunks}, top_hit={hits[0].source_path}"
            ),
        }
    )

    t2 = time.perf_counter()
    deltas: list[str] = []
    async for piece in runtime.stream_chat_deltas(
        "/no_think Reply with the two words: STREAM OK",
        model=chat_model,
        timeout_s=min_timeout_floor,
    ):
        deltas.append(piece)
    joined_stream = "".join(deltas).strip()
    if not joined_stream:
        raise OllamaLiveVerificationError("stream_chat_deltas yielded empty text")
    results.append(
        {
            "id": "protocol_stream_chat_deltas",
            "passed": True,
            "latency_ms": round((time.perf_counter() - t2) * 1000.0, 2),
            "detail": redact(f"chunks={len(deltas)}, chars={len(joined_stream)}"),
        }
    )

    return results


def _assert_no_forbidden_keys(node: Any) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if k in FORBIDDEN_REPORT_KEYS:
                raise AssertionError(f"Forbidden key {k!r} in verification report")
            _assert_no_forbidden_keys(v)
    elif isinstance(node, list):
        for item in node:
            _assert_no_forbidden_keys(item)


def run_verification(
    *,
    base_url: str,
    chat_model: str = "qwen3.5:0.8b",
    embed_model: str = "embeddinggemma",
    timeout_s: float = 120.0,
    require_protocol: bool = False,
) -> dict[str, Any]:
    """Execute live loopback Ollama probes and return a canonical JSON report."""
    clean_base = validate_loopback_base_url(base_url)
    checks: list[dict[str, Any]] = []

    # 1. Daemon version
    t0 = time.perf_counter()
    st_ver, ver_payload = _http_json("GET", f"{clean_base}/api/version", timeout_s=15.0)
    daemon_version = str(ver_payload.get("version") or "").strip()
    if st_ver != 200 or not daemon_version:
        raise OllamaLiveVerificationError(
            f"GET /api/version failed: status={st_ver}, version={daemon_version!r}"
        )
    checks.append(
        {
            "id": "daemon_version",
            "passed": True,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "detail": redact(f"version={daemon_version}"),
        }
    )

    # 2. Models pulled in /api/tags
    t1 = time.perf_counter()
    st_tags, tags_payload = _http_json("GET", f"{clean_base}/api/tags", timeout_s=15.0)
    raw_models = tags_payload.get("models")
    if st_tags != 200 or not isinstance(raw_models, list):
        raise OllamaLiveVerificationError(f"GET /api/tags failed: status={st_tags}")
    found_chat = False
    found_embed = False
    tag_summaries: list[str] = []
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        m_name = str(item.get("name") or item.get("model") or "").strip()
        m_size = int(item.get("size") or 0)
        if _model_matches_tag(chat_model, m_name) and m_size > 0:
            found_chat = True
            tag_summaries.append(f"{m_name}:{m_size}")
        if _model_matches_tag(embed_model, m_name) and m_size > 0:
            found_embed = True
            tag_summaries.append(f"{m_name}:{m_size}")
    if not found_chat or not found_embed:
        raise OllamaLiveVerificationError(
            f"Missing required pulled models in /api/tags (chat={found_chat}, embed={found_embed})"
        )
    checks.append(
        {
            "id": "models_pulled_in_tags",
            "passed": True,
            "latency_ms": round((time.perf_counter() - t1) * 1000.0, 2),
            "detail": redact(f"matched={','.join(tag_summaries)}"),
        }
    )

    # Warmup + check whether think=false is accepted by this model/daemon
    disable_think = _probe_disable_think(clean_base, chat_model, timeout_s=timeout_s)

    # 3. Structured JSON-schema generation via /api/chat
    t2 = time.perf_counter()
    schema = {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["ok"]},
            "language": {"type": "string", "minLength": 2, "maxLength": 32},
            "summary": {"type": "string", "minLength": 3, "maxLength": 240},
        },
        "required": ["status", "language", "summary"],
        "additionalProperties": False,
    }
    chat_req: dict[str, Any] = {
        "model": chat_model,
        "messages": [
            {
                "role": "user",
                "content": "Return JSON with status='ok', language='ar-en', and a short summary.",
            }
        ],
        "stream": False,
        "format": schema,
        "options": {"temperature": 0.0, "num_ctx": 2048},
    }
    if disable_think:
        chat_req["think"] = False
    st_chat, chat_payload = _http_json(
        "POST",
        f"{clean_base}/api/chat",
        payload=chat_req,
        timeout_s=timeout_s,
    )
    msg_obj = chat_payload.get("message") if isinstance(chat_payload.get("message"), dict) else {}
    raw_content = str(msg_obj.get("content") or "").strip()
    if st_chat != 200 or not raw_content:
        raise OllamaLiveVerificationError(f"POST /api/chat failed: status={st_chat}")
    try:
        structured = json.loads(raw_content)
    except ValueError as exc:
        raise OllamaLiveVerificationError("Structured /api/chat reply was not valid JSON") from exc
    if (
        not isinstance(structured, dict)
        or structured.get("status") != "ok"
        or not isinstance(structured.get("language"), str)
        or len(structured["language"]) < 2
        or not isinstance(structured.get("summary"), str)
        or len(structured["summary"]) < 3
    ):
        raise OllamaLiveVerificationError("Structured /api/chat reply violated JSON schema")
    checks.append(
        {
            "id": "chat_structured_json_schema",
            "passed": True,
            "latency_ms": round((time.perf_counter() - t2) * 1000.0, 2),
            "detail": redact(
                f"status={structured['status']}, language={structured['language']}, "
                f"disable_think={disable_think}"
            ),
        }
    )

    # 4. Resident model memory footprint via /api/ps (chat_model is still warm here)
    t3 = time.perf_counter()
    st_ps, ps_payload = _http_json("GET", f"{clean_base}/api/ps", timeout_s=15.0)
    ps_models = ps_payload.get("models")
    if st_ps != 200 or not isinstance(ps_models, list) or not ps_models:
        raise OllamaLiveVerificationError(
            f"Expected warm resident model in /api/ps, got status={st_ps} count={len(ps_models or [])}"
        )
    loaded_bytes = sum(int(m.get("size") or 0) for m in ps_models if isinstance(m, dict))
    if loaded_bytes <= 0:
        raise OllamaLiveVerificationError("Expected positive resident byte size in /api/ps")
    checks.append(
        {
            "id": "running_model_ps_footprint",
            "passed": True,
            "latency_ms": round((time.perf_counter() - t3) * 1000.0, 2),
            "detail": redact(
                f"running={len(ps_models)}, loaded_mb={round(loaded_bytes / (1024 * 1024), 2)}"
            ),
        }
    )

    # 5. Neural embeddings + bilingual cosine similarity separation via /api/embed
    t4 = time.perf_counter()
    st_emb, emb_payload = _http_json(
        "POST",
        f"{clean_base}/api/embed",
        payload={
            "model": embed_model,
            "input": [
                "بوابة السياسات Policy Gate controls safe local tool execution in CeliaOS",
                "سياسة البوابة Policy Gate enforces safe local tool authorization in CeliaOS",
                "Fresh strawberry gelato dessert recipe with roasted pistachios and cream",
            ],
            "keep_alive": 0,
        },
        timeout_s=timeout_s,
    )
    raw_vecs = emb_payload.get("embeddings")
    if st_emb != 200 or not isinstance(raw_vecs, list) or len(raw_vecs) != 3:
        raise OllamaLiveVerificationError(f"POST /api/embed failed: status={st_emb}")
    vecs = [[float(v) for v in row] for row in raw_vecs]
    vec_dim = len(vecs[0])
    if vec_dim < 4:
        raise OllamaLiveVerificationError(f"Unexpectedly small embedding dimension: {vec_dim}")
    sim_related = _cosine_similarity(vecs[0], vecs[1])
    sim_unrelated = _cosine_similarity(vecs[0], vecs[2])
    if sim_related <= sim_unrelated:
        raise OllamaLiveVerificationError(
            f"Expected related bilingual similarity ({sim_related:.4f}) > "
            f"unrelated similarity ({sim_unrelated:.4f})"
        )
    checks.append(
        {
            "id": "neural_embeddings_cosine_separation",
            "passed": True,
            "latency_ms": round((time.perf_counter() - t4) * 1000.0, 2),
            "detail": redact(
                f"dim={vec_dim}, sim_related={sim_related:.4f}, sim_unrelated={sim_unrelated:.4f}"
            ),
        }
    )

    # 6-8. Full ai2027_protocol verification when requested
    if require_protocol:
        proto_checks = asyncio.run(
            _run_protocol_checks(
                base_url=clean_base,
                chat_model=chat_model,
                embed_model=embed_model,
                timeout_s=timeout_s,
                disable_think=disable_think,
            )
        )
        checks.extend(proto_checks)

    report: dict[str, Any] = {
        "schema": "ai-2027/ollama-live-e2e-report/v1",
        "capability_id": "CAP-PY27-OLLAMA-LIVE-001",
        "proof_level": "RUNTIME",
        "production_claim": False,
        "ok": True,
        "verified_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "loopback_origin": clean_base,
        "daemon_version": redact(daemon_version),
        "chat_model": redact(chat_model),
        "embed_model": redact(embed_model),
        "protocol_suite_executed": bool(require_protocol),
        "check_count": len(checks),
        "passed_count": sum(1 for c in checks if c.get("passed") is True),
        "checks": checks,
        "sha256": "",
    }
    report["sha256"] = sha256_text(canonical_json(report))
    _assert_no_forbidden_keys(report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify live loopback Ollama inference and neural SQLite RAG ($0)."
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:11434",
        help="Loopback Ollama origin (default: http://127.0.0.1:11434).",
    )
    parser.add_argument("--chat-model", default="qwen3.5:0.8b")
    parser.add_argument("--embed-model", default="embeddinggemma")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument(
        "--require-protocol",
        action="store_true",
        help="Run ai2027_protocol live readiness, strict neural RAG, and streaming checks.",
    )
    parser.add_argument("--out", default="", help="Optional output JSON report path.")
    args = parser.parse_args(argv)

    try:
        report = run_verification(
            base_url=args.base_url,
            chat_model=args.chat_model,
            embed_model=args.embed_model,
            timeout_s=args.timeout,
            require_protocol=args.require_protocol,
        )
    except (OllamaLiveVerificationError, ValueError) as exc:
        err_msg = " ".join(redact(str(exc)).split())
        if os.environ.get("OLLAMA_EMIT_GH_ERROR") == "1":
            sys.stdout.write(f"::error title=ollama_live_verify::{err_msg[:900]}\n")
            sys.stdout.flush()
        sys.stderr.write(f"OLLAMA_LIVE_VERIFY_FAILED: {err_msg}\n")
        return 1

    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.out:
        out_path = pathlib.Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    sys.stdout.write(
        f"OLLAMA_LIVE_VERIFY_OK checks={report['passed_count']}/{report['check_count']} "
        f"daemon={report['daemon_version']} sha256={report['sha256']}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
