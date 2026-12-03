# دراسة واقتراح: سياسة إتاحة المراجع التاريخية في بوابة الأدلة (Evidence Gateway)

> **الحالة:** دراسة + اقتراح فقط. **لم يُنفَّذ بعد**، وتنفيذه يتطلب تفويضًا لاحقًا مستقلًا.
> **القيود المُتعهد بها:** لا تخفيف للبوابة، ولا تغيير لـ `registry.json` أو ملفات `reports/*.json` أو بصماتها (SHA‑256)، ولا commit/PR/merge/تشغيل Actions دون تفويض.

---

## 0. ملخص تنفيذي (Arabic)

بوابة الأدلة (`scripts/verify_project_evidence.py`) تربط كل ادّعاء قابلية (capability) بمراجع تاريخية من تاريخ Git: `verified_commit_sha`، `run_head_sha`، `baseline_commit_sha`، `source.branch`، `source.pull_request`، وحقل `head_ref`/`event` داخل `github_actions_runs_on_refs`.

اليوم **لا توجد سياسة صريحة** تحكم:
1. أي مرجع تاريخي يُسمح به لكل حالة ادّعاء (`PROVEN`/`DECLARED`/`SIMULATED`/`FAILED`/`STALE`).
2. متى وكيف تُعرض (تُتاح) هذه المراجع للمراجعين دون تخفيف البوابة.
3. ماذا يحدث عندما يصبح مرجع تاريخي غير قابل للحل في نسخة معيّنة (clone ضحل/مُجلَب جزئيًا) — إذ يُخلَط حاليًا بين «المرجع غير موجود فعلًا» و«المرجع غير متاح في هذه النسخة».

هذا المستند **يَدْرس** الوضع الحالي ويَقْتَرِح سياسة من 5 طبقات (P1–P5) تبقى مغلقة الفشل (fail‑closed) ولا تُضعف البوابة. الإصلاح المرافق (تمييز أخطاء Git عن الانجراف الفعلي — `DriftVerdict`/`GitInvocationError`) هو الأساس الذي تبني عليه هذه السياسة، لكن **السياسة نفسها لم تُنفَّذ**.

### English abstract
The evidence gateway binds every capability claim to historical Git references (commit SHAs, branch, PR, `head_ref`). There is currently **no explicit policy** for (a) which historical refs are acceptable per claim status, (b) how/when to *expose* them to reviewers without weakening the gateway, and (c) how to treat a historical ref that is unresolved only in a given clone (shallow/partial fetch) vs. one that genuinely never existed. This document studies the current behavior and proposes a 5‑tier, fail‑closed, fingerprint‑preserving policy (P1–P5). The accompanying code fix (git‑error vs. real‑drift distinction) is implemented and tested; **this policy is proposed only and not implemented.**

---

## 1. الوضع الحالي (Current State — what the gateway actually does today)

| المرجع التاريخي | أين يُستخدم | سلوك البوابة الحالي |
| --- | --- | --- |
| `verified_commit_sha` | `verification.*` | يجب أن يكون 40‑hex، ويُتحقَّق من وجوده عبر `_git_commit_exists` → `git cat-file -e {sha}^{commit}`. عدم الوجود = خطأ فادح. |
| `run_head_sha` | `verification.*` | يجب أن يساوي `verified_commit_sha`، وأن يطابق ما في أثر التشغيل (artifact run). |
| `baseline_commit_sha` | جذر `registry.json` | 40‑hex، ويُتحقَّق من وجوده؛ مع `--require-full-git` يُرفَض الاستنساخ الضحل. |
| `source.branch` / `source.pull_request` | `source.*` | مُسجَّلان كمعلومات منشأ فقط؛ لا تُفرض عليهما قيود صريحة حاليًا. |
| `github_actions_runs_on_main` | تقرير الأدلة | قائمة تشغيلات على `main` (قديم/legacy). |
| `github_actions_runs_on_refs` | تقرير الأدلة | قائمة تشغيلات مُحدَّدة المرجع؛ كل مدخل يتطلب `head_ref` و`event` صادقَيْن. تُقبل أي قيمة `head_ref` طالما صادقة. |
| `current_branch` / `current_head_sha` / `origin_main_sha` | `build_onboarding_brief` | تُعرض فقط الحالة *الحالية* للمستودع، لا المراجع التاريخية المُثبَّتة. |

