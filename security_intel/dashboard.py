"""Arabic-first truthful dashboard rendering for a FindingsBundle.

The dashboard states clearly that every item is a CANDIDATE heuristic until a
structured verification record exists. It renders only what the Finding model
holds: secret findings carry the engine's masked form, dangerous-construct
findings carry no source excerpt at all. Known test fixtures are shown as a
separate tag (exact line fingerprint), never as rejections.
"""

from __future__ import annotations

from html import escape

from .findings import FindingsBundle


def render_dashboard(bundle: FindingsBundle, *, generated_note: str = "") -> str:
    counts = bundle.count_by_status()
    total = sum(counts.values())
    by_severity: dict[int, int] = {}
    rows: list[str] = []
    for f in bundle.findings[:100]:
        by_severity[int(f.severity)] = by_severity.get(int(f.severity), 0) + 1
        rows.append(
            "<tr>"
            f"<td>{escape(f.status.value)}</td>"
            f"<td>{int(f.severity)}</td>"
            f"<td>{escape(f.scanner)}</td>"
            f"<td>{escape(f.rule_id)}</td>"
            f'<td><code>{escape(f.path)}:{f.line}</code></td>'
            f"<td>{escape(f.title)}</td>"
            f"<td>{escape(f.redacted_excerpt) or '—'}</td>"
            f"<td>{'تجهيز اختبار معروف ' + escape(f.fixture_id) if f.fixture_id else ''}</td>"
            "</tr>"
        )
    sev_summary = " · ".join(f"L{sev}×{n}" for sev, n in sorted(by_severity.items(), reverse=True))
    note = (
        f"<p>{escape(generated_note)}</p>"
        if generated_note
        else "<p>أُنتجت هذه اللوحة محليًا بفاحصات استدلالية بصفر تكلفة.</p>"
    )
    return f"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI-2027 Security Intelligence — لوحة الفحص الأمني</title>
<style>
  body {{ font-family: system-ui, sans-serif; background: #0d1117; color: #e6edf3; margin: 2rem; }}
  h1 {{ font-size: 1.5rem; }}
  .summary {{ display: flex; gap: 1rem; flex-wrap: wrap; margin: 1rem 0; }}
  .card {{ background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 1rem 1.5rem; }}
  table {{ border-collapse: collapse; width: 100%; margin-top: 1rem; }}
  td, th {{ border: 1px solid #30363d; padding: 0.4rem 0.7rem; text-align: right; font-size: 0.9rem; }}
  code {{ color: #79c0ff; }}
</style>
</head>
<body>
<h1>AI-2027 Security Intelligence — لوحة الفحص الأمني</h1>
<p>كل نتائج هذه اللوحة <strong>مرشّحة استدلالية (CANDIDATE)</strong> ولا تُعد ثغرة مثبتة
إلا بسجل تحقق منظَّم يشير إلى دليل قابل للفحص (اختبار في المستودع، أو تشغيل CI، أو مراجعة PR، أو التزام).
لا تحتوي اللوحة على أي قيمة سر: المطابقات الشبيهة بالأسرار تُعرض مُقنَّعة من المحرك المعتمد، ونتائج الأنماط الخطرة
لا تتضمن أي مقتطف من الشيفرة.</p>
{note}
<div class="summary">
  <div class="card"><strong>الإجمالي:</strong> {total}</div>
  <div class="card"><strong>مرشّحة:</strong> {counts.get("CANDIDATE", 0)}</div>
  <div class="card"><strong>مؤكدة:</strong> {counts.get("CONFIRMED", 0)}</div>
  <div class="card"><strong>مرفوضة (بعد تحقق):</strong> {counts.get("REJECTED", 0)}</div>
  <div class="card"><strong>مُعالجة:</strong> {counts.get("REMEDIATED", 0)}</div>
  <div class="card"><strong>تجهيزات اختبار معروفة (ما زالت مرشّحة):</strong> {bundle.known_fixture_count()}</div>
  <div class="card"><strong>حسب الخطورة:</strong> {escape(sev_summary)}</div>
</div>
<table>
<thead><tr><th>الحالة</th><th>الخطورة</th><th>الفاحص</th><th>القاعدة</th><th>الموقع</th><th>العنوان</th><th>قيمة مُقنَّعة</th><th>وسم</th></tr></thead>
<tbody>
{"".join(rows)}
</tbody>
</table>
<p>التكلفة: $0 — فاحصات محلية استدلالية بدون شبكة وبدون أي نموذج ذكاء اصطناعي. المنسّق محلي
(ليس تكاملًا مع Hermes)، والتوجيه جدول محلي للفاحصات (ليس توجيهًا بين نماذج).</p>
</body>
</html>
"""
