"""Model-catalogue guarantees: no retired ID is advertised as a free default."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest

from ai2027_protocol.ai_providers import (
    DeterministicFallbackProvider,
    GeminiFreeProvider,
    HttpJsonResult,
    HttpxJsonTransport,
    OpenAICompatibleFreeProvider,
    ProviderError,
    build_default_providers,
    create_groq_free_provider,
    create_nvidia_nim_provider,
    create_openrouter_free_provider,
)
from ai2027_protocol.budget import (
    FREE_TIER_MODELS,
    BudgetGuard,
    BudgetPolicy,
    classify_billing_tier,
)
from ai2027_protocol.cli import main as cli_main
from ai2027_protocol.contracts import BillingTier, PromptRequest, ProviderKind
from ai2027_protocol.demo import verify_live_providers
from ai2027_protocol.model_catalog import (
    DEFAULT_MODELS,
    OPENROUTER_FREE_ROUTER,
    RETIRED_MODELS,
    find_retired_model,
    is_openrouter_free_model,
    normalize_model_id,
    served_model_matches,
)

_MODEL_ENV_VARS = (
    "GEMINI_MODEL",
    "NVIDIA_MODEL",
    "GROQ_MODEL",
    "OPENROUTER_MODEL",
    "AI2027_FREE_MODELS",
)


@pytest.fixture(autouse=True)
def _clear_model_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _MODEL_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


class _ExplodingTransport:
    """Transport that fails the test if a request is attempted."""

    async def post_json(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        json_body: Mapping[str, Any],
        timeout_s: float,
    ) -> HttpJsonResult:
        raise AssertionError(f"no outbound request expected, got {url}")


def test_openrouter_free_router_is_classified_free_tier() -> None:
    provider = create_openrouter_free_provider(api_key="sk-or-fixture")
    assert provider.model == OPENROUTER_FREE_ROUTER
    assert provider.billing_tier == BillingTier.FREE_TIER
    tier, reason = classify_billing_tier(
        kind=ProviderKind.OPENROUTER,
        model=OPENROUTER_FREE_ROUTER,
        is_remote=True,
    )
    assert tier == BillingTier.FREE_TIER
    assert "free routing" in reason
    explicit_tier, _ = classify_billing_tier(
        kind=ProviderKind.OPENROUTER,
        model=OPENROUTER_FREE_ROUTER,
        is_remote=True,
        explicit_tier=BillingTier.FREE_TIER,
    )
    assert explicit_tier == BillingTier.FREE_TIER
    assert is_openrouter_free_model("meta-llama/llama-3.3-70b-instruct:free") is True
    assert is_openrouter_free_model("openai/gpt-4o") is False


def test_openrouter_paid_model_is_blocked_before_any_request() -> None:
    provider = OpenAICompatibleFreeProvider(
        kind=ProviderKind.OPENROUTER,
        endpoint_url="https://openrouter.ai/api/v1/chat/completions",
        api_key="sk-or-fixture",
        model="openai/gpt-4o",
        transport=_ExplodingTransport(),
    )
    assert provider.billing_tier == BillingTier.UNKNOWN_COST
    decision = BudgetGuard(BudgetPolicy(max_spend_usd=0.0)).evaluate_provider(provider)
    assert decision.allowed is False


@pytest.mark.parametrize(
    ("kind", "model", "retired_on", "replacement"),
    [
        (ProviderKind.GROQ, "llama-3.1-8b-instant", "2026-08-16", "openai/gpt-oss-20b"),
        (ProviderKind.GROQ, "llama-3.3-70b-versatile", "2026-08-16", "openai/gpt-oss-120b"),
        (
            ProviderKind.NVIDIA,
            "meta/llama-3.1-8b-instruct",
            "2026-08-26",
            "z-ai/glm-5.3-flash",
        ),
        (
            ProviderKind.NVIDIA,
            "meta/llama-3.3-70b-instruct",
            "2026-08-26",
            "z-ai/glm-5.3-flash",
        ),
    ],
)
def test_retired_ids_are_never_classified_free(
    kind: ProviderKind, model: str, retired_on: str, replacement: str
) -> None:
    tier, reason = classify_billing_tier(kind=kind, model=model, is_remote=True)
    assert tier == BillingTier.UNKNOWN_COST
    assert "retired" in reason
    assert retired_on in reason
    assert replacement in reason

    # An explicit FREE_TIER claim must not override a provider retirement either.
    explicit_tier, _ = classify_billing_tier(
        kind=kind,
        model=model,
        is_remote=True,
        explicit_tier=BillingTier.FREE_TIER,
    )
    assert explicit_tier == BillingTier.UNKNOWN_COST


def test_free_tier_allowlist_contains_no_retired_ids() -> None:
    for entry in RETIRED_MODELS:
        assert entry.model not in FREE_TIER_MODELS.get(entry.kind, frozenset())
    # Groq's set was empty while llama was retired from the free plan; the
    # published gpt-oss ids restored it. The invariant is "no retired id is
    # ever declared free", not "some provider's set is empty".
    assert "openai/gpt-oss-120b" in FREE_TIER_MODELS[ProviderKind.GROQ]
    # gemini-2.5-flash is rerouted since 2026-12-01, so it is retired now; its
    # -lite sibling is not deprecated and must stay live.
    assert find_retired_model(ProviderKind.GEMINI, "gemini-2.5-flash") is not None
    assert find_retired_model(ProviderKind.GEMINI, "gemini-2.5-flash-lite") is None


def test_defaults_follow_the_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    providers = {p.kind: p for p in build_default_providers()}
    assert providers[ProviderKind.NVIDIA].model == "z-ai/glm-5.3-flash"
    assert providers[ProviderKind.GROQ].model == DEFAULT_MODELS[ProviderKind.GROQ]
    assert providers[ProviderKind.OPENROUTER].model == OPENROUTER_FREE_ROUTER
    for provider in providers.values():
        assert find_retired_model(provider.kind, provider.model) is None

    monkeypatch.setenv("NVIDIA_MODEL", "z-ai/glm-5.3-flash")
    assert create_nvidia_nim_provider().model == "z-ai/glm-5.3-flash"


def test_groq_free_models_are_the_published_ones() -> None:
    """Groq's free plan covers gpt-oss; llama left it.

    The earlier test asserted that *no* Groq model was free, which was true
    when Llama was retired from the free plan. Groq publishes 30 requests/min,
    1,000/day and 200,000 tokens/day on gpt-oss-120b and -20b, so the default
    is now allowlisted — 1,000 requests a day is 20x OpenRouter's free 50.
    """
    allowed = create_groq_free_provider(api_key="gsk-fixture")
    assert allowed.model == "openai/gpt-oss-20b"
    decision = BudgetGuard(BudgetPolicy(max_spend_usd=0.0)).evaluate_provider(allowed)
    assert decision.allowed is True
    assert decision.cost_status.value == "declared_free_tier_unbilled"


def test_a_groq_model_outside_the_published_set_is_still_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The allowlist must stay a list: an unknown Groq id is not assumed free."""
    # Not retired, simply not on the published free list.
    blocked = create_groq_free_provider(api_key="gsk-fixture", model="groq/compound")
    decision = BudgetGuard(BudgetPolicy(max_spend_usd=0.0)).evaluate_provider(blocked)
    assert decision.allowed is False
    assert "AI2027_FREE_MODELS" in decision.reason