### ملاحظة مهمة (لوحظت أثناء العمل)
في النسخة المحلية بعد جلب كامل (`--unshallow`)، فشل التحقق على قدرتين بسبب
`verified_commit_sha missing in git: 6bcd75214d4257919a5f3b3769dd4c739c11ad44`،
وهذا الـ SHA **غير موجود في أي فرع/وسم بعيد** (تحقّقنا بـ `git branch -a --contains`).
هذه حالة بيانات قائمة مسبقًا في `registry.json`، **خارج نطاق هذا الإصلاح** (ممنوع تغيير الـ registry).
قبل الإصلاح كان هذا الخطأ يظهر كـ `code_drift_since_6bcd752` (كان يُلبَس ثوب «انجراف محتوى»!)،
وبعد الإصلاح يظهر بصدق كـ `git_error_during_drift_check(anchor=6bcd752)` — وهو بالضبط الفرق بين «خطأ أداة Git» و«انجراف فعلي».

---

## 2. الفجوات (Gaps)

- **GAP A — خلط «غير موجود» بـ«غير متاح في هذه النسخة».** `_git_commit_exists` يُعيد `False` على أي رمز خروج غير صفر، فيُبلَّغ عنه كـ «missing in git». لا يميّز بين: (أ) الـ SHA لم يوجد قط، و(ب) الـ SHA موجود في التاريخ الكامل لكنه غير مُجلَب في نسخة ضحلة/جزئية. الإصلاح المرافق عالج هذا التمييز في انجراف الكود (`DriftVerdict.ERROR`)؛ لكن **وجود المرجع التاريخي نفسه** ما زال يخلط الحالتين.
- **GAP B — لا تدرّج (tiering) لقبول المراجع غير‑main.** `github_actions_runs_on_refs` يقبل أي `head_ref` صادق (فرع ميزة، commit تاريخي، PR‑head) دون تقييد الحالة. قد يدعم ادّعاء `PROVEN` مرجعًا على فرع سَرَيانه قصير الأمد.
- **GAP C — لا سياسة عرض (exposure) صريحة.** `build_onboarding_brief` يعرض الحالة الحالية فقط؛ لا يُبرز المراجع التاريخية المُثبَّتة بصمةً (أي `head_ref` استُخدم لكل تشغيل مقبول) بطريقة قابلة للتدقيق.
- **GAP D — لا نص صريح حول ثبات/إعادة التشغيل (immutability/replay).** يُرفَض `run_id` مكرر حاليًا، لكن لا يوجد بيان سياسة أن المرجع التاريخي المُبصَّم يبقى append‑only.

---

## 3. السياسة المقترحة (Proposed Policy — P1…P5)

> كل بنودها **مغلقة الفشل**: أي مرجع تاريخي لا يمكن حله/التحقق من وصوله → `STALE`/error بسبب صريح ومميّز، لا `FRESH`. لا تُضعف البوابة إطلاقًا.

### P1 — طبقات قبول المراجع التاريخية (Acceptance tiers)
- **Tier‑0 — تشغيلات `main` (event=push):** موثوقة لكل حالات الادّعاء.
- **Tier‑1 — دمج/PR يصبّ في `main`:** موثوقة.
- **Tier‑2 — مراجع غير‑main** (فروع ميزات، commits تاريخية، PR‑heads): تُقبَل **فقط** لحالات `DECLARED`/`SIMULATED`/`STALE`/`FAILED`.
  - قيد إضافي على `PROVEN`: يجب أن يكون `head_sha` **سلفًا من `origin/main`** (قابلًا للوصول/reachable) حتى يبقى قابلًا لإعادة التحقق.

### P2 — متطلّب الوصول والثبات (Reachability & persistence)
- أي مرجع تاريخي مُقبول يجب أن يكون (أ) قابلًا للحل، و(ب) **قابلًا للوصول من القاعدة الموثوقة `origin/main`**، **أو** أن يُعلَّم صراحةً بـ `HISTORICAL_UNREACHABLE` (مُثبَّت بالبصمة) بحيث تفشل البوابة مغلقةً لكن **بصدق** (`git_reference_unavailable(sha=…)`) بدل «missing in git».
- هذا يوسّع تمييز «خطأ Git عن الانجراف» ليشمل «وجود المرجع»: يفرّق بين *غير موجود قط* و*غير متاح في هذه النسخة*.

