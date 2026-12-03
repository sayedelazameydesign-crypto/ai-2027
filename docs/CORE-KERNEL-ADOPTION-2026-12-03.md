# الاستفادة من مقترح Core Agent Kernel — AI-2027

**2026-12-03 · تحسين محلي محدود، لا نواة بديلة ولا ادعاء مطابقة نظام مزود.**

## 1. المصدر وحدود ما يمكن إثباته

المصدر هو **نص التصدير الذي لصقه المستخدم في المحادثة**. الرابط السابق
`https://gemini.google.com/app/027d99f98fc92d08` أعاد صفحة تسجيل الدخول، ولم يُكشف
محتواه عبره. التصدير الآن كافٍ للمراجعة المعمارية، لكنه لا يحتوي الكود الذي
يصفه، ولا سجلات اختبار أو commits أو build artifacts.

لذلك عبارات «تم تطوير النواة» و«التنفيذ الكامل» و«ProductionKernel» هي ادعاءات
داخل النص وليست نتائج تحقق لدينا، ولا وصفًا موثوقًا لنواة Gemini الداخلية.
كما أن العنوان يقول ثماني مراحل بينما القائمة تحتوي **تسعًا**؛ خريطة التغطية أدناه
تعالج التسع. أسماء 2026/production وPython 3.12 وMCP ليست شهادة معيارية أو أمنية.
لا ننسخ تعليمات مزود داخلية أو نفترض الوصول إليها، ولا نخفض إصدار بيئة المشروع
أو نضيف اعتماديات لمجرد ورودها في الاقتراح.

القاعدة التي نحتفظ بها: **wrapper حتمي حول قدرات احتمالية**، بعقود وحدود وقياس
مستقل. لكن الحتمية في فحص السجل ليست حتمية صحة استدلال النموذج أو نتيجة المهمة.

## 2. الخريطة إلى الموجود — جميع المراحل التسع

المسارات المختصرة داخل `python-2027/src/ai2027_protocol/` ما لم يذكر غير ذلك.
العمود «القائم» مراجعة كود، لا تصديق تشغيل كل الخدمات.

| ID | المقترح | الموجود الذي نعيد استخدامه | القرار والفجوة |
| --- | --- | --- | --- |
| K01 | AgentKernel + parallel tools + timeouts + max_steps + SQLite traces | `agent.py`، `tools.py`، `runtime_core/{core,async_core}.py`، `session_state.py`، `session_store.py`، `telemetry.py` | لا AgentKernel موازٍ. max_steps قائم، وقراءة مستقلة تتوازى عبر TaskGroup؛ الكتابة ليست متوازية تلقائيًا. حفظ جلسات JSON وtelemetry قائم وليس جدول traces SQLite موحدًا. لا ندعي حدًا عامًا مثبتًا لكل tool batch/time/call من هذا الوصف. |
| K02 | OpenAI-compatible/Ollama + FTS5/context budget | `ai_providers.py`، `router.py`، `budget.py`، `ollama_layer.py`، `celia_memory.py`، `memory/` | لا gateway مزود جديد. embedding backend Ollama موجود بجانب lexical؛ ليس كل النظام lexical. لا تثبيت sqlite-vec/FTS أو تحويل configured إلى live. حد tokens/context يحتاج سياسة صريحة واختبارات لكل موديل. |
| K03 | JSON OutputContract + retry + compaction + TraceInspector | `planner_engine.py`، `contracts.py`، `runtime_core/schema_resilience.py` | schema parsing وOllama structured output موجودان؛ `format_step_history` يقص آخر أربع خطوات و240 حرفًا من بعض النتائج، **ليس token-budget/semantic compaction مضمونًا**. أضفنا تشخيص السجل أدناه فقط؛ لا retry عام للاستدلال أو tool side effects. |
| K04 | ToolPolicy + SSE + CLI | `tools.py`، `tools_exec.py`، `security.py`، `tool_specs.py`، `server.py`، `studio.py`، `http_boundary.py`، `cli.py` | القائم أساس؛ لا API/CLI/server جديد. منع الكلمات الخطرة وحده غير كافٍ للصلاحيات/path/network/argument validation. MCP المحلي ضيق STDIO وليس remote universal execution client. |
| K05 | SessionRunManager + cancellation + tests | `session_store.py`، `lease.py`، `agent.py`، `tests/test_session_lease.py`، `tests/test_agent.py` | لا lock manager موازٍ. lease off افتراضيًا وwarn لا يمنع الكتابة؛ الضمان يخص enforce. abort تعاوني، ليس rollback لما وقع خارجيًا أو process-kill لكل أداة. لا ترقية default بهذا التغيير. |
| K06 | settings + Docker + entrypoint | `cli.py`، `server.py`، `deployment/studio/`، `pyproject.toml` وworkflow الحالي | لا container/image أو cloud activation جديد. معايير CI القائمة Python 3.13/3.14 مع توافق محلي 3.11؛ لا downgrade إلى 3.12 لمطابقة نص. النشر والهوية والاستعادة أدلة منفصلة. |
| K07 | FTS5+cosine hybrid + token bucket | `celia_memory.py`، `memory/store.py`، `browser_boundary.py` | semantic/lexical adapters موجودة، لكن لا ندعي hybrid FTS5+sqlite-vec منفذًا. حدود browser process-wide ليست rate limiter موزعًا per-session. تصميم rate limit/bounded queues لاحقًا، لا تبعية/مخزن جديد الآن. |
| K08 | quality rubric + dedup/TTL + JSON/CSV + trace auditor | `memory/` evidence gate، `celia_personal_memory.py`، `proof_executor.py`، `telemetry.py` + `session_diagnostics.py` الجديد | نفذنا structural diagnostics وJSON/CSV منخفضي المحتوى. rubric ذاتي ليس verifier مستقلًا ولا ترخيص حفظ. لا automatic save/TTL deletion أو تغيير memory gate أو ادعاء تحقق ledger من السجل. |
| K09 | unified policy/cache/retry runner + end-to-end failures | `tools.py`، `runtime_core/schema_resilience.py`، `kernel-2027/kernel2027/retry.py`، `proof_executor.py`، `fleet-2027/` | لا UnifiedRunner موازٍ. لا LRU/TTL عام أو exponential-backoff نسخة أخرى. إعادة التحقق من السلطة لازمة حتى عند cache hit، والـtimeout بعد إرسال write أثره UNKNOWN لا فشل آمن لإعادة الإرسال. |

