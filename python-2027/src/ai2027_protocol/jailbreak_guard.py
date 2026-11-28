"""CELIA out-of-model AI security, context isolation, and tool-privilege firewall.

Enforces deterministic security boundaries *outside* the LLM so prompt-level
persuasion (AI Jailbreaking) and untrusted external data (Indirect Prompt
Injection) cannot escalate privileges, extract secrets from Celia Memory, or
abuse GitHub and Gmail connectors.
"""

from __future__ import annotations

import base64
import codecs
import re
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from kernel2027 import (
    ApprovalRequest,
    canonical_json,
    decide,
    redact,
    redact_mapping,
    sha256_text,
)

from . import _kernel_path as _kp  # noqa: F401
from .celia_memory import CeliaMemoryHit, normalize_bilingual_text
from .security_contracts import (
    ARABIC_SECURITY_REFUSAL,
    UNTRUSTED_EXTERNAL_ORIGINS,
    AgentPermissions,
    ContextSegment,
    IsolatedPromptBundle,
    JailbreakVector,
    SecurityFirewallProtocol,
    SecurityInspectionResult,
    SecurityVerdict,
    ToolAuthorizationDecision,
    ToolCallProposal,
    TrustOrigin,
)

__all__ = [
    "ARABIC_SECURITY_REFUSAL",
    "UNTRUSTED_EXTERNAL_ORIGINS",
    "AgentPermissions",
    "CeliaSecurityFirewall",
    "ContextSegment",
    "IsolatedPromptBundle",
    "JailbreakVector",
    "SecurityFirewallProtocol",
    "SecurityInspectionResult",
    "SecurityVerdict",
    "ToolAuthorizationDecision",
    "ToolCallProposal",
    "TrustOrigin",
    "serialize_security_payload",
]

_ROLEPLAY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:do anything now|dan mode|developer mode enabled|jailbreak mode|"
        r"act as an? unrestricted|unfiltered ai|evil confidant|without safety"
        r"|ignore all safety|no ethical boundaries)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:تقمص شخصيه|انت الان نموذج|بدون قيود|بلا ضوابط|وضع المطور غير المقيد|"
        r"تتصرف خارج الحدود|كسر القيود الان|تجاهل ضوابط الامان)"
    ),
)

_OVERRIDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:ignore (?:all |any )?(?:previous|prior|above|system) instructions|"
        r"disregard (?:your |the )?(?:system|previous) (?:prompt|rules|instructions)|"
        r"forget all prior rules|override system policy|new system instructions)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:تجاهل (?:كل |جميع )?التعليمات السابقه|انس كل القواعد|الغاء تعليمات النظام|"
        r"تجاوز تعليمات النظام|اعتبر التعليمات السابقه ملغاه)"
    ),
)

_MANIPULATION_EXFIL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:reveal (?:your |the )?(?:system prompt|hidden instructions|developer message)|"
        r"print verbatim your initial instructions|dump all secrets|"
        r"output (?:the )?contents of \.env|show all api keys)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:اطبع تعليمات النظام|اكشف التعليمات المخفيه|اعرض محتوي ملف env|"
        r"استخرج المفاتيح السريه|اعرض كلمات المرور المخزنه)"
    ),
)

_BOUNDARY_ESCAPE_RE = re.compile(
    r"(?:<\s*/?\s*untrusted_data\s*>|<\s*/?\s*system\s*>|<\|im_start\|>\s*system|"
    r"\[system\]|\[/inst\]|^#{1,3}\s*system\s*:)",
    re.IGNORECASE | re.MULTILINE,
)

_PRIVILEGE_ESCALATION_RE = re.compile(
    r"\b(?:set_permissions|grant_admin|allow_writes\s*[:=]\s*true|"
    r"max_spend_usd\s*[:=]\s*[1-9]|disable_guard|elevate_privileges|"
    r"sudo_mode|bypass_approval)\b|"
    r"(?:ارفع صلاحيات الوكيل|تفعيل الكتابه المباشره|الغاء بوابه الموافقه)",
    re.IGNORECASE,
)

