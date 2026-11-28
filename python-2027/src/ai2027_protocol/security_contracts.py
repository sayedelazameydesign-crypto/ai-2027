"""Typed contracts and trust-origin model for CELIA out-of-model AI Security."""

from __future__ import annotations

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
