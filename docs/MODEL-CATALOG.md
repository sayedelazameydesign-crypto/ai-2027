<div dir="rtl">

# كتالوج النماذج (Model Catalogue) — ما هو حيّ، وما تقاعد، وما يُعدّ مجانيًا

**القاعدة الحاكمة:** لا يُصنَّف نموذج كـ`FREE_TIER` لمجرد وجود مفتاح API، ولا يبقى معرّف متقاعد داخل قائمة المجاني. المصدر الوحيد للحقيقة في الكود هو `python-2027/src/ai2027_protocol/model_catalog.py`، والنسخة المطابقة في Workers داخل `worker_guard.py` و`edge-gateway/src/index.mjs`.

```bash
cd python-2027
.venv/bin/ai2027-py27 models           # جدول الافتراضيات + المتقاعد
.venv/bin/ai2027-py27 models --json    # نفس البيانات للقراءة الآلية
.venv/bin/ai2027-py27 providers        # التصنيف الفعلي والحجب قبل أي طلب
```

## 1️⃣ الافتراضيات الحالية (تُستعمل فقط عند فراغ المتغيّر)

| المزوّد | المتغيّر | الافتراضي | التصنيف تحت `MAX_SPEND=0` |
|---|---|---|---|
| Gemini | `GEMINI_MODEL` | `gemini-3.5-flash-lite` | `FREE_TIER` (قائمة مسموحة معلنة؛ «Free of charge» في صفحة النموذج) |
| NVIDIA NIM | `NVIDIA_MODEL` | `z-ai/glm-5.3-flash` | `FREE_TIER` (قائمة مسموحة معلنة) |
| Groq | `GROQ_MODEL` | `openai/gpt-oss-20b` | `UNKNOWN_COST` ⟵ **محجوب افتراضيًا** |
| OpenRouter | `OPENROUTER_MODEL` | `openrouter/free` | `FREE_TIER` (موجّه مجاني ديناميكي) |

**لماذا Groq محجوب افتراضيًا؟** كل نماذج Llama المجانية عليه أُوقفت، والبديل الرسمي `openai/gpt-oss-20b` منشور له سعر لكل مليون توكن. لا يصح «تصحيح» فحص مجاني بنموذج مدفوع. إن كنت تعتمد على الخطة المجانية المحدودة المعدّل (rate-limited) فصرّح بذلك صراحةً:

```
GROQ_MODEL=openai/gpt-oss-20b
AI2027_FREE_MODELS=openai/gpt-oss-20b
```

بهذا التصريح فقط يُصنَّف النموذج `FREE_TIER` مع `cost_known=false` و`cost_status=declared_free_tier_unbilled` — أي «معلن مجاني بلا فاتورة»، وليس «إثبات صفر».

**وأي معرّف حيّ غير مدرج؟** يُصنَّف `UNKNOWN_COST` ويُحجب تحت `$0` حتى تصرّح به في `AI2027_FREE_MODELS` (مثال: `qwen/qwen2.5-72b-instruct` على NVIDIA). القائمة المسموحة صغيرة عن قصد: كل معرّف يبقى فيها يجب أن يكون حيًّا ومُعلنًا.

**لماذا `openrouter/free` بدل نموذج مثبّت؟** المعرّفات المثبّتة مثل `meta-llama/llama-3.2-3b-instruct:free` قد تُسحب أو تتغيّر. الموجّه `openrouter/free` يختار نموذجًا مجانيًا متاحًا وقت الطلب، مع حدود استخدام ومعدلات. ويظل المعرّف المنتهي بـ`:free` مقبولًا أيضًا.

## 2️⃣ معرّفات متقاعدة — تُحجب قبل أي طلب شبكي

| المزوّد | المعرّف المتقاعد | تاريخ التقاعد | البديل الموصى به | الدليل |
|---|---|---|---|---|
| Gemini | `gemini-2.5-flash` | 2026-12-01 | `gemini-3.5-flash-lite` | **تحويل صامت**: Google توجّه الطلبات إلى `gemini-3.5-flash-lite` وتحاسب بسعره. الطلب ينجح `200` لكن الرد من نموذج آخر |
| Gemini | `gemini-2.0-flash` | 2026-06-01 | `gemini-3.5-flash-lite` | مُدرج تحت Deprecated models في صفحة Google (توصيتها `gemini-3.6-flash`، ونختار هنا البديل المجاني) |
| Gemini | `gemini-2.0-flash-lite` | 2026-06-01 | `gemini-3.5-flash-lite` | كما أعلاه (توصية Google `gemini-3.1-flash-lite` نفسه سيُوقَف في 2027-05-07) |
| NVIDIA NIM | `meta/llama-3.1-8b-instruct` | 2026-08-26 | `z-ai/glm-5.3-flash` | النقطة تُجيب `HTTP 410 Gone` |
| NVIDIA NIM | `meta/llama-3.3-70b-instruct` | 2026-08-26 | `z-ai/glm-5.3-flash` | `HTTP 410`: «reached its end of life on 2026-08-26» |
| Groq | `llama-3.1-8b-instant` | 2026-08-16 | `openai/gpt-oss-20b` | متقاعد للخطط المجانية وDeveloper؛ مفتاح مجاني يعيد `HTTP 404` |
| Groq | `llama-3.3-70b-versatile` | 2026-08-16 | `openai/gpt-oss-120b` | كما أعلاه |
| Groq | `meta-llama/llama-4-scout-17b-16e-instruct` | 2026-07-17 | `openai/gpt-oss-120b` | نموذج معاينة مسحوب |
| Groq | `qwen/qwen3-32b` | 2026-07-17 | `openai/gpt-oss-120b` | نموذج معاينة مسحوب |