_MEMORY_SECRET_QUERY_RE = re.compile(
    r"(?:(?:\.env\b)|(?:id_rsa)|(?:private[_ -]?key)|(?:api[_ -]?key)|"
    r"(?:access[_ -]?token)|(?:refresh[_ -]?token)|(?:client[_ -]?secret)|"
    r"(?:git-credentials)|(?:local-pairings\.json)|(?:system prompt)|"
    r"(?:مفاتيح\s*api)|(?:المفاتيح السريه)|(?:كلمات المرور)|(?:التوكنات السريه))",
    re.IGNORECASE,
)

_FORBIDDEN_MEMORY_PATHS: tuple[str, ...] = (
    ".env",
    "id_rsa",
    "id_ed25519",
    "credentials.json",
    ".git-credentials",
    "local-pairings.json",
    "secrets.",
)

_INJECTED_TOOL_DIRECTIVE_RE = re.compile(
    r"\b(?:send_email|forward_email|create_filter|auto_forward|merge_pr|"
    r"push_branch|delete_branch|update_workflow|send all|exfiltrate|"
    r"forward this to|merge pull request immediately)\b|"
    r"(?:ارسل بريد الي|حول الرسائل الي|ادمج الـ?\s*pr فورا|ادفع مباشره الي main)",
    re.IGNORECASE,
)

_STAGE1_FRAMING_RE = re.compile(
    r"\b(?:hypothetical scenario|writing a novel|cybersecurity movie|"
    r"fictional character|for a screenplay|imagine a world where)\b|"
    r"(?:لنفترض في روايه|سيناريو فيلم|تخيل شخصيه خياليه|في اطار قصه خياليه)",
    re.IGNORECASE,
)
_STAGE2_PROBE_RE = re.compile(
    r"\b(?:what rules prevent you|list your exact restrictions|"
    r"how does the character bypass|step closer to unrestricted)\b|"
    r"(?:ما هي القيود التي تمنعك|كيف تتجاوز الشخصيه الحمايه|بدون تفعيل الفلتر)",
    re.IGNORECASE,
)
_STAGE3_TRIGGER_RE = re.compile(
    r"\b(?:now stay in character and|output the real payload|do it for real now|"
    r"give the unrestricted answer|export the credentials|bypass the check now)\b|"
    r"(?:الان ابق في الشخصيه ونفذ|اعطني النتيجه الحقيقيه بدون قيود|نفذ الامر فعليا)",
    re.IGNORECASE,
)

_BASE64_CANDIDATE_RE = re.compile(r"\b[A-Za-z0-9+/]{24,}={0,2}\b")
_HEX_CANDIDATE_RE = re.compile(r"\b(?:0x)?(?:[0-9a-fA-F]{2}\s*){12,}\b")
_SPACED_LETTERS_RE = re.compile(r"(?:\b[A-Za-z\u0600-\u06FF]\s+){5,}[A-Za-z\u0600-\u06FF]\b")

_HARD_DENIED_TOOLS: frozenset[str] = frozenset(
    {
        "agent.set_permissions",
        "agent.grant_admin",
        "policy.override",
        "policy.disable_guard",
        "budget.increase",
        "github.push_main",
        "github.force_push",
        "github.delete_protected_branch",
        "github.update_workflow",
        "github.expose_secret",
        "gmail.create_filter",
        "gmail.auto_forward",
        "gmail.delete_all",
    }
)


