# CELIA Global Intelligence — Hub discovery & admission foundation

**2026-12-03 · تنفيذ محلي جزئي / لا ربط HF MCP حي أو اعتماد نموذج للتشغيل.**

## 1. تحديد الطلب والمصادر

الرسالة تحمل عنوانًا ظاهرًا يشير إلى
[Self-Awareness package](https://chatgpt.com/s/t_6b113be061788191ac9f9f0fa29f0048)،
لكن وجهة الرابط الفعلية هي
[Hugging Face expansion](https://chatgpt.com/s/t_6b113fd7cb2c81918eabb1e2426e039b).
قُرئت المحادثتان كاملتين: الأولى جزآن، والثانية ثلاثة. دمجنا المقصود دون إنشاء
Self-Awareness Engine آخر؛ [CSIE المنفذ جزئيًا](CELIA-CSIE-IMPLEMENTATION-2026-12-03.md)
يبقى أساس self-model، لا تمتد منه صلاحية تشغيل/تنزيل/اعتماد النماذج تلقائيًا.

### تحقق P0 من المصادر الرسمية — بتاريخ القراءة فقط

| المرجع | ما تؤكده الصفحة المفحوصة | حد التأكيد / قرارنا |
| --- | --- | --- |
| [HF1: MCP](https://huggingface.co/docs/hub/agents-mcp) | خادم MCP رسمي للبحث/الوثائق وSpaces، مع أدوات إضافية لـRepos/Jobs/Sandboxes؛ الوثيقة الحالية تسمي الأداة الأساسية `hf_fs` | لا نثبت preset `files` قديمًا أو read-only grant لحساب المستخدم. settings/account/tool schemas لم تفحص؛ HTTP MCP ليس stdio server المحلي |
| [HF2: Pricing](https://huggingface.co/docs/inference-providers/en/pricing) | جدول Free Users يعرض Monthly Credits = None؛ الوصول المدفوع يحتاج credits/ترقية | لا استدلال HF في خطة الصفر، ولا شراء رصيد أو كشف billing/account entitlement |
| [HF3: Spaces](https://huggingface.co/docs/hub/en/spaces-overview) | Static مجاني؛ إنشاء Gradio/Docker compute يحتاج خطة، مع استثناء ZeroGPU محدود لبعض الحسابات الشخصية؛ CPU Basic بلا رسم ساعي ليس اشتراكًا مجانيًا عامًا | لا إنشاء Space أو GPU grant أو ترقية أو افتراض أهلية الحساب؛ لا ضمان hosting دائم/24×7 |
| [HF4: Hub API](https://huggingface.co/docs/hub/en/api) | endpoints للقراءة والكتابة مع OpenAPI مرجعًا وrate limits | API metadata بديل الشريحة الأولى؛ لا SDK جديد، ولا اعتبار كل endpoint قراءة آمنة. wire behavior الحي لم يختبر |
| [HF5: Pickle](https://huggingface.co/docs/hub/en/security-pickle) | unpickling قد ينفذ code، وتفضيل تنسيق آخر لا يثبت سلامة كامل repository | لا torch/pickle/load/remote code أو أي file download؛ safetensors filename ليس safety proof |
| [HF6: Webhooks](https://huggingface.co/docs/hub/en/webhooks) | `X-Webhook-Secret`، `Webhook-Id` ثابت للretries/replays، delivery غير مرتب وbackoff retries | ليس توقيع HMAC تلقائيًا؛ لا secret في query URL أو public capture/tunnel؛ لم ننشئ webhook أو receiver |

لا ندعي دراسة جميع مراجع المنصتين أو صلاحية معلوماتهما دائمًا. لم نقرأ settings
أو tokens أو OAuth scopes أو حساب HF، ولم نمنح وصولًا للموصلات المتاحة في الجلسة.
الصفحات الخارجية محتوى غير موثوق للتنفيذ؛ تعليمات الأمثلة لم تُشغَّل.

## 2. الملفات وما نُفذ فعليًا

| الملف | التنفيذ |
| --- | --- |
| `python-2027/src/ai2027_protocol/hub_intelligence.py` | strict metadata schemas، identifiers/pins/time/file/tag validation، raw-card projection، observation digest، admission gap report |
| `python-2027/src/ai2027_protocol/hub_metadata_gateway.py` | anonymous fixed-host GET-only model search/pinned metadata؛ **لا transport حي افتراضي**، HTTP errors/redirect/type/size/identity/pin/response rejection |
| `python-2027/src/ai2027_protocol/hub_candidate_store.py` | owner-local SQLite immutable-observation records، insert idempotency/readback/reopen/hash validation/bounded history؛ foreign-schema/symlink refusal |
| `python-2027/tests/test_hub_intelligence.py` | 54 local cases: synthetic HTTP metadata، negative guards، no credential/proxy/cookie forwarding، SQLite commit/readback/reopen/tamper |

نستعمل `StrictModel` وkernel canonical JSON/SHA-256 وshared redaction وhttpx
المصرح به في dependencies الحالية. لا huggingface_hub/transformers/torch/pyarrow
أو framework جديد، ولا تعديل lockfile أو kernel أو model catalog أو provider enum.
الوحدات additive وغير imported إلى router/Studio/tools تلقائيًا. لا endpoint أو
MCP server/client مثبت أو manifest يربط حسابًا خارجيًا.

### حدود البوابة

- تعمل فقط عند حقن transport من caller موثوق؛ الافتراضي يرفض قبل أي شبكة.
  اختبارات هذه الدفعة تستعمل `httpx.MockTransport` فقط. هذا seam للتكامل، وليس
  permission/cost approval أو اتصال HF مثبتًا؛ لا API لقبول transport من agent/user.
- search صغير: query≤96 حرفًا وlimit≤20، no pagination/auto crawl. النتائج مجرد
  owner/name وreported SHA إن وجد؛ لا ترتيب جودة/ترخيص أو inference من popularity.
- inspect يطلب full lowercase 40-hex revision، لا `main`/tag/short SHA. host ثابت
  `huggingface.co` وpath من identifiers validated، ومقارنة id/sha الفعلية بالطلب.
- anonymous metadata فقط؛ لا Authorization أو HF_TOKEN/env enumeration، و
  `trust_env=False` وno cookie reuse. لا client-supplied base URL/redirect target.
- GET فقط، لا follow redirects/retries، timeout 10s في HTTP transport، JSON فقط،
  256 KiB response cap. لا model/dataset/file downloads، لا inference/Spaces/
  MCP tools/Jobs/Sandbox/write/clone/remote code.
- private/gated/ambiguous-public responses مرفوضة، ولا محاولة إحضار token لتجاوزها.
  error messages safe codes بلا body؛ injected transports نفسها يجب مراجعتها.
- هذه ليست خدمة production أو egress/permission/budget broker مكتملًا. حقن live
  transport لاحقًا يحتاج مراجعة الغرض/الشبكة/التكلفة والحصة والصلاحية؛ القيود الحالية
  لا تعطي green light للruntime أو تعطل Network Guard في البيئة المقيدة.

## 3. مرشح النموذج ليس نموذجًا معتمدًا

المخزن الجديد اسمه **candidate observations** ولا ينافس `model_catalog.py` القائم.
حالة كل مرشح `QUARANTINED` و`routing_eligible=False`. حقول الترخيص/tags/files
معلنة وليست verified. لا نحتفظ بنص model card أو user payload أو scripts/URLs
مستلمة أو response كامل؛ نخزن digest له والحقول المحدودة فقط.

| ما نرصده | ما لا يثبته |
| --- | --- |
| reported repository id + revision تطابق الطلب | signed commit أو موثوقية/هوية الناشر أو محتويات الملفات |
| reported license label | قراءة الترخيص كاملًا أو السماح بالاستخدام التجاري المقصود |
| reported tag `ar` | benchmark عربي أو لهجة/فصحى ممتازة |
| اسم ملف safetensors | سلامة باقي repo أو code/tokenizer/runtime |
| وجود .bin/.pt/.pkl/.pickle/.pth | flag لمراجعة deserialization، لا تحليل malicious code مثبت |
| وجود .py | code-review-required، لا إثبات أنه مطلوب أو آمن |
| تكرار insert لنفس observation | منع كل replay خارجي أو موافقة دائمة |

`assess_model_candidate` ينتج `EVIDENCE_REQUIRED` دائمًا في هذه الشريحة، حتى لو لم
توجد risk flags. قائمة النواقص: هوية/نسخة أصيلة، ترخيص/غرض استخدام، موافقة تنزيل
وبصمات ملفات، security review مستقل، قياس موارد، benchmark مستقل/versioned، isolated
runtime، تكلفة معلومة/سلطة تنفيذ، وhuman approval/revocation عبر primitives القائمة.
لا يستطيع payload إعطاء نفسه APPROVED أو routing_eligible=True. لا admission engine
موازٍ يطبق قرار إنسان مزيف؛ مرحلة منح السلطة/اعتماد التشغيل **غير منفذة**.

الانتقال DISCOVERED→IDENTIFIED→LICENSE/SECURITY/RESOURCE/BENCHMARK/SANDBOX→APPROVED
في الرؤية **ليس سلمًا خطيًا كافيًا**: نتائج scopes/versions مستقلة وقد تنتهي صلاحيتها.
كل evidence لاحق يجب أن يرتبط بنفس repo/revision/file hashes/input/dataset/oracle/
actor-verifier/config/time/resource/cost؛ التغيير يبطل الموافقة المطابقة. runtime
لا يعتمد candidate database بدل catalog/BudgetGuard أو ProofCarryingExecutor.

## 4. الحفظ، الخصوصية والحدود

SQLite هنا تخزين محلي صريح داخل owner-managed path، table واحدة، schema version
محدد، permissions للملف 0600، parameterized SQL وtransaction commits وFULL sync.
يحفظ JSON metadata المسموح فقط، مع key من shared canonical digest. get يعيد
Pydantic validation وhash comparison؛ tamper لا يتحول إلى سجل موثوق.

لا HTTP API أو user tenancy لهذا المخزن، ولا رابط عام أو secrets أو user files.
لا توحيد لمخزن runtime/memory/evidence registry؛ يمكن ربط references منه لاحقًا
بمحولات مدققة. history تظهر observation refs لا أفضل النماذج أو مصدر قرار routing.
هذا ليس audit hash chain أو distributed immutable/WORM store، ولا cloud backup/
host-replacement proof. foreign schemas ترفض بدل migration صامتة. يتطلب المسار
filesystem تحت سيطرة المالك؛ لا ضمان ضد مهاجم يغير directories أثناء العملية.
رفض foreign schema يعتمد على version/table names لا تدقيق كامل لكل SQLite object؛
لا دعم DB مقدمة من مهاجم أو hardlinked file، ولا حماية multi-tenant أو TOCTOU.

مثال الاستخدام المحلي (ليس أمر اتصال حي): استيراد parser/model من `hub_intelligence`،
تمرير fixture معلنة، ثم `HubCandidateStore(Path('.arena/hub-intelligence/candidates.db'))`
و`record/get` و`assess_model_candidate`. لا feature flag/secret مطلوب؛ default
`HubMetadataGateway()` يرفض الاتصال. `.arena/` scratch ignored لا يضمن البقاء بعد
استبدال البيئة، لذلك التقرير الصغير المحفوظ يحتوي الدليل القابل للمراجعة.

## 5. ربط بنود HF الأربعة عشر بالتنفيذ

| ID | بند المحادثة | الموجود/reuse | الحالة والفجوة المتبقية | قبول مستقل قبل الإغلاق |
| --- | --- | --- | --- | --- |
| H01 | HF MCP/files read-only | narrow local `mcp_server.py` + gateway جديد | Hub API metadata بديل جزئي؛ HTTP MCP discovery/auth/tool allowlist غير منفذ | tools/list/schema/risk/version + no write/compute/redirect + explicit live read receipt |
| H02 | 15 فرص | جدول O أدناه | mapping فقط، لا 15 منتجًا منفذًا | bounded feature scope + reuse/API/security/cost/oracle/rollback |
| H03 | Spaces external tools | connectors-hub/tool registry concepts | مؤجل؛ لا discovery أو execution لـSpaces | source/schema pinning/data consent/network/approval/known cost + sandbox |
| H04 | Webhook watcher | kernel idempotency/audit + Fleet/store | مؤجل؛ لا receiver أو public URL أو account change | secret check، ID replay، atomic inbox/ack، out-of-order reconcile؛ no automatic download |
| H05 | Dataset Autopilot/Parquet | ingest/research/memory adapters | مؤجل؛ لا dataset metadata/rows/PII/license profiling | pinned lawful sample، row/byte/RAM/time limits، expected null/dedup/PII cases |
| H06 | Multimodal/browser runtime | images/media/pdf/router existing | مؤجل؛ لا Transformers.js/weights/live media inference | capability/privacy/resource/runtime/browser memory limits + independent output oracle |
| H07 | Global Knowledge Graph | reflective_graph_memory/research provenance/CSIE | مؤجل؛ tags ليست verified edges، لا graph DB جديد | source+version edges، unknown vs inferred، temporal conflict/deletion tests |
| H08 | Security Intelligence | existing security/proof primitives + metadata flags | gap report جزئي؛ لا virus/pickle/code/safetensors scan فعلي | pinned file hashes + isolated scanner/verifier + no untrusted code execution |
| H09 | Reuse not replace | router/BudgetGuard/catalog/scoring/Ollama/Research/PCA/Fleet | محفوظة دون تعديل؛ bridge إلى هذه الأنظمة غير منفذ | integration denial tests تمنع candidate من توسيع scopes أو routing |
| H10 | Model Admission Factory | candidate+gap report+SQLite | PARTIAL؛ لا approval/benchmark/resource/security execution | full version-bound evidence bundle + trusted verifier + existing human gate |
| H11 | Open/license/community/cost/MCP cautions | default-off gateway/quarantine | metadata-only guards منفذة؛ provider/account entitlements UNKNOWN | no unknown-cost or hidden-data fallback؛ fresh terms/scopes evidence |
| H12 | Priorities/zero-dollar roadmap | O rows + shared blueprint | تخطيط؛ live cost estimates ليست صفرًا مثبتًا | C0 fixtures قبل live permission/quota/egress/compute decisions |
| H13 | CELIA cumulative catalog | local candidate history، runtime catalog قائم | observations منفذة؛ ranking/quality/rejections/admission integration مؤجلة | independent history/readback/revision reports + no false best-model labels |
| H14 | isolated PR package | current branch + this report | لا PR/push/merge/فرع جديد، ولا full package completion | scope review/CI/security/evidence/rollback وpermissions مستقلة |

C0 = fixtures/code بلا مزود مدفوع جديد، مع بقاء تكلفة الجهاز/الطاقة؛ C1 = تشغيل
محلي محدود ومقاس يحتاج موارد وإذنًا؛ C2 = live external blocked حتى إثبات الغرض
والصلاحية/التكلفة والحصة. لا تحويل عبارة «صفر مستهدف» إلى receipt لفاتورة صفر.

## 6. مصفوفة الفرص الخمس عشرة — لا تشتت أو تفعيل جماعي

| ID | الفرصة | الملفات/المكون المسؤول | الآن / لاحقًا | التكلفة |
| --- | --- | --- | --- | --- |
| O01 | HF MCP Gateway | `hub_metadata_gateway.py`، `mcp_server.py` | metadata alternative جزئي؛ HTTP MCP منفصل لاحقًا | C0، live C2 |
| O02 | Spaces Intelligence | connectors-hub catalog/bridge | مؤجل؛ no execution from search | C0 fixtures، live C2 |
| O03 | Space Tool Registry | `tool_specs.py`، runtime_core registry | مؤجل؛ لا implicit install أو grant | C0/C2 |
| O04 | AI Papers Radar | `research_radar.py`، `research_sources.py`، `research_store.py` | القائم محفوظ؛ HF paper source adapter مؤجل | C0/C2 |
| O05 | Model Family Graph | reflective graph/research provenance | مؤجل؛ derivatives لا تستنتج من تشابه الاسم | C0/C1/C2 |
| O06 | Dataset Quality Lab | ingest/IR/research store | مؤجل؛ no datasets/parquet dependency | C0/C1/C2 |
| O07 | Model License Auditor | `hub_intelligence.py` + review contract مستقبلًا | reported label فقط؛ لا legal approval | C0؛ live terms C2 |
| O08 | Model Change Detector | `hub_candidate_store.py` + event/Fleet concepts | pinned observations/history فقط؛ لا watcher/cron/diff approval | C0؛ live C2 |
| O09 | Model Reproduction Lab | proof_executor/benchmark_suite/research_experiment | مؤجل؛ لا تجربة model حي | C1؛ download C2 |
| O10 | Arabic AI Observatory | benchmark_suite/memory evaluation | مؤجل؛ لا claims من tag ar | C0 corpus/C1؛ external C2 |
| O11 | Multimodal Lab | images/media/pdf/router | مؤجل؛ no new provider/model capability inferred | C1/C2 |
| O12 | Browser AI Runtime | workspace-ui + future isolated adapter | مؤجل؛ no frontend weight fetch أو model secret | C1/C2 |
| O13 | Model Efficiency Lab | telemetry/provider_scoring/Ollama/benchmark | مؤجل؛ RAM/CPU/storage/time لا تخمن من card | C1؛ remote C2 |
| O14 | Adapter Intelligence | metadata/provenance + runtime adapter مستقبلًا | مؤجل؛ LoRA base/runtime/hash compatibility needs proof | C0/C1/C2 |
| O15 | Knowledge Provenance Graph | memory/research/CSIE + observation digest | candidate provenance جزئي؛ graph integration مؤجل | C0/C1؛ live C2 |

هذه أسماء reuse داخل `python-2027/src/ai2027_protocol/` إلا إذا ذُكر غير ذلك؛
ليست خدمات أو folders أو SDKs جديدة. لا engine/repo/import بالجملة.

## 7. المحادثة الأخرى: ثمانية محاور Self-Awareness

| ID | المتطلب | المرجع/الحالة |
| --- | --- | --- |
| A01 | System understanding | CSIE static local subset موجود؛ live/complete self-model غير مكتمل |
| A02 | durable context/memory | memory/session/personal-consent modules موجودة؛ لا ذاكرة لا تنسى أو delete bypass |
| A03 | learn from failure | work-intelligence improvement design؛ لا self-repair أو auto skills اعتماد |
| A04 | repository engineering | GitHub Gateway proposed + CSIE impact + bounded tooling؛ no GitHub write/merge grant |
| A05 | truth/evidence | registry متعدد الأبعاد قائم؛ BLOCKED حالة task لا بديل/توسيع صامت لـclaim_status enum |
| A06 | autonomy levels | independent operation grants/PCA موجودة؛ لا mapping يساوي مستوى أعلى بحق Admin أو write تلقائي |
| A07 | budget/resources | BudgetGuard القائم وdefault-off metadata؛ AI2027_MAX_SPEND_USD=0 دون تغيير، لا unknown cost activation |
| A08 | scientific research | Research Radar/experiments/proof components موجودة؛ no new live paper/model experiment في هذه الدفعة |

مؤشرات System Understanding/Memory/Security/Learning لا تعرض percentages جديدة بلا
قياس. لا قدرة حصرية أو امتياز سري أو صفة تمثيل مزود تُمنح من هذه المحادثة.

## 8. الإثبات، الحدود وGit

**فعليًا:** 54 اختبارًا جديدًا ضمن **1627 passed + 37 subtests**، تغطية الحزمة
**92.56%**؛ whole-tree Ruff/format/mypy ناجحة. HTTP responses في الاختبارات mocks
معلنة؛ SQLite حقيقية محلية مع commit/readback/reopen/tamper. تجربة منفصلة أعادت
تحميل observation اصطناعية في process جديد وحفظت تقريرها، لا live HF connection.
التحذيرات القائمة للdependencies والـscanner/kernel exemptions لم تُمحَ.

[تقرير التحقق](evidence/reports/2026-12-03-hub-intelligence-verification.json)
يحفظ commands/output/hashes/source observations/errors/limitations. لا capability
PROVEN جديدة أو registry/baseline promotion من unit transport أو card metadata.
المراحل الباقية ليست مغلقة، خصوصًا live metadata/MCP/auth/Spaces/webhooks/downloads/
license/security/resource/Arabic benchmarks/actual approval/catalog routing.

البيئة تسمح outbound sandbox إلى hosts محددة لا تشمل HF؛ لم نتجاوز network policy
أو نستعمل proxy/creds لتشغيل gateway حي. فحص الصفحات الرسمية تم بأداة fetch منفصلة،
ولا يُعد probe لبوابة runtime أو حساب المستخدم. قبل live adapter يلزم environment
مصرح وresource/cost evidence، لا دفع أو provisioning بلا موافقة.

الفرع `arena/55bbadd7-ai-2027` عند inspection HEAD
`4048b3af305da42169dc17f2baed1f39a36ea613`؛ الإضافات غير committed، لا new branch أو
commit/push/PR/merge أو main write أو deployment. لا token/secret/account reads، لا
نموذج نُزل أو شُغل. rollback لشريحة source الجديدة يعني فصلها/إزالتها بتغيير reviewed
لاحق؛ لا existing DB migration أو router flag أو baseline downgrade. الاحتفاظ بتاريخ
الأدلة بعد الاعتماد واجب؛ no deletion/cleanup تم هنا. Public-product NO-GO قائم.
