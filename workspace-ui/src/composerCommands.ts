import { isHonestNoAction, type CapabilityStatus, type Language } from './capabilities';

export type QuickCardId = 'website' | 'slides' | 'research' | 'video' | 'explore';

export interface HeroQuickCard {
  id: QuickCardId;
  label_en: string;
  label_ar: string;
  status: CapabilityStatus;
  accent: string;
  /**
   * Prompt template inserted into the composer ONLY for implemented/partial capabilities.
   * Must remain null whenever `isHonestNoAction(status)` is true (planned/unavailable/blocked).
   */
  prompt_en: string | null;
  prompt_ar: string | null;
  honestNotice_en?: string;
  honestNotice_ar?: string;
}

export const HERO_QUICK_CARDS: readonly HeroQuickCard[] = [
  {
    id: 'website',
    label_en: 'Build a website',
    label_ar: 'بناء موقع أو واجهة',
    status: 'partial',
    accent: '#4f8ff7',
    prompt_en:
      'Design and verify a clean, accessible web interface specification with explicit component boundaries and evidence checks: ',
    prompt_ar:
      'صمّم وحقّق مواصفة واجهة ويب نظيفة وقابلة للوصول مع حدود مكونات واضحة وفحوصات تحقق: ',
  },
  {
    id: 'slides',
    label_en: 'Create slides',
    label_ar: 'إنشاء عرض تقديمي',
    status: 'planned',
    accent: '#e2645a',
    prompt_en: null,
    prompt_ar: null,
    honestNotice_en:
      'Slide deck generation is marked Planned (Phase 6) in capabilities.json — no live presentation exporter is connected yet.',
    honestNotice_ar:
      'توليد العروض التقديمية مصنّف «مخطّط» (المرحلة 6) في خريطة القدرات capabilities.json — لا يوجد مصدّر عروض حي متصل بعد.',
  },
  {
    id: 'research',
    label_en: 'Research a topic',
    label_ar: 'بحث وتوثيق بالأدلة',
    status: 'implemented',
    accent: '#6bc453',
    prompt_en:
      'Research the following topic through Agent Studio and produce a structured, evidence-backed summary with verifiable artifacts: ',
    prompt_ar:
      'ابحث في الموضوع التالي عبر Agent Studio وقدّم ملخصًا منظمًا مدعومًا بالأدلة والمخرجات القابلة للتحقق: ',
  },
  {
    id: 'video',
    label_en: 'Make a video',
    label_ar: 'إنتاج فيديو',
    status: 'planned',
    accent: '#d8a33a',
    prompt_en: null,
    prompt_ar: null,
    honestNotice_en:
      'Video generation is marked Planned (Phase 6) in capabilities.json — no live media pipeline is wired yet.',
    honestNotice_ar:
      'إنتاج الفيديو مصنّف «مخطّط» (المرحلة 6) في خريطة القدرات capabilities.json — لا يوجد خط معالجة وسائط حي متصل بعد.',
  },
  {
    id: 'explore',
    label_en: 'Explore more',
    label_ar: 'استكشاف القدرات',
    status: 'implemented',
    accent: '#9ca3af',
    prompt_en: null,
    prompt_ar: null,
  },
] as const;

export type SlashCommandKind = 'prompt' | 'mode-kernel' | 'nav-connectors' | 'nav-projects' | 'open-approvals';

export interface SlashCommand {
  id: string;
  trigger: string;
  label_en: string;
  label_ar: string;
  description_en: string;
  description_ar: string;
  kind: SlashCommandKind;
  template_en?: string;
  template_ar?: string;
}

