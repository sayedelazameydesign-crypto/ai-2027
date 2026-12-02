# ربط الواجهة بالواجهة الخلفية — Frontend ↔ Backend Binding

> **ملخص عربي:** الواجهة (`workspace-ui`) كانت تعمل في التطوير المحلي عبر وكيل
> Vite، لكن في الإنتاج (Netlify ثابت) لم يكن هناك وكيل فتظهر أخطاء "غير متصل".
> هذا المستند يشرح كيف تُربط الواجهة بالخلفية في البيئتين دون كسر نموذج الأمان
> same-origin، ودون بيانات وهمية.

## المعمارية

```
المتصفح (same-origin دائمًا)
   │
   ├─ /studio-api/* ──► Agent Studio  (FastAPI, :8080)  — جلسات/حالة/موافقات/موصلات
   ├─ /auth/*       ──► Agent Studio  (تسجيل دخول Google + جلسة + CSRF)
   ├─ /api/*        ──► Live Agent    (مساحة ملفات النواة, :8090)
   └─ /ops/*        ──► Command HUD   (وحدة تحكم العمليات, :8091)
```

- **التطوير المحلي:** وكيل Vite في `workspace-ui/vite.config.ts` يمرّر البادئات
  الأربعة إلى خدمات loopback (مع حقن الاعتمادات خادميًا — لا تدخل حزمة المتصفح).
- **الإنتاج (Netlify):** دالة Edge في
  `workspace-ui/netlify/edge-functions/api-proxy.mjs` تؤدي الدور نفسه عند الحافة،
  بقراءة عناوين الخلفية من متغيرات بيئة خادمية (`STUDIO_API_URL`،
  `LIVE_AGENT_API_URL`، `COMMAND_HUD_URL`). الردود تُمرَّر كما هي (بما فيها بث
  SSE وملفات تعريف الارتباط)، مع إعادة كتابة `Host`/`Origin` إلى أصل الخلفية
  كما يفعل وكيل Vite المحلي — حتى تجتاز فحوص same-origin في الخلفية.

## إعداد الواجهة (مدمج في الكود)

كل استدعاءات الخلفية في الواجهة تمر عبر دوال مساعدة في
`workspace-ui/src/integrations.ts` (`studioUrl`، `liveAgentUrl`، `opsUrl`،
`authUrl`)، وتُضبط عند البناء عبر متغيرات `VITE_*` (عناوين فقط — **ممنوع**
وضع أي توكن أو سر فيها لأنها تُضمَّن في حزمة المتصفح):

| المتغير | الافتراضي | الخلفية |
|---|---|---|
| `VITE_STUDIO_API_URL` | `/studio-api` | Agent Studio |
| `VITE_LIVE_AGENT_API_URL` | `/api` | Live Agent |
| `VITE_COMMAND_HUD_URL` | `/ops` | Command HUD |
| `VITE_AUTH_API_URL` | `/auth` | مصادقة Studio |

القيم الافتراضية تحافظ على السلوك الحالي تمامًا. القيم غير الصالحة (عناوين
ببيانات اعتماد، استعلامات، بروتوكولات غير http/https) تُرفض بخطأ واضح بدل
الاتصال بأصل خاطئ بصمت. راجع `workspace-ui/.env.example`.

## نشر الخلفية

الخلفية موجودة أصلًا في المستودع — لا حاجة لإنشائها:

1. **Render (مجاني):** مخطط `render.yaml` ينشر خدمتين: `ai-2027-studio`
   (`ai2027-py27 studio`) و`ai-2027-live-agent` (`deployment/live_server.py`).
   اضبط أسرار لوحة التحكم (`AI2027_API_TOKEN`، مفاتيح المزوّد) ولا تضعها في Git.
2. **Docker + Caddy (أحادي الأصل، موصى به للنشر العام):**
   `deployment/studio/` يخدم الواجهة والـ API من أصل واحد عبر Caddy — وهو
   البنية المقصودة عندما تُفعَّل مصادقة المتصفح (Google OIDC).
3. **Netlify:** بعد نشر الخلفية، اضبط في إعدادات الموقع:
   `STUDIO_API_URL`، `LIVE_AGENT_API_URL`، `COMMAND_HUD_URL` (عناوين عامة
   https)، ثم أعد النشر. ملف `workspace-ui/netlify.toml` يعلن البناء ودوال
   الـ Edge. إن كان مجلد أساس الموقع هو جذر المستودع، انقل `netlify.toml`
   ومجلد `netlify/` إلى الجذر وعدّل أمر البناء إلى
   `npm --prefix workspace-ui run build` والنشر إلى `workspace-ui/dist`.

## ملاحظة المصادقة (مهمة)

مصادقة المتصفح (Google OIDC + CSRF) مصممة **same-origin فقط** عمدًا
(`BrowserBoundary` في `python-2027`). لذلك:

- لا تربط الواجهة مباشرة بخلفية عبر الأصل المتقاطع (CORS) إلا بقرار أمني
  صريح ومراجعة — الوكيل same-origin هو الطريق الافتراضي.
- عند تفعيل `AI2027_BROWSER_AUTH=1` يجب أن يطابق `AI2027_PUBLIC_ORIGIN`
  أصل الخلفية الذي يراه الوكيل بعد إعادة الكتابة، وأن تكون ملفات تعريف
  الارتباط `__Host-` محفوظة عبر الوكيل (وهو ما يحدث لأن الردود تُمرَّر كما هي).

## ضمانات الصدق

- لا بيانات وهمية: إن لم تُضبط خلفية، يرد الوكيل `503 backend_not_configured`
  وتُظهر الواجهة حالة "غير متصل" — لا نجاحًا مزيفًا.
- لا أسرار في الحزمة: اختبار `api-config.test.mjs` يتحقق أن الواجهة لا تقرأ
  أي متغير `VITE_*` سوى عناوين الخلفية الأربعة.
- الاختبارات: `workspace-ui/test/api-config.test.mjs` (إعدادات الربط) و
  `workspace-ui/test/netlify-proxy.test.mjs` (توجيه الوكيل) و
  `workspace-ui/test/celia-contract.test.mjs` (العقد الأمني).

## التحقق

```bash
cd workspace-ui
npm ci
npm run typecheck
npm run build
npm test
```

ثم اختبار دخان حي: شغّل Studio (`ai2027-py27 studio --host 127.0.0.1 --port 8080`)
وواجهة التطوير (`npm run dev`)، واطلب
`http://127.0.0.1:4173/studio-api/v1/studio/status` — يجب أن يرد `200`.