async def test_retired_provider_fails_before_network() -> None:
    provider = OpenAICompatibleFreeProvider(
        kind=ProviderKind.NVIDIA,
        endpoint_url="https://integrate.api.nvidia.com/v1/chat/completions",
        api_key="nvapi-fixture",
        model="meta/llama-3.1-8b-instruct",
        transport=_ExplodingTransport(),
    )
    assert provider.retirement_reason is not None
    assert "meta/llama-3.1-8b-instruct" in provider.retirement_reason
    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(PromptRequest(prompt="ping"), timeout_s=1.0)
    assert excinfo.value.code == "model_retired"


async def test_http_410_is_reported_as_model_retired() -> None:
    def _gone(request: httpx.Request) -> httpx.Response:
        return httpx.Response(410, json={"error": "gone"})

    transport = HttpxJsonTransport(client=httpx.AsyncClient(transport=httpx.MockTransport(_gone)))
    with pytest.raises(ProviderError) as excinfo:
        await transport.post_json(
            "https://example.test/v1/chat/completions",
            headers={},
            json_body={"model": "m"},
            timeout_s=2.0,
        )
    assert excinfo.value.code == "model_retired"
    assert excinfo.value.retryable is False


async def test_live_probe_reports_model_retired_without_calling() -> None:
    retired = OpenAICompatibleFreeProvider(
        kind=ProviderKind.GROQ,
        endpoint_url="https://api.groq.com/openai/v1/chat/completions",
        api_key="gsk-fixture",
        model="llama-3.3-70b-versatile",
        transport=_ExplodingTransport(),
    )
    report = await verify_live_providers(
        providers=[retired, DeterministicFallbackProvider()],
        target="groq",
    )
    probe = report["probes"][0]
    assert probe["status"] == "model_retired"
    assert "openai/gpt-oss-120b" in probe["error"]
    assert probe["latency_ms"] == 0.0