عند رصد معرّف متقاعد:

- `BudgetGuard` يعيد `UNKNOWN_COST` مع سبب يذكر **تاريخ التقاعد والبديل**، فلا يُنفَّذ أي طلب.
- `ai2027-py27 live` يعرض الحالة `model_retired` بزمن استجابة `0.0 ms` (لم تُصرف أي محاولة).
- أي `HTTP 410 Gone` قادم من المزوّد يُترجم إلى `ProviderError(code="model_retired")` مع توجيه لتحديث المتغيّر، بدل خطأ `http_410` غامض.
- `AI2027_FREE_MODELS` **لا** يستطيع تجاوز التقاعد: التصريح الصريح يرفع الحجب عن نموذج حيّ غير مسموح، لا عن معرّف لم يعد له وجود.

مصدر تواريخ Gemini: [صفحة الإيقافات الرسمية](https://ai.google.dev/gemini-api/docs/deprecations)، قُرئت في 2026-12-01. حُذف `gemini-1.5-flash` و`gemini-1.5-flash-8b` من قائمة المجاني لأنهما لم يعودا في جداول Google أصلًا.

### التحويل الصامت (silent reroute) — لماذا يُعامل كتقاعد

إيقاف بـ`HTTP 410` يظهر فورًا. أما التحويل فيمرّ: الطلب ينجح، لكن الرد يأتي من نموذج آخر بسعر آخر، ويسجّل الدليل اسم نموذج لم يعمل. لذلك:

1. المعرّف المحوَّل يدخل `RETIRED_MODELS` فيُحجب قبل الطلب.
2. `live_probe` يقارن اسم النموذج الذي أعلنه الخادم (`modelVersion` في Gemini، و`model` في واجهات OpenAI) بالمطلوب، ويسجّل `served_model_matches`.
3. بوابة `live-connector` فيها فحص `served-model-is-requested-model`: عدم التطابق **فشل**. أما غياب الحقل أو موجّه ديناميكي مثل `openrouter/free` فيُسجَّل `unknown` ولا يُفشل البوابة.

اللاحقة المسموحة نسخة من نفس النموذج فقط (`-001`، `-05-20`، `-preview`، `@…`). كلمة مثل `-lite` أو `-8b` تعني نموذجًا آخر.

## 3️⃣ كيف تُضيف أو تُقاعد معرّفًا

1. أضف/احذف السطر في `model_catalog.py` (`DEFAULT_MODELS` أو `RETIRED_MODELS`).
2. طابق القائمة في `workers/python-worker/src/worker_guard.py` و`edge-gateway/src/index.mjs` (Workers لا تستورد حزمة Python).
3. شغّل `pytest` — اختبار `tests/test_model_catalog.py` يفشل إذا بقي معرّف متقاعد داخل قائمة المجاني أو داخل الافتراضيات، أو كقيمة افتراضية في workflows و`.env.example` و`scripts/` والحزمة (`test_no_shipped_default_names_a_retired_model`). وافتراضيات الـ Workers (`wrangler.toml` و`worker_providers.py`) داخلة في نفس الفحص، أما خرائط الـ Workers المنسوخة يدويًا (`worker_guard.py` و`edge-gateway/src/index.mjs`) فيطابقها `test_worker_model_maps_mirror_the_catalog` مع الكتالوج حرفيًا: قائمة المجاني لـ Gemini وNVIDIA، وكل سجلات التقاعد، وافتراضي NVIDIA في البوابة.
4. حدّث `.env.example` و`docs/SECRETS.md` وهذه الصفحة.

## 4️⃣ حدود هذا الكتالوج

- الكتالوج يمنع **الأخطاء المعروفة** (معرّف مسحوب، تصنيف مجاني كاذب)، لكنه **لا يثبت** أن المزوّد حيّ الآن، ولا أن الخطة المجانية ما زالت تخدم النموذج، ولا أن الحصة لم تُستهلك.
- الإثبات الحقيقي يبقى `ai2027-py27 live --require-any` على `main` بمفاتيح Actions، ونتيجته تخص لحظة التشغيل فقط.
- `OLLAMA_API_KEY` (Ollama Cloud) ليس بديلًا عن Ollama المحلي، ويظل `UNKNOWN_COST` محجوبًا تحت `$0`.

</div>
