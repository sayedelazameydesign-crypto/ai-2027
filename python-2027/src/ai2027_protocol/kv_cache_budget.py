"""KV-Cache budget calculator for local Ollama profiles.

Why this module exists
----------------------
``ollama_readiness.inspect_host_readiness`` measures real RAM
(``/proc/meminfo`` / ``GlobalMemoryStatusEx``) but historically paired it with
a *fixed* ``num_ctx`` (2048 for 4 GB, 4096 for 8 GB) that ignored two things
that actually decide whether a model OOMs:

1. **GQA** — grouped-query attention means the KV cache scales with
   ``num_kv_heads``, not ``num_heads``. A model with 32 query heads but 2 KV
   heads needs ~16× less KV memory than the naive estimate.
2. **Quantization** — an INT4 KV cache is 4× smaller than FP16 for the same
   sequence length; a 1.58-bit cache is ~10× smaller.

This module turns the measured ``available_ram_gb`` into a *mathematically
safe* ``max_safe_num_ctx`` before the user ever hits an OOM, using the
standard transformer KV-cache formula::

    bytes_per_token = 2 * num_layers * num_kv_heads * head_dim
                      * (bits_per_element / 8) * batch_size
    max_seq_len     = floor(budget_bytes / bytes_per_token)

The factor ``2`` is K + V. ``head_dim`` is ``hidden_size / num_heads`` for
most decoder models. All arithmetic is pure stdlib — no provider, no I/O —
so it can be unit-tested exhaustively and reused by any profile.

Honest limits
-------------
* Model architecture presets (``MODEL_PRESETS``) are *estimates* from public
  model cards, not measurements. Verify with ``ollama show <model>`` (which
  reports ``num_layers`` / ``num_heads`` / ``num_kv_heads`` / ``head_dim``)
  before trusting a preset for a model not listed here. Unknown models fall
  back to a conservative default and the caller should treat the result as
  an upper bound, not a guarantee.
* The budget subtracts model weights and an OS reserve, then applies a
  safety factor. It cannot know about other processes, GPU offload, or
  Ollama's own overhead — which is exactly why the safety factor exists.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

#: Quantization name → bits per element. Ollama quantization labels are
#: accepted as aliases (``Q4_K_M`` → INT4, ``Q8_0`` → INT8, ``F16`` → FP16).
QUANTIZATION_BITS: dict[str, float] = {
    "FP16": 16.0,
    "F16": 16.0,
    "FP32": 32.0,
    "F32": 32.0,
    "INT8": 8.0,
    "Q8_0": 8.0,
    "INT4": 4.0,
    "Q4_K_M": 4.0,
    "Q4_K_S": 4.0,
    "Q4_0": 4.0,
    "1.58-BIT": 1.58,
    "1.58": 1.58,
    "BITNET": 1.58,
}

#: Default OS/system reserve (MiB) subtracted before sizing the KV cache.
DEFAULT_OS_RESERVE_MB = 512.0
#: Fraction of the post-weights budget we are willing to spend on KV cache.
#: The remainder is headroom for Ollama, the OS, and measurement error.
DEFAULT_SAFETY_FACTOR = 0.8

_MIB = 1024 * 1024


def quantization_bits(quantization: str) -> float:
    """Return bits per element for a quantization label (case-insensitive)."""
    key = (quantization or "FP16").strip().upper()
    if key not in QUANTIZATION_BITS:
        raise ValueError(
            f"unknown quantization {quantization!r}; expected one of "
            f"{sorted(set(QUANTIZATION_BITS))}"
        )
    return QUANTIZATION_BITS[key]


@dataclass(frozen=True)
class ModelKVCacheSpec:
    """Architecture facts needed to size a KV cache.

    ``num_kv_heads`` is the GQA group count. When a model uses plain MHA
    (``num_kv_heads == num_heads``) pass the same value for both. When
    ``num_kv_heads`` is unknown, pass ``num_heads`` and the estimate will be
    conservative (larger cache, smaller safe context).
    """

    model_name: str
    num_layers: int
    num_kv_heads: int
    head_dim: int
    bits_per_element: float = 16.0
    batch_size: int = 1
    num_heads: int | None = None

    def __post_init__(self) -> None:
        """Refuse a spec that cannot describe a real transformer."""
        if not self.model_name.strip():
            raise ValueError("model_name must not be empty")
        if self.num_layers < 1:
            raise ValueError("num_layers must be >= 1")
        if self.num_kv_heads < 1:
            raise ValueError("num_kv_heads must be >= 1")
        if self.head_dim < 1:
            raise ValueError("head_dim must be >= 1")
        if self.bits_per_element <= 0:
            raise ValueError("bits_per_element must be > 0")
        if self.batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        if self.num_heads is not None and self.num_heads < 1:
            raise ValueError("num_heads must be >= 1 when provided")

    @property
    def effective_kv_heads(self) -> int:
        """KV heads actually used for sizing (GQA-aware)."""
        return self.num_kv_heads

    @property
    def bytes_per_token(self) -> int:
        """KV-cache bytes for one token (K + V, all layers), rounded up.

        Rounding *up* is deliberate: for fractional bit widths (1.58-bit)
        a fractional byte per token would under-count the real allocation.
        """
        raw = (
            2
            * self.num_layers
            * self.effective_kv_heads
            * self.head_dim
            * (self.bits_per_element / 8.0)
            * self.batch_size
        )
        return max(1, math.ceil(raw))

    @property
    def bytes_per_token_float(self) -> float:
        """Exact (fractional) bytes per token before rounding."""
        return (
            2
            * self.num_layers
            * self.effective_kv_heads
            * self.head_dim
            * (self.bits_per_element / 8.0)
            * self.batch_size
        )

    def kv_cache_bytes(self, seq_len: int) -> int:
        """Total KV-cache bytes for ``seq_len`` tokens."""
        if seq_len < 0:
            raise ValueError("seq_len must be >= 0")
        return self.bytes_per_token * seq_len

    def kv_cache_mb(self, seq_len: int) -> float:
        """Total KV-cache MiB for ``seq_len`` tokens."""
        return self.kv_cache_bytes(seq_len) / _MIB


#: Backwards-compatible alias: the PDF design called this ``TensorSpec``.
TensorSpec = ModelKVCacheSpec


def compute_max_seq_len(spec: ModelKVCacheSpec, budget_mb: float) -> int:
    """Largest sequence length whose KV cache fits in ``budget_mb`` MiB.

    Returns ``0`` when the budget is non-positive or smaller than one
    token — the caller must treat ``0`` as "cannot run this model at any
    useful context on this host", not as "use 0 tokens".
    """
    if budget_mb <= 0:
        return 0
    budget_bytes = int(budget_mb * _MIB)
    per_token = spec.bytes_per_token
    if per_token <= 0:
        return 0
    return budget_bytes // per_token


def estimate_kv_cache_mb(spec: ModelKVCacheSpec, seq_len: int) -> float:
    """KV-cache MiB required for ``seq_len`` tokens under ``spec``."""
    return spec.kv_cache_mb(seq_len)


def budget_for_host(
    available_ram_gb: float,
    weights_mb: float,
    *,
    os_reserve_mb: float = DEFAULT_OS_RESERVE_MB,
    safety_factor: float = DEFAULT_SAFETY_FACTOR,
) -> float:
    """KV-cache budget (MiB) left after weights + OS reserve, scaled.

    ``available_ram_gb`` is the *measured* free RAM (GiB), not the total.
    The result is clamped at ``0`` — a negative budget means the weights
    alone do not fit, and no context length will save the host.
    """
    if available_ram_gb < 0:
        raise ValueError("available_ram_gb must be >= 0")
    if weights_mb < 0:
        raise ValueError("weights_mb must be >= 0")
    if not 0.0 < safety_factor <= 1.0:
        raise ValueError("safety_factor must be in (0, 1]")
    available_mb = available_ram_gb * 1024.0
    usable_mb = available_mb - weights_mb - os_reserve_mb
    if usable_mb <= 0:
        return 0.0
    return usable_mb * safety_factor


@dataclass(frozen=True)
class ModelPreset:
    """Public-card architecture estimate for one Ollama model tag."""

    model_name: str
    num_layers: int
    num_kv_heads: int
    head_dim: int
    num_heads: int
    weights_mb_int4: float
    params_b: float


#: Architecture estimates from public model cards (Qwen / Gemma families).
#: ``weights_mb_int4`` is the on-disk INT4 (Q4_K_M) size used for budgeting;
#: FP16 weights would be ~4× larger. These are starting points for
#: ``spec_for_model`` — always prefer ``ollama show`` output when available.
MODEL_PRESETS: dict[str, ModelPreset] = {
    "qwen3.5:0.8b": ModelPreset("qwen3.5:0.8b", 24, 2, 128, 8, 550.0, 0.8),
    "qwen2.5-coder:0.5b": ModelPreset("qwen2.5-coder:0.5b", 24, 2, 128, 8, 400.0, 0.5),
    "qwen2.5-coder:1.5b": ModelPreset("qwen2.5-coder:1.5b", 28, 2, 128, 12, 1000.0, 1.5),
    "qwen3.5:2b": ModelPreset("qwen3.5:2b", 28, 2, 128, 12, 1300.0, 2.0),
    "qwen2.5-coder:3b": ModelPreset("qwen2.5-coder:3b", 36, 2, 128, 16, 1900.0, 3.0),
    "qwen3.5:4b": ModelPreset("qwen3.5:4b", 36, 2, 128, 16, 2500.0, 4.0),
    "embeddinggemma": ModelPreset("embeddinggemma", 18, 8, 256, 8, 300.0, 0.3),
}

#: Conservative fallback for unknown models (MHA-sized, 24 layers).
_FALLBACK_PRESET = ModelPreset("unknown", 24, 8, 128, 8, 1000.0, 1.0)


def spec_for_model(
    model_name: str,
    quantization: str = "INT4",
    *,
    batch_size: int = 1,
) -> ModelKVCacheSpec:
    """Build a :class:`ModelKVCacheSpec` for an Ollama model tag.

    Known tags use :data:`MODEL_PRESETS`; unknown tags use the conservative
    fallback so the result is an upper bound on cache size (lower bound on
    safe context) rather than an optimistic guess.
    """
    name = (model_name or "").strip()
    preset = MODEL_PRESETS.get(name, _FALLBACK_PRESET)
    return ModelKVCacheSpec(
        model_name=name or preset.model_name,
        num_layers=preset.num_layers,
        num_kv_heads=preset.num_kv_heads,
        head_dim=preset.head_dim,
        bits_per_element=quantization_bits(quantization),
        batch_size=batch_size,
        num_heads=preset.num_heads,
    )


def weights_mb_for_model(model_name: str, quantization: str = "INT4") -> float:
    """Estimated weight MiB for ``model_name`` at ``quantization``.

    Presets store the INT4 size; other bit widths scale linearly from it.
    Unknown models use the fallback preset's size.
    """
    name = (model_name or "").strip()
    preset = MODEL_PRESETS.get(name, _FALLBACK_PRESET)
    bits = quantization_bits(quantization)
    return preset.weights_mb_int4 * (bits / 4.0)


@dataclass(frozen=True)
class SafeContextResult:
    """Outcome of sizing one model against measured host RAM."""

    model_name: str
    quantization: str
    budget_mb: float
    bytes_per_token: int
    max_safe_num_ctx: int
    requested_num_ctx: int
    fits: bool
    advisory: str | None


def max_safe_num_ctx(
    *,
    model_name: str,
    requested_num_ctx: int,
    available_ram_gb: float | None,
    quantization: str = "INT4",
    batch_size: int = 1,
    os_reserve_mb: float = DEFAULT_OS_RESERVE_MB,
    safety_factor: float = DEFAULT_SAFETY_FACTOR,
) -> SafeContextResult:
    """Compute the safe ``num_ctx`` for ``model_name`` on this host.

    When ``available_ram_gb`` is ``None`` (RAM could not be measured) the
    result is honest about it: ``max_safe_num_ctx`` is ``0`` and ``fits`` is
    ``False`` with an advisory to measure RAM first, rather than blessing
    the requested context blindly.
    """
    spec = spec_for_model(model_name, quantization, batch_size=batch_size)
    if available_ram_gb is None:
        return SafeContextResult(
            model_name=model_name,
            quantization=quantization.upper(),
            budget_mb=0.0,
            bytes_per_token=spec.bytes_per_token,
            max_safe_num_ctx=0,
            requested_num_ctx=requested_num_ctx,
            fits=False,
            advisory=(
                "RAM could not be measured; refusing to bless "
                f"num_ctx={requested_num_ctx} for {model_name!r} without a "
                "measured budget."
            ),
        )
    weights_mb = weights_mb_for_model(model_name, quantization)
    budget_mb = budget_for_host(
        available_ram_gb,
        weights_mb,
        os_reserve_mb=os_reserve_mb,
        safety_factor=safety_factor,
    )
    safe = compute_max_seq_len(spec, budget_mb)
    fits = safe >= requested_num_ctx and safe > 0
    advisory: str | None = None
    if safe <= 0:
        advisory = (
            f"{model_name} ({quantization}) does not fit in "
            f"{available_ram_gb:.2f} GB free RAM after weights "
            f"({weights_mb:.0f} MB) + OS reserve ({os_reserve_mb:.0f} MB); "
            "reduce model size or free RAM before loading."
        )
    elif not fits:
        advisory = (
            f"num_ctx={requested_num_ctx} exceeds safe {safe} for "
            f"{model_name} ({quantization}) with {available_ram_gb:.2f} GB "
            f"free RAM (KV budget {budget_mb:.0f} MB, "
            f"{spec.bytes_per_token} bytes/token); lower num_ctx to <={safe} "
            "to avoid OOM."
        )
    return SafeContextResult(
        model_name=model_name,
        quantization=quantization.upper(),
        budget_mb=round(budget_mb, 2),
        bytes_per_token=spec.bytes_per_token,
        max_safe_num_ctx=safe,
        requested_num_ctx=requested_num_ctx,
        fits=fits,
        advisory=advisory,
    )


__all__ = [
    "DEFAULT_OS_RESERVE_MB",
    "DEFAULT_SAFETY_FACTOR",
    "MODEL_PRESETS",
    "QUANTIZATION_BITS",
    "ModelKVCacheSpec",
    "ModelPreset",
    "SafeContextResult",
    "TensorSpec",
    "budget_for_host",
    "compute_max_seq_len",
    "estimate_kv_cache_mb",
    "max_safe_num_ctx",
    "quantization_bits",
    "spec_for_model",
    "weights_mb_for_model",
]
