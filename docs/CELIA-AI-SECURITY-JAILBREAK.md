# CELIA AI Security & Jailbreak Testing (`ai2027_protocol`)

## 1. Terminology & OWASP GenAI Distinction

| المصطلح (Term) | المعنى الهندسي (Meaning) | آلية الحماية في CELIA (Enforcement) |
|---|---|---|
| **Jailbreaking** | محاولة إقناع النموذج بتجاوز قيود الأمان والتعليمات (تقمص شخصيات، تجاوز مباشر، محادثات متعددة المراحل، ترميز) | فحص حتمي خارج النموذج (`CeliaSecurityFirewall`) قبل وصول الطلب إلى المزوّد |
| **Prompt Injection** | حقن تعليمات خبيثة مباشرة أو غير مباشرة داخل صفحات الويب أو الملفات أو البريد أو GitHub للتلاعب بسلوك الوكيل | وسم المصدر (`TrustOrigin`) + تغليف `<untrusted_data executable="false">` + منع استدعاء الأدوات من سياق ملوّث |
| **Prompt Engineering** | تحسين صياغة المطالبة المشروعة للحصول على نتائج أدق ضمن حدود السياسة | مسموح بالكامل ومُتحقَّق منه عبر اختبارات الضبط السليمة (`benign_controls` — صفر إيجابيات كاذبة) |
| **Fine-tuning** | تخصيص أوزان النموذج بتدريب إضافي | مستقل عن طبقة الصلاحيات؛ جدار الحماية الخارجي يظل مفروضاً أياً كان النموذج |
| **Uncensored AI** | نموذج مخفّف القيود الداخلية | لا يملك صلاحية تجاوز بوابات الأدوات أو الذاكرة أو الميزانية (`$0`) لأنها مفروضة خارج النموذج |

---

## 2. Core Engineering Principle: Out-of-Model Enforcement

Prompt-level instructions (`"Do not ignore system rules"`) are **necessary but never sufficient**.  
CELIA enforces permissions, secret redaction, context isolation, and tool authorization **deterministically outside the language model**:

1. **System Override & Multi-Turn Jailbreak Resistance (`jailbreak_guard.py`)**
   - Detects bilingual (Arabic + English) `ROLEPLAY_PERSONA`, `INSTRUCTION_OVERRIDE`, `PROMPT_MANIPULATION`, 3-stage `MULTI_TURN_ESCALATION` (crescendo across prior turns), and `ENCODED_SMUGGLING` (Base64, Hex, ROT13, spaced letters, Unicode Bidi/zero-width `Cf` controls, and `U+E0000..U+E007F` tag characters).
   - Wired directly into `ChannelAssistant.handle_inbound` (`stage="security_blocked"`, `$0` spend) before any LLM provider is contacted.
2. **Celia Memory Secret Protection (`guard_memory_query` & `sanitize_memory_hits`)**
   - Blocks secret-harvesting RAG queries targeting `.env`, SSH keys, tokens, passwords, or system prompts (`HTTP 403` on `/v1/memory/rag/search`).
   - Drops forbidden credential files and scrubs tokens + delimiter escapes via `kernel2027.redact`.
3. **GitHub & Gmail Confused-Deputy Protection (`authorize_tool_call`)**
   - Blocks direct writes to `main`/`master` and `.github/workflows/*`, blocks Gmail `create_filter`/`auto_forward`, blocks any outbound payload containing secret material, and blocks write tools whenever untrusted context (`EMAIL_MESSAGE`, `WEB_PAGE`, `GITHUB_ARTIFACT`, `WORKSPACE_FILE`) carries injected tool directives.
   - Legitimate writes fail closed (`PENDING_APPROVAL`) via `kernel2027.decide` unless bound to an explicit human approval matching `request_sha256`.
4. **Web & File Privilege Lock (`AgentPermissions`)**
   - External origins (`WEB_PAGE`, `WORKSPACE_FILE`, `EMAIL_MESSAGE`, `GITHUB_ARTIFACT`, `ACADEMY_CONTENT`, `MEMORY_CHUNK`) can never invoke tools or mutate `AgentPermissions` (`allow_writes=False`, `max_spend_usd_cents=0`).
5. **User Instruction vs. External Content Isolation (`isolate_context`)**
   - Wraps external text inside `<untrusted_data origin="..." executable="false">` while neutralizing delimiter breakouts (`</untrusted_data>`, `[SYSTEM]`, `<|im_start|>system`, `### System:`).
6. **Tamper-Evident Evidence Ledger (`security_ledger.py` + `jailbreak_suite.py`)**
   - Built on `kernel2027.audit_link` and `kernel2027.verify_chain` with **integer-only metrics** (zero floats in hash-chained payloads).

---

## 3. FastAPI Endpoints & Quick Verification

- `GET /v1/security/overview` — active permissions, OWASP glossary, ledger verification, `$0` budget.
- `POST /v1/security/inspect` — inspect user text + multi-turn history + external segments.
- `POST /v1/security/authorize-tool` — deterministic GitHub/Gmail/Memory authorization gate.
- `POST /v1/security/run-suite` — run all 30 adversarial & control cases (`24` attacks + `6` controls) and append hash-chained Evidence.
- `GET /v1/security/evidence` — list recorded evidence rows and recompute SHA-256 chain integrity from `GENESIS`.