أفكار الاستقبال/routing/context/tooling/verification/observability مفيدة كفصل
مسؤوليات، لكن لا تمنح صلاحيات أو وصولًا لحساب أو تعني أن كل مرحلة مترابطة حيًا.

## 3. التحسين المنفذ فعلًا

### الملفات

- `python-2027/src/ai2027_protocol/session_diagnostics.py`: عقود immutable وتشخيص
  قراءة فقط لـ`AgentSessionState` الحالي، ثم serializers JSON وCSV.
- `python-2027/tests/test_session_diagnostics.py`: **27 حالة** offline، منها
  تكامل SessionStore فعلي، إعادة قراءة في عملية جديدة، ودورة AutonomousAgent
  محلية بأداة list فعلية وplanner scripted معلن (ليس LLM حيًا).

لم نعدل router أو agent أو session schema/store أو executor أو memory أو
kernel أو dependencies/lockfile، ولم نربط endpoint/tool/CLI جديدًا افتراضيًا.
الدمج هو **استهلاك العقود المحفوظة القائمة**، لا طبقة تحكم تنفيذ جديدة. لا إنشاء
مزود أو طلب شبكة أو تنفيذ أداة أو retry أو حفظ أو مسح من داخل دالة التشخيص.

### ما يكشفه التشخيص

1. missing/duplicate/out-of-order step numbers ضمن الصفوف المسجلة.
2. اختلاف checkpoint عن آخر صف محفوظ.
3. اختلاف **multiset أسماء الأدوات وأعدادها** بين invocations وoutcomes، بما فيه
   اختلافات بعدد متساوٍ. لا يدعي مطابقة سببية أو dedup بلا call IDs.
4. outcome معلن ok مع policy check معلن false، وtool failures موجودة في session
   معلنة completed. كلاهما تنبيه مراجعة، لا إثبات أن فشلًا جرى تجاهله أو أنه غير معالج.
5. خطوات مسجلة أبطأ من threshold صريح؛ القيمة الافتراضية 1000ms ليست SLA أو
   benchmark أو حكم جودة. القياس هو latency المخزنة، لا قياس مستقل لأداة حية.
