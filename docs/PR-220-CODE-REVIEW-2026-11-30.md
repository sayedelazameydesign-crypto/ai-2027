# تقرير مراجعة PR #220 — ملفًا ملفًا (2026-11-30)

**الرابط:** https://github.com/sayedelazameydesign-crypto/ai-2027/pull/220
**الفرع:** `arena/03ff27d8-ai-2027` → `main` · **الرأس:** `92c8656` · **7 commits** · **5 ملفات** (+386/−55)
**نتيجة الفحوصات على الرأس:** 27 SUCCESS · 0 FAILURE · 0 PENDING · 1 SKIPPED (Gemini opt-in) — الحجب من الـ ruleset فقط.

> **حدود هذا التقرير:** مراجعة كود فقط. لم يُدمَج الـ PR، ولم يُشغَّل `confirm`، ولم يُعدَّل أي ruleset — كلها تنتظر موافقة المالك.

---

## أولاً: فحص الأمان (أول ما يُفحص)

| الفحص | النتيجة |
|---|---|
| أنماط مفاتيح مُضافة في الـ diff (`rnd_`، `sk-`، `ghp_`، `AKIA`، PEM) | **لا شيء** ✓ |
| مراجع `secrets.*` في القارئ الجديد | **لا شيء** ✓ (يقرأ تقريرًا مُثبت خلوّه من أسراره في الاختبارات 20–23) |
| صلاحيات القارئ | `permissions: actions: read` فقط — لا `contents` write، لا `deployments`، لا `id-token` ✓ |
| `environment:` في القارئ | **غير موجود** — لا يصل لسرّ `production` أصلًا ✓ |
| `pull_request_target` | **غير مستخدم** ✓ |
| actions خارجية في القارئ | **لا يوجد `uses:` أصلًا** — سكربت صريح فقط (لا حاجة لتثبيت SHAs) ✓ |
| إمكانية استدعاء النشر/الدفع من القارئ | لا `gh workflow run`، لا `git push`، لا تعديل main ✓ |
| حقن أوامر سير العمل (workflow-command injection) | **كانت هناك فجوة — أُصلحت في `92c8656`** (انظر ثالثًا) ✓ |
| سلامة `LookupError` الجديد | يمرّ بـ `scrub(str(exc), key)` قبل التسجيل — المفتاح يُنزع حتى لو ظهر في رسالة الخطأ ✓ |

**الخلاصة:** لا سرّ جديد يُضاف، ولا صلاحية زائدة، ولا مسار يصل لمفتاح Render.

---

## ثانياً: مراجعة الملفات الخمسة

### 1. `.github/workflows/render-report-read.yml` (جديد، 243 سطر)
قارئ تقارير بـ **action: read** فقط، مشغَّل بـ `workflow_dispatch` (run_id اختياري) و`pull_request` على ملفه هو (لأن ملف workflow جديد لا يعمل قبل دمجه).
- يقرأ كل تشغيلات الفشل (حتى 5) → artifact ثم fallback لسجلات الوظيفة → ينشر الـ verdict كـ annotations.
- كل مخرجاته تمرّ عبر `emit()` الذي يهرب `%`/CR/LF — **لا حقن ممكن**.
- معرّفات الرحلات تُفلتر بـ `isdigit()` قبل دخولها أوامر `gh` — لا حقن مسار.
- الفحص العام للرابطين مُثبَّت على عنوانين ثابتين (لا SSRF — لا مدخلات مستخدم).
- **الحكم:** ✓ مقبول — الأدلة الثلاثة كلها خضراء (reader run `46512744248` نجح على الرأس نفسه).

### 2. `.github/workflows/deploy.yml` (+30/−1)
خطوة Judge تكتب تقرير `/tmp/deploy.json` كـ annotations قبل الـ case.
- النصوص المُثبَّتة التي يفحصها `test_workflow_secret_audit.py` (test 27–29) **كلها موجودة** — 38/38 اختبارًا أخضر.
- SHAs المثبّتة للـ actions لم تُمَس.
- **فجوة وُجدت وأُصلحت (`92c8656`):** السطر الأول كان يطبع `status` و`service name` بلا escaping — اسم خدمة يحمل `\n` أو `::warning::` كان يمكنه تزوير annotation. الآن **كل الحقول تمرّ عبر `esc()`** — اختبرت بحقن خبيث (`%0A`، `::notice::`، LF حقيقي): كلها محايدة، والـ rc matrix (0→نجاح، 1→فشل، 4→فشل) سليم.
- **الحكم:** ✓ مقبول بعد الإصلاح.

