# AI-2027 MASTER GAP MATRIX
**نوع الوثيقة:** سجل مرجعي للتخطيط والإغلاق والاختبارات والأدلة.
**الحالة:** نسخة محدّثة بعد مراجعة تنفيذية مقابل الفرع والحالة الفعلية على GitHub.
**تاريخ التحديث:** 2026-11-30 (النسخة السابقة: 2026-11-24)
**الفرع الحالي:** `arena/03ff27d8-ai-2027` · **HEAD:** `661b656`
**طريقة التحديث:** قراءة مباشرة للملفات + `gh` (Issues/PRs/Actions/ruleset) — كل صف مدعوم بدليل مذكور.

> **تنبيه طريقة القراءة:** كلمة «موجود» تعني **وجود تنفيذ برمجي**، لا **إثبات تشغيل حي** لكل خدمة. إغلاق الفجوة يتطلب اختباراً تنفيذياً وEvidence، وليس وجود كود.

---

## أولاً: البوابات السابقة — أُغلقت بالكامل ✅

| البوابات | الحالة السابقة | الحالة الآن | الدليل |
|---|---|---|---|
| **Issue #21** — المفتاح الأمني (Gemini) | مفتوحة | **مغلقة** 2026-11-25 | إبطال وتدوير المفتاح مؤكَّد من المالك في تعليق الإغلاق |
| **Issue #168** — Ember Health Gate | مفتوحة (`beat_freshness` فاشل) | **مغلقة** 2026-11-28 | «Health gate passed the next beat» — أغلقها `ember.yml` |
| **PR #185** — P4 Scientific Intelligence | مفتوح، `BLOCKED` | **مدمج** 2026-11-29 | دمج عبر `#214` (reconcile #204/#185/#154) ثم `#215` |

**الترتيب الموصى به القديم (البنود 1–3) — منفَّذ بالكامل.** الترتيب الجديد في الأسفل.

---

## ثانياً: البوابات الحالية (التي حلّت محل البوابات الثلاث)

