"""Unit tests for the KV-cache budget calculator (stdlib only, no Ollama)."""

from __future__ import annotations

import pytest

from ai2027_protocol.kv_cache_budget import (
    ModelKVCacheSpec,
    budget_for_host,
    compute_max_seq_len,
    estimate_kv_cache_mb,
    max_safe_num_ctx,
    quantization_bits,
    spec_for_model,
    weights_mb_for_model,
)


def _spec(bits: float = 16.0, kv_heads: int = 2, batch: int = 1) -> ModelKVCacheSpec:
    return ModelKVCacheSpec(
        model_name="test-model",
        num_layers=28,
        num_kv_heads=kv_heads,
        head_dim=128,
        bits_per_element=bits,
        batch_size=batch,
        num_heads=12,
    )


def test_bytes_per_token_formula_fp16() -> None:
    # 2 * 28 * 2 * 128 * (16/8) * 1 = 28672
    assert _spec(bits=16.0).bytes_per_token == 28672


def test_bytes_per_token_int4_is_quarter_of_fp16() -> None:
    assert _spec(bits=4.0).bytes_per_token == 7168
    assert _spec(bits=4.0).bytes_per_token * 4 == _spec(bits=16.0).bytes_per_token


def test_bytes_per_token_int8_is_half_of_fp16() -> None:
    assert _spec(bits=8.0).bytes_per_token == 14336


def test_bytes_per_token_158bit_rounds_up() -> None:
    # 2*28*2*128*(1.58/8) = 2831.36 -> ceil 2832
    assert _spec(bits=1.58).bytes_per_token == 2832
    assert _spec(bits=1.58).bytes_per_token_float == pytest.approx(2831.36)


def test_gqa_kv_heads_scale_cache_linearly() -> None:
    # Doubling KV heads doubles the cache; query heads are irrelevant.
    assert _spec(kv_heads=4).bytes_per_token == 2 * _spec(kv_heads=2).bytes_per_token


def test_batch_size_scales_cache_linearly() -> None:
    assert _spec(batch=4).bytes_per_token == 4 * _spec(batch=1).bytes_per_token


def test_compute_max_seq_len_floors() -> None:
    spec = _spec(bits=16.0)  # 28672 bytes/token
    # 1 MiB = 1048576 bytes -> 36 tokens (36*28672=1032192, 37*28672=1060864)
    assert compute_max_seq_len(spec, 1.0) == 36
    assert compute_max_seq_len(spec, 0.0) == 0
    assert compute_max_seq_len(spec, -5.0) == 0


def test_estimate_kv_cache_mb_roundtrip() -> None:
    spec = _spec(bits=16.0)
    seq = compute_max_seq_len(spec, 10.0)
    assert estimate_kv_cache_mb(spec, seq) <= 10.0
    assert estimate_kv_cache_mb(spec, seq + 1) > 10.0


def test_budget_for_host_subtracts_weights_and_reserve() -> None:
    # 4 GB free - 1000 MB weights - 512 MB reserve = 2584 MB * 0.8 = 2067.2
    assert budget_for_host(4.0, 1000.0) == pytest.approx(2067.2)
    # Weights alone exceed free RAM -> 0, never negative.
    assert budget_for_host(1.0, 2000.0) == 0.0


def test_budget_for_host_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError):
        budget_for_host(-1.0, 0.0)
    with pytest.raises(ValueError):
        budget_for_host(4.0, -1.0)
    with pytest.raises(ValueError):
        budget_for_host(4.0, 0.0, safety_factor=0.0)
    with pytest.raises(ValueError):
        budget_for_host(4.0, 0.0, safety_factor=1.5)


def test_quantization_aliases() -> None:
    assert quantization_bits("FP16") == 16.0
    assert quantization_bits("f16") == 16.0
    assert quantization_bits("Q4_K_M") == 4.0
    assert quantization_bits("Q8_0") == 8.0
    assert quantization_bits("1.58-bit") == 1.58
    with pytest.raises(ValueError):
        quantization_bits("FP99")


def test_spec_validation() -> None:
    with pytest.raises(ValueError):
        ModelKVCacheSpec(model_name="", num_layers=1, num_kv_heads=1, head_dim=1)
    with pytest.raises(ValueError):
        ModelKVCacheSpec(model_name="m", num_layers=0, num_kv_heads=1, head_dim=1)
    with pytest.raises(ValueError):
        ModelKVCacheSpec(model_name="m", num_layers=1, num_kv_heads=0, head_dim=1)
    with pytest.raises(ValueError):
        ModelKVCacheSpec(model_name="m", num_layers=1, num_kv_heads=1, head_dim=0)
    with pytest.raises(ValueError):
        ModelKVCacheSpec(model_name="m", num_layers=1, num_kv_heads=1, head_dim=1, batch_size=0)


def test_spec_for_model_known_and_unknown() -> None:
    known = spec_for_model("qwen2.5-coder:1.5b", "INT4")
    assert known.model_name == "qwen2.5-coder:1.5b"
    assert known.num_layers == 28
    assert known.num_kv_heads == 2
    unknown = spec_for_model("some-future-model:99b", "INT4")
    # Unknown models get the conservative fallback (larger cache).
    assert unknown.bytes_per_token > known.bytes_per_token


def test_weights_scale_with_quantization() -> None:
    int4 = weights_mb_for_model("qwen2.5-coder:1.5b", "INT4")
    fp16 = weights_mb_for_model("qwen2.5-coder:1.5b", "FP16")
    assert fp16 == pytest.approx(int4 * 4.0)


def test_max_safe_num_ctx_fits_and_warns() -> None:
    # Generous RAM: requested context fits, no advisory.
    roomy = max_safe_num_ctx(
        model_name="qwen3.5:0.8b", requested_num_ctx=2048, available_ram_gb=8.0
    )
    assert roomy.fits is True
    assert roomy.advisory is None
    assert roomy.max_safe_num_ctx >= 2048

    # Tight RAM: requested context exceeds the safe budget -> advisory.
    tight = max_safe_num_ctx(model_name="qwen3.5:4b", requested_num_ctx=8192, available_ram_gb=2.0)
    assert tight.fits is False
    assert tight.advisory is not None
    assert "exceeds safe" in tight.advisory or "does not fit" in tight.advisory


def test_max_safe_num_ctx_unmeasured_ram_is_honest() -> None:
    result = max_safe_num_ctx(
        model_name="qwen3.5:0.8b", requested_num_ctx=2048, available_ram_gb=None
    )
    assert result.fits is False
    assert result.max_safe_num_ctx == 0
    assert result.advisory is not None
    assert "could not be measured" in result.advisory


def test_int4_context_is_4x_fp16_context() -> None:
    int4 = max_safe_num_ctx(
        model_name="qwen2.5-coder:1.5b",
        requested_num_ctx=1,
        available_ram_gb=8.0,
        quantization="INT4",
    )
    fp16 = max_safe_num_ctx(
        model_name="qwen2.5-coder:1.5b",
        requested_num_ctx=1,
        available_ram_gb=8.0,
        quantization="FP16",
    )
    # Same budget, quarter the bytes/token -> ~4x the tokens (floor effects ok).
    assert int4.max_safe_num_ctx >= 3 * fp16.max_safe_num_ctx