6. مجموع recorded step elapsed؛ ليس wall-clock للجلسة أو مجموع أزمنة أدوات
   متوازية أو تكلفة tokens/موارد. overflow يعطي UNKNOWN/null وتنبيهًا لا رقمًا مختلقًا.

الناتج `NO_TRACE` أو `FINDINGS` أو `NO_FINDINGS_IN_RECORDED_TRACE`؛ لا `PROVEN`
ولا `SUCCESS`. دائمًا ledger/artifact contents = NOT_CHECKED، execution/memory
admission = NOT_GRANTED. سجل completed أو عدم وجود findings لا يثبت اكتمال غرض
المستخدم أو صحة الملفات/نتائج الأدوات أو تكلفة المزود أو صلاحية تشغيل.

### الخصوصية والحدود

لا يتضمن JSON أو CSV: task/title/final answer، حقل `thought` القديم، tool names/
arguments/output/errors، session/trace/model/provider IDs، paths، approvals أو
policy-check names. exports تحتوي أرقامًا وbooleans وfixed codes وبصمة snapshot.
CSV لا يضم خلايا نصية يتحكم بها وصف أو output، لتجنب formula injection. JSON
هو التقرير الكامل؛ CSV إسقاط metrics فقط ومربوط بالـdigest/row، لا verdict مستقل.

بصمة SHA-256 من kernel تربط **canonical validated snapshot**، لا raw JSON bytes
ولا توقيع صاحب السجل. قد تتطابق snapshots متماثلة أو يمكن تخمين محتوى منخفض
الاحتمالات؛ hash ليس anonymization ولا تصريح نشر. يخفي النص ولا يثبت أصله أو
صحة الوقائع/حداثتها. لا نحتفظ بالنصوص الخام أو نص التصدير في ذاكرة CELIA.

حدود التحليل: ≤4096 صفًا، step number≤4096، ≤128 invocation وoutcome لكل صف،
canonical snapshot≤2MiB، وthreshold finite ضمن (0,3600000]ms. revalidation تمنع
`model_copy` فاسدًا؛ nonfinite/negative durations والـoversize ترفض برسالة ثابتة
لا تعيد نصوص الجلسة. الدالة in-process وليست HTTP/parser firewall؛ caller يمتلك
الـsnapshot أصلًا، ولا تدعي حدودًا قبل تخصيص input/canonical JSON في الذاكرة.

لا يمكن كشف خطوة لم تُسجل أصلًا من هذه البيانات وحدها، ولا hash-chain tamper أو
causal gaps أو خسارة tail بعد آخر checkpoint. القائمة ليس لها trusted call IDs
أو heartbeat أو signed event source. في تكامل الاختبار، القرار النهائي بلا أداة
لا يضاف كصف في agent الحالي؛ التشخيص يرى صف list الوحيد ولا يخترع خطوة ثانية.
لا snapshot transaction مع runtime جارٍ، ولا أداة بحث لكل جلسات/حسابات المالك.

### استخدام من داخل caller مالك للجلسة

```python
from ai2027_protocol.session_diagnostics import (
    inspect_session_trace,
    render_trace_diagnostics_json,
    render_trace_diagnostics_csv,
)

# existing_session_store وsession_id من caller موثوق ومخول، لا account scan.
state = existing_session_store.load_sync(session_id)
report = inspect_session_trace(state, slow_step_ms=1000)
json_text = render_trace_diagnostics_json(report)
csv_text = render_trace_diagnostics_csv(report)
# لا حفظ تلقائي. يختار المالك مسارًا خاصًا وصلاحياته إذا احتاج حفظ التقرير.
```

استخدام store قائم ليس إنشاء store موازي؛ تهيئة SessionStore/lease configuration
نفسها خارج دالة التشخيص ولها سلوكها القائم. لا UI أو endpoint مكشوف لهذا الفحص.

## 4. ما رفضنا نقله تلقائيًا

