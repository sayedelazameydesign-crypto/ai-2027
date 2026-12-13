# CELIA System Intelligence Engine — CSIE

**2026-12-03 · تنفيذ محلي جزئي مثبت، وليس تأكيدًا بأن كل الرؤية اكتملت.**

طلب المالك: تأكيد وتطبيق محتوى
[المحادثة المشتركة](https://chatgpt.com/s/t_6b1139bfd44c8191ab6c149bdcb1822c).
قُرئت أجزاؤها الخمسة، والبنود 1–25 هي متطلبات التصميم هنا؛ أمثلة الأرقام والـJSON
والـdashboard والمراجع الخارجية ليست نتائج تشغيل أو تفويضًا لتفعيل حسابات.
لا ادعاء بوعي أو شعور؛ Operational Self-Model فقط.

هذه أولوية جديدة مكملة لـ[Master Blueprint](CELIA-SH-2027-MASTER-ARCHITECTURE-EXECUTION-BLUEPRINT.md)
و[Work Intelligence Addendum](CELIA-SH-2027-WORK-INTELLIGENCE-EXECUTION-ADDENDUM.md).
لم نعد كتابة الوثيقتين أو أدلتهما. رحلة PDF→Office ما زالت غير منفذة كمنتج متكامل؛
CSIE ليس بديلًا عنها أو سببًا لإعلانها مكتملة.

## 1. ما طُبق في الكود

المسار الأساسي القائم `python-2027` يستضيف الوحدة بدل إنشاء مشروع/نواة/قاعدة
قدرات جديدة في root؛ لا dependency جديدة أو `system-intelligence/` موازٍ.

| الوحدة الجديدة | مسؤوليتها المنفذة |
| --- | --- |
| `python-2027/src/ai2027_protocol/system_intelligence_models.py` | snapshot schemas: Git identity، paths، component boundaries، imports، literal routes، dependencies، reported capabilities، coverage، unknowns وdigest |
| `python-2027/src/ai2027_protocol/system_intelligence_collect.py` | Git read-only، Python AST، Python/JS manifest names، registry projection + artifact rehash، unknown component detection؛ لا exec/import لكود الهدف |
| `python-2027/src/ai2027_protocol/system_intelligence_query.py` | إجابات 20 سؤالًا محددًا، static impact، snapshot diff، consistency findings وintegrity/coverage checking |
| `python-2027/src/ai2027_protocol/system_intelligence.py` | CLI + explicit atomic snapshot persistence/load باستعمال writer الحالي |
| `python-2027/src/ai2027_protocol/system_intelligence_api.py` | opt-in standalone ASGI app، owner authentication إلزامية، snapshot queries فقط؛ لا mount في Studio |
| `python-2027/tests/test_system_intelligence.py` | 59 اختبارًا محليًا مع miniature Git oracle مستقل ومسارات رفض API/secret/symlink/tamper/unknown/diff |

نعيد استعمال `StrictModel` و`kernel2027` canonical JSON/SHA-256/time، و
`runtime_core.schema_resilience.write_checkpoint_atomic` و`install_http_boundary`.
لا Approval Engine أو hasher أو registry/freshness authority بديل. التغيير additive؛
لم نعدل `server.py` أو SessionStore أو kernel أو المخازن أو Evidence Registry أو
ملفات archive أو workflow أو lockfile. Source files الجديدة غير committed.

## 2. عقد المعرفة ومصادر الحقيقة

كل لقطة لها وقت UTC ونسخة collector وschema وHEAD/branch/dirty وحساب تغطية وdigest
لـcanonical content. الـHEAD هو الأساس المفحوص **وليس commit يحتوي هذه الإضافات**؛
البصمات في تقرير التحقق تربطها ببايتات شجرة العمل غير committed.

- الهوية: Git local checkout الذي اختاره operator. لم نقرأ remote credential URL،
  ولم نتحقق من ownership أو deployment build identity. `production=NOT_CHECKED`.
- الكود: AST في ملفات Python النشطة فقط؛ modules/symbol counts/imports/decorator
  routes static. لا code execution/import للكود المكتشف، ولا shell أو أوامر README.
- manifests: أسماء direct `[project].dependencies` وJS dependencies/devDependencies
  فقط؛ لا scripts أو tokens/URLs أو arbitrary config values. لا installed-package
  أو SBOM/vulnerability/lockfile consistency claim؛ optional groups ليست مفهرسة.
- registry: declared implementation/proof/claim/result/date/source paths تُعرض
  بأسماء `reported_*`. يعاد حساب بصمة artifact محليًا في `artifact_integrity`.
  MATCH يثبت بايتات ملف الدليل لا صحة مضمونه أو حداثة التشغيل أو نجاح اختباره الآن.
  `registry_source_sha256` يربط projection بالمصدر المقروء، ولا يمنح المصدر authority.
  rehash محصور بمراجع JSON داخل `docs/evidence/reports/`؛ registry لا يستطيع توجيهه
  لملف آخر أو URL أو مسار أسرار.
- `current_runtime=NOT_CHECKED` و`current_freshness=VALIDATOR_REQUIRED` و
  `production_approval=UNKNOWN` تبقى منفصلة؛ collector لا يعيد تنفيذ validator أو
  أوامر JSON. أُجري validator القائم كفحص هندسي صريح خارج collector وحُفظ في التقرير.
- runtime/providers/connectors/permissions/incident causes كلها UNKNOWN حيث لا
  collector/probe مصرح به. configured لا يصبح connected من اكتشاف ملف أو import.

لا percentage واحدة لـ«اتساق النظام». findings الحالية محصورة بـevidence mismatch/
unavailability وregistry unavailable وGit capture change؛ لا NLP يقارن كل README
بالحقيقة ولا freshness engine جديد. غياب findings لا يثبت خلو النظام من المشكلات.

## 3. نطاق الجرد وعدم فقد المسارات

مصدر path universe هو `git ls-files --cached --others --exclude-standard -z` في
Git root المحدد. يشمل tracked paths حتى لو حُذفت من working tree، وuntracked غير
ignored؛ لا يشمل كل ملفات القرص أو مخازن المستخدم أو خدمات cloud أو ignored state.

لكل مسار مسموح سجل واحد وتحليل معلن: `python_ast`/`manifest`/`metadata_only`/
`archive_metadata`/`not_read`. أسماء private/unsafe paths تُستبعد **قبل الفتح**
ولا تُنشر، ويسجل عددها فقط. المعادلة المطلوبة:

`len(files) + policy_excluded_paths == enumerated_paths`

- frozen `projects/*`: metadata للأسماء فقط، بلا قراءة المحتوى أو parsing أو تشغيل.
- لا قراءة `.env*`/credentials/private keys/pairing files أو `.git` أو state dirs؛
  no environment credential enumeration. لا snapshot للمحادثات/التوكنات/الـsource text.
- قراءة محتوى source/manifest/registry/artifact محدودة، regular files فقط، بـPOSIX
  `O_NOFOLLOW` وdirectory descriptors، مع رفض symlink parents وsize/change أثناء
  القراءة. لا resolve خارجي/URLs/network probe. Shared redactor يمنع credential-shaped
  metadata المعروفة؛ هذه ليست ضمان DLP لكل سر مشفر أو مستخدم متعمدًا في اسم مسار.
- الحد 30,000 Git paths، 1 MiB لكل source/evidence file، 32 MiB aggregate Python/
  manifest bytes، 50,000 structural rows. تجاوز path/row bound يفشل اللقطة كاملة؛
  file/budget/parse failure يسجل `not_read` صراحةً ولا يصير «فُحص بنجاح».
- `DISCOVERED_UNREGISTERED` يعني boundary غير مشار إليه من source paths في registry،
  وليس مشروعًا خبيثًا أو approved active service. boundary heuristic: top-level dir،
  وكل `projects/<name>` archive boundary. nested semantic subsystems لا تُكتشف كلها.
- TypeScript/JS/Deno/SQL route execution وruntime call graph وdynamic imports و
  mounted prefixes وDB tables/roles لا تزال غير محللة. literal route قد لا يكون
  HTTP route فعلًا، وقد يكون unmounted/conditional؛ لا يفيد reachability أو auth.

تؤخذ ملاحظة Git قبل/بعد capture؛ `capture_changed` يرصد تغير HEAD أو status text،
لكنه لا يجعل اللقطة filesystem transaction ولا يكتشف كل تعديل متزامن بنفس status.
توقف/ثبّت الكتابات أو استعمل frozen tree لفحص أقوى؛ لا نعلن atomic repo snapshot.

## 4. خريطة العلاقات وتحليل التأثير

كل edge = source Python path + imported module name + line +
`kind=IMPORTS / proof=STATIC_DISCOVERED`. لا CALLS/RUNTIME_OBSERVED أو صلاحية ناتجة
من import. resolver يربط modules الفريدة وفق src/package convention ويرد unresolved
للambiguous/external imports؛ absolute sys.path aliases وdynamic imports غير مكتملة.

`static_change_impact` يجمع transitive import reachability للمكون ويرشح tests من
المكونات المتأثرة. هذه **potential impact وtest candidates**، ليست قائمة أعطال
مؤكدة ولا ضمان test selection كامل. العلاقات AUTHORIZED_BY/DEPLOYED_AS/PERSISTS_TO/
ADR-to-component/causal graph تحتاج collectors/contracts إضافية؛ لم تُختلق.

`compare` يفرق بين added/removed Git path observations وchanged observations و
`content_not_compared` و`unavailable_source_paths`. ملف tracked حُذف يظل ضمن Git
universe ويصبح missing source بدل اختفائه بصمت؛ metadata-only بدون hash لا تعني
unchanged content. لا runtime diff دون probes، ولا rollback/تعديل عند اكتشاف drift.

## 5. Self-Knowledge API — منفذة كواجهة snapshot، لا Runtime API مكتملة

Factory: `create_self_knowledge_app(snapshot, owner_token=...)`. يقبل snapshot
محليًا موثوق المصدر عند bootstrap ويعيد فحص integrity؛ hash ليس authentication
لمنتِج snapshot. لا HTTP upload/refresh/file-path/probe/command/source-root input.
كل introspection/docs تحتاج owner bearer عبر boundary الحالي؛ token لا يأتي من
snapshot ولا يعود في response. لا multi-tenant/per-agent auth/SSO، ولا owner token
في browser/mobile/localStorage. لا server أو port أو deployment بدأ بهذه الدفعة.

| المسار تحت `/v1/system/self` | السلوك المنفذ/حده |
| --- | --- |
| GET /identity | Git observation/environment، لا verified production identity |
| GET /architecture | static import/route/dependency projection؛ offset/limit≤500 |
| GET /components | discovered non-archive boundaries؛ active runtime غير مفحوص |
| GET /capabilities | registry reported states + saved local artifact integrity |
| GET /limitations | collector unknowns والتغطية |
| GET /runtime | UNKNOWN، لا فحص live health |
| GET /dependencies | static projection مثل architecture، ليست installed deps |
| GET /memory | NOT_CHECKED؛ لا historical database جديدة |
| GET /evidence | reported evidence + hash observations؛ no test replay |
| GET /risks | consistency findings محددة؛ security audit NOT_CHECKED |
| POST /diagnose | known-component validation ثم root_cause UNKNOWN؛ لا causality مزعومة |
| POST /change-impact | bounded component selector؛ static potential impact فقط |
| POST /verify | saved integrity observation لقدرة محددة؛ **لا live recheck** |
| GET /unknowns | حدود المعرفة المعلنة |
| GET /questions?number=1..20 | إجابة deterministic مرتبطة باللقطة؛ UNKNOWN إجابة صحيحة عند غياب الدليل |

الـPOSTs الثلاثة read-only queries ولا dispatch/approve/write effects؛ لم نركب
router على Studio حتى لا نوسع واجهة introspection أو نكسر contract/source hashes
بلا مراجعة. دمج Studio، pagination/response/resource controls الأوسع، stable API
version، tenant/agent scopes وruntime probes تحتاج PR scope مستقل قبل نشر هذه الواجهة.

## 6. تشغيل محلي قابل للتكرار

من root بعد إعداد dependencies الحالية من lockfile، دون secret/provider/cloud:

```bash
python-2027/.venv/bin/python -m ai2027_protocol.system_intelligence snapshot \
  --root . --store .arena/csie/snapshots
python-2027/.venv/bin/python -m ai2027_protocol.system_intelligence query \
  .arena/csie/snapshots/<snapshot-digest>.json --question 1
python-2027/.venv/bin/python -m ai2027_protocol.system_intelligence impact \
  .arena/csie/snapshots/<snapshot-digest>.json --component kernel-2027
python-2027/.venv/bin/python -m ai2027_protocol.system_intelligence compare \
  .arena/csie/snapshots/<before-digest>.json .arena/csie/snapshots/<after-digest>.json
```

استبدل placeholders بالاسم الناتج الفعلي؛ لا shell commands مأخوذة من snapshot.
الـcollector لا يكتب؛ save explicit إلى owner-managed directory باستخدام atomic
writer الحالي. load يعيد schema validation وcanonical hash/coverage checks.
الاستبدال الذري ليس immutable/WORM multi-writer store أو backup أو host restore.
`.arena/` ignored scratch؛ لا تعتمد عليه للبقاء بعد استبدال sandbox أو النسخ إلى
بيئة أخرى. source والتقرير الصغير محفوظان في Git working tree؛ يُعاد توليد اللقطة
أو تصدّر إلى مخزن مصرح مستقبلاً. لا تُرفع snapshots الخام إلى public Git تلقائيًا.

## 7. التغطية الكاملة لبنود الرابط — لا ادعاء إتمام شامل

| البند | المتطلب | الحالة الحالية/ما يلزم لاحقًا |
| --- | --- | --- |
| 01 | Seven dimensions/identity | PARTIAL Git/environment؛ structural/capability observations؛ runtime/causal/evolution لا تزال unknown |
| 02 | Five truth sources/reuse | STATIC + Git + reported evidence/hash منفصلة؛ existing validator reused خارج collector؛ live sources غير مفحوصة |
| 03 | Collectors/architecture graph | PARTIAL Git/Python/API literals/manifests/registry؛ Data/Runtime/Integration live collectors غير منفذة |
| 04 | Capability truth | reported dimensions منفصلة + local integrity؛ لا credential/grant/read/write/merge أو production verification |
| 05 | Runtime intelligence | NOT_IMPLEMENTED live collection؛ telemetry القائم reusable ولا exporter جديد |
| 06 | Epistemic/time/freshness | sourced snapshots/time/unknowns؛ validator_required لا auto freshness upgrade؛ lifetime/conflict policy أوسع مؤجلة |
| 07 | Causal incidents/impact | static impact منفذ؛ incident DB/root cause UNKNOWN؛ لا استنتاج سبب من symptom أو import |
| 08 | Self-questioning | 20 deterministic queries إلى snapshot fields؛ لا LLM self-answer أو probes ضمنية |
| 09 | Self-consistency | PARTIAL hash/unavailability/capture/registry findings؛ doc/runtime/API/lockfile comparison الشامل غير منفذ |
| 10 | Digital twin | PARTIAL static snapshot/graph، لا live simulation أو physics/behavior twin |
| 11 | Safe self-evolution | DESIGN ONLY؛ no source edit/branch/push/PR/merge/auto repair من collector |
| 12 | Self-Knowledge API | owner-only opt-in snapshot API منفذ؛ runtime/history/diagnosis semantics غير مكتملة؛ Studio unmounted |
| 13 | Self-Model DB/snapshots | explicit JSON local snapshot/save/load/diff؛ no new 15-table DB أو cloud resource |
| 14 | Temporal/Decision Memory | snapshot history selectable؛ ADR paths قائمة بالأسئلة لا linked decision graph أو deploy/rollback history |
| 15 | Unknown component discovery | منفذ ضمن Git universe مع heuristic status ومصدر وتغطية؛ no auto activation |
| 16 | Self-security audits | collector safeguards وAPI auth negatives مثبتة؛ لا full permission/tenant/SSRF/escape/security audit تلقائي |
| 17 | Early warning/forecast | NOT_IMPLEMENTED؛ لا probabilities أو trend forecasts بلا samples/baseline |
| 18 | Self-Knowledge compiler | deterministic query/evidence projection منفذ؛ natural-language resolver/LLM integration مؤجل |
| 19 | Benchmark20/contradictions | 20 query contract cases + artifact tamper/diff/unknown/privacy tests؛ لا benchmark يثبت كل معرفة runtime أو production |
| 20 | Module/reuse/local storage | منفذ في primary Python package؛ shared kernel/boundary/checkpoint reuse، no new frameworks |
| 21 | Agent integration | NOT_INTEGRATED؛ لا تلقين scopes مشتركة لكل agents أو bypass للتفويض |
| 22 | Self-aware development after merge | NOT_AUTOMATED؛ لا workflow/scheduler/registry mutation؛ manual snapshots/diffs فقط |
| 23 | S1–S6 stages | S1/S2/S3 PARTIAL؛ S4 غير منفذة؛ S5 snapshot subset؛ S6 design-only؛ لا release gate مغلق |
| 24 | OTel/Google/NIST references | reading candidates فقط؛ no external standards conformance claim أو cloud purchase |
| 25 | Final self-model vision | foundation implemented، لا اكتمال كل المنصة أو وعي بشري أو ضمان root cause/production |

هذا الجدول هو تأكيد **النطاق والحالة**، لا موافقة على صحة كل وصف تاريخي في الرابط.
أي source/README date قديمة تبقى dated report؛ لا تُمحى لإظهار تناسق مصطنع.

## 8. نتائج محلية وحدود الإثبات

- 59 اختبارًا جديدًا: fixture oracle يعدد paths المتوقعة مستقلًا؛ AST لا ينفذ code
  يثير RuntimeError عمدًا؛ README وmanifest scripts وevidence commands لا تنفذ.
- يغطي الاختبار 20 سؤالًا مع مصدر/وقت/hash، NEW unregistered component، archive
  metadata-only، `.env` exclusion، traversal/symlink/size/budget/invalid registry،
  snapshot tamper، missing evidence، actual mismatch مع reported PROVEN، diff وsave/load.
- API: كل GET introspection يرفض anonymous/wrong bearer؛ POSTs ترفض anonymous
  وunknown selectors/extra command field؛ schema bounds/architecture pagination؛
  لا live network/provider/OAuth أو tenant/agent-isolation claim من ASGI fixtures.
- Final whole-tree gate: **1573 passed + 37 subtests، 92.49% coverage**، Ruff/format
  وmypy strict ناجحة. 59 ضمن 1573، وليست إضافة حسابية إليه. تحذيرا Starlette/Authlib
  deprecation باقيان؛ test pass لا يثبت readiness أو كل خصائص S1–S6.
- collector شُغّل على checkout فعلي، مع fresh-process reload/query ودليل محفوظ في
  [تقرير التحقق](evidence/reports/2026-12-03-csie-verification.json). snapshot counts
  هي observations بتاريخ capture داخل التقرير، لا source constants أو dashboard totals.

Initial corrections محفوظة: import ترتيب kernel bootstrap في test منفرد، formatting/
lint annotations للـfixture Git، وتوقع حذف tracked file في diff. تصحيح الأخير أبقى
المسار محاسبًا عليه وسجل missing source بدل إسقاطه؛ لا masking للفشل أو للحدود.

## 9. ما التالي دون توسيع الثقة أو التكلفة؟

1. مراجعة schema/threat model/pagination واختبار independent verifier خارجي أقوى؛
   typed internal-module resolution وTS/Deno/SQL inventory ثم criterion coverage جديد.
2. ربط references بـvalidator outputs موثقة/موقعة/محددة المصدر والوقت دون registry
   موازٍ؛ freshness/dependency/API/doc comparisons لكل scope بدل percentage عامة.
3. Runtime collectors opt-in ذات URLs/resources مسموحة: read-only scoped health مع
   budgets/timeouts/auth/redaction؛ لا اكتشاف credentials أو scanning عام للشبكة.
4. Incident/causal traces: direct symptom vs hypothesis vs tested root cause؛
   لا automatic remediation أو provider switch أو source edits من استنتاج.
5. Studio integration بعد auth/resource review؛ shared agent access يتطلب per-agent
   scopes لا مشاركة bearer. safe-evolution proposals تظل human-reviewed diff/PR مع
   branch/runtime isolation وrollback، ولا صلاحية Admin أو direct main merge.

التكلفة تبقى `AI2027_MAX_SPEND_USD=0` دون تغيير env. لا LLM/embedding أو cloud/
connector/accounts/paid service استُخدمت. فحص الملفات ليس منحة read لحساب متصل.
كل provisioning/read/write/push/PR/merge/production تغيير مستقل ومقيد. العمل الحالي
على `arena/55bbadd7-ai-2027`، HEAD `4048b3af305da42169dc17f2baed1f39a36ea613`،
غير committed؛ لا تغيير branch أو main أو permissions أو deployment.

Rollback لهذه الإضافة فقط: إزالة references الجديدة والوحدات/الاختبار الجديدة
بتغيير reviewed لاحق؛ لا schema migration أو بيانات مستخدم تستدعي downgrade.
لا يُحذف تاريخ الدليل بعد اعتماده؛ يسجل superseding record. لا public-product NO-GO
أُغلق ولا capability registry status رُقي بمجرد هذا التنفيذ المحلي.
