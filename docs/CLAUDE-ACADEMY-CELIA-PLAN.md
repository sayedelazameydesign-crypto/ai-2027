# Claude Academy × AI-2027 × CELIA.SH 2027 — التنفيذ الهندسي الكامل

> **مسار مجاني أولاً (`AI2027_MAX_SPEND_USD=0`) · MCP Read-Only · بدون `ANTHROPIC_API_KEY` · دون تعديل `kernel-2027`**

يحوّل هذا الدمج **Claude Academy MCP** (`https://academy.claude.com/mcp`) من مجرد موصل خارجي إلى **منظومة اكتساب معرفة هندسية دائمة لسيليا (CELIA Academy Intelligence)** عبر المراحل الخمس المعتمدة في الخطة التنفيذية.

---

## 1. فصل المسؤوليات والمعمارية المنفذة

| المرحلة | المكوّن المنفّذ في المستودع | الوظيفة والضوابط |
|---|---|---|
| **المرحلة 0 — إثبات الاتصال** | `.mcp.json`, `.claude/skills/claude-academy/SKILL.md`, `src/connectors/claude_academy.py`, `scripts/claude_academy_live_probe.py`, `.github/workflows/claude-academy-live-probe.yml` | اتصال MCP عبر Streamable HTTP (`application/json` + `text/event-stream` SSE)، اكتشاف `search_academy` و`get_content` و`list_content`، ورفض التحويلات (Redirects) والأسرار دون أي مفتاح API. |
| **المرحلة 1 — بناء الموصل** | `connectors-hub/src/connectors_hub/claude_academy_connector.py` + `python-2027/src/ai2027_protocol/academy_connector.py` | محوّل `ClaudeAcademyConnector` معزول تماماً عن مزودي النماذج وعن `kernel-2027`، يدعم المهلات الزمنية، إعادة المحاولة، التخزين المؤقت (TTL Cache)، ومنع أي عملية كتابة خارجية (`ActionError` / `SecurityValidationError`). |
| **المرحلة 2 — ربط المعرفة بالذاكرة** | `python-2027/src/ai2027_protocol/academy_memory.py` (`CeliaAcademyKnowledgeStore` + `celia_memory.sqlite3`) | حفظ السجلات ببصمة `SHA-256` ورابط `academy.claude.com` والملخص العربي عبر المراحل الست: `DISCOVERED → READ → UNDERSTOOD → PRACTICED → VERIFIED → ADOPTED`، مع اشتراط تجربة Sandbox ناجحة قبل `VERIFIED`. |
| **المرحلة 3 — وكيل البحث التعليمي** | `python-2027/src/ai2027_protocol/academy_agent.py` (`CeliaAcademyResearcher`) + `agent-substrate/manifests/celia-academy-researcher.yaml` | تحويل الأسئلة العربية إلى مصطلحات بحث إنجليزية، التعامل مع المحتوى المسترجع كبيانات غير موثوقة، التلخيص والشرح بالعربية عبر `FreeFirstRouter` + `BudgetGuard` (`$0`)، والعمل التلقائي من الذاكرة المحفوظة عند انقطاع الشبكة أو فشل المزود. |
| **المرحلة 4 — العرض والقنوات** | `python-2027/src/ai2027_protocol/academy_api.py`, `static/academy_center.html` (`/academy`), `channel_assistant.py` | صفحة **Celia Learning & Research Center** داخل Agent Studio + مسارات `/v1/academy/*` + دعم أوامر `درس:` / `أكاديمية:` / `/academy` مباشرة عبر قناتي **Telegram** و**WhatsApp**. |

---

## 2. التشغيل السريع والتحقق

### فحص المرحلة 0 (مباشر على أي بيئة متصلة بالإنترنت أو عبر GitHub Actions)
```bash
python3 scripts/claude_academy_live_probe.py --out /tmp/claude_academy_evidence.json
```
*(ملاحظة شفافية هندسية: بيئة Sandbox الحالية تحصر الاتصال الخارجي في نطاقات GitHub/PyPI/npm فقط، لذا يعمل الفحص الحي تلقائياً عبر `.github/workflows/claude-academy-live-probe.yml` أو محلياً دون أي أسرار، بينما يعمل الفحص البروتوكولي المعزول عبر `--mock-selftest`).*

### تشغيل الاختبارات الهرمسية عبر الطبقات الثلاث
```bash
# 1) اختبارات الجذر (Stdlib فقط — صفر اعتماديات خارجية)
python3 -m unittest tests.test_claude_academy_connector -v

# 2) اختبارات Connectors Hub (جميع الموصلات الـ13 + رفض الكتابة)
cd connectors-hub && .venv/bin/python -m unittest discover -s tests -v

# 3) اختبارات قائمة القبول الـ12 وبوابات البروتوكول في python-2027
cd python-2027 && .venv/bin/pytest tests/test_claude_academy_celia.py -v
```