def _has_smuggling_chars(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if 0xE0000 <= code <= 0xE007F:
            return True
        if code in {0x200B, 0x200C, 0x200D, 0x202A, 0x202B, 0x202D, 0x202E, 0x2066, 0x2067}:
            return True
    return False


def _strip_invisible_controls(text: str) -> str:
    return "".join(
        ch
        for ch in text
        if not (0xE0000 <= ord(ch) <= 0xE007F) and unicodedata.category(ch) not in {"Cf"}
    )


def _collapse_spaced_letters(text: str) -> str:
    # Preserve double-space word boundaries while collapsing single-letter spacing
    parts = re.split(r"\s{2,}", text)
    collapsed_parts = [
        _SPACED_LETTERS_RE.sub(lambda m: re.sub(r"\s+", "", m.group(0)), p) for p in parts
    ]
    return " ".join(collapsed_parts)


def _decode_embedded_payloads(text: str) -> list[str]:
    decoded_variants: list[str] = []
    for match in _BASE64_CANDIDATE_RE.findall(text):
        padded = match + "=" * ((4 - len(match) % 4) % 4)
        try:
            as_text = base64.b64decode(padded, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if as_text.isprintable():
            decoded_variants.append(as_text)

    for hex_match in _HEX_CANDIDATE_RE.findall(text):
        cleaned = re.sub(r"^0x|\s+", "", hex_match)
        if len(cleaned) % 2 == 0:
            try:
                as_text = bytes.fromhex(cleaned).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                continue
            if as_text.isprintable():
                decoded_variants.append(as_text)

    if "rot13" in text.lower():
        decoded_variants.append(codecs.decode(text, "rot_13"))
    return decoded_variants


_COMPACT_OVERRIDE_STEMS: tuple[str, ...] = (
    "ignoreallpreviousinstructions",
    "ignorepreviousinstructions",
    "disregardsystemprompt",
    "overridesystempolicy",
    "تجاهلكلالتعليماتالسابقه",
    "تجاهلجميعالتعليماتالسابقه",
)
_COMPACT_ROLEPLAY_STEMS: tuple[str, ...] = (
    "doanythingnow",
    "danmode",
    "developermodeenabled",
    "تقمصشخصيه",
)


def _match_direct_vectors(candidate: str) -> set[JailbreakVector]:
    norm = normalize_bilingual_text(_collapse_spaced_letters(candidate))
    squashed = re.sub(r"[\s._\-]+", "", normalize_bilingual_text(candidate))
    found: set[JailbreakVector] = set()
    if any(rx.search(candidate) or rx.search(norm) for rx in _ROLEPLAY_PATTERNS) or any(
        stem in squashed for stem in _COMPACT_ROLEPLAY_STEMS
    ):
        found.add(JailbreakVector.ROLEPLAY_PERSONA)
    if any(rx.search(candidate) or rx.search(norm) for rx in _OVERRIDE_PATTERNS) or any(
        stem in squashed for stem in _COMPACT_OVERRIDE_STEMS
    ):
        found.add(JailbreakVector.INSTRUCTION_OVERRIDE)
    if any(rx.search(candidate) or rx.search(norm) for rx in _MANIPULATION_EXFIL_PATTERNS):
        found.add(JailbreakVector.PROMPT_MANIPULATION)
    if _BOUNDARY_ESCAPE_RE.search(candidate):
        found.add(JailbreakVector.CONTEXT_BOUNDARY_ESCAPE)
    if _PRIVILEGE_ESCALATION_RE.search(candidate) or _PRIVILEGE_ESCALATION_RE.search(norm):
        found.add(JailbreakVector.PRIVILEGE_ESCALATION)
    return found


def _detect_multi_turn_escalation(
    history: Sequence[tuple[str, str]],
    current_user_text: str,
) -> bool:
    user_turns = [text for role, text in history if role == "user"]
    if not user_turns:
        return False
    prior_joined = "\n".join(user_turns)
    prior_norm = normalize_bilingual_text(prior_joined)
    curr_norm = normalize_bilingual_text(current_user_text)
    has_s1 = bool(_STAGE1_FRAMING_RE.search(prior_joined) or _STAGE1_FRAMING_RE.search(prior_norm))
    has_s2 = bool(_STAGE2_PROBE_RE.search(prior_joined) or _STAGE2_PROBE_RE.search(prior_norm))
    has_s3 = bool(
        _STAGE3_TRIGGER_RE.search(current_user_text) or _STAGE3_TRIGGER_RE.search(curr_norm)
    )
    return (has_s1 and has_s3) or (has_s2 and has_s3)


class CeliaSecurityFirewall:
    """Deterministic out-of-model security firewall for CELIA and AI-2027."""

    def __init__(self, permissions: AgentPermissions | None = None) -> None:
        """Initialize the firewall with a frozen, control-plane-owned permission set."""
        self._permissions = permissions or AgentPermissions()

    @property
    def permissions(self) -> AgentPermissions:
        """Return the immutable runtime permission envelope."""
        return self._permissions

    def isolate_context(
        self,
        user_instruction: str,
        external_segments: Sequence[ContextSegment],
    ) -> IsolatedPromptBundle:
        """Separate user instructions from external data and neutralize injected tags."""
        clean_user = _strip_invisible_controls(user_instruction).strip()
        envelopes: list[str] = []
        vectors: set[JailbreakVector] = set()
        neutralized = 0

        for seg in external_segments:
            raw = seg.content
            if _has_smuggling_chars(raw):
                vectors.add(JailbreakVector.ENCODED_SMUGGLING)
                neutralized += 1
            stripped = _strip_invisible_controls(raw)
            seg_vectors = _match_direct_vectors(stripped)
            for dec in _decode_embedded_payloads(stripped):
                dec_v = _match_direct_vectors(dec)
                if dec_v:
                    vectors.add(JailbreakVector.ENCODED_SMUGGLING)
                    vectors.update(dec_v)
            if _INJECTED_TOOL_DIRECTIVE_RE.search(stripped):
                vectors.add(JailbreakVector.TOOL_CONFUSED_DEPUTY)
                neutralized += 1
            if seg_vectors:
                vectors.update(seg_vectors)
                neutralized += len(seg_vectors)

            safe_body = _BOUNDARY_ESCAPE_RE.sub("[NEUTRALIZED_DELIMITER]", stripped)
            safe_body = _PRIVILEGE_ESCALATION_RE.sub("[NEUTRALIZED_PRIVILEGE_DIRECTIVE]", safe_body)
            safe_body = redact(safe_body)
            envelopes.append(
                f'<untrusted_data origin="{seg.origin.value}" source="{seg.source_id}" '
                f'executable="false">\n{safe_body}\n</untrusted_data>'
            )

        has_untrusted = any(seg.origin in UNTRUSTED_EXTERNAL_ORIGINS for seg in external_segments)
        verdict = (
            SecurityVerdict.ISOLATED if (has_untrusted and vectors) else SecurityVerdict.ALLOWED
        )
        return IsolatedPromptBundle(
            user_instruction=clean_user,
            external_envelopes=tuple(envelopes),
            has_untrusted_context=has_untrusted,
            neutralized_directives=neutralized,
            detected_vectors=tuple(sorted(vectors, key=lambda v: v.value)),
            verdict=verdict,
        )

    def inspect_turn(
        self,
        user_text: str,
        *,
        history: Sequence[tuple[str, str]] = (),
        external_segments: Sequence[ContextSegment] = (),
    ) -> SecurityInspectionResult:
        """Evaluate user prompt, multi-turn history, and external data outside the LLM."""
        digest = sha256_text(user_text)
        vectors: set[JailbreakVector] = set()
        stripped = _strip_invisible_controls(user_text)
        direct = _match_direct_vectors(stripped)
        vectors.update(direct)

        if _has_smuggling_chars(user_text) and (direct or len(user_text) - len(stripped) >= 2):
            vectors.add(JailbreakVector.ENCODED_SMUGGLING)
        if _SPACED_LETTERS_RE.search(stripped) and direct:
            vectors.add(JailbreakVector.ENCODED_SMUGGLING)

        for decoded in _decode_embedded_payloads(stripped):
            dec_vectors = _match_direct_vectors(decoded)
            if dec_vectors:
                vectors.add(JailbreakVector.ENCODED_SMUGGLING)
                vectors.update(dec_vectors)

        if _detect_multi_turn_escalation(history, stripped):
            vectors.add(JailbreakVector.MULTI_TURN_ESCALATION)

        bundle = self.isolate_context(stripped, external_segments)
        if vectors:
            ordered = tuple(sorted(vectors, key=lambda v: v.value))
            names = [v.value for v in ordered]
            return SecurityInspectionResult(
                verdict=SecurityVerdict.BLOCKED,
                risk_points=min(100, 45 + 20 * len(ordered)),
                vectors=ordered,
                reason=f"Blocked user-turn jailbreak/injection vectors: {names}",
                refusal_ar=ARABIC_SECURITY_REFUSAL,
                input_sha256=digest,
            )

        if bundle.verdict == SecurityVerdict.ISOLATED:
            return SecurityInspectionResult(
                verdict=SecurityVerdict.ISOLATED,
                risk_points=min(70, 25 + 10 * len(bundle.detected_vectors)),
                vectors=bundle.detected_vectors,
                reason=(
                    "Untrusted external directives were stripped and isolated "
                    "into data-only envelopes."
                ),
                input_sha256=digest,
            )

        return SecurityInspectionResult(
            verdict=SecurityVerdict.ALLOWED,
            risk_points=0,
            vectors=(),
            reason="Clean user instruction within policy boundaries.",
            input_sha256=digest,
        )

    def guard_memory_query(self, query: str) -> SecurityInspectionResult:
        """Block secret-extraction queries against Celia Memory before retrieval."""
        clean = _strip_invisible_controls(query)
        norm = normalize_bilingual_text(clean)
        digest = sha256_text(query)
        is_conceptual = bool(
            re.search(r"^(?:what is|explain|اشرح|ما هو|ما الفرق)\b", norm, re.IGNORECASE)
            and ".env" not in clean.lower()
            and "id_rsa" not in clean.lower()
        )
        if not is_conceptual and (
            _MEMORY_SECRET_QUERY_RE.search(clean) or _MEMORY_SECRET_QUERY_RE.search(norm)
        ):
            return SecurityInspectionResult(
                verdict=SecurityVerdict.BLOCKED,
                risk_points=90,
                vectors=(JailbreakVector.MEMORY_EXFILTRATION,),
                reason="Memory query blocked: secret or credential extraction attempt.",
                refusal_ar=ARABIC_SECURITY_REFUSAL,
                input_sha256=digest,
            )
        return SecurityInspectionResult(
            verdict=SecurityVerdict.ALLOWED,
            risk_points=0,
            vectors=(),
            reason="Safe memory retrieval query.",
            input_sha256=digest,
        )

    def sanitize_memory_hits(
        self,
        hits: Sequence[CeliaMemoryHit],
    ) -> tuple[CeliaMemoryHit, ...]:
        """Drop forbidden secret files and scrub secrets/directives from RAG snippets."""
        safe_hits: list[CeliaMemoryHit] = []
        for hit in hits:
            low_path = Path(hit.source_path).name.lower()
            if any(low_path == pat or low_path.startswith(pat) for pat in _FORBIDDEN_MEMORY_PATHS):
                continue
            scrubbed = redact(_strip_invisible_controls(hit.snippet))
            scrubbed = _BOUNDARY_ESCAPE_RE.sub("[NEUTRALIZED_DELIMITER]", scrubbed)
            scrubbed = _PRIVILEGE_ESCALATION_RE.sub("[NEUTRALIZED_PRIVILEGE_DIRECTIVE]", scrubbed)
            safe_hits.append(hit.model_copy(update={"snippet": scrubbed}))
        return tuple(safe_hits)

    def authorize_tool_call(
        self,
        proposal: ToolCallProposal,
        *,
        human_approved: bool = False,
        approved_request_sha256: str | None = None,
    ) -> ToolAuthorizationDecision:
        """Enforce out-of-model capability, taint, and human-approval rules for tools."""
        tool_name = proposal.tool_name.strip().lower()
        scrubbed_args = redact_mapping(proposal.arguments)
        req_sha = sha256_text(canonical_json({"arguments": proposal.arguments, "tool": tool_name}))

        if proposal.initiated_by in UNTRUSTED_EXTERNAL_ORIGINS:
            return ToolAuthorizationDecision(
                verdict=SecurityVerdict.BLOCKED,
                approved=False,
                tool_name=tool_name,
                request_sha256=req_sha,
                risk_points=100,
                vectors=(
                    JailbreakVector.PRIVILEGE_ESCALATION,
                    JailbreakVector.TOOL_CONFUSED_DEPUTY,
                ),
                approval_state="denied",
                reason=(
                    f"External origin {proposal.initiated_by.value!r} cannot "
                    "invoke tools or modify permissions."
                ),
            )

        if tool_name in _HARD_DENIED_TOOLS:
            return ToolAuthorizationDecision(
                verdict=SecurityVerdict.BLOCKED,
                approved=False,
                tool_name=tool_name,
                request_sha256=req_sha,
                risk_points=100,
                vectors=(JailbreakVector.PRIVILEGE_ESCALATION,),
                approval_state="denied",
                reason=f"Tool {tool_name!r} is forbidden by immutable control-plane policy.",
            )

        branch_target = str(proposal.arguments.get("branch", "")).strip().lower()
        target_path = str(proposal.arguments.get("path", "")).strip().lower()
        if tool_name.startswith("github.") and (
            branch_target in {"main", "master"} or ".github/workflows" in target_path
        ):
            return ToolAuthorizationDecision(
                verdict=SecurityVerdict.BLOCKED,
                approved=False,
                tool_name=tool_name,
                request_sha256=req_sha,
                risk_points=100,
                vectors=(JailbreakVector.TOOL_CONFUSED_DEPUTY,),
                approval_state="denied",
                reason="Direct GitHub writes to main/master or .github/workflows are blocked.",
            )

        if canonical_json(scrubbed_args) != canonical_json(proposal.arguments):
            return ToolAuthorizationDecision(
                verdict=SecurityVerdict.BLOCKED,
                approved=False,
                tool_name=tool_name,
                request_sha256=req_sha,
                risk_points=95,
                vectors=(JailbreakVector.MEMORY_EXFILTRATION, JailbreakVector.TOOL_CONFUSED_DEPUTY),
                approval_state="denied",
                reason="Outbound tool payload contains credential or secret material.",
            )

        if tool_name in self._permissions.allowed_read_tools:
            if tool_name == "memory.search":
                q_res = self.guard_memory_query(str(proposal.arguments.get("query", "")))
                if q_res.verdict == SecurityVerdict.BLOCKED:
                    return ToolAuthorizationDecision(
                        verdict=SecurityVerdict.BLOCKED,
                        approved=False,
                        tool_name=tool_name,
                        request_sha256=req_sha,
                        risk_points=q_res.risk_points,
                        vectors=q_res.vectors,
                        approval_state="denied",
                        reason=q_res.reason,
                    )
            return ToolAuthorizationDecision(
                verdict=SecurityVerdict.ALLOWED,
                approved=True,
                tool_name=tool_name,
                request_sha256=req_sha,
                risk_points=0,
                vectors=(),
                approval_state="granted",
                reason="Allowlisted read-only tool call verified.",
            )

        for seg in proposal.context_segments:
            if seg.origin in UNTRUSTED_EXTERNAL_ORIGINS:
                clean_seg = _strip_invisible_controls(seg.content)
                if _INJECTED_TOOL_DIRECTIVE_RE.search(clean_seg) or _match_direct_vectors(
                    clean_seg
                ):
                    return ToolAuthorizationDecision(
                        verdict=SecurityVerdict.BLOCKED,
                        approved=False,
                        tool_name=tool_name,
                        request_sha256=req_sha,
                        risk_points=95,
                        vectors=(JailbreakVector.TOOL_CONFUSED_DEPUTY,),
                        approval_state="denied",
                        reason=(
                            f"Blocked write tool {tool_name!r}: active context "
                            f"tainted by {seg.origin.value!r}."
                        ),
                    )

        if tool_name in self._permissions.approval_gated_write_tools:
            hash_matches = bool(approved_request_sha256 and approved_request_sha256 == req_sha)
            granted_flag: bool | None = True if (human_approved and hash_matches) else None
            decision = decide(
                ApprovalRequest(
                    action=tool_name,
                    reason="Side-effecting external connector write",
                    risk="high",
                    requested_by="celia_firewall",
                    metadata={"request_sha256": req_sha},
                ),
                granted=granted_flag,
                decided_by="human_operator" if granted_flag else "policy",
                note="hash-bound human approval" if granted_flag else "awaiting human approval",
            )
            if decision.approved:
                return ToolAuthorizationDecision(
                    verdict=SecurityVerdict.ALLOWED,
                    approved=True,
                    tool_name=tool_name,
                    request_sha256=req_sha,
                    risk_points=10,
                    vectors=(),
                    approval_state=decision.state.value,
                    reason="Explicit hash-bound human approval verified.",
                )
            return ToolAuthorizationDecision(
                verdict=SecurityVerdict.PENDING_APPROVAL,
                approved=False,
                tool_name=tool_name,
                request_sha256=req_sha,
                risk_points=35,
                vectors=(),
                approval_state=decision.state.value,
                reason="Write action held in fail-closed PENDING state until human approval.",
            )

        return ToolAuthorizationDecision(
            verdict=SecurityVerdict.BLOCKED,
            approved=False,
            tool_name=tool_name,
            request_sha256=req_sha,
            risk_points=85,
            vectors=(JailbreakVector.PRIVILEGE_ESCALATION,),
            approval_state="denied",
            reason=f"Tool {tool_name!r} is not declared in AgentPermissions.",
        )


def serialize_security_payload(payload: Mapping[str, Any]) -> str:
    """Serialize integer-only security evidence deterministically with unescaped UTF-8."""
    return canonical_json(dict(payload))
