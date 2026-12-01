import { useEffect, useState } from 'react';
import { Check, LoaderCircle, ShieldAlert, X } from 'lucide-react';
import { formatApprovalNote } from './composerCommands';
import type { Language, StudioApproval } from './integrations';

const copyByLanguage = {
  ar: {
    gateTitleApprove: 'بوابة الموافقة الصريحة · تسجيل موافقة',
    gateTitleReject: 'بوابة الموافقة الصريحة · تسجيل رفض',
    gateWarning:
      'يسجّل هذا القرار حالة المراجعة في Agent Studio فقط، ولا ينفّذ أي تغيير خارجي أو كتابة عبر الموصلات؛ تبقى إجراءات Connectors Hub خاضعة لمسار التفويض المحلي المستقل.',
    connector: 'الموصل',
    operation: 'العملية المقترحة',
    digest: 'بصمة الطلب (SHA-256)',
    summary: 'ملخص المقترح',
    noteLabel: 'ملاحظة المراجع (اختيارية)',
    notePlaceholder: 'أضف سبب الموافقة أو الرفض لتوثيقه في سجل المراجعة…',
    cancel: 'إلغاء',
    confirmApprove: 'تأكيد تسجيل الموافقة',
    confirmReject: 'تأكيد تسجيل الرفض',
  },
  en: {
    gateTitleApprove: 'Explicit Approval Gate · Record approval',
    gateTitleReject: 'Explicit Approval Gate · Record rejection',
    gateWarning:
      'This records a review decision inside Agent Studio only. It never executes an external write; Connectors Hub mutations still require their separately authorized local path.',
    connector: 'Connector',
    operation: 'Proposed request',
    digest: 'Request digest (SHA-256)',
    summary: 'Proposal summary',
    noteLabel: 'Reviewer note (optional)',
    notePlaceholder: 'Document your approval or rejection rationale…',
    cancel: 'Cancel',
    confirmApprove: 'Confirm approval record',
    confirmReject: 'Confirm rejection record',
  },
} as const;

interface ApprovalGateModalProps {
  lang: Language;
  approval: StudioApproval;
  intent: 'approve' | 'reject';
  busy: boolean;
  onCancel: () => void;
  onConfirm: (sanitizedNote: string) => void;
}

export function ApprovalGateModal({
  lang,
  approval,
  intent,
  busy,
  onCancel,
  onConfirm,
}: ApprovalGateModalProps) {
  const copy = copyByLanguage[lang];
  const [note, setNote] = useState('');

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) {
        event.preventDefault();
        onCancel();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [busy, onCancel]);

  const isApprove = intent === 'approve';

  return (
    <div
      className="spatial-modal-backdrop"
      role="presentation"
      onClick={() => {
        if (!busy) onCancel();
      }}
    >
      <div
        className="spatial-modal approval-gate-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="approval-gate-title"
        dir={lang === 'ar' ? 'rtl' : 'ltr'}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="spatial-modal-head">
          <div className="spatial-modal-title-wrap">
            <span className={`approval-gate-badge ${isApprove ? 'gate-approve' : 'gate-reject'}`}>
              <ShieldAlert size={15} />
            </span>
            <h2 id="approval-gate-title">
              {isApprove ? copy.gateTitleApprove : copy.gateTitleReject}
            </h2>
          </div>
          <button
            type="button"
            className="icon-button"
            onClick={onCancel}
            disabled={busy}
            aria-label={copy.cancel}
          >
            <X size={15} />
          </button>
        </div>

        <p className="approval-gate-warning">{copy.gateWarning}</p>

        <dl className="approval-gate-facts">
          <div>
            <dt>{copy.connector}</dt>
            <dd dir="auto">{approval.connector}</dd>
          </div>
          <div>
            <dt>{copy.summary}</dt>
            <dd dir="auto">{approval.summary}</dd>
          </div>
          <div>
            <dt>{copy.operation}</dt>
            <dd>
              <code dir="ltr">
                {approval.method} {approval.path}
              </code>
            </dd>
          </div>
          <div>
            <dt>{copy.digest}</dt>
            <dd>
              <code dir="ltr">{approval.request_sha256}</code>
            </dd>
          </div>
        </dl>

        <label className="approval-gate-note">
          <span>{copy.noteLabel}</span>
          <input
            type="text"
            dir="auto"
            autoFocus
            maxLength={280}
            value={note}
            onChange={(event) => setNote(event.target.value)}
            placeholder={copy.notePlaceholder}
            disabled={busy}
          />
        </label>

        <div className="spatial-modal-actions">
          <button type="button" className="secondary-button" onClick={onCancel} disabled={busy}>
            {copy.cancel}
          </button>
          <button
            type="button"
            className={`approval-confirm-btn ${isApprove ? 'is-approve' : 'is-reject'}`}
            disabled={busy}
            onClick={() => onConfirm(formatApprovalNote(note))}
          >
            {busy ? (
              <LoaderCircle size={14} className="spin" />
            ) : isApprove ? (
              <Check size={14} />
            ) : (
              <X size={14} />
            )}
            <span>{isApprove ? copy.confirmApprove : copy.confirmReject}</span>
          </button>
        </div>
      </div>
    </div>
  );
}
