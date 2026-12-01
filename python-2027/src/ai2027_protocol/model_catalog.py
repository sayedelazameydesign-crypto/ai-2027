"""Single source of truth for default, free-tier, and retired remote model IDs.

A provider-side retirement used to surface only as a raw ``HTTP 404/410`` inside a
live check, with the old ID still advertised in docs and defaults. Every remote
model ID that we ship as a default therefore lives here, and every ID a provider
has stopped serving is recorded with its retirement date and replacement so the
guard blocks it *before* a request is spent and tells the operator what to use.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .contracts import ProviderKind

#: Default model per remote provider, used when the matching ``*_MODEL`` env var
#: is empty. None of these is assumed free by itself: `BudgetGuard` still decides.
DEFAULT_MODELS: dict[ProviderKind, str] = {
    # gemini-2.5-flash was shut down on 2026-12-01: Google now routes it to
    # gemini-3.5-flash-lite, so naming it means answers come from another model.
    ProviderKind.GEMINI: "gemini-3.5-flash-lite",
    # The previous default was retired by NVIDIA on 2026-08-26 (HTTP 410).
    # This id is on NVIDIA's published free-endpoint list.
    ProviderKind.NVIDIA: "z-ai/glm-5.3-flash",
    ProviderKind.GROQ: "openai/gpt-oss-20b",
    ProviderKind.OPENROUTER: "openrouter/free",
}

#: OpenRouter's dynamic free router alias. It is accepted next to the historical
#: ``:free`` suffix because a pinned free model can be withdrawn at any time.
OPENROUTER_FREE_ROUTER = "openrouter/free"

#: Environment variable that carries each remote provider's model ID.
MODEL_ENV_VARS: dict[ProviderKind, str] = {
    ProviderKind.GEMINI: "GEMINI_MODEL",
    ProviderKind.NVIDIA: "NVIDIA_MODEL",
    ProviderKind.GROQ: "GROQ_MODEL",
    ProviderKind.OPENROUTER: "OPENROUTER_MODEL",
    # OmniRouters has NO default model: the catalogue is per-account and the
    # provider is not free-guaranteed, so a pinned guess would be both wrong
    # and unverifiable. `OMNIROUTERS_MODEL` must be set explicitly.
    ProviderKind.OMNIROUTERS: "OMNIROUTERS_MODEL",
    # Qwen (Alibaba Cloud Model Studio) also has NO default model: ids rotate
    # (qwen4-max is current as of 2026-11; qwen3.8-max still exists), and the
    # service is free-quota-then-paid, not free-guaranteed.
    # `QWEN_MODEL` must be set explicitly.
    ProviderKind.QWEN: "QWEN_MODEL",
}


@dataclass(frozen=True, slots=True)
class RetiredModel:
    """A model ID a provider no longer serves, with its dated replacement."""

    kind: ProviderKind
    model: str
    retired_on: str
    replacement: str
    evidence: str


#: Retirements we have evidence for. Ordering is provider, newest retirement first.
RETIRED_MODELS: tuple[RetiredModel, ...] = (
    # Gemini dates are from Google's deprecations page (ai.google.dev/gemini-api/
    # docs/deprecations, read 2026-12-01). A rerouted ID counts as retired here:
    # it still returns 200, but the answer comes from another model at that
    # model's price. So a recorded run would credit a model that never ran.
    RetiredModel(
        kind=ProviderKind.GEMINI,
        model="gemini-2.5-flash",
        retired_on="2026-12-01",
        replacement="gemini-3.5-flash-lite",
        evidence="Google shut it down; requests now route to gemini-3.5-flash-lite "
        "and are billed at its rates",
    ),
    RetiredModel(
        # Google recommends gemini-3.6-flash. The replacement here is the
        # free-tier default because this catalogue is free-first.
        kind=ProviderKind.GEMINI,
        model="gemini-2.0-flash",
        retired_on="2026-06-01",
        replacement="gemini-3.5-flash-lite",
        evidence="Google shut down the endpoint (listed under Deprecated models)",
    ),
    RetiredModel(
        # Google's recommended gemini-3.1-flash-lite is itself scheduled to shut
        # down on 2027-05-07, with gemini-3.5-flash-lite as its replacement.
        # Pointing at it would repeat the NVIDIA trap described below.
        kind=ProviderKind.GEMINI,
        model="gemini-2.0-flash-lite",
        retired_on="2026-06-01",
        replacement="gemini-3.5-flash-lite",
        evidence="Google shut down the endpoint (listed under Deprecated models)",
    ),
    RetiredModel(
        # Observed directly by this repo's smoke step (run 44728029339):
        #   [nvidia] http 410 - The model 'meta/llama-3.3-70b-instruct' has
        #   reached its end of life on 2026-08-26T09:00:00Z
        # Note the trap this created: 3.1's recorded replacement was itself
        # already retired, so the registry pointed at a dead model and three
        # files kept defaulting to it.
        kind=ProviderKind.NVIDIA,
        model="meta/llama-3.3-70b-instruct",
        retired_on="2026-08-26",
        replacement="z-ai/glm-5.3-flash",
        evidence="NVIDIA NIM answers HTTP 410 Gone: 'reached its end of life on "
        "2026-08-26T09:00:00Z and is no longer available'",
    ),
    RetiredModel(
        kind=ProviderKind.NVIDIA,
        model="meta/llama-3.1-8b-instruct",
        retired_on="2026-08-26",
        replacement="z-ai/glm-5.3-flash",
        evidence="NVIDIA NIM answers HTTP 410 Gone for this endpoint",
    ),
    RetiredModel(
        kind=ProviderKind.GROQ,
        model="llama-3.1-8b-instant",
        retired_on="2026-08-16",
        replacement="openai/gpt-oss-20b",
        evidence="Groq retired it for free and developer tiers; free keys answer HTTP 404",
    ),
    RetiredModel(
        kind=ProviderKind.GROQ,
        model="llama-3.3-70b-versatile",
        retired_on="2026-08-16",
        replacement="openai/gpt-oss-120b",
        evidence="Groq retired it for free and developer tiers; free keys answer HTTP 404",
    ),
    RetiredModel(
        kind=ProviderKind.GROQ,
        model="meta-llama/llama-4-scout-17b-16e-instruct",
        retired_on="2026-07-17",
        replacement="openai/gpt-oss-120b",
        evidence="Groq retired this preview model",
    ),
    RetiredModel(
        kind=ProviderKind.GROQ,
        model="qwen/qwen3-32b",
        retired_on="2026-07-17",
        replacement="openai/gpt-oss-120b",
        evidence="Groq retired this preview model",
    ),
)


def normalize_model_id(raw_model: str) -> str:
    """Return a comparison form of a model ID (trimmed, lower-case, no parameters)."""
    return raw_model.strip().lower().split(" ", 1)[0]


def find_retired_model(kind: ProviderKind, model: str) -> RetiredModel | None:
    """Return the retirement record for ``(kind, model)`` when the ID is dead."""
    norm = normalize_model_id(model)
    for entry in RETIRED_MODELS:
        if entry.kind == kind and entry.model == norm:
            return entry
    return None


def retirement_reason(entry: RetiredModel) -> str:
    """Return an operator-facing explanation naming the dated replacement."""
    return (
        f"{entry.kind.value} model {entry.model!r} was retired on {entry.retired_on} "
        f"({entry.evidence}); use {entry.replacement!r} instead."
    )


#: Model IDs that name a router, not a model. The server picks the answering
#: model, so a different served model ID is expected, not drift.
DYNAMIC_MODEL_ALIASES: frozenset[str] = frozenset({OPENROUTER_FREE_ROUTER})


def _bare_model_id(raw_model: str) -> str:
    norm = normalize_model_id(raw_model)
    return norm.removeprefix("models/")


def served_model_matches(requested: str, served: str | None) -> bool | None:
    """Return whether the server says it answered with the model we asked for.

    Providers can silently reroute a deprecated ID to a newer model. The call
    still returns 200, so the only trace is the model ID the server reports
    (Gemini ``modelVersion``, OpenAI-style ``model``). Returns:

    * ``None`` when it cannot be judged: no served ID was reported, or the
      request named a dynamic router alias;
    * ``True`` when the served ID is the requested one or a version of it
      (``gemini-3.5-flash-lite-001``, or the same name without the org prefix);
    * ``False`` when the server answered with a different model.
    """
    if not served or not served.strip():
        return None
    want = _bare_model_id(requested)
    if not want or want in DYNAMIC_MODEL_ALIASES or want.endswith("-latest"):
        return None
    got = _bare_model_id(served)
    names = {want, want.rsplit("/", 1)[-1]}
    return any(
        _is_version_of(candidate, name)
        for candidate in {got, got.rsplit("/", 1)[-1]}
        for name in names
    )


#: What may follow a model name in a served ID and still be the same model: a
#: dated or numbered snapshot (``-001``, ``-05-20``), a preview tag, or a
#: ``@`` version pin. Anything with letters (``-lite``, ``-8b``) is a
#: *different* model, so ``gemini-3.5-flash`` must not match
#: ``gemini-3.5-flash-lite``.
_VERSION_SUFFIX = re.compile(r"(?:-\d[\d-]*|-preview(?:-[\d-]+)?|@[0-9a-z._-]+)")


def _is_version_of(served: str, name: str) -> bool:
    if served == name:
        return True
    return served.startswith(name) and _VERSION_SUFFIX.fullmatch(served[len(name) :]) is not None


def is_openrouter_free_model(model: str) -> bool:
    """Return True for OpenRouter ``:free`` IDs and the dynamic free router alias."""
    norm = normalize_model_id(model)
    return norm.endswith(":free") or norm == OPENROUTER_FREE_ROUTER
