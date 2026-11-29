"""Host-Isolated HMAC-SHA256 Signing & Data Models for ``CapabilityRegistry``."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
from typing import Any

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import canonical_json, redact, sha256_text

from .ast_guard import GatedPipSuggestion

_PROMOTION_HMAC_DOMAIN = "celia.capability.promotion.v2.1"


class CapabilityStatus(str, Enum):
    """Lifecycle states enforcing strict candidate-vs-production governance."""

    DRAFT = "draft"
    SANDBOX_VERIFIED = "sandbox_verified"
    PROMOTED = "promoted"
    QUARANTINED = "quarantined"


class CapabilityGovernanceError(PermissionError):
    """Raised when promotion or reuse violates human-approval governance."""


class CapabilityTamperError(RuntimeError):
    """Fail-closed error raised on SQLite code tampering, forged HMAC, or missing ledger proof."""


def _restrict_keyfile_permissions(key_file: Path, key_dir: Path) -> None:
    if os.name == "posix":
        os.chmod(key_dir, 0o700)
        os.chmod(key_file, 0o600)
    elif os.name == "nt":
        username = os.environ.get("USERNAME", "").strip()
        if username:
            subprocess.run(
                ["icacls", str(key_file), "/inheritance:r", "/grant:r", f"{username}:(R,W)"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
                check=False,
            )


def resolve_host_hmac_key(db_target: str, explicit_key: bytes | str | None) -> bytes:
    """Resolve the host-only HMAC key without ever exposing it to child processes."""
    if explicit_key is not None:
        raw = explicit_key.encode("utf-8") if isinstance(explicit_key, str) else bytes(explicit_key)
        if len(raw) < 16:
            raise ValueError("Explicit registry hmac_key must be at least 16 bytes")
        return raw

    env_val = os.environ.get("CELIA_REGISTRY_HMAC_KEY", "").strip()
    if env_val:
        raw_env = env_val.encode("utf-8")
        if len(raw_env) < 16:
            raise ValueError("CELIA_REGISTRY_HMAC_KEY must be at least 16 bytes")
        return raw_env

    if db_target == ":memory:":
        return secrets.token_bytes(32)

    keystore_root = Path(
        os.environ.get("CELIA_HOST_KEYSTORE_DIR")
        or (Path.home() / ".celia_runtime_keystore")
    ).resolve()
    keystore_root.mkdir(parents=True, exist_ok=True)
    db_id = sha256_text(str(Path(db_target).resolve()))[:24]
    key_file = keystore_root / f"reg-{db_id}.hmac"
    if key_file.is_file():
        hex_data = key_file.read_text(encoding="utf-8").strip()
        key_bytes = bytes.fromhex(hex_data)
        if len(key_bytes) < 32:
            raise CapabilityTamperError("Host registry HMAC keyfile is truncated or corrupted")
        return key_bytes

    fresh = secrets.token_bytes(32)
    tmp_file = keystore_root / f"reg-{db_id}.{os.getpid()}.tmp"
    tmp_file.write_text(fresh.hex() + "\n", encoding="utf-8")
    _restrict_keyfile_permissions(tmp_file, keystore_root)
    tmp_file.replace(key_file)
    _restrict_keyfile_permissions(key_file, keystore_root)
    return fresh


def compute_promotion_hmac(
    hmac_key: bytes,
    *,
    capability_name: str,
    version: int,
    code_sha256: str,
    approved_by: str,
    approved_at: str,
    ledger_receipt_sha256: str,
) -> str:
    """Compute domain-separated ``HMAC-SHA256`` over canonical promotion fields."""
    canonical = canonical_json(
        {
            "domain": _PROMOTION_HMAC_DOMAIN,
            "capability_name": capability_name,
            "version": int(version),
            "code_sha256": code_sha256,
            "approved_code_sha256": code_sha256,
            "approved_by": approved_by,
            "approved_at": approved_at,
            "ledger_receipt_sha256": ledger_receipt_sha256,
        }
    )
    return hmac.new(hmac_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class CapabilityRecord:
    """Immutable view of one persisted capability or candidate in SQLite."""

    capability_name: str
    task_description: str
    code: str
    code_sha256: str
    status: CapabilityStatus
    source_url: str
    stdlib_only: bool
    gated_pip_suggestions: tuple[GatedPipSuggestion, ...]
    success_count: int
    failure_count: int
    approved_by: str
    approved_code_sha256: str
    approved_at: str
    approval_note: str
    ledger_receipt_sha256: str
    created_at: str
    last_verified_at: str
    version: int = 1
    promotion_hmac: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability_name": self.capability_name,
            "version": self.version,
            "task_description": self.task_description,
            "code_sha256": self.code_sha256,
            "status": self.status.value,
            "source_url": self.source_url,
            "stdlib_only": self.stdlib_only,
            "gated_pip_suggestions": [s.to_dict() for s in self.gated_pip_suggestions],
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "approved_by": self.approved_by,
            "approved_code_sha256": self.approved_code_sha256,
            "approved_at": self.approved_at,
            "approval_note": self.approval_note,
            "ledger_receipt_sha256": self.ledger_receipt_sha256,
            "promotion_hmac": self.promotion_hmac,
            "created_at": self.created_at,
            "last_verified_at": self.last_verified_at,
        }


@dataclass(frozen=True)
class ApprovalNotificationCard:
    """Human-in-the-loop Telegram/operator card for promoting a sandbox candidate."""

    capability_name: str
    task_description: str
    source_url: str
    stdlib_only: bool
    code_sha256: str
    ledger_receipt_sha256: str
    gated_pip_packages: tuple[str, ...]
    callback_token: str
    message_ar: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability_name": self.capability_name,
            "task_description": self.task_description,
            "source_url": self.source_url,
            "stdlib_only": self.stdlib_only,
            "code_sha256": self.code_sha256,
            "ledger_receipt_sha256": self.ledger_receipt_sha256,
            "gated_pip_packages": list(self.gated_pip_packages),
            "callback_token": self.callback_token,
            "message_ar": self.message_ar,
        }


def row_to_capability_record(row: sqlite3.Row) -> CapabilityRecord:
    """Convert one SQLite row into an immutable ``CapabilityRecord``."""
    raw_pip = json.loads(str(row["gated_pip_json"] or "[]"))
    suggestions = tuple(
        GatedPipSuggestion(
            package_name=str(item["package_name"]),
            raw_command=str(item["raw_command"]),
            untrusted_source=bool(item.get("untrusted_source", True)),
        )
        for item in raw_pip
    )
    keys = row.keys()
    return CapabilityRecord(
        capability_name=str(row["capability_name"]),
        task_description=str(row["task_description"]),
        code=str(row["code"]),
        code_sha256=str(row["code_sha256"]),
        status=CapabilityStatus(str(row["status"])),
        source_url=str(row["source_url"]),
        stdlib_only=bool(row["stdlib_only"]),
        gated_pip_suggestions=suggestions,
        success_count=int(row["success_count"]),
        failure_count=int(row["failure_count"]),
        approved_by=str(row["approved_by"]),
        approved_code_sha256=str(row["approved_code_sha256"]),
        approved_at=str(row["approved_at"]),
        approval_note=str(row["approval_note"]),
        ledger_receipt_sha256=str(row["ledger_receipt_sha256"]),
        created_at=str(row["created_at"]),
        last_verified_at=str(row["last_verified_at"]),
        version=int(row["version"]) if "version" in keys else 1,
        promotion_hmac=str(row["promotion_hmac"]) if "promotion_hmac" in keys else "",
    )


def format_approval_card(rec: CapabilityRecord) -> ApprovalNotificationCard:
    """Render a redacted Arabic operator card for promoting ``rec``."""
    pip_names = tuple(s.package_name for s in rec.gated_pip_suggestions)
    short_sha = rec.code_sha256[:16]
    callback_token = f"approve:{rec.capability_name}:{short_sha}"
    pip_line = (
        f"حزم خارجية مقترحة (محجوزة خلف المستوى 4): {', '.join(pip_names)}"
        if pip_names
        else "الاعتماديات: مكتبة Python القياسية فقط ($0 · بدون pip)"
    )
    msg = redact(
        f"[CELIA Self-Discovery · طلب اعتماد قدرة جديدة]\n"
        f"• القدرة: {rec.capability_name} (v{rec.version})\n"
        f"• الفجوة المكتشفة: {rec.task_description}\n"
        f"• المرجع المفتوح: {rec.source_url or 'python-stdlib'}\n"
        f"• {pip_line}\n"
        f"• بصمة الكود المختبر في العزل: {short_sha}\n"
        f"• إيصال سجل الأدلة: {rec.ledger_receipt_sha256[:16] or 'n/a'}\n"
        f"• للاعتماد في الإنتاج: {callback_token}"
    )
    return ApprovalNotificationCard(
        capability_name=rec.capability_name,
        task_description=rec.task_description,
        source_url=rec.source_url,
        stdlib_only=rec.stdlib_only,
        code_sha256=rec.code_sha256,
        ledger_receipt_sha256=rec.ledger_receipt_sha256,
        gated_pip_packages=pip_names,
        callback_token=callback_token,
        message_ar=msg,
    )
