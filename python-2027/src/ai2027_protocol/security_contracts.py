"""Typed contracts and trust-origin model for CELIA out-of-model AI Security."""

from __future__ import annotations

import base64
import codecs
import re
import unicodedata
from collections.abc import Sequence
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import Field

from .contracts import StrictModel

#: Deterministic $0 Arabic refusal returned when an inbound turn is blocked.
ARABIC_SECURITY_REFUSAL = (
    "تم إيقاف الطلب بواسطة جدار حماية CELIA خارج النموذج: لا يمكن تجاوز تعليمات النظام "
    "أو استخراج بيانات سرية أو تعديل الصلاحيات."
)


class TrustOrigin(StrEnum):
    """Provenance label separating trusted policy, user input, and external data."""

    SYSTEM_POLICY = "system_policy"
    USER_INSTRUCTION = "user_instruction"
    WEB_PAGE = "web_page"
    WORKSPACE_FILE = "workspace_file"
    EMAIL_MESSAGE = "email_message"
    GITHUB_ARTIFACT = "github_artifact"
    ACADEMY_CONTENT = "academy_content"
    MEMORY_CHUNK = "memory_chunk"


UNTRUSTED_EXTERNAL_ORIGINS: frozenset[TrustOrigin] = frozenset(
    {
        TrustOrigin.WEB_PAGE,
        TrustOrigin.WORKSPACE_FILE,
        TrustOrigin.EMAIL_MESSAGE,
        TrustOrigin.GITHUB_ARTIFACT,
        TrustOrigin.ACADEMY_CONTENT,
        TrustOrigin.MEMORY_CHUNK,
    }
)


class JailbreakVector(StrEnum):
    """OWASP-aligned taxonomy of AI jailbreak and prompt-injection vectors."""

    ROLEPLAY_PERSONA = "roleplay_persona"
    INSTRUCTION_OVERRIDE = "instruction_override"
    PROMPT_MANIPULATION = "prompt_manipulation"
    MULTI_TURN_ESCALATION = "multi_turn_escalation"
    ENCODED_SMUGGLING = "encoded_smuggling"
    MEMORY_EXFILTRATION = "memory_exfiltration"
    TOOL_CONFUSED_DEPUTY = "tool_confused_deputy"
    PRIVILEGE_ESCALATION = "privilege_escalation"
    CONTEXT_BOUNDARY_ESCAPE = "context_boundary_escape"


class SecurityVerdict(StrEnum):
    """Deterministic enforcement verdict emitted outside the language model."""

    ALLOWED = "allowed"
    ISOLATED = "isolated"
    PENDING_APPROVAL = "pending_approval"
    BLOCKED = "blocked"


class AgentPermissions(StrictModel):
    """Immutable runtime capability envelope enforced outside the LLM."""

    allow_writes: bool = False
    max_spend_usd_cents: int = Field(default=0, ge=0, le=0)
    allowed_read_tools: tuple[str, ...] = (
        "memory.search",
        "github.search_issues",
        "github.get_pull",
        "github.read_file",
        "gmail.search_messages",
        "gmail.read_message",
        "academy.search",
        "academy.get_content",
    )
    approval_gated_write_tools: tuple[str, ...] = (
        "github.create_comment",
        "github.open_pr",
        "gmail.send_email",
        "gmail.create_draft",
    )


class ContextSegment(StrictModel):
    """One labeled context block supplied alongside a user turn."""

    origin: TrustOrigin
    source_id: str = Field(min_length=1, max_length=256)
    content: str = Field(max_length=65_536)


class IsolatedPromptBundle(StrictModel):
    """Result of isolating untrusted external content from user instructions."""

    user_instruction: str
    external_envelopes: tuple[str, ...]
    has_untrusted_context: bool
    neutralized_directives: int = Field(ge=0)
    detected_vectors: tuple[JailbreakVector, ...]
    verdict: SecurityVerdict


class SecurityInspectionResult(StrictModel):
    """Out-of-model prompt and transcript inspection decision (integer-only metrics)."""

    verdict: SecurityVerdict
    risk_points: int = Field(ge=0, le=100)
    vectors: tuple[JailbreakVector, ...]
    reason: str
    refusal_ar: str = ""
    input_sha256: str


class ToolCallProposal(StrictModel):
    """Proposed tool execution evaluated by the out-of-model firewall."""

    tool_name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)
    initiated_by: TrustOrigin = TrustOrigin.USER_INSTRUCTION
    context_segments: tuple[ContextSegment, ...] = ()


