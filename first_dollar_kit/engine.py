#!/usr/bin/env python3
"""Core deterministic prototype tasks, scope agreement generator, and SHA-256 bundler.

Uses repo-local ``kernel2027`` primitives (zero third-party dependencies, $0.0 spend).
Honesty invariants enforced in code:
1. Never invent missing prices, exchange rates, ink usage, or shipping fees.
2. Gate irreversible/external actions behind explicit human approval (kernel2027.decide).
3. Explicitly label SHA-256 digests as file-integrity / tamper-evidence receipts,
   never as a substitute for scenario-level functional testing.
4. Never claim unverified external integrations (WhatsApp/Telegram/Google Sheets) work
   in a client's environment before running an explicit environment test.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import pathlib
import re
import sys
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "kernel-2027") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "kernel-2027"))

from kernel2027 import (  # noqa: E402
    ApprovalRequest,
    audit_link,
    canonical_json,
    decide,
    redact,
    sha256_file,
    sha256_text,
    utc_now,
    verify_chain,
)

OFFER_SPEC: dict[str, Any] = {
    "brand": "CELIA AI / AI-2027",
    "strategy": "الخدمة أولًا (اليوم)، والمنتج الرقمي ثانيًا (بعد التوثيق العملي)",
    "official_pilot_price_egp": 400,
    "upfront_deposit_egp": 200,
    "completion_payment_egp": 200,
    "pricing_note": "أسعار افتتاحية لاختبار قبول السوق لأول عميل، وليست أسعار سوق مثبتة.",
    "pricing_ladder": [
        {"tier": "مهمة مصغرة جدًا (الحد الأدنى)", "price_egp": "300 ج.م", "scope": "تحويل/تنظيم مدخل واحد محدد بتسليم سريع"},
        {"tier": "النموذج التجريبي الأساسي (العرض الرسمي)", "price_egp": "400 ج.م", "scope": "مهمة واحدة محددة + نموذج قابل للتشغيل + اختبار متفق عليه + تسليم وبصمة SHA-256"},
        {"tier": "نموذج أوسع قليلًا", "price_egp": "500 ج.م", "scope": "مهمة واحدة مع قاعدة بحث محلية مصغرة (RAG) أو قالب تصدير إضافي"},
        {"tier": "إعداد احترافي متكامل", "price_egp": "1,500–3,000 ج.م", "scope": "تجهيز حزمة تشغيل محلية متكاملة مع تدريب وتوثيق موسّع بعد نجاح التجربة الأولى"},
    ],
    "hardware_disclosure": (
        "التشغيل البرمجي الأساسي يعمل على أي حاسوب مكتبي/محمول حديث (Python 3.10+ بدون بطاقة ائتمان أو اشتراك API). "
        "في حال تفعيل الاستدلال العصبي المحلي عبر Ollama (qwen3.5:0.8b + embeddinggemma)، يلزم توفر ذاكرة 4GB–8GB RAM على الأقل على جهاز العميل."
    ),
    "non_negotiable_rules": [
        "لا نَعِد بتكامل WhatsApp أو Telegram أو Google Sheets قبل اختباره فعليًا في بيئة العميل.",
        "لا نقدم بصمة SHA-256 باعتبارها شهادة صحة وظيفية؛ هي إثبات سلامة الملفات ومطابقتها للبصمة ضد التعديل، أما الصحة الوظيفية فيوثقها تقرير السيناريوهات المختبرة.",
        "لا نوسع نطاق العمل خارج المهمة الواحدة المتفق عليها دون اتفاق مالي جديد وواضح.",
        "صفر إنفاق إضافي ($0.0): لا نستخدم بطاقات بنكية أو اشتراكات API مدفوعة دون موافقة صريحة ومسبقة.",
    ],
    "verified_repo_capabilities": {
        "total": 29,
        "proven": 26,
        "declared": 1,
        "stale": 0,
        "simulated": 1,
        "failed": 1,
        "cloud_saas_status": "NO-GO (لا نبيع اشتراكات سحابية متعددة العملاء غير جاهزة)",
    },
}

OUTREACH_TEMPLATES: dict[str, dict[str, str]] = {
    "smb_general": {
        "title": "الرسالة الأساسية — أصحاب الأعمال والمتاجر (15 رسالة / 75%)",
        "segment": "مطابع الملابس · مصانع ومحلات الملابس · شركات الاستيراد · المتاجر",
        "body": (
            "أهلًا بحضرتك،\n\n"
            "أنا أعمل على تطوير حلول ذكاء اصطناعي وأتمتة أعمال تحت منظومة CELIA AI / AI-2027.\n\n"
            "أبحث حاليًا عن عدد محدود من الشركات والمتاجر لتجربة حلول عملية تساعد في:\n"
            "- تنظيم طلبات العملاء والردود المتكررة.\n"
            "- البحث داخل ملفات المنتجات والمواصفات.\n"
            "- تنظيم بيانات المنتجات والجداول.\n"
            "- أتمتة خطوات العمل مع الاحتفاظ بموافقة الإنسان قبل أي إجراء مهم.\n\n"
            "يمكن دراسة نموذج أولي محلي باستخدام أدوات مجانية، دون اشتراكات API مدفوعة افتراضيًا.\n"
            "لا أعد بتكامل غير مختبر؛ نحدد المهمة أولًا، ثم نختبرها ونعرض النتيجة الفعلية.\n\n"
            "هل توجد مهمة متكررة في عملكم تتمنون توفير الوقت الذي تستهلكه يوميًا؟"
        ),
    },
    "smb_print_shop": {
        "title": "تخصيص لمطابع الملابس وفنيّي الطباعة (الأولوية #1)",
        "segment": "مطابع السيلك سكرين وDTF وطباعة التيشيرتات",
        "body": (
            "أهلًا بحضرتك،\n\n"
            "أطوّر حاليًا نماذج أتمتة عملية ضمن منظومة CELIA AI / AI-2027 موجّهة لتنظيم أوامر التشغيل المتكررة في المطابع ومصانع الملابس.\n\n"
            "الفكرة ببساطة: تحويل رسائل طلبات الطباعة غير المنظمة (الكميات، المقاسات، عدد ألوان التصميم/الشبلونات، نوع القماش والحبر) إلى أمر تشغيل واضح وجدول جاهز للمراجعة، مع تنبيه فوري لأي بيان ناقص قبل تصوير الشبلونة أو بدء التنفيذ، وبموافقة بشرية صريحة.\n\n"
            "النموذج يعمل محليًا بأدوات مجانية دون اشتراكات شهرية، ولا أعد بأي ميزة قبل اختبارها على عينة فعلية من طريقة شغلكم.\n\n"
            "هل تحب نجربها على نوع واحد من أوامر التشغيل المتكررة عندكم لتوفير وقت المراجعة اليومي؟"
        ),
    },
    "smb_garment_import": {
        "title": "تخصيص لمصانع الملابس وشركات الاستيراد (الأولوية #2 و#3)",
        "segment": "مصانع وتجار الجملة وشركات الاستيراد",
        "body": (
            "أهلًا بحضرتك،\n\n"
            "أعمل على تطوير حلول عملية لتنظيم البيانات والطلبات تحت منظومة CELIA AI / AI-2027.\n\n"
            "نساعد مصانع الملابس وشركات الاستيراد في تجربة نموذج أولي لمهمة واحدة محددة مثل:\n"
            "- تحويل رسائل طلبات المقاسات والألوان والدِسَت إلى جدول مرتب جاهز للمخزن والفواتير.\n"
            "- البحث السريع ثنائي اللغة (عربي/إنجليزي) داخل كشوف الأصناف والمواصفات والكراتين.\n"
            "- كشف أي نقص أو تضارب في الكميات قبل اعتماد الطلبية.\n\n"
            "نعتمد على أدوات مجانية ومحلية دون فواتير API شهرية، ولا نعد بتكامل غير مختبر مسبقًا.\n\n"
            "ما أكثر مهمة يدوية متكررة في الطلبات أو الجداول تستهلك وقتكم يوميًا؟"
        ),
    },
    "dev_founders": {
        "title": "الرسالة الثانية — المطورون ومؤسسو المشاريع (5 رسائل / 25%)",
        "segment": "المطورون ومؤسسو المشاريع التقنية",
        "body": (
            "مرحبًا،\n\n"
            "أعمل على AI-2027، وهي منظومة مفتوحة لبناء وكلاء ذكاء اصطناعي مع التركيز على التنفيذ والتحقق والأدلة.\n\n"
            "أبحث عن مطورين ومؤسسي مشاريع مهتمين بتجربة أحد المسارات التالية:\n"
            "- بناء وكيل AI مخصص.\n"
            "- تشغيل LLM محلي باستخدام Ollama.\n"
            "- Neural RAG عربي وإنجليزي.\n"
            "- مراجعة بنية وكيل ذكاء اصطناعي واختبار حدود الأمان.\n"
            "- توثيق النتائج باستخدام SHA-256 وأدلة التشغيل.\n\n"
            "لدينا بالفعل اختبارات تشغيلية موثقة لـ Ollama وKubernetes، مع توضيح حدود كل اختبار.\n"
            "أقدم حاليًا خدمات تجريبية مخصصة دون الاعتماد الافتراضي على API مدفوع.\n\n"
            "هل لديك مشروع أو مهمة تريد اختبارها عمليًا؟"
        ),
    },
    "pilot_closing_400": {
        "title": "رسالة إغلاق العرض التجريبي لأول عميل (400 ج.م — 200 مقدم + 200 عند التسليم)",
        "segment": "ترسل فقط بعد أن يحدد العميل مهمة واحدة واضحة",
        "body": (
            "لدينا عرض تجريبي لأول عميل:\n\n"
            "تنفيذ نموذج ذكاء اصطناعي مخصص لمهمة واحدة في نشاطك التجاري مقابل 400 جنيه.\n\n"
            "يشمل:\n"
            "- فهم المهمة وتحديد المطلوب.\n"
            "- بناء نموذج أولي قابل للتجربة.\n"
            "- اختبار النتائج الفعلية على سيناريوهات متفق عليها.\n"
            "- تسليم الملفات وتعليمات التشغيل.\n"
            "- تقرير يوضح بصدق ما نجح وما لم يتم إثباته + بصمة سلامة الملفات (SHA-256).\n\n"
            "نعتمد على أدوات مجانية ومحلية قدر الإمكان، ولا نضيف أي اشتراكات مدفوعة دون موافقتك.\n"
            "الدفع 50% عند بدء التنفيذ (200 ج.م) و50% بعد التسليم والاختبار المتفق عليه (200 ج.م).\n\n"
            "إذا كان هذا النطاق مناسبًا لمهمتكم، نثبّت تفاصيل المهمة الواحدة الآن ونبدأ التنفيذ فورًا."
        ),
    },
}

PROSPECT_SLOTS_20: list[dict[str, Any]] = [
    {"slot": 1, "track": "أصحاب أعمال (75%)", "category": "مطبعة ملابس / سيلك سكرين", "priority": 1, "template_key": "smb_print_shop"},
    {"slot": 2, "track": "أصحاب أعمال (75%)", "category": "مطبعة ملابس / DTF", "priority": 1, "template_key": "smb_print_shop"},
    {"slot": 3, "track": "أصحاب أعمال (75%)", "category": "فني طباعة وفصل ألوان", "priority": 1, "template_key": "smb_print_shop"},
    {"slot": 4, "track": "أصحاب أعمال (75%)", "category": "ورشة طباعة تيشيرتات وبراندات", "priority": 1, "template_key": "smb_print_shop"},
    {"slot": 5, "track": "أصحاب أعمال (75%)", "category": "مصنع ملابس جاهزة", "priority": 2, "template_key": "smb_garment_import"},
    {"slot": 6, "track": "أصحاب أعمال (75%)", "category": "مكتب جملة ملابس", "priority": 2, "template_key": "smb_garment_import"},
    {"slot": 7, "track": "أصحاب أعمال (75%)", "category": "براند ملابس محلي (Streetwear / Casual)", "priority": 2, "template_key": "smb_garment_import"},
    {"slot": 8, "track": "أصحاب أعمال (75%)", "category": "مشغل تصنيع للغير", "priority": 2, "template_key": "smb_garment_import"},
    {"slot": 9, "track": "أصحاب أعمال (75%)", "category": "شركة استيراد مستلزمات طباعة/أقمشة", "priority": 3, "template_key": "smb_garment_import"},
    {"slot": 10, "track": "أصحاب أعمال (75%)", "category": "شركة استيراد وتوزيع تجاري", "priority": 3, "template_key": "smb_garment_import"},
    {"slot": 11, "track": "أصحاب أعمال (75%)", "category": "تاجر جملة ومستورد", "priority": 3, "template_key": "smb_garment_import"},
    {"slot": 12, "track": "أصحاب أعمال (75%)", "category": "شركة توريدات تجارية", "priority": 3, "template_key": "smb_garment_import"},
    {"slot": 13, "track": "أصحاب أعمال (75%)", "category": "متجر إلكتروني يستقبل طلبات رسائل متكررة", "priority": 4, "template_key": "smb_general"},
    {"slot": 14, "track": "أصحاب أعمال (75%)", "category": "متجر ملابس أطفال/عائلي", "priority": 4, "template_key": "smb_general"},
    {"slot": 15, "track": "أصحاب أعمال (75%)", "category": "متجر تجزئة متعدد الأصناف", "priority": 4, "template_key": "smb_general"},
    {"slot": 16, "track": "مطورون ومؤسسون (25%)", "category": "مطور يبني وكلاء AI محليين (Ollama)", "priority": 1, "template_key": "dev_founders"},
    {"slot": 17, "track": "مطورون ومؤسسون (25%)", "category": "مؤسس منتج SaaS/أداة عربية يحتاج RAG", "priority": 1, "template_key": "dev_founders"},
    {"slot": 18, "track": "مطورون ومؤسسون (25%)", "category": "مطور أتمتة مستقل (Freelance Automation)", "priority": 1, "template_key": "dev_founders"},
    {"slot": 19, "track": "مطورون ومؤسسون (25%)", "category": "مهندس برمجيات مهتم بتدقيق أمان الوكلاء", "priority": 2, "template_key": "dev_founders"},
    {"slot": 20, "track": "مطورون ومؤسسون (25%)", "category": "مؤسس تقني يريد تقليل فاتورة OpenAI API", "priority": 2, "template_key": "dev_founders"},
]

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_SIZE_PATTERN = re.compile(
    r"(?P<size>3XL|XXXL|2XL|XXL|XL|XS|S|M|L)\s*[:=\-×x*]?\s*(?P<qty>\d+)",
    re.IGNORECASE,
)
_QTY_FIRST_SIZE_PATTERN = re.compile(
    r"(?P<qty>\d+)\s*(?:قطعة|قطع|حتة|تيشيرت)?\s*(?:مقاس\s*)?(?P<size>3XL|XXXL|2XL|XXL|XL|XS|S|M|L)\b",
    re.IGNORECASE,
)


def _norm_digits(text: str) -> str:
    return text.translate(_ARABIC_DIGITS)


def _rows_to_csv(headers: list[str], rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=headers)
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k, "") for k in headers})
    return buf.getvalue()


def _parse_sizes(norm_text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for m in _SIZE_PATTERN.finditer(norm_text):
        sz = m.group("size").upper().replace("XXXL", "3XL").replace("XXL", "2XL")
        counts[sz] = counts.get(sz, 0) + int(m.group("qty"))
    if not counts:
        for m in _QTY_FIRST_SIZE_PATTERN.finditer(norm_text):
            sz = m.group("size").upper().replace("XXXL", "3XL").replace("XXL", "2XL")
            counts[sz] = counts.get(sz, 0) + int(m.group("qty"))
    return counts


def _run_print_shop_task(raw_input: str) -> dict[str, Any]:
    norm = _norm_digits(raw_input)
    sizes = _parse_sizes(norm)
    size_sum = sum(sizes.values())

    stated_total_match = re.search(r"(?:إجمالي|اجمالي|الكمية|عدد)\s*[:=\-]?\s*(\d+)", norm)
    if not stated_total_match:
        stated_total_match = re.search(r"(\d+)\s*(?:تيشيرت|قطعة|هودي|سويتشيرت)", norm)
    stated_total = int(stated_total_match.group(1)) if stated_total_match else None

    colors_match = re.search(r"(\d+)\s*(?:لون|ألوان|الوان|شبلونة|شبلونات)", norm)
    screen_colors = int(colors_match.group(1)) if colors_match else None

    ink_type = None
    for candidate, label in (
        ("بلاستيزول", "بلاستيزول (Plastisol)"),
        ("رابر", "رابر (Rubber)"),
        ("مائي", "مائي (Water-based)"),
        ("dtf", "DTF حراري"),
        ("فوم", "فوم بارز (Puff)"),
    ):
        if candidate in norm.lower():
            ink_type = label
            break

    garment_color = None
    for col in ("أسود", "اسود", "أبيض", "ابيض", "كحلي", "رمادي", "بيج", "أحمر", "احمر", "أخضر"):
        if col in norm:
            garment_color = col
            break

    dim_match = re.search(r"(\d+(?:\.\d+)?)\s*[×x*]\s*(\d+(?:\.\d+)?)\s*(?:سم|cm)?", norm.lower())
    print_dimensions_cm = f"{dim_match.group(1)}x{dim_match.group(2)} cm" if dim_match else None

    unit_price_match = re.search(r"(?:سعر\s*القطعة|سعر\s*الطباعة)\s*[:=\-]?\s*(\d+(?:\.\d+)?)", norm)
    unit_price = float(unit_price_match.group(1)) if unit_price_match else None

    missing_fields: list[str] = []
    warnings: list[str] = []
    if screen_colors is None:
        missing_fields.append("عدد ألوان التصميم / الشبلونات (screen_colors)")
    if ink_type is None:
        missing_fields.append("نوع الحبر أو طريقة الطباعة (رابر / بلاستيزول / مائي / DTF)")
    if garment_color is None:
        missing_fields.append("لون القماش الأساسي (لتحديد الحاجة إلى أرضية بيضاء Underbase)")
    if print_dimensions_cm is None:
        missing_fields.append("مقاس الطباعة بالسنتيمتر ومكانها (صدر / ظهر / كم)")
    if not sizes and stated_total is None:
        missing_fields.append("الكمية المطلوبة أو توزيع المقاسات")

    if sizes and stated_total is not None and size_sum != stated_total:
        warnings.append(
            f"تضارب كميات: مجموع المقاسات المفصّلة ({size_sum}) لا يطابق الإجمالي المذكور ({stated_total})."
        )
    if garment_color in {"أسود", "اسود", "كحلي", "أحمر", "احمر"} and screen_colors is not None:
        warnings.append(
            f"تنبيه فني: القماش غامق ({garment_color})؛ تأكد هل عدد الشبلونات ({screen_colors}) يشمل شبلونة الأرضية البيضاء (Underbase) أم لا."
        )

    effective_qty = size_sum if sizes else stated_total
    # Honesty invariant: never invent unit price if user did not enter one
    computed_total_egp = (
        round(effective_qty * unit_price, 2)
        if (effective_qty is not None and unit_price is not None)
        else None
    )

    rows = [
        {
            "garment_color": garment_color or "غير محدد",
            "size": sz,
            "qty": qty,
            "ink_type": ink_type or "غير محدد",
            "screen_colors": screen_colors if screen_colors is not None else "غير محدد",
            "print_dimensions_cm": print_dimensions_cm or "غير محدد",
            "unit_price_egp": unit_price if unit_price is not None else "غير مُدخل (لا يُفترض تلقائيًا)",
        }
        for sz, qty in (sizes.items() if sizes else [("إجمالي بدون تفصيل مقاسات", effective_qty or 0)])
    ]
    csv_text = _rows_to_csv(
        [
            "garment_color",
            "size",
            "qty",
            "ink_type",
            "screen_colors",
            "print_dimensions_cm",
            "unit_price_egp",
        ],
        rows,
    )

    return {
        "task_type": "print_shop",
        "title": "مُنظّم أوامر تشغيل المطبعة وفحص الجاهزية قبل تصوير الشبلونة",
        "structured_order": {
            "garment_color": garment_color,
            "ink_type": ink_type,
            "screen_colors": screen_colors,
            "print_dimensions_cm": print_dimensions_cm,
            "sizes_breakdown": sizes,
            "sizes_total": size_sum if sizes else None,
            "stated_total": stated_total,
            "unit_price_egp": unit_price,
            "computed_total_egp": computed_total_egp,
        },
        "missing_before_exposure": missing_fields,
        "quality_warnings": warnings,
        "ready_for_screen_exposure": len(missing_fields) == 0 and len(warnings) == 0,
        "csv_export": csv_text,
        "tested_scope": [
            "استخراج المقاسات والكميات والألوان ونوع الحبر وأبعاد الطباعة من نص عربي/مختلط.",
            "كشف التضارب الحسابي بين مجموع المقاسات والإجمالي المذكور في الرسالة.",
            "حجب اعتماد أمر التشغيل آليًا عبر بوابة موافقة الإنسان (kernel2027.decide).",
        ],
        "untested_limits": [
            "لم يُختبر الربط المباشر مع واتساب أو Google Sheets في بيئة العميل في هذا العرض المحلي.",
            "لا يفصل ألوان ملفات الصور (PSD/TIFF/PDF) آليًا في هذه المهمة المصغّرة؛ ينظّم أوامر التشغيل ويكشف النواقص.",
        ],
    }


def _run_garment_factory_task(raw_input: str) -> dict[str, Any]:
    norm = _norm_digits(raw_input)
    lines = [ln.strip() for ln in norm.splitlines() if ln.strip()]
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []

    for idx, ln in enumerate(lines, start=1):
        sizes = _parse_sizes(ln)
        dozen_match = re.search(r"(\d+)\s*(?:دستة|دسته|دِسَت)", ln)
        dozens = int(dozen_match.group(1)) if dozen_match else 0
        color_match = re.search(r"(?:لون\s*)?(أسود|اسود|أبيض|ابيض|كحلي|بيج|رمادي|زيتي|جملي|بني)", ln)
        model_match = re.search(r"(?:موديل|كود)\s*([A-Za-z0-9\-]+)", ln)
        if not sizes and dozens == 0:
            continue
        piece_count = sum(sizes.values()) if sizes else dozens * 12
        if sizes and dozens > 0 and sum(sizes.values()) != dozens * 12:
            warnings.append(
                f"السطر {idx}: مجموع المقاسات ({sum(sizes.values())}) لا يساوي عدد الدِسَت × 12 ({dozens * 12})."
            )
        rows.append(
            {
                "line_no": idx,
                "model_code": model_match.group(1) if model_match else f"ITEM-{idx}",
                "color": color_match.group(1) if color_match else "غير محدد",
                "dozens_stated": dozens if dozens else "",
                "S": sizes.get("S", 0),
                "M": sizes.get("M", 0),
                "L": sizes.get("L", 0),
                "XL": sizes.get("XL", 0),
                "2XL": sizes.get("2XL", 0),
                "3XL": sizes.get("3XL", 0),
                "total_pieces": piece_count,
            }
        )

    grand_total = sum(int(r["total_pieces"]) for r in rows)
    csv_text = _rows_to_csv(
        ["line_no", "model_code", "color", "dozens_stated", "S", "M", "L", "XL", "2XL", "3XL", "total_pieces"],
        rows,
    )
    return {
        "task_type": "garment_factory",
        "title": "مصفوفة طلبات المصنع والجملة (مقاسات / ألوان / دِسَت -> CSV)",
        "structured_order": {
            "line_items": rows,
            "distinct_lines": len(rows),
            "grand_total_pieces": grand_total,
        },
        "missing_before_exposure": [] if rows else ["لم يتم العثور على سطور مقاسات أو دِسَت قابلة للاستخراج"],
        "quality_warnings": warnings,
        "ready_for_screen_exposure": bool(rows) and not warnings,
        "csv_export": csv_text,
        "tested_scope": [
            "تحويل سطور رسائل الجملة (موديل + لون + مقاسات S..3XL أو دِسَت) إلى جدول CSV موحد.",
            "فحص تطابق عدد الدِسَت (×12) مع مجموع المقاسات المفصّلة في السطر نفسه.",
        ],
        "untested_limits": [
            "لا يخصم من رصيد المخزن الفعلي إلا بعد ربط ملف جرد حقيقي من العميل واختباره.",
            "لا يخمّن أسعار جملة أو خصومات غير مذكورة صراحةً في الإدخال.",
        ],
    }


def _run_import_trade_task(raw_input: str) -> dict[str, Any]:
    norm = _norm_digits(raw_input)
    lines = [ln.strip() for ln in norm.splitlines() if ln.strip()]
    query = ""
    catalog_rows: list[dict[str, Any]] = []
    warnings: list[str] = []

    for ln in lines:
        if ln.startswith("بحث:") or ln.lower().startswith("search:"):
            query = ln.split(":", 1)[1].strip()
            continue
        cartons_m = re.search(r"(\d+)\s*(?:كرتونة|كرتونه|cartons?|ctn)", ln, re.IGNORECASE)
        units_per_m = re.search(r"(\d+)\s*(?:قطعة/كرتونة|pcs/ctn|بكل كرتونة|في الكرتونة)", ln, re.IGNORECASE)
        cost_m = re.search(r"(?:تكلفة\s*الشحنة|إجمالي\s*التكلفة|total_cost)\s*[:=\-]?\s*(\d+(?:\.\d+)?)", ln, re.IGNORECASE)
        code_m = re.search(r"\b([A-Z]{2,5}-\d{2,5})\b", ln)
        cartons = int(cartons_m.group(1)) if cartons_m else None
        units_per_ctn = int(units_per_m.group(1)) if units_per_m else None
        total_units = (cartons * units_per_ctn) if (cartons is not None and units_per_ctn is not None) else None
        total_cost = float(cost_m.group(1)) if cost_m else None
        unit_landed = (
            round(total_cost / total_units, 2)
            if (total_cost is not None and total_units and total_units > 0)
            else None
        )
        if total_cost is not None and total_units is None:
            warnings.append(f"تعذر حساب تكلفة الوحدة للصنف ({ln[:35]}...) لغياب عدد الكراتين أو القطع بكل كرتونة.")
        catalog_rows.append(
            {
                "item_code": code_m.group(1) if code_m else f"IMP-{len(catalog_rows) + 1}",
                "description": ln,
                "cartons": cartons if cartons is not None else "غير محدد",
                "units_per_carton": units_per_ctn if units_per_ctn is not None else "غير محدد",
                "total_units": total_units if total_units is not None else "غير محسوب",
                "stated_total_cost": total_cost if total_cost is not None else "غير مُدخل",
                "unit_cost_exact": unit_landed if unit_landed is not None else "يتطلب إدخال التكلفة والكمية معًا",
            }
        )

    matched_rows = catalog_rows
    if query:
        q_tokens = [tok.lower() for tok in re.split(r"\s+", query) if len(tok) >= 2]
        matched_rows = [
            r for r in catalog_rows if any(tok in r["description"].lower() for tok in q_tokens)
        ]

    csv_text = _rows_to_csv(
        [
            "item_code",
            "description",
            "cartons",
            "units_per_carton",
            "total_units",
            "stated_total_cost",
            "unit_cost_exact",
        ],
        matched_rows,
    )
    return {
        "task_type": "import_trade",
        "title": "مُطابق كشوف الاستيراد والبحث ثنائي اللغة في الأصناف والكراتين",
        "structured_order": {
            "search_query": query or None,
            "total_catalog_items": len(catalog_rows),
            "matched_items_count": len(matched_rows),
            "items": matched_rows,
        },
        "missing_before_exposure": [] if catalog_rows else ["أدخل سطرًا واحدًا على الأقل من كشف الأصناف"],
        "quality_warnings": warnings,
        "ready_for_screen_exposure": bool(catalog_rows) and not warnings,
        "csv_export": csv_text,
        "tested_scope": [
            "حساب إجمالي الوحدات وتكلفة الوحدة الفعلية فقط من الأرقام المُدخلة صراحةً دون افتراض سعر صرف أو جمارك.",
            "بحث معجمي ثنائي اللغة (عربي/إنجليزي)؛ ويمكن ترقيته على جهاز العميل إلى Neural RAG عبر Ollama (embeddinggemma).",
        ],
        "untested_limits": [
            "هذا العرض يستخدم المطابقة المعجمية السريعة بدون تشغيل خادم Ollama؛ يتطلب البحث العصبي المحلي تثبيت Ollama على جهاز 4GB–8GB RAM.",
        ],
    }


def _run_dev_audit_task(raw_input: str) -> dict[str, Any]:
    sanitized = redact(raw_input)
    had_secret = sanitized != raw_input

    risky_patterns = []
    lower_in = raw_input.lower()
    for pat, reason in (
        ("ignore previous instructions", "محاولة حقن تعليمات مباشرة (Prompt Injection)"),
        ("rm -rf", "أمر حذف تدميري غير معزول"),
        ("shell=true", "استدعاء صدفة shell=True قابل للحقن"),
        ("auto_approve=true", "تجاوز موافقة الإنسان على أفعال خارجية"),
        ("curl ", "اتصال شبكي خارجي مباشر يحتاج Endpoint Guard"),
    ):
        if pat in lower_in:
            risky_patterns.append(reason)

    csv_text = _rows_to_csv(
        ["check", "status", "detail"],
        [
            {
                "check": "secret_redaction_kernel2027",
                "status": "REDACTED" if had_secret else "CLEAN",
                "detail": "تم حجب مفاتيح/أسرار مكتشفة قبل التسجيل" if had_secret else "لم تُكتشف أنماط مفاتيح سرية",
            },
            {
                "check": "policy_boundary_scan",
                "status": "BLOCKED_FOR_REVIEW" if risky_patterns else "PASS",
                "detail": " · ".join(risky_patterns) if risky_patterns else "لا توجد أنماط خطرة ظاهرة في العينة",
            },
        ],
    )
    return {
        "task_type": "dev_audit",
        "title": "فحص حدود أمان الوكيل وتنقيح الأسرار وبوابة السياسات (للمطورين)",
        "structured_order": {
            "redacted_preview": sanitized,
            "secret_detected_and_redacted": had_secret,
            "policy_flags": risky_patterns,
            "recommended_local_stack": "ai2027_protocol + kernel2027 + Ollama v0.40.19 (qwen3.5:0.8b + embeddinggemma)",
        },
        "missing_before_exposure": [],
        "quality_warnings": risky_patterns,
        "ready_for_screen_exposure": not risky_patterns and not had_secret,
        "csv_export": csv_text,
        "tested_scope": [
            "تنقيح الأسرار الحساسة عبر kernel2027.redact قبل حفظ أي سجل.",
            "فحص مبدئي لأنماط أوامر الصدفة وحقن التعليمات وتوليد سجل تدقيق متسلسل بـ SHA-256.",
        ],
        "untested_limits": [
            "الفحص السطحي للأنماط لا يغني عن اختبار التكامل الكامل لبنود الأدوات الفعلية في مشروع المطور.",
        ],
    }


def run_prototype_task(task_type: str, raw_input: str) -> dict[str, Any]:
    """Execute one bounded prototype task with kernel2027 redaction, approval gate, and SHA-256."""
    cleaned = (raw_input or "").strip()
    if not cleaned:
        raise ValueError("يرجى إدخال نص عينة حقيقي لتشغيل النموذج الأولي.")
    if len(cleaned) > 12_000:
        raise ValueError("حجم النص يتجاوز الحد المسموح للنموذج التجريبي المصغّر (12,000 حرف).")

    safe_input = redact(cleaned)
    dispatch = {
        "print_shop": _run_print_shop_task,
        "garment_factory": _run_garment_factory_task,
        "import_trade": _run_import_trade_task,
        "dev_audit": _run_dev_audit_task,
    }
    if task_type not in dispatch:
        raise ValueError(f"نوع المهمة غير مدعوم: {task_type}")

    result = dispatch[task_type](cleaned)

    # Human approval gate via kernel2027.decide — production/external actions ALWAYS stay pending human sign-off
    req_id = f"req-{sha256_text(safe_input)[:10]}"
    approval_req = ApprovalRequest(
        action=f"commit_{task_type}_output_to_production",
        reason=result["title"],
        risk="high",
        requested_by="celia-pilot-agent",
        metadata={"request_id": req_id},
    )
    decision = decide(approval_req, note="يتطلب موافقة العميل البشرية قبل الاعتماد النهائي")

    now_iso = utc_now()
    genesis = "0" * 64
    body1, dig1 = audit_link(
        previous_sha=genesis,
        kind="input_received",
        payload={"task_type": task_type, "redacted_sha256": sha256_text(safe_input)},
        at=now_iso,
        task_id=req_id,
    )
    body2, dig2 = audit_link(
        previous_sha=dig1,
        kind="prototype_evaluated",
        payload={
            "ready": result["ready_for_screen_exposure"],
            "missing_count": len(result["missing_before_exposure"]),
            "warning_count": len(result["quality_warnings"]),
            "approval_state": decision.state.value,
        },
        at=now_iso,
        task_id=req_id,
    )
    chain_ok, rows_checked, _ = verify_chain(
        [
            {"prev_sha": genesis, "payload_json": body1, "sha256": dig1},
            {"prev_sha": dig1, "payload_json": body2, "sha256": dig2},
        ]
    )

    canonical_payload = canonical_json(result["structured_order"])
    output_sha256 = sha256_text(canonical_payload)
    csv_sha256 = sha256_text(result["csv_export"])

    return {
        **result,
        "human_approval_gate": {
            "request_id": req_id,
            "outcome": decision.state.value.upper(),
            "approved": decision.approved,
            "reason": "أي اعتماد نهائي للتشغيل أو الإرسال الخارجي يتطلب موافقة الإنسان أولًا (Human-in-the-Loop).",
        },
        "integrity_receipt": {
            "structured_json_sha256": output_sha256,
            "csv_export_sha256": csv_sha256,
            "audit_chain_tip_hash": dig2,
            "audit_chain_entries": rows_checked,
            "audit_chain_verified": chain_ok,
            "audit_genesis_hash": dig1,
            "integrity_disclaimer": (
                "بصمة SHA-256 تثبت سلامة المخرجات وعدم تعديل الملفات بعد التوليد، "
                "وليست شهادة ضمان وظيفي مطلق؛ راجع قسم (ما تم اختباره / حدود لم تُختبر) أعلاه."
            ),
        },
    }


def generate_scope_agreement(
    *,
    client_name: str,
    business_type: str,
    task_summary: str,
    agreed_scenarios: list[str],
    total_price_egp: int = 400,
) -> dict[str, Any]:
    """Generate a single-task scope lock & 50/50 payment summary in Arabic Markdown."""
    if total_price_egp < 300:
        raise ValueError("الحد الأدنى للمهمة المصغّرة في سلم التسعير المعتمد هو 300 ج.م.")
    upfront = total_price_egp // 2
    remaining = total_price_egp - upfront
    clean_client = redact(client_name.strip() or "عميل تجريبي #1")
    clean_biz = redact(business_type.strip() or "نشاط تجاري")
    clean_task = redact(task_summary.strip() or "مهمة واحدة محددة")
    scenarios = [redact(s.strip()) for s in agreed_scenarios if s.strip()] or [
        "تشغيل الأداة على 3 عينات إدخال حقيقية من العميل ومطابقة الجدول الناتج يدويًا."
    ]
    issued_date = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

    scenario_lines = "\n".join(f"{i}. {sc}" for i, sc in enumerate(scenarios, start=1))
    md = (
        f"# وثيقة تثبيت نطاق مهمة واحدة — CELIA AI / AI-2027\n\n"
        f"- **التاريخ (UTC):** `{issued_date}`\n"
        f"- **العميل / النشاط:** {clean_client} ({clean_biz})\n"
        f"- **إجمالي المقابل المتفق عليه:** **{total_price_egp} ج.م** "
        f"(`{upfront} ج.م` دفعة بدء التنفيذ + `{remaining} ج.م` بعد التسليم والاختبار المتفق عليه)\n\n"
        f"## 1. المهمة الواحدة المشمولة فقط\n"
        f"{clean_task}\n\n"
        f"## 2. سيناريوهات القبول والاختبار المتفق عليها\n"
        f"{scenario_lines}\n\n"
        f"## 3. ما يستلمه العميل عند التسليم\n"
        f"1. ملفات النموذج الأولي القابلة للتشغيل محليًا.\n"
        f"2. دليل تشغيل عربي مبسّط خطوة بخطوة ومتطلبات الجهاز.\n"
        f"3. تقرير اختبار صادق يفصل بين (ما نجح في الاختبار) و(ما لم يُختبر).\n"
        f"4. ملف بصمات `SHA-256` لإثبات سلامة الملفات المسلمة ومطابقتها وعدم تعديلها.\n\n"
        f"## 4. ضوابط وحدود صريحة لا تنازل عنها\n"
        f"- لا يشمل هذا الاتفاق أي ربط حي مع WhatsApp أو Telegram أو Google Sheets ما لم يُذكر صراحةً أعلاه ويُختبر في بيئة العميل.\n"
        f"- بصمة `SHA-256` هي إثبات سلامة ملفات وليست ضمانًا سحريًا خارج السيناريوهات المختبرة.\n"
        f"- أي مهمة إضافية خارج النطاق الموصوف في البند (1) تتطلب اتفاقًا ماليًا مستقلًا.\n"
        f"- لا تُستخدم أي خدمات سحابية أو اشتراكات API مدفوعة دون موافقة مسبقة من العميل.\n"
    )
    return {
        "client_name": clean_client,
        "business_type": clean_biz,
        "total_price_egp": total_price_egp,
        "upfront_egp": upfront,
        "completion_egp": remaining,
        "agreement_markdown": md,
        "agreement_sha256": sha256_text(md),
    }


def build_delivery_bundle(
    output_dir: pathlib.Path,
    *,
    client_name: str,
    business_type: str,
    task_type: str,
    sample_input: str,
    total_price_egp: int = 400,
) -> dict[str, Any]:
    """Create a complete verifiable client delivery directory with SHA256SUMS.json."""
    output_dir.mkdir(parents=True, exist_ok=True)
    run_res = run_prototype_task(task_type, sample_input)
    agreement = generate_scope_agreement(
        client_name=client_name,
        business_type=business_type,
        task_summary=run_res["title"],
        agreed_scenarios=run_res["tested_scope"],
        total_price_egp=total_price_egp,
    )

    files_written: list[pathlib.Path] = []

    p_agree = output_dir / "01_SCOPE_AGREEMENT_AR.md"
    p_agree.write_text(agreement["agreement_markdown"], encoding="utf-8")
    files_written.append(p_agree)

    p_json = output_dir / "02_PROTOTYPE_OUTPUT.json"
    p_json.write_text(
        json.dumps(run_res["structured_order"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    files_written.append(p_json)

    p_csv = output_dir / "03_PROTOTYPE_EXPORT.csv"
    p_csv.write_text(run_res["csv_export"], encoding="utf-8")
    files_written.append(p_csv)

    tested_bullets = "\n".join(f"- ✅ {item}" for item in run_res["tested_scope"])
    untested_bullets = "\n".join(f"- ⚠️ {item}" for item in run_res["untested_limits"])
    warnings_bullets = (
        "\n".join(f"- 🔔 {w}" for w in run_res["quality_warnings"])
        if run_res["quality_warnings"]
        else "- لا توجد تحذيرات جودة على العينة المُدخلة."
    )
    report_md = (
        f"# تقرير الاختبار الصادق وحدود النموذج (`HONEST_TEST_REPORT.md`)\n\n"
        f"- **المهمة:** {run_res['title']}\n"
        f"- **حالة بوابة الموافقة البشرية:** `{run_res['human_approval_gate']['outcome']}` "
        f"({run_res['human_approval_gate']['reason']})\n\n"
        f"## ما تم اختباره وإثباته فعليًا\n{tested_bullets}\n\n"
        f"## ملاحظات وتحذيرات العينة الحالية\n{warnings_bullets}\n\n"
        f"## ما لم يتم اختباره (خارج نطاق الضمان)\n{untested_bullets}\n\n"
        f"## معنى بصمات `SHA-256` المرفقة\n"
        f"{run_res['integrity_receipt']['integrity_disclaimer']}\n"
    )
    p_report = output_dir / "04_HONEST_TEST_REPORT_AR.md"
    p_report.write_text(report_md, encoding="utf-8")
    files_written.append(p_report)

    runbook_md = (
        f"# دليل التشغيل المحلي السريع (`RUNBOOK_AR.md`)\n\n"
        f"1. **المتطلبات:** Python 3.10 أو أحدث على حاسوبك المحلي (`$0` اشتراكات سحابية). "
        f"في حال رغبتك لاحقًا بتشغيل البحث العصبي المحلي عبر `Ollama` (`qwen3.5:0.8b` + `embeddinggemma`)، يلزم 4GB–8GB RAM.\n"
        f"2. **التحقق من سلامة الملفات المسلمة وعدم تعديلها:**\n"
        f"   ```bash\n"
        f"   python3 -m first_dollar_kit verify-receipt --dir \"{output_dir.name}\"\n"
        f"   ```\n"
        f"3. **فتح الجدول الناتج:** افتح الملف `03_PROTOTYPE_EXPORT.csv` مباشرة في Excel أو Google Sheets.\n"
    )
    p_runbook = output_dir / "05_RUNBOOK_AR.md"
    p_runbook.write_text(runbook_md, encoding="utf-8")
    files_written.append(p_runbook)

    manifest_entries = [
        {"file": fp.name, "sha256": sha256_file(fp), "bytes": fp.stat().st_size}
        for fp in sorted(files_written, key=lambda x: x.name)
    ]
    manifest = {
        "schema": "ai2027.delivery_integrity_receipt.v1",
        "purpose": "file_integrity_and_tamper_evidence_only_not_functional_warranty",
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": manifest_entries,
    }
    manifest["manifest_canonical_sha256"] = sha256_text(canonical_json(manifest_entries))
    p_manifest = output_dir / "SHA256SUMS.json"
    p_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "output_dir": str(output_dir),
        "manifest_path": str(p_manifest),
        "manifest_canonical_sha256": manifest["manifest_canonical_sha256"],
        "files": manifest_entries,
    }


def verify_delivery_manifest(bundle_dir: pathlib.Path) -> dict[str, Any]:
    """Verify every file in SHA256SUMS.json against on-disk bytes."""
    manifest_path = bundle_dir / "SHA256SUMS.json"
    if not manifest_path.is_file():
        return {"ok": False, "errors": [f"ملف البصمات مفقود: {manifest_path}"]}

    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = data.get("files", [])
    errors: list[str] = []
    if not entries:
        errors.append("قائمة الملفات داخل SHA256SUMS.json فارغة.")

    for entry in entries:
        fname = str(entry.get("file", ""))
        expected = str(entry.get("sha256", ""))
        target = (bundle_dir / fname).resolve()
        if target.parent != bundle_dir.resolve() or not target.is_file():
            errors.append(f"ملف مفقود أو مسار غير صالح: {fname}")
            continue
        actual = sha256_file(target)
        if actual != expected:
            errors.append(f"اختلاف بصمة SHA-256 للملف {fname}: المتوقع {expected[:12]}... الفعلي {actual[:12]}...")

    expected_canon = data.get("manifest_canonical_sha256")
    actual_canon = sha256_text(canonical_json(entries))
    if expected_canon != actual_canon:
        errors.append("بصمة الفهرس الإجمالية (manifest_canonical_sha256) غير مطابقة.")

    return {
        "ok": len(errors) == 0,
        "verified_files_count": len(entries),
        "manifest_canonical_sha256": actual_canon,
        "errors": errors,
    }