### P3 — إتاحة المراجع التاريخية (Exposure / إتاحة) — للقراءة فقط وقابل للإضافة
- تعرض البوابة المراجع التاريخية المُقبولة في `build_onboarding_brief` وفي سجل `docs/evidence/verification-history.md` بإضافة (append) فقط، مع: `head_ref`، `event`، `run_id`، `head_sha` (مختصر)، طبقة القبول (Tier)، وعلامة `reachable`.
- **محظور:** كشف `run_url`/أسرار، أو عرض مرجع من شأنه تخفيف البوابة، أو تعديل بصمات/تقارير قائمة. الإتاحة **للقراءة وفقط**.

### P4 — الثبات (Immutability)
- المرجع التاريخي المُبصَّم يبقى append‑only؛ إعادة التحقق تُضيف مدخلًا جديدًا ولا تُعدّل القديم؛ `run_id` مكرر يُرفَض (مُطبَّق اليوم، يُثبَّت كسياسة).

### P5 — الافتراضي مغلق الفشل (Fail‑closed default)
- أي مرجع تاريخي لا يمكن حله/التحقق من وصوله → `STALE`/error بسبب صريح ومميّز (`git_reference_unavailable(…)` / `git_error_during_drift_check(…)`)، **أبدًا** `FRESH`.

---

## 4. مقاربة التنفيذ (مقترحة فقط — لم تُنفَّذ)

تُركت هنا كحدود تصميمية لتسريع التفويض لاحقًا، **دون أي تغيير في الكود الآن**:

1. إضافة `ReferenceTier(enum)` و `HISTORICAL_UNREACHABLE` في `_load_evidence_artifact_runs` / `evaluate_freshness`.
2. تمديد `_git_commit_exists` لإعادة حالة ثلاثية: `EXISTS` / `UNREACHABLE_IN_CLONE` / `ABSENT` (عبر التقاط `GitInvocationError` كما في الإصلاح المرافق).
3. فحص `reachable-from-origin/main` (مثلاً `git merge-base --is-ancestor <sha> origin/main`) عند تطبيق P1/P2 على `PROVEN`.
4. إثراء `build_onboarding_brief` بحقل `historical_references` (للقراءة فقط).

كل ذلك يجب أن يمرّ عبر اختبارات جديدة على غرار `GitDriftErrorVsDriftTests`، وأن **يحافظ على البوابة مغلقة الفشل وأن لا يمسّ الـ registry/reports/البصمات**.

---

## 5. القيود المُحترَمة (Honored constraints)

- ✅ لا تخفيف للبوابة (يبقى fail‑closed).
- ✅ لا تغيير لـ `docs/evidence/registry.json`.
- ✅ لا تغيير لملفات `docs/evidence/reports/*.json`.
- ✅ لا تغيير لبصمات SHA‑256.
- ✅ لا commit / push / PR / merge / تشغيل Actions (سواء هنا أو في CI) دون تفويض لاحق مستقل.

---

## 6. أسئلة مفتوحة للملّاك (Open questions for the owner)

1. هل نرفض تمامًا `PROVEN` المبني على مرجع غير‑main (حتى لو reachable)، أم نسمح به ضمن Tier‑2 مع شرط الوصول؟
2. عند `HISTORICAL_UNREACHABLE`، هل نكتفي بوضع `STALE` أم نضيف تحذيرًا (warning) منفصلًا للتمييز عن الانجراف؟
3. هل نعرض `head_ref` في الـ onboarding brief افتراضيًا، أم فقط عند الطلب الصريح (flag)؟
4. هل نطبّق P2 على `_git_commit_exists` (GAP A) في نفس التفويض اللاحق، أم كمهمة منفصلة؟

---

*هذا المستند اقتراح دراسي فقط ولم يُنفَّذ. أي تنفيذ يتطلب تفويضًا لاحقًا مستقلًا وفق القيود أعلاه.*