export const SLASH_COMMANDS: readonly SlashCommand[] = [
  {
    id: 'research',
    trigger: '/research',
    label_en: 'Evidence-backed research',
    label_ar: 'بحث موثّق بالأدلة',
    description_en: 'Prepare a structured Agent Studio research task',
    description_ar: 'تجهيز مهمة بحث وتحقق منظمة عبر Agent Studio',
    kind: 'prompt',
    template_en: 'Investigate and verify with concrete evidence: ',
    template_ar: 'افحص وحقّق بالأدلة الملموسة في: ',
  },
  {
    id: 'audit',
    trigger: '/audit',
    label_en: 'Repository & policy audit',
    label_ar: 'تدقيق المستودع والسياسات',
    description_en: 'Prepare an evidence-first audit task',
    description_ar: 'تجهيز مهمة تدقيق وفحص حواجز الأمان',
    kind: 'prompt',
    template_en: 'Audit the target module for policy compliance, edge cases, and verifiable outputs: ',
    template_ar: 'دقّق الوحدة المستهدفة للتحقق من الامتثال للسياسات والحالات الحدية والمخرجات الموثّقة: ',
  },
  {
    id: 'plan',
    trigger: '/plan',
    label_en: 'Step-by-step execution plan',
    label_ar: 'خطة تنفيذ مرحلية',
    description_en: 'Draft a bounded multi-step execution plan',
    description_ar: 'صياغة خطة تنفيذ مرحلية محددة الخطوات',
    kind: 'prompt',
    template_en: 'Produce a bounded, verifiable execution plan for: ',
    template_ar: 'أعدّ خطة تنفيذ مرحلية قابلة للتحقق لـ: ',
  },
  {
    id: 'kernel',
    trigger: '/kernel',
    label_en: 'Switch to Local Kernel sandbox',
    label_ar: 'التحويل إلى النواة المحلية (Live Agent)',
    description_en: 'Open deterministic zero-dependency local sandbox execution',
    description_ar: 'فتح التنفيذ الحتمي المعزول عبر النواة المحلية',
    kind: 'mode-kernel',
  },
  {
    id: 'connectors',
    trigger: '/connectors',
    label_en: 'Inspect Connectors Hub catalog',
    label_ar: 'فحص كتالوج الموصلات (Connectors Hub)',
    description_en: 'View read-only connector configuration status',
    description_ar: 'عرض حالة تهيئة الموصلات الفعلية دون ادعاء اتصال حي',
    kind: 'nav-connectors',
  },
  {
    id: 'approvals',
    trigger: '/approvals',
    label_en: 'Review pending approvals',
    label_ar: 'مراجعة الموافقات المعلّقة',
    description_en: 'Open the human-in-the-loop Approval Gate panel',
    description_ar: 'فتح لوحة بوابة الموافقات البشرية للمقترحات المعلّقة',
    kind: 'open-approvals',
  },
] as const;

// Strip ASCII control chars (except \t, \n, \r) and bidirectional override chars (Trojan Source).
const UNSAFE_CONTROL_CHARS_RE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F\u202A-\u202E\u2066-\u2069]/g;

export function sanitizeTaskInput(raw: string, maxLength = 16_000): string {
  return raw.replace(UNSAFE_CONTROL_CHARS_RE, '').slice(0, maxLength);
}

export function formatApprovalNote(raw: string): string {
  const cleaned = sanitizeTaskInput(raw, 280).trim();
  return cleaned || 'Reviewed in CELIA.SH workspace UI';
}

/**
 * Returns the active slash query (without leading `/`) when the composer starts
 * with `/` on a single token (e.g. `/` -> `""`, `/re` -> `"re"`), else `null`.
 */
export function extractSlashQuery(input: string): string | null {
  const trimmedStart = input.replace(/^\s+/, '');
  if (!trimmedStart.startsWith('/')) return null;
  const body = trimmedStart.slice(1);
  if (/\s/.test(body)) return null;
  return body.toLowerCase();
}

export function filterSlashCommands(query: string): SlashCommand[] {
  const normalized = query.trim().toLowerCase().replace(/^\//, '');
  if (!normalized) return [...SLASH_COMMANDS];
  return SLASH_COMMANDS.filter(
    (cmd) =>
      cmd.id.toLowerCase().includes(normalized) ||
      cmd.trigger.toLowerCase().includes(normalized) ||
      cmd.label_en.toLowerCase().includes(normalized) ||
      cmd.label_ar.includes(normalized),
  );
}

export function resolveQuickCardSelection(
  card: HeroQuickCard,
  lang: Language,
): { kind: 'prompt'; text: string } | { kind: 'explore' } | { kind: 'planned-notice'; message: string } {
  if (card.id === 'explore') {
    return { kind: 'explore' };
  }
  if (isHonestNoAction(card.status)) {
    return {
      kind: 'planned-notice',
      message:
        (lang === 'ar' ? card.honestNotice_ar : card.honestNotice_en) ??
        (lang === 'ar' ? 'هذه الميزة مخطّطة ولم تُوصَّل بعد.' : 'This capability is planned and not wired yet.'),
    };
  }
  const text = lang === 'ar' ? card.prompt_ar : card.prompt_en;
  return { kind: 'prompt', text: text ?? '' };
}