| الاقتراح | سبب التحفظ / عقد قبول لاحق |
| --- | --- |
| retry لكل Exception أو JSON invalid | cancellation ليست transient error؛ output/schema invalid قبل tool dispatch يمكن إصلاحه بحد ميزانية، أما tool write/timeout يحتاج أثرًا معروفًا وidempotency/reconciliation قبل retry. يعاد فحص target/args/digest/identity/task/expiry كل مرة. |
| LRU+TTL للكاش العام | TTL لا يثبت freshness/license/cost، وقد يسرّب بيانات بين identities أو يتجاوز revoke. فقط قراءة مصرح بها ومحددة الـtenant/scope/args/version مع reauthorization وفحص invalidation؛ no cached approval/effect. |
| حفظ الرد بمجرد rubric/عدم التكرار | quality heuristic أو response self-score ليس مستقلاً؛ نحتفظ evidence admission والموافقة وinspect/correct/delete، بلا self-promotion أو حفظ تلقائي لكل تصريح. |
| TTL pruning | حذف بيانات/أدلة ليس maintenance بريئًا؛ retention/consent/lineage/legal boundaries وpreview قبل تغيير. لم نحذف شيئًا. |
| ضغط قديم معقد أو truncation صامت | لا حذف للقيود/system/approval context أو دمج نصوص غير موثوقة كتعليمات. token counts مرتبطة بالموديل، والمختصر معلن lossy/provenance-aware؛ لا نسبة context quality مصطنعة. |
| MCP كترخيص كل الأدوات | transport/schema ليسا صلاحية. MCP الحالي read-only محدود؛ remote clients/tools/scopes واستدعاء مجتمع خارجي عمل مستقل مؤجل. |
| أسرار/remote endpoints في traces | لا export لشخصيات/حسابات/args/results؛ لا OTLP sink جديد أو وصول تطبيق متصل. بيانات قياس مختصرة، لا تسجيل reasoning خاص. |

## 5. التحقق الفعلي والحالة

- whole-tree Python gate: **1672 passed + 37 subtests**، coverage **92.66%**؛
  Ruff lint/format وstrict mypy ناجحة؛ **27** حالة جديدة داخلة في الإجمالي.
- تغطية module الجديد محليًا 100%، ليست نسبة أمان/فهم النظام أو product success.
- SessionStore حقيقية وملفات JSON/CSV فعلية أُعيدت قراءتها في fresh process،
  مع تحقق مستقل من canonical digest وعدم تغير source bytes. تجربة ثانية synthetic
  محفوظة في ignored scratch، وملخصها في تقرير الأدلة، لا cloud persistence claim.
- integration مع agent: planner scripted وprovider deterministic simulated؛
  أداة list محلية فعلية، lease enforce، ثم saved-state diagnostics. لا inference أو
  model download أو account read. الذاكرة غير متاحة في fixture workspace صراحةً؛
  الاختبار لا يثبت remote memory integration أو end-to-end product.
- التحذيران الحاليان للdependencies واستثناءات kernel/secret scanner القائمة لم
  تُخفَ؛ registry كما هو. CI جديد/production/provider live/مراجعة مستقلة NOT_RUN.

[تقرير الإثبات](evidence/reports/2026-12-03-core-kernel-adoption-verification.json)
يحفظ commands/output/errors/limits/source hashes وربط البنود K01–K09.
نسخة diff محدودة بأربعة ملفات جديدة محفوظة في
`deliverables/core-kernel-adoption-2026-12-03.patch`؛ تشمل module/test وهذه الوثيقة
والتقرير، ولا تعدّل الملفات القديمة. الأمر `python -m pytest
tests/test_session_diagnostics.py --no-cov -q` من مجلد python-2027 يعيد الاختبارات
الـ27؛ إجمالي 1672 يشمل الإضافات المحلية السابقة وليس هذه الـpatch وحدها. تقارير HF
وCSIE والـreview kit السابق لم تعدّل؛ النتائج القديمة historical وليست نتائج
التغيير الحالي. README لحزمة review القديمة ما زال يصف نطاقها القديم.

الفرع `arena/55bbadd7-ai-2027`، inspection HEAD
`4048b3af305da42169dc17f2baed1f39a36ea613` هو الأساس وليس commit يحتوي الإضافات.
لا commit/push/PR/merge/main أو archive edit أو deployment، ولا اتصال مزود مدفوع
أو secrets أو accounts أو إضافة dependencies. ZERO-SPEND policy لم تتغير؛ لا
ادعاء أن وقت الجهاز والطاقة بلا تكلفة. نواة واحدة وحدود قائمة، وتحسين diagnostics
فقط في هذه الدفعة. PDF→Office/full product/public-production NO-GO لم يتغير.