| البوابات | الحالة | الدليل / السبب | الشرط لإغلاقها |
|---|---|---|---|
| **PR #216** — Persistent Project Memory & Evidence | مفتوح، `BLOCKED` | كل الفحوصات الناجحة (29 SUCCESS) لكن **8 سياقات مطلوبة في ruleset لم تُبلَّغ**: `docs/GOVERNANCE.md`، `git`، `Evidence gate · 11 gates…`، `Dependabot`، `Cloudflare Workers…`، `Cloudflare Edge Gateway…`، `Apply to the configured Kubernetes cluster`، سياق `a` — و`strict_required_status_checks_policy: true` | إبلاغ الفحوصات المفقودة أو مواءمة سياقات الـ workflow مع الـ ruleset (بدون `--admin`) |
| **PR #217** — [pre-prod] Secure Studio browser access | مفتوح، `BLOCKED` | 31 SUCCESS / 3 SKIPPED (`Deploy…Pages` و`Free-First live routing` و`Live Gemini` — كلها main-only)؛ نفس فجوة الفحوصات المطلوبة | كما أعلاه |
| **Issue #205** — Approvals: audit line missing after decision write | مفتوح | سطر التدقيق لا يُكتب إذا فشل الـ append بعد حفظ القرار (`not_pending` يظهر بدله) | تنفيذ قرار «persist the sender first» الوارد في الوصف |
| **Issue #206** — CELIA memory: runner/instant write race | مفتوح | فجوة متبقية: كتابة instant بين re-read و`memory_replace` تُمحى | إغلاق الفجوة بـ per-change server op |
| **Deploy to Render** | **مُشخَّص — السبب الجذري مُثبَت** | **3/3 تشغيلات → `service_not_found`**: المفتاح سليم والـ API يعمل لكن **الخدمتان لم تُنشأ على Render أصلاً** (فحص عام: `ai-2027-live-agent.onrender.com` و`ai-2027-studio.onrender.com` يعيدان 404 من Render نفسه)؛ blueprint `render.yaml` لم يُطبَّق | **الإصلاح يدوي (المالك)**: تطبيق blueprint من لوحة Render (`New → Blueprint`)، ثم حفظ `RENDER_SERVICE_ID`، ثم دمج #220 (إصلاح ruleset) وإعادة التشغيل بـ `confirm` → `exit 0 verified_live` |
| **Approval bot · Telegram** | فاشل (2026-11-30) | تشغيل `Approval bot` الأخير `failure` | إصلاح الربط (متعلق جزئياً بـ #205) |
| Issues مفتوحة أخرى | #23 (403 توكن قراءة) · #7/#6/#5 (good first issue) | — | خارج مسار P0 |

**الحالة الخضراء الحالية (آخر 24–48 ساعة):** `Python 2027 Protocol CI` ✅ · `Evidence-First CI` ✅ · `CodeQL` ✅ · `Ember beat` ✅ · `Watchdog · 24x7` ✅ · `Live egress audit` ✅ · `Deploy AI frontend to GitHub Pages` ✅.

---

## ثالثاً: المصفوفة الرئيسية (محدّثة 2026-11-30)

| المجال | الحالة الحالية | الفجوة المحددة | الأولوية |
|---|---|---|---|
| **Core / Kernel** | ناضج: `kernel-2027` (approvals/audit/circuit/idempotency/retry/redaction) + **PCA L1–L5 مدمج** (`#215`، ADR-0009) + CI أخضر | استكمال الربط والتشغيل الإنتاجي (النشر ما زال فاشلاً) | **P0** |
| **Live LLM** | Router/Planner موجودان + **benchmark نموذج حقيقي ناجح** (`real-model.yml`، آخره 2026-11-20، مزوّد مجاني) + `gemini-live-check.yml` opt-in | **إثبات دورة مهمة كاملة E2E بمزوّد حقيقي** — الـ benchmark يقيس الجودة لا دورة مهمة؛ فحص Gemini يتخطى بلا مفتاح في PRs | **P0** |
| **Adaptive Planning** | `planner.decide` في كل خطوة (`agent.py:230`) + اختبارات reflexion مع إشارات `replan` (`test_reflexion.py`) | اختبار إعادة التخطيط فعلياً **من نتائج فشل تنفيذ** (ليس تكرار استدعاء) | **P1** |
| **Coding Agent** | تحرير + اختبار داخل Sandbox (`test_edit.py`, `containers.py`)؛ **Coding Workspace Engine لم يُبنَ بعد** (لا ملفات تنفيذية — وثائق فقط) | بناء المحرك وتطبيقه على مشروع حقيقي بموافقة | **P1** |
| **Browser** | Stage 1 `local` فقط؛ **PR #217** يفتح وصول Studio الآمن (محجوب) | تفعيل Stage 2 (`skill_mcp`) وStage 3 (`remote_wss`) — العقود موجودة والبوابات ترفض الانتحار | **P1** |
| **MCP** | تطور ملحوظ: `mcp_server` + `mcp_stdio` + `mcp_contracts` + `mcp_inspector` + `mcp_attestation`؛ اختبارات ADR-0017 ناجحة | نقل HTTP/SSE موسع + كتالوج أدوات أكبر؛ `serve_stdio` موجود لكن لا http-transport مكتمل في النواة | **P1** |
| **Memory** | Evidence + SQLite lexical صريح (`memory/store.py` يصرّح أنه غير عصبي) + **PR #216** (ذاكرة مشاريع دائمة + سجل قدرات) محجوب | إغلاق #216 + تحسين البحث الدلالي + التزامن المشفّر + إصلاح سباق #206 | **P1** |
| **Deep Research** | **Research Radar v2 مدمج** (`#213`): سجل مستمر، 19 ورقة موثّقة المصدر، `field_provenance`، API/ledger/catalog | إثبات دورة بحث حية كاملة (مصدر → تقرير → قرار) عبر مزوّد شبكي حقيقي | **P1** |
| **Experiment Intelligence** | **✅ مُغلق — P4 مدمج 2026-11-29** (`#185` عبر `#214`) | لا يوجد — أُغلق؛ راقب التراجع فقط | ~~P0~~ ✅ |
| **Agent Fleet** | DAG + SQLite + موجات تبعية (`runner.py`)؛ اختبارات loopback Ollama ناجحة؛ **الـ demo بلا LLM حقيقي** (README يصرّح) | إثبات تشغيل وكلاء LLM حقيقيين بالتوازي (شبكة حقيقية) | **P1** |
| **Cloud Computer** | `agent-substrate` MVP مع `runtimeClassName: gVisor`/Kata موثّق + `e2b-live-check.yml` | اختبار عزل حي (gVisor فعلي على عقدة) + بيئة دائمة | **P1** |
| **Connectors** | `connectors-hub` مكتمل الهيكل (catalog/credentials/crypto/approvals/http_api) + اختبارات mock ناجحة | OAuth متصفح وrefresh-token **غير منفَّذ** (مذكور صراحة في `catalog.py` و`cli.py`) + التحقق من قراءة حقيقية | **P1** |
| **UI** | `workspace-ui` + اختبار gateway حقيقي (loopback HTTP) ناجح + Pages deploy أخضر | مراجعة تجربة Coding وBrowser وArtifacts | **P2** |
| **Multi-user** | **لا تنفيذ**: لا `RBAC` ولا `require_role` ولا `has_permission` في النواة (تحققت بالبحث)؛ Supabase stack موجَّه لبوت CELIA لا لمنتج متعدد المستخدمين | Identity + RBAC + عزل بيانات المستخدمين من الصفر | **P0** |
| **Production** | ملفات نشر موجودة (`render.yaml`, `Dockerfile`, `deployment/`) + Pages ناجح + صفحة حالة Vercel؛ **Render: التشخيص اكتمل — الخدمتان غير مُنشأتان** (وليس عيب كود: المفتاح سليم، `mutations_sent=0`، الروابط العامة 404) | تطبيق blueprint على Render يدوياً (المالك) ثم نشر أخضر حي + فحص ما بعد النشر | **P0** |
| **Observability** | ناضج نسبياً: Telemetry (`telemetry.py`) + Health Gates (`scripts/health_gate.py`) + Ember beats خضراء + Watchdog 24/7 ناجح + Evidence-First CI | مراقبة موحدة فعلية للنشر الحي + قياس التشغيل خارج CI | **P1** |

---

## رابعاً: ترتيب التنفيذ الموصى به (جديد — 2026-11-30)

| الترتيب | المهمة | شرط الانتقال |
|---|---|---|
| 1 | **إصلاح Render Deploy** — ✅ التشخيص والكود جاهزان في #220؛ **المتبقي يدوي**: تطبيق blueprint + حفظ `RENDER_SERVICE_ID` (المالك) | نشر أخضر + فحص ما بعد النشر |
| 2 | **فكّ حجب PR #216** (الذاكرة الدائمة) — 8 سياقات فحوصات مفقودة | دمج ناجح بعد إبلاغ الفحوصات (بدون `--admin`) |
| 3 | **فكّ حجب PR #217** (Browser pre-prod) | دمج ناجح |
| 4 | **إصلاح Issue #205 و#206** (تدقيق الموافقات + سباق الذاكرة) | اختبارات انحدار خضراء |
| 5 | **Multi-user: Identity + RBAC + عزل** (P0 الوحيد غير المُنفَّذ أصلاً) | اختبارات عزل مستخدمين |
| 6 | **Live LLM E2E** — دورة مهمة كاملة بمزوّد حقيقي | إثبات مسجَّل (الأمر/النتيجة/المزوّد) — يبدأ بالتوازي لا يُؤجَّل |
| 7 | **Coding Workspace Engine** | اختبارات أمان + تطبيق حقيقي على مشروع (الشروط الإلزامية أدناه) |
| 8 | **Browser Stage 2** ثم **Memory/MCP** ثم **Production نهائي** | كما في المصفوفة |

> **تنبيه:** لا يؤخر اختبار النموذج الحقيقي حتى نهاية المراحل — البيئة جاهزة (`real-model.yml` + `gemini-live-check.yml`) والفاتورة مجانية؛ المطلوب سيناريو دورة مهمة لا benchmark.

---

## خامساً: شروط تنفيذ Coding Workspace Engine (إلزامية — لم تتغير)

- لا تعديل مباشر على `main`.
- كل تعديل مرتبط ببصمة Diff معتمدة.
- **رفض المستخدم = صفر كتابة.**
- لا تنفيذ أوامر Shell حرة يقدمها النموذج.
- اختبارات **حسب المشروع**، ليس `unittest` فقط.
- التحقق من النتيجة على **الملفات الحقيقية**.
- الموافقة على **Push وPR منفصلة** عن الموافقة على تعديل الملفات.
- استخدام **Router وKernel الحاليين**.
- **عدم إدخال اعتماد مدفوع جديد** (لا `openai-agents`، لا Nebius) إلى النواة.

---

## سادساً: معيار النجاح النهائي (سيناريو متكامل — لم يتغير)

> المستخدم يطلب بناء تطبيق ويب. النظام يفهم الطلب، يضع خطة، يختار النموذج، ينشئ بيئة عمل معزولة، يبحث عند الحاجة، يكتب الملفات، يشغل الاختبارات، يعالج الأخطاء، يعرض معاينة حقيقية، يحفظ المشروع والذاكرة، ولا ينشر إلا بعد موافقة المستخدم.

هذا هو الاختبار الذي يحدد إن كنا بنينا منصة وكلاء حقيقية أم مجرد مجموعة أدوات منفصلة.

---

## سابعاً: سجل التغييرات (Change Log)

| التاريخ | التغيير |
|---|---|
| 2026-11-24 | النسخة الأولى (تحليلية) |
| 2026-11-25 | إغلاق #21 (المفتاح) — خارج المصفوفة |
| 2026-11-28 | إغلاق #168 (Ember) — خارج المصفوفة |
| 2026-11-29 | دمج #185 (P4) + #215 (PCA) + #213 (Research Radar v2) + #204/#214 |
| **2026-11-30** | **مراجعة كاملة**: إغلاق البوابات الثلاث، رفع P4، إضافة البوابات الجديدة (#216/#217/#205/#206/Render)، تحديث المصفوفة والترتيب، فرع `arena/03ff27d8-ai-2027` |
| **2026-11-30 (2)** | **سبب فشل Render مُثبَت بدليل**: `service_not_found` في 3/3 تشغيلات + فحص عام للرابطين يعيد 404 من Render → الخدمتان لم تُنشأ (وليس خطأ كود). أُضيف في #220: قارئ تقارير `render-report-read.yml` (يقرأ كل تشغيلات الفشل وينشر annotations)، رسالة خطأ تعرض الخدمات المرئية، خطوة Judge تكتب تقريرها كـ `::error::`، فحص عام للروابط |

## ملاحظة المصداقية

هذه المصفوفة أصبحت **ملف محفوظ في المستودع** (`docs/AI-2027-MASTER-GAP-MATRIX.md`) وقابل للمراجعة بعد كل مرحلة إغلاق. كل ادعاء في هذا التحديث مستند إلى قراءة ملف أو أمر `gh` في 2026-11-30؛ ما لم يُذكر دليله يعني أنه **غير مُتحقق** ويجب قراءته كفجوة مفتوحة.