### 3. `scripts/render_deploy.py` (+16/−5)
`resolve_service` عند الفشل يعرض كل الأسماء المرئية للمفتاح، أو `NONE (account sees zero services)`.
- **الأسماء ليست أسرارًا** — إنصاف عناوين `onrender.com` العامة (مُوثَّق في التعليق).
- الرسالة تُمسح بـ `scrub(..., key)` عند الالتقاط (سطر 160–162).
- **الحكم:** ✓ مقبول.

### 4. `scripts/test_render_deploy.py` (+17)
`test_06` يثبّت كلا الفرعين: حساب يخدم أسماء (تظهر في الخطأ) + حساب فارغ (`NONE…`).
- **الحكم:** ✓ مقبول — 15/15 أخضر.

### 5. `docs/AI-2027-MASTER-GAP-MATRIX.md` (+4/−3)
تحديث الحالة: Render مُشخَّص (لا كود فاسد)؛ الإصلاح يدوي. **لا أسرار، لا ادعاءات نجاح غير مُثبتة.**
- **الحكم:** ✓ مقبول.

---

## ثالثاً: ما لم يُنجز (بقصد — قيود المهمة)

| لم أفعله | السبب |
|---|---|
| دمج PR #220 | يتطلب موافقة المالك صراحة |
| تعديل Branch Ruleset | يتطلب موافقة المالك (والتوكين يرفض 403) |
| تشغيل `confirm`/نشر فعلي | اكتمال التحقق يسبق النشر — لم يكتمل بعد |
| إنشاء خدمات Render | من لوحة Render فقط (OAuth مع GitHub) — خارج وصولي |

---

## رابعاً: فحص `render.yaml` (المرحلة 2 من خطتك)

| البند | القياس |
|---|---|
| الخدمات | 2: `ai-2027-live-agent` + `ai-2027-studio` — **kلاتاها `plan: free`، `region: frankfurt`** (ZERO-COST ✓) |
| أهداف البداية | `deployment/live_server.py` **موجود** ✓ · `ai2027-py27` console script موجود في `pyproject.toml` ✓ |
| health checks | `/api/health` مُعرَّف في `live_server.py` ✓ · `/v1/studio/status` route موجود في `studio.py:241` ✓ |
| أسرار القوالب | 3 متغيرات `sync: false` (`OPENROUTER_API_KEY`، `OPENROUTER_MODEL`، `CONNECTORS_HUB_API_TOKEN`) — تُدخل مرة واحدة في لوحة Render، **لا تظهر في المستودع** ✓ |
| `repo`/`branch` في القالب | **غير مكتوبة** — Render تملأهما من المستودع الموصول عند تطبيق الـ Blueprint (طبيعي) |
| قرص دائم | **لا يوجد** — موثّق في تعليق الملف: لا دعم استمرارية ملفات على خطة free (متوقع) |
| بياناتベース | لا بيانات مُعلَنة |

**الحكم:** القالب صالح للتطبيق كـ Blueprint على خطة مجانية. المطلوب منك عند التطبيق: ربط مستودع GitHub → مراجعة `envVars` → إدخال الأسرار الثلاثة (`sync: false`) يدويًا في لوحة Render.

---

## خامساً: تشخيص الـ ruleset (المرحلة 4 من خطتك) — **تصحيح مهم لخطة الإغلاق**

الـ ruleset يطلب **13 سياقًا**؛ على PR #220 **8 لا تُبلِّغ أبدًا**. تصنيفها بالسبب الفعلي (ليس كلها "ميتة"):