def test_cli_models_command_lists_defaults_and_retirements(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli_main(["models", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    defaults = {row["provider"]: row["model"] for row in payload["defaults"]}
    assert defaults["openrouter"] == OPENROUTER_FREE_ROUTER
    assert defaults["nvidia"] == "z-ai/glm-5.3-flash"
    retired_models = {row["model"] for row in payload["retired"]}
    assert "llama-3.3-70b-versatile" in retired_models
    assert "meta/llama-3.1-8b-instruct" in retired_models

    assert cli_main(["models"]) == 0
    text = capsys.readouterr().out
    assert "openrouter/free" in text
    assert "retired 2026-08-16" in text


def test_no_retirement_points_at_another_retired_model() -> None:
    """The registry must not send a caller from one dead model to another.

    meta/llama-3.1-8b-instruct recorded meta/llama-3.3-70b-instruct as its
    replacement, and 3.3 was retired on the same day. Every default that
    followed the registry therefore landed on a dead endpoint, which is how
    three files came to ship a model NVIDIA answers with HTTP 410.
    """
    retired = {(entry.kind, normalize_model_id(entry.model)) for entry in RETIRED_MODELS}
    for entry in RETIRED_MODELS:
        key = (entry.kind, normalize_model_id(entry.replacement))
        assert key not in retired, (
            f"{entry.model} is replaced by {entry.replacement}, which is itself retired"
        )


@pytest.mark.parametrize(
    ("model", "retired_on"),
    [
        ("gemini-2.5-flash", "2026-12-01"),
        ("gemini-2.0-flash", "2026-06-01"),
        ("gemini-2.0-flash-lite", "2026-06-01"),
    ],
)
def test_rerouted_and_shut_down_gemini_ids_are_blocked(model: str, retired_on: str) -> None:
    """A Gemini ID that Google reroutes or has shut down never counts as free.

    gemini-2.5-flash still answers 200 after 2026-12-01, but from
    gemini-3.5-flash-lite at that model's price. A run recorded under the old
    name would credit a model that never ran, so the guard blocks it before
    any request and names the replacement.
    """
    tier, reason = classify_billing_tier(kind=ProviderKind.GEMINI, model=model, is_remote=True)
    assert tier == BillingTier.UNKNOWN_COST
    assert retired_on in reason
    assert "gemini-3.5-flash-lite" in reason

    provider = GeminiFreeProvider(
        api_key="fixture-key", model=model, transport=_ExplodingTransport()
    )
    assert provider.billing_tier == BillingTier.UNKNOWN_COST
    decision = BudgetGuard(BudgetPolicy(max_spend_usd=0.0)).evaluate_provider(provider)
    assert decision.allowed is False


def test_gemini_default_is_the_live_free_tier_model() -> None:
    provider = GeminiFreeProvider(api_key="fixture-key", transport=_ExplodingTransport())
    assert provider.model == DEFAULT_MODELS[ProviderKind.GEMINI] == "gemini-3.5-flash-lite"
    assert provider.billing_tier == BillingTier.FREE_TIER
    assert find_retired_model(ProviderKind.GEMINI, provider.model) is None
    # The 1.5 IDs left the allowlist: no free claim for a model nobody serves.
    for gone in ("gemini-1.5-flash", "gemini-1.5-flash-8b"):
        tier, _ = classify_billing_tier(kind=ProviderKind.GEMINI, model=gone, is_remote=True)
        assert tier == BillingTier.UNKNOWN_COST


@pytest.mark.parametrize(
    ("requested", "served", "expected"),
    [
        # The case this exists for: the 2026-12-01 silent reroute.
        ("gemini-2.5-flash", "gemini-3.5-flash-lite", False),
        ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite", True),
        ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite-001", True),
        ("gemini-3.5-flash-lite", "models/gemini-3.5-flash-lite", True),
        ("gemini-2.5-flash", "gemini-2.5-flash-preview-05-20", True),
        ("Gemini-3.5-Flash-Lite", "gemini-3.5-flash-lite", True),
        # A sibling is a different model, not a version of it.
        ("gemini-3.5-flash", "gemini-3.5-flash-lite", False),
        ("gemini-1.5-flash", "gemini-1.5-flash-8b", False),
        ("openai/gpt-oss-20b", "openai/gpt-oss-120b", False),
        ("openai/gpt-oss-20b", "openai/gpt-oss-20b", True),
        # Some OpenAI-compatible servers drop the org prefix.
        ("z-ai/glm-5.3-flash", "glm-5.3-flash", True),
        # Not judgeable: a router alias picks the model, or nothing was reported.
        (OPENROUTER_FREE_ROUTER, "meta-llama/llama-3.3-70b-instruct:free", None),
        ("gemini-flash-latest", "gemini-3.6-flash", None),
        ("gemini-3.5-flash-lite", None, None),
        ("gemini-3.5-flash-lite", "  ", None),
    ],
)
def test_served_model_matches(requested: str, served: str | None, expected: bool | None) -> None:
    assert served_model_matches(requested, served) is expected


_REPO_ROOT = Path(__file__).resolve().parents[2]

#: Files that pick a model for a real call. A retired ID here is a live
#: default, not history. model_catalog.py holds the retirement records
#: themselves and is the one place they are expected; test files use dead IDs
#: on purpose to prove they are blocked.
#:
#: The Cloudflare workers' default surfaces are scanned here too. Their
#: hand-mirrored retirement maps (worker_guard.py, edge-gateway index.mjs)
#: legitimately name retired IDs as keys, so those two files are checked by
#: test_worker_model_maps_mirror_the_catalog instead of by this regex.
_CONFIG_SURFACES = (
    ".env.example",
    "python-2027/.env.example",
    ".github/workflows/*.yml",
    "scripts/*.py",
    "python-2027/src/ai2027_protocol/*.py",
    "supabase/functions/*/index.ts",
    "python-2027/workers/python-worker/wrangler.toml",
    "python-2027/workers/python-worker/src/worker_providers.py",
)


def test_no_shipped_default_names_a_retired_model() -> None:
    """Fail when a retired ID is still a default in config or code.

    Matches the ID as a quoted string or an ``=`` value only, so comments
    that tell the history do not trip it, and ``gemini-2.5-flash`` does not
    match ``gemini-2.5-flash-lite``.
    """
    offenders: list[str] = []
    for entry in RETIRED_MODELS:
        model = re.escape(entry.model)
        pattern = re.compile(rf"""(?:["'`]{model}["'`]|={model}(?![\w.:/-]))""")
        for glob in _CONFIG_SURFACES:
            for path in sorted(_REPO_ROOT.glob(glob)):
                if path.name == "model_catalog.py" or path.name.startswith("test_"):
                    continue
                text = path.read_text(encoding="utf-8")
                for lineno, line in enumerate(text.splitlines(), 1):
                    if pattern.search(line):
                        rel = path.relative_to(_REPO_ROOT)
                        offenders.append(f"{rel}:{lineno}: {entry.model}")
    assert not offenders, "retired model IDs still shipped as defaults:\n" + "\n".join(offenders)


_WORKER_SRC = _REPO_ROOT / "python-2027" / "workers" / "python-worker" / "src"
_EDGE_GATEWAY = _REPO_ROOT / "python-2027" / "workers" / "edge-gateway" / "src" / "index.mjs"


def _js_string_set(source: str, name: str) -> set[str]:
    """Contents of ``const NAME = new Set([...])``, resolving one const alias."""
    match = re.search(rf"const {name} = new Set\(\[(.*?)\]\)", source, re.S)
    assert match, f"{name} not found in index.mjs"
    items: set[str] = set(re.findall(r'"([^"]+)"', match.group(1)))
    for alias in re.findall(r"\b([A-Z][A-Z0-9_]+)\b", match.group(1)):
        const = re.search(rf'const {alias} = "([^"]+)";', source)
        assert const, f"{alias} referenced by {name} is not a string const"
        items.add(const.group(1))
    return items


def _js_retired_map(source: str) -> dict[str, dict[str, str]]:
    block = re.search(r"const RETIRED_MODELS = \{(.*?)\n\};", source, re.S)
    assert block, "RETIRED_MODELS not found in index.mjs"
    out: dict[str, dict[str, str]] = {}
    for provider, body in re.findall(r"(\w+): \{(.*?)\}", block.group(1), re.S):
        out[provider] = dict(re.findall(r'"([^"]+)": "([^"]+)"', body))
    return out


def test_worker_model_maps_mirror_the_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both Cloudflare workers copy the catalogue by hand; pin them to it.

    A Worker cannot import ai2027_protocol, so its free set and retirement map
    are duplicated. This is how meta/llama-3.3-70b-instruct stayed the worker
    default for months after NVIDIA retired it: nothing compared the copies.
    """
    monkeypatch.syspath_prepend(str(_WORKER_SRC))
    import worker_guard

    retired_ids = {entry.model for entry in RETIRED_MODELS}
    catalog_retired: dict[str, dict[str, str]] = {}
    for entry in RETIRED_MODELS:
        catalog_retired.setdefault(entry.kind.value, {})[entry.model] = entry.replacement

    js = _EDGE_GATEWAY.read_text(encoding="utf-8")
    js_free = {
        "gemini": _js_string_set(js, "GEMINI_FREE_MODELS"),
        "nvidia": _js_string_set(js, "NVIDIA_FREE_MODELS"),
    }
    js_retired = _js_retired_map(js)

    for provider in ("gemini", "nvidia"):
        expected = set(FREE_TIER_MODELS[ProviderKind(provider)])
        assert set(worker_guard.FREE_MODELS[provider]) == expected, provider
        assert js_free[provider] == expected, provider
        assert not expected & retired_ids, provider
    for provider, mapping in catalog_retired.items():
        assert worker_guard.RETIRED_MODELS[provider] == mapping, provider
        assert js_retired[provider] == mapping, provider

    default = re.search(r'const DEFAULT_NVIDIA_MODEL = "([^"]+)";', js)
    assert default and default.group(1) == DEFAULT_MODELS[ProviderKind.NVIDIA]
