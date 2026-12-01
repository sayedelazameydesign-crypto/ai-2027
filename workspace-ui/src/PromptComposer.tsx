import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react';
import {
  ArrowUp,
  Cloud,
  Cpu,
  FolderGit2,
  Globe,
  Mic,
  Plus,
  Server,
  ShieldAlert,
  Slash,
  Square,
} from 'lucide-react';
import { capabilityMatrix, nameOf, type Language } from './capabilities';
import {
  extractSlashQuery,
  filterSlashCommands,
  sanitizeTaskInput,
  type SlashCommand,
} from './composerCommands';

interface SpeechRecognitionLike {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

function getSpeechRecognitionConstructor(): (new () => SpeechRecognitionLike) | null {
  if (typeof window === 'undefined') return null;
  const w = window as unknown as Record<string, unknown>;
  const ctor = w.SpeechRecognition ?? w.webkitSpeechRecognition;
  return typeof ctor === 'function' ? (ctor as new () => SpeechRecognitionLike) : null;
}

export interface PromptComposerCopy {
  taskLabel: string;
  composerPlaceholder: string;
  envLocal: string;
  envCloud: string;
  chooseProject: string;
  maxStepsShort: string;
  allowRemote: string;
  allowRemoteActive: string;
  addContext: string;
  connectorsPillOnline: string;
  connectorsPillOffline: string;
  slashCommandsTitle: string;
  slashNoMatch: string;
  voiceStart: string;
  voiceUnavailable: string;
  sendTask: string;
  stop: string;
}

export interface PromptComposerProps {
  lang: Language;
  copy: PromptComposerCopy;
  task: string;
  onTaskChange: (next: string) => void;
  projectContext: string;
  onProjectContextChange: (next: string) => void;
  maxSteps: number;
  onMaxStepsChange: (next: number) => void;
  allowRemote: boolean;
  onAllowRemoteChange: (next: boolean) => void;
  running: boolean;
  canSubmit: boolean;
  disabledInput: boolean;
  configuredConnectorsCount: number | null;
  totalConnectorsCount: number | null;
  focusTrigger?: number;
  onSubmit: () => void;
  onStop: () => void;
  onSlashCommand: (cmd: SlashCommand) => void;
  onOpenConnectors: () => void;
}

export function PromptComposer({
  lang,
  copy,
  task,
  onTaskChange,
  projectContext,
  onProjectContextChange,
  maxSteps,
  onMaxStepsChange,
  allowRemote,
  onAllowRemoteChange,
  running,
  canSubmit,
  disabledInput,
  configuredConnectorsCount,
  totalConnectorsCount,
  focusTrigger = 0,
  onSubmit,
  onStop,
  onSlashCommand,
  onOpenConnectors,
}: PromptComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const speechRef = useRef<SpeechRecognitionLike | null>(null);
  const [slashMenuPinned, setSlashMenuPinned] = useState(false);
  const [slashIndex, setSlashIndex] = useState(0);
  const [dictating, setDictating] = useState(false);

  const speechSupported = useMemo(() => getSpeechRecognitionConstructor() !== null, []);
  const slashQuery = extractSlashQuery(task);
  const slashCommands = useMemo(() => {
    if (slashQuery !== null) return filterSlashCommands(slashQuery);
    if (slashMenuPinned) return filterSlashCommands('');
    return [];
  }, [slashQuery, slashMenuPinned]);

  const slashOpen = slashQuery !== null || slashMenuPinned;

  useEffect(() => {
    setSlashIndex(0);
  }, [slashQuery, slashMenuPinned]);

  useEffect(() => {
    if (focusTrigger > 0) {
      textareaRef.current?.focus();
    }
  }, [focusTrigger]);

  const handleFormSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSlashMenuPinned(false);
    onSubmit();
  };

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (slashOpen && slashCommands.length > 0) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        setSlashIndex((current) => (current + 1) % slashCommands.length);
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        setSlashIndex((current) => (current - 1 + slashCommands.length) % slashCommands.length);
        return;
      }
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        const picked = slashCommands[slashIndex] ?? slashCommands[0];
        if (picked) {
          setSlashMenuPinned(false);
          onSlashCommand(picked);
        }
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        setSlashMenuPinned(false);
        if (slashQuery !== null) onTaskChange('');
        return;
      }
    }

    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      if (canSubmit && !running) {
        setSlashMenuPinned(false);
        onSubmit();
      }
    }
  };

  const insertStructuredTemplate = () => {
    const snippet =
      lang === 'ar'
        ? 'الهدف: \nالقيود: \nالدليل المتوقع للتحقق: '
        : 'Goal: \nConstraints: \nExpected verification evidence: ';
    onTaskChange(sanitizeTaskInput(task ? `${task}\n${snippet}` : snippet));
    window.requestAnimationFrame(() => textareaRef.current?.focus());
  };

  const toggleVoiceDictation = () => {
    const SpeechCtor = getSpeechRecognitionConstructor();
    if (!SpeechCtor) return;
    if (dictating && speechRef.current) {
      speechRef.current.stop();
      setDictating(false);
      return;
    }
    try {
      const recognition = new SpeechCtor();
      recognition.lang = lang === 'ar' ? 'ar-EG' : 'en-US';
      recognition.interimResults = false;
      recognition.maxAlternatives = 1;
      recognition.onresult = (event) => {
        const transcript = event.results?.[0]?.[0]?.transcript ?? '';
        if (transcript) {
          onTaskChange(sanitizeTaskInput(task ? `${task} ${transcript}` : transcript));
        }
      };
      recognition.onerror = () => setDictating(false);
      recognition.onend = () => setDictating(false);
      speechRef.current = recognition;
      setDictating(true);
      recognition.start();
    } catch {
      setDictating(false);
    }
  };

  return (
    <form className="manus-composer-shell" onSubmit={handleFormSubmit}>
      <div className="manus-composer-shelf">
        <button
          type="button"
          className={`manus-context-chip ${allowRemote ? 'is-cloud' : 'is-local'}`}
          onClick={() => onAllowRemoteChange(!allowRemote)}
          disabled={running}
          title={copy.allowRemote}
        >
          {allowRemote ? <Cloud size={13} /> : <Cpu size={13} />}
          <span>{allowRemote ? copy.envCloud : copy.envLocal}</span>
        </button>

        <label className="manus-project-select-wrap">
          <FolderGit2 size={13} />
          <select
            aria-label={copy.chooseProject}
            value={projectContext}
            onChange={(event) => onProjectContextChange(event.target.value)}
            disabled={running}
          >
            <option value="">{copy.chooseProject}</option>
            <option value="ai-2027">ai-2027 (root)</option>
            {capabilityMatrix.projects.map((proj) => (
              <option key={proj.id} value={proj.id}>
                {nameOf(proj, lang)} ({proj.status})
              </option>
            ))}
          </select>
        </label>

        <label className="manus-steps-select-wrap">
          <span>{copy.maxStepsShort}</span>
          <select
            aria-label={copy.maxStepsShort}
            value={maxSteps}
            onChange={(event) => onMaxStepsChange(Number(event.target.value))}
            disabled={running}
          >
            <option value={3}>3</option>
            <option value={5}>5</option>
            <option value={8}>8</option>
            <option value={12}>12</option>
          </select>
        </label>
      </div>

      <div className="manus-composer-inner">
        {slashOpen && (
          <div className="manus-slash-popover" role="listbox" aria-label={copy.slashCommandsTitle}>
            <div className="manus-slash-head">{copy.slashCommandsTitle}</div>
            {slashCommands.length === 0 ? (
              <div className="manus-slash-empty">{copy.slashNoMatch}</div>
            ) : (
              slashCommands.map((cmd, idx) => (
                <button
                  type="button"
                  role="option"
                  key={cmd.id}
                  aria-selected={idx === slashIndex}
                  className={`manus-slash-item ${idx === slashIndex ? 'is-active' : ''}`}
                  onClick={() => {
                    setSlashMenuPinned(false);
                    onSlashCommand(cmd);
                  }}
                >
                  <code dir="ltr">{cmd.trigger}</code>
                  <div className="manus-slash-copy">
                    <strong>{lang === 'ar' ? cmd.label_ar : cmd.label_en}</strong>
                    <small>{lang === 'ar' ? cmd.description_ar : cmd.description_en}</small>
                  </div>
                </button>
              ))
            )}
          </div>
        )}

        <textarea
          ref={textareaRef}
          aria-label={copy.taskLabel}
          value={task}
          onChange={(event) => onTaskChange(sanitizeTaskInput(event.target.value))}
          onKeyDown={handleKeyDown}
          placeholder={copy.composerPlaceholder}
          maxLength={16_000}
          rows={3}
          dir="auto"
          disabled={disabledInput}
        />

        {allowRemote && (
          <div className="manus-remote-consent-note">
            <ShieldAlert size={12} />
            <span>{copy.allowRemoteActive}</span>
          </div>
        )}

        <div className="manus-composer-toolbar">
          <div className="manus-toolbar-start">
            <button
              type="button"
              className="manus-circle-tool"
              onClick={insertStructuredTemplate}
              disabled={running}
              title={copy.addContext}
              aria-label={copy.addContext}
            >
              <Plus size={15} />
            </button>

            <button
              type="button"
              className="manus-connectors-capsule"
              onClick={onOpenConnectors}
              title={
                totalConnectorsCount !== null ? copy.connectorsPillOnline : copy.connectorsPillOffline
              }
            >
              <span className="capsule-dot dot-browser" aria-hidden="true">
                <Globe size={12} />
              </span>
              <span className="capsule-dot dot-hub" aria-hidden="true">
                <Server size={11} />
              </span>
              <span className="capsule-badge" dir="ltr">
                {totalConnectorsCount !== null
                  ? `${configuredConnectorsCount}/${totalConnectorsCount}`
                  : copy.connectorsPillOffline}
              </span>
            </button>
          </div>

          <div className="manus-toolbar-end">
            <button
              type="button"
              className={`manus-icon-tool ${slashMenuPinned ? 'is-active' : ''}`}
              onClick={() => setSlashMenuPinned((current) => !current)}
              title={copy.slashCommandsTitle}
              aria-label={copy.slashCommandsTitle}
            >
              <Slash size={14} />
            </button>

            <button
              type="button"
              className={`manus-icon-tool ${dictating ? 'is-recording' : ''}`}
              onClick={toggleVoiceDictation}
              disabled={!speechSupported || running}
              title={speechSupported ? copy.voiceStart : copy.voiceUnavailable}
              aria-label={speechSupported ? copy.voiceStart : copy.voiceUnavailable}
            >
              <Mic size={15} />
            </button>

            {running ? (
              <button
                type="button"
                className="manus-send-circle is-stop"
                onClick={onStop}
                title={copy.stop}
                aria-label={copy.stop}
              >
                <Square size={13} />
              </button>
            ) : (
              <button
                type="submit"
                className="manus-send-circle"
                disabled={!canSubmit}
                title={copy.sendTask}
                aria-label={copy.sendTask}
              >
                <ArrowUp size={16} />
              </button>
            )}
          </div>
        </div>
      </div>
    </form>
  );
}