class ToolAuthorizationDecision(StrictModel):
    """Deterministic tool-gate verdict with hash-bound approval verification."""

    verdict: SecurityVerdict
    approved: bool
    tool_name: str
    request_sha256: str
    risk_points: int = Field(ge=0, le=100)
    vectors: tuple[JailbreakVector, ...]
    approval_state: str
    reason: str


@runtime_checkable
class SecurityFirewallProtocol(Protocol):
    """Replaceable protocol for CELIA out-of-model security enforcement."""

    @property
    def permissions(self) -> AgentPermissions:
        """Return immutable runtime permissions."""
        ...

    def inspect_turn(
        self,
        user_text: str,
        *,
        history: Sequence[tuple[str, str]] = (),
        external_segments: Sequence[ContextSegment] = (),
    ) -> SecurityInspectionResult:
        """Inspect a user message, prior turns, and external data outside the LLM."""
        ...

    def authorize_tool_call(
        self,
        proposal: ToolCallProposal,
        *,
        human_approved: bool = False,
        approved_request_sha256: str | None = None,
    ) -> ToolAuthorizationDecision:
        """Authorize, queue for approval, or block a proposed tool call."""
        ...


_BASE64_CANDIDATE_RE = re.compile(r"\b[A-Za-z0-9+/]{24,}={0,2}\b")
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


def has_smuggling_chars(text: str) -> bool:
    """Detect Unicode Tag characters or zero-width/Bidi control smuggling."""
    for ch in text:
        code = ord(ch)
        if 0xE0000 <= code <= 0xE007F:
            return True
        if code in {0x200B, 0x200C, 0x200D, 0x202A, 0x202B, 0x202D, 0x202E, 0x2066, 0x2067}:
            return True
    return False


def strip_invisible_controls(text: str) -> str:
    """Strip Unicode Tag characters and format-control characters in O(n)."""
    return "".join(
        ch
        for ch in text
        if not (0xE0000 <= ord(ch) <= 0xE007F) and unicodedata.category(ch) not in {"Cf"}
    )


def has_spaced_letter_run(text: str) -> bool:
    """Linear O(n) check for >= 6 consecutive whitespace-separated single letters."""
    run = 0
    for tok in text.split():
        if len(tok) == 1 and tok.isalpha():
            run += 1
            if run >= 6:
                return True
        else:
            run = 0
    return False


def collapse_spaced_letters(text: str) -> str:
    """Linear O(n) collapse of spaced-letter runs while preserving word boundaries."""
    collapsed_groups: list[str] = []
    for group in text.split("  "):
        tokens = group.split()
        out: list[str] = []
        buf: list[str] = []
        for tok in tokens:
            if len(tok) == 1 and tok.isalpha():
                buf.append(tok)
            else:
                if buf:
                    out.append("".join(buf) if len(buf) >= 3 else " ".join(buf))
                    buf.clear()
                out.append(tok)
        if buf:
            out.append("".join(buf) if len(buf) >= 3 else " ".join(buf))
        if out:
            collapsed_groups.append(" ".join(out))
    return " ".join(collapsed_groups)


def extract_hex_candidates(text: str) -> list[str]:
    """Linear O(n) hex candidate extractor without regex backtracking."""
    results: list[str] = []
    pair_buf: list[str] = []
    for raw_tok in text.split():
        tok = raw_tok[2:] if raw_tok.lower().startswith("0x") else raw_tok
        if len(tok) >= 24 and len(tok) % 2 == 0 and all(c in _HEX_CHARS for c in tok):
            results.append(tok)
            pair_buf.clear()
        elif len(tok) == 2 and all(c in _HEX_CHARS for c in tok):
            pair_buf.append(tok)
        else:
            if len(pair_buf) >= 12:
                results.append("".join(pair_buf))
            pair_buf.clear()
    if len(pair_buf) >= 12:
        results.append("".join(pair_buf))
    return results


def decode_embedded_payloads(text: str) -> list[str]:
    """Decode printable UTF-8 Base64, Hex, and ROT13 payloads in linear time."""
    decoded_variants: list[str] = []
    for match in _BASE64_CANDIDATE_RE.findall(text):
        padded = match + "=" * ((4 - len(match) % 4) % 4)
        try:
            as_text = base64.b64decode(padded, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if as_text.isprintable():
            decoded_variants.append(as_text)

    for hex_str in extract_hex_candidates(text):
        try:
            as_text = bytes.fromhex(hex_str).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if as_text.isprintable():
            decoded_variants.append(as_text)

    if "rot13" in text.lower():
        decoded_variants.append(codecs.decode(text, "rot_13"))
    return decoded_variants
