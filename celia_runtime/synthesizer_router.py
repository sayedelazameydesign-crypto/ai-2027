"""Zero-Cost LLM Provider Failover Router (`ZeroCostSynthesizerRouter`).

Enforces ``MAX_SPEND_USD = 0`` across free/open synthesis providers
(``groq`` -> ``gemini`` -> ``openrouter :free`` -> loopback ``ollama`` or
injected local callables) with per-provider ``kernel2027.CircuitBreaker``,
``validate_endpoint``, and secret redaction.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import (
    CircuitBreaker,
    CircuitOpenError,
    UnsafeValueError,
    redact,
    require_safe_id,
    validate_endpoint,
)

from .ast_guard import strip_markdown_code_fences

MAX_SPEND_USD = 0.0
MAX_LLM_RESPONSE_BYTES = 256 * 1024


@dataclass(frozen=True)
class SynthesisPrompt:
    """Structured prompt context passed to a zero-cost code synthesizer."""

    capability_name: str
    task_description: str
    doc_summary: str
    stdlib_modules: tuple[str, ...]
    attempt_index: int
    previous_code: str = ""
    previous_error: str = ""
    expect_result_json: bool = True

    def render(self) -> str:
        io_contract = (
            "If 'input.json' exists in the current working directory, read JSON input from it. "
            "Write structured JSON output to 'result.json' in the current working directory and print a short summary."
            if self.expect_result_json
            else "If 'input.json' exists in the current working directory, read JSON input from it and print output to stdout."
        )
        base = (
            "Write a standalone Python 3.11 script using ONLY safe Python standard library modules.\n"
            f"Allowed recommended modules: {', '.join(self.stdlib_modules)}\n"
            "Do NOT import third-party packages, subprocess, socket, urllib.request, or os.system.\n"
            f"I/O contract: {io_contract}\n"
            f"Task: {self.task_description}\n"
            f"Reference guidance:\n{self.doc_summary}\n"
        )
        if self.attempt_index > 0 and self.previous_error:
            base += (
                f"\nPrevious attempt #{self.attempt_index} failed with:\n{self.previous_error}\n"
                f"Previous code:\n{self.previous_code}\n"
                "Return ONLY the corrected Python code without markdown explanations.\n"
            )
        else:
            base += "\nReturn ONLY valid Python code without markdown explanations.\n"
        return base


SynthesizerCallable = Callable[[SynthesisPrompt], str]


@dataclass(frozen=True)
class ZeroCostProviderSpec:
    """Configuration for one $0 LLM synthesis provider in the failover chain."""

    provider_id: str
    kind: str  # "openai_compat" | "gemini" | "ollama" | "callable"
    endpoint: str
    model: str
    env_key: str = ""
    allow_loopback_http: bool = False
    handler: SynthesizerCallable | None = None

    def __post_init__(self) -> None:
        require_safe_id(self.provider_id, where="ZeroCostProviderSpec.provider_id")
        if self.kind != "callable":
            clean = validate_endpoint(self.endpoint, allow_loopback_http=self.allow_loopback_http)
            if self.kind == "ollama":
                host = (urlparse(clean).hostname or "").lower()
                if host not in {"127.0.0.1", "localhost", "::1"}:
                    raise UnsafeValueError("ollama_local provider must target loopback only")
        if "openrouter" in self.provider_id.lower() and not self.model.endswith(":free"):
            raise ValueError(
                f"MAX_SPEND_USD=0 violation: OpenRouter model {self.model!r} must end with ':free'"
            )


def build_default_zero_cost_specs() -> tuple[ZeroCostProviderSpec, ...]:
    """Default $0 failover order: Groq -> Gemini Free -> OpenRouter (:free) -> Local Ollama."""
    return (
        ZeroCostProviderSpec(
            provider_id="groq-free",
            kind="openai_compat",
            endpoint="https://api.groq.com/openai/v1/chat/completions",
            model="llama-3.3-70b-versatile",
            env_key="GROQ_API_KEY",
        ),
        ZeroCostProviderSpec(
            provider_id="gemini-free",
            kind="gemini",
            endpoint="https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
            model="gemini-2.5-flash",
            env_key="GEMINI_API_KEY",
        ),
        ZeroCostProviderSpec(
            provider_id="openrouter-free",
            kind="openai_compat",
            endpoint="https://openrouter.ai/api/v1/chat/completions",
            model="qwen/qwen3-coder:free",
            env_key="OPENROUTER_API_KEY",
        ),
        ZeroCostProviderSpec(
            provider_id="ollama-local",
            kind="ollama",
            endpoint="http://127.0.0.1:11434/api/generate",
            model="qwen2.5-coder:1.5b",
            allow_loopback_http=True,
        ),
    )


class ProviderExhaustedError(RuntimeError):
    """Raised when every $0 synthesis provider in the failover chain is unavailable."""


@dataclass(frozen=True)
class SynthesisResult:
    """Output from the first healthy $0 provider in the failover chain."""

    provider_id: str
    code: str
    failover_errors: tuple[str, ...]


class ZeroCostSynthesizerRouter:
    """Failover router across $0 LLM providers guarded by ``kernel2027.CircuitBreaker``."""

    def __init__(
        self,
        providers: tuple[ZeroCostProviderSpec, ...] | None = None,
        *,
        timeout_s: float = 20.0,
        failure_threshold: int = 2,
        cooldown_s: float = 30.0,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._providers = providers if providers is not None else build_default_zero_cost_specs()
        if not self._providers:
            raise ValueError("ZeroCostSynthesizerRouter requires at least one provider")
        self._timeout_s = timeout_s
        self._env = environ
        self._breakers: dict[str, CircuitBreaker] = {
            spec.provider_id: CircuitBreaker(
                failure_threshold=failure_threshold,
                cooldown_s=cooldown_s,
            )
            for spec in self._providers
        }

    def breaker_states(self) -> dict[str, str]:
        return {pid: breaker.state for pid, breaker in self._breakers.items()}

    def synthesize(self, prompt: SynthesisPrompt) -> SynthesisResult:
        env_map = self._env if self._env is not None else os.environ
        errors: list[str] = []

        for spec in self._providers:
            breaker = self._breakers[spec.provider_id]
            if not breaker.is_available():
                errors.append(f"{spec.provider_id}: circuit_open")
                continue

            api_key = ""
            if spec.env_key:
                api_key = env_map.get(spec.env_key, "").strip()
                if not api_key:
                    errors.append(f"{spec.provider_id}: missing_env_key({spec.env_key})")
                    continue

            try:
                raw_text = breaker.call(lambda s=spec, k=api_key: self._invoke_provider(s, k, prompt))
                cleaned = strip_markdown_code_fences(raw_text)
                if not cleaned.strip():
                    raise RuntimeError("empty synthesis response")
                return SynthesisResult(
                    provider_id=spec.provider_id,
                    code=cleaned,
                    failover_errors=tuple(errors),
                )
            except (CircuitOpenError, HTTPError, URLError, TimeoutError, RuntimeError, ValueError) as exc:
                errors.append(f"{spec.provider_id}: {redact(str(exc))}")

        raise ProviderExhaustedError(
            "All zero-cost synthesis providers failed or lacked keys: " + "; ".join(errors)
        )

    def _invoke_provider(
        self,
        spec: ZeroCostProviderSpec,
        api_key: str,
        prompt: SynthesisPrompt,
    ) -> str:
        if spec.kind == "callable":
            if spec.handler is None:
                raise RuntimeError(f"Provider {spec.provider_id} has no callable handler")
            return spec.handler(prompt)

        rendered = prompt.render()
        clean_url = validate_endpoint(spec.endpoint, allow_loopback_http=spec.allow_loopback_http)

        if spec.kind == "openai_compat":
            body = json.dumps(
                {
                    "model": spec.model,
                    "temperature": 0.1,
                    "messages": [
                        {
                            "role": "system",
                            "content": "You generate safe, deterministic Python 3.11 stdlib-only scripts.",
                        },
                        {"role": "user", "content": rendered},
                    ],
                }
            ).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "User-Agent": "CELIA-2027-ZeroCostRouter/2.0",
            }
            data = self._post_json(clean_url, body, headers)
            return str(data["choices"][0]["message"]["content"])

        if spec.kind == "gemini":
            body = json.dumps(
                {
                    "contents": [{"parts": [{"text": rendered}]}],
                    "generationConfig": {"temperature": 0.1},
                }
            ).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
                "User-Agent": "CELIA-2027-ZeroCostRouter/2.0",
            }
            data = self._post_json(clean_url, body, headers)
            return str(data["candidates"][0]["content"]["parts"][0]["text"])

        if spec.kind == "ollama":
            body = json.dumps(
                {"model": spec.model, "prompt": rendered, "stream": False}
            ).encode("utf-8")
            headers = {"Content-Type": "application/json"}
            data = self._post_json(clean_url, body, headers)
            return str(data["response"])

        raise ValueError(f"Unsupported provider kind: {spec.kind!r}")

    def _post_json(self, url: str, body: bytes, headers: Mapping[str, str]) -> Mapping[str, Any]:
        req = Request(url, data=body, headers=dict(headers), method="POST")
        with urlopen(req, timeout=self._timeout_s) as resp:  # noqa: S310 - validated endpoint
            raw = resp.read(MAX_LLM_RESPONSE_BYTES + 1)
            if len(raw) > MAX_LLM_RESPONSE_BYTES:
                raise RuntimeError("Provider response exceeded MAX_LLM_RESPONSE_BYTES")
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(parsed, Mapping):
                raise RuntimeError("Provider returned non-object JSON")
            return parsed