| السياق | الحقيقة المقاسة | التصنيف |
|---|---|---|
| `a` · `git` · `docs/GOVERNANCE.md` | لا workflow يُعرِّفها | **ميتة — احذفها** |
| `Cloudflare Edge Gateway · Node contract tests ($0)` | لا يوجد بهذا الاسم (الاختبارات داخل وظيفة Cloudflare Workers) | **ميتة (اسم قديم) — احذفها** |
| `Evidence gate · 11 gates incl. SIGKILL + two-process recovery` | الـ workflow الحالي يسمّي نفسه **`…12 gates incl. SIGKILL, two-process, router failover`** | **مُعاد تسميتها — احذفها (أو صحّح الاسم لـ 12 gates)** |
| `Dependabot` | يعمل على PRs الخاصة بـ Dependabot فقط | **مشروطة بالحدث — احذفها من القائمة المطلوبة** |
| `Apply to the configured Kubernetes cluster` | `agent-substrate-deploy.yml` = `workflow_dispatch` فقط | **غير قابل للتشغيل على PR — احذفها** |
| `Cloudflare Workers · Contract Tests + Wrangler Dry-Run ($0)` | موجود ونجح على #215/#217 — لكن `python-2027.yml` له **فلتر paths** (`python-2027/**`, `protocol/**`) و #220 لا يلمسهما | **مشروطة بالمسارات — ليست ميتة** |

### الخطر الذي لم ترصد خطة الإغلاق:

خطة الإغلاق تقترح الإبقاء على `Cloudflare Workers` + **إضافة** `Python 3.13 · …` و`Python 3.14 · …` كسياقات مطلوبة. القياس اليوم:
- `Python 3.13/3.14 · uv.lock · ruff · mypy · pytest >90%` تُبلِّغ من `python-2027.yml` **نفسه المقيَّد بـ paths** → على #220: **NOT REPORTED** (قِيست)، وعلى #217 (لمس `protocol/`): SUCCESS.
- مع `strict_required_status_checks_policy: true` (الحالي)، أي سياق مطلوب **لا يُبلِّغ** يكبح الدمج — أي PR لا يلمس `python-2027/**` سيبقى محجوبًا حتى بعد حذف السبعة الميتة.

### الإصلاح المقترح (يحافظ على الحماية — لا يُنفَّذ بدون موافقة):

1. **احذف 7:** `a`, `git`, `docs/GOVERNANCE.md`, `Cloudflare Edge Gateway…`, `Evidence gate · 11 gates…`, `Dependabot`, `Apply to the configured Kubernetes cluster`.
2. **أصلِح مشكلة paths قبل إضافة أي سياق جديد:** أفضل خيار — **إزالة فلتر `paths` من `pull_request` في `python-2027.yml`** (التشغيل على المستودع العام مجاني؛ الفلتر يوفّر وقتًا لا مالًا) → تُبلِّغ الـ 3 سياقات (`Cloudflare Workers` + `Python 3.13` + `Python 3.14`) على كل PR. بديل: عدم طلبها كمطلوب.
3. **أضف 2 فقط** (تُبلِّغان أصلًا على كل PR — قِيست SUCCESS على #220): `One-command recovery + real task under 60 s (T4 + T6)` و`Measured benchmarks + regression guard`.
4. **الاحتفاظ بـ 5:** `Deployment configs` · `Command HUD` · `BrowserSkill` · `Analyze (python)` · `Analyze (javascript-typescript)` (كلها SUCCESS على #220).
5. **افحص `bypass_actors`:** القياسي `[{RepositoryRole, id 5, always}]` — والمالك دمج #214/#215 مع فحوصات ناقصة ⇒ يملك مسار تجاوز فعليًا. أكِّد في الواجهة أي دور هذا الـ id (وإن كان دورًا منخفضًا فهذه ثغرة تستوجب تصحيحه).

**بعد هذا الإصلاح:** #220 يجمع شروطه من الفحوصات الفعلية، ويصبح الدمج متاحًا دون أي تجاوز.

---

## سادساً: معيار الاكتمال — موقعنا منه الآن

| الشرط | الموقع |
|---|---|
| الخدمتان موجودتان في Render | ❌ **غير منجز** — خطوة يدوية (لوحة Render → Blueprint) |
| Deployment ناجح | ❌ **غير منجز** — يتبع إنشاء الخدمات |
| Health checks ناجحة | ❌ **غير منجز** — تتبع النشر |
| `verified_live` بدليل HTTP حقيقي | ❌ **غير منجز** — الفحص العام اليوم يعطي 404 (دليل على عدم الإنشاء) |
| مراجعة PR #220 | ✅ **منجزة** — هذا التقرير؛ 27/27 فحوصات خضراء، 0 أسرار، فجوة الحقن أُصلحت |
| لا أسرار في السجلات/التقارير | ✅ **مُثبَت** — اختبارات 20–23 + فحص الأنماط أعلاه |

**لا تُعلن المهمة مكتملة.** الترتيب الآمن المتبقي: (1) موافقتك على مراجعتي → (2) تطبيق Blueprint وحفظ `RENDER_SERVICE_ID` → (3) موافقتك على إصلاح الـ ruleset بالمُقترح أعلاه → (4) دمج #220 → (5) Dry Run → (6) موافقتك على `confirm` → (7) إثبات HTTP حقيقي.

---

## سابعاً: حالة تنفيذ الملاحظات الست (2026-11-30 — بعد موافقة المالك)

| # | الملاحظة | الحالة |
|---|---|---|
| 1 | توحيد escaping في خطوة Judge (حقن أوامر سير العمل) | ✅ **منفَّذ** — `92c8656`، مُختبر بحقن خبيث (LF/`::command::`/`%`) |
| 2 | حذف 7 سياقات ميتة من الـ ruleset | ⏳ **ينتظر المالك** — التوكين الحالي يرفض PUT بـ 403 (`administration:write` مفقود)؛ الجسم جاهز: `docs/ruleset-patch-2026-11-30.json` |
| 3 | إزالة فلتر `paths` من `pull_request` في `python-2027.yml` | ✅ **منفَّذ ومُتحقَّق** — `e9dc2d1`؛ على PR #220 نفسه: `Cloudflare Workers` + `Python 3.13` + `Python 3.14` أصبحت تُبلِّغ و SUCCESS |
| 4 | إضافة 2 سياق جديد (`One-command recovery`, `Measured benchmarks`) | ⏳ **نفس خطوة المالك أعلاه** (جسم واحد يفعل الحذف والإضافة معًا) |
| 5 | الإبقاء على 5 سياقات خضراء | ✅ **لا إجراء** — كلها SUCCESS على الرأس `e9dc2d1` |
| 6 | فحص `bypass_actors` | ✅ **مُتحقَّق — ليس ثغرة**: `actor_id 5` = دور **Admin** (موثَّق في مستندات GitHub/Terraform؛ نفس مثال GitHub الرسمي) — bypass المالك متوقَّع بحكم دوره |

**القياس النهائي على الرأس `e9dc2d1`:** السياقات الثمانية المستهدفة كلها `SUCCESS`، لا فشل واحد في الـ rollup.

**الإجراء الوحيد المتبقي على المالك (خطوة واحدة):**
Settings → Rules → Branch rulesets → **Protect main** → Edit → قسم *Require status checks to pass* →
(أ) احذف 7: `a`, `git`, `docs/GOVERNANCE.md`, `Cloudflare Edge Gateway · Node contract tests ($0)`, `Evidence gate · 11 gates incl. SIGKILL + two-process recovery`, `Dependabot`, `Apply to the configured Kubernetes cluster` →
(ب) أضف 2: `One-command recovery + real task under 60 s (T4 + T6)`, `Measured benchmarks + regression guard` →
(ج) اترك الـ 5 الباقية كما هي (وبقية القواعد كلها — التوقيعات، CodeQL، السحب — لم تُمَس) → Save.
بديل للواجهة (إن رغبت): PUT بنفس المحتوى عبر توكن يملك `administration:write` على المستودع — الملف `docs/ruleset-patch-2026-11-30.json` جاهز للرفع كما هو.

**ملاحظة اختيارية:** خطة الإغلاق الأصلية أردت أيضًا `Python 3.13 · uv.lock · ruff · mypy · pytest >90%` و`Python 3.14 · …` كسياقين مطلوبين. بعد إزالة فلتر `paths` أصبحا يُبلِّغان و SUCCESS على كل PR — يمكن إضافتهما لاحقًا بنقرة (الوصول إلى 10 سياقات). تقرير الملاحظات الست توقّف عند «أضف 2 فقط».

**بعد تطبيق الـ ruleset:** #220 يجتمع شروطه (8/8 خضراء، main لم يتقدّم منذ فرعه `661b656` فشرط `strict` مُحقق) → الدمج بـ `gh pr merge 220 --merge` (نفس أسلوب #215 — merge commit موقَّع يُلبّي `required_signatures`) **بموافقتك الصريحة وقتها**.
