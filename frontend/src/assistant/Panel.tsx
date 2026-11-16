import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import type { ApiError } from '../api/client';
import SafeText from '../components/SafeText';
import RecommendationCards from '../advisor/RecommendationCards';
import { useAssistant, type AssistantMessage } from './AssistantContext';
import type { AssistantAction, AssistantSource } from './sse';
import SupportForm from './SupportForm';

/**
 * Non-modal help assistant panel (Req 24.2–24.7, 26.8, 27.3, 27.7, 28.11).
 *
 * - Focus moves to the message input when the panel opens; Escape or the close
 *   control closes it and the parent returns focus to the launcher. While the panel is
 *   shown, Escape also works from the launcher or with no element focused (a document
 *   listener); Escape aimed at anything else (another dialog, a menu) is left alone.
 * - When not shown (closed or minimised) the root is `display: none` (Tailwind `hidden`,
 *   not just the `hidden` attribute, which the `flex` utility would override), so it
 *   takes no pointer or keyboard input.
 * - Message text is rendered with SafeText only, so markup shows literally. The only
 *   clickable items in a reply are its actions (buttons) and source references (links).
 * - One polite live region announces each finished reply once; streamed tokens are not announced.
 * - The AI notice and privacy link sit above the input, outside the scrolling message list.
 */

export const SUPPORT_ACTION_ID = 'contact_support';
const SUPPORT_ROUTE = '/support';
const UNAVAILABLE = 'The assistant is temporarily unavailable. Please try again.';

export type PanelView = 'chat' | 'support';

/** Text for the full-page layout of the Assistant view (`/assistant`). Its presence selects that layout. */
export interface PagePanelCopy {
  /** Accessible name of the conversation region. */
  regionLabel: string;
  /** Accessible name of the message input, for example "Message <Assistant_Name>". */
  inputLabel: string;
  placeholder: string;
  /** Shown in the chat log while there are no messages. */
  greeting: string;
}

export interface PanelProps {
  id: string;
  /** Shown (open and not minimised). The page layout is always shown, so its caller passes true. */
  visible: boolean;
  view: PanelView;
  onViewChange: (view: PanelView) => void;
  /** Close the panel and return focus to the launcher. */
  onClose: () => void;
  /** Minimise the panel and return focus to the launcher. */
  onMinimise: () => void;
  /** Full-page layout: no floating frame, no header or Escape close, and no focus move on open. */
  page?: PagePanelCopy;
}

/** In-app routes only: one leading slash, no protocol-relative or backslash tricks. */
export function isSafeRoute(route: string | undefined): route is string {
  return typeof route === 'string' && route.startsWith('/') && !route.startsWith('//') && !route.includes('\\');
}

function isSupportAction(action: AssistantAction): boolean {
  return action.id === SUPPORT_ACTION_ID || action.route === SUPPORT_ROUTE;
}

function bodyField(detail: unknown, key: string): unknown {
  return detail && typeof detail === 'object' && !Array.isArray(detail) ? (detail as Record<string, unknown>)[key] : undefined;
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

/** User-facing text for a send error; the typed text has already been put back in the input. */
export function errorText(err: ApiError): string {
  const serverMessage = typeof bodyField(err.detail, 'message') === 'string' ? (bodyField(err.detail, 'message') as string) : '';
  if (err.status === 422) {
    const max = bodyField(err.detail, 'max_chars');
    if (err.code === 'message_too_long' || typeof max === 'number') {
      return typeof max === 'number'
        ? `Your message is too long. The maximum is ${max.toLocaleString('en-GB')} characters.`
        : serverMessage || 'Your message is too long.';
    }
    return serverMessage || 'Type a message before sending.';
  }
  if (err.status === 429) {
    const at = bodyField(err.detail, 'available_at');
    if (typeof at === 'string') {
      const when = new Date(at);
      if (!Number.isNaN(when.getTime())) {
        return `The assistant is busy right now. It is available again at ${when.toISOString().slice(0, 16).replace('T', ' ')} UTC.`;
      }
    }
    if (serverMessage) return serverMessage;
    return err.retryAfter ? `Too many messages. Try again in ${plural(err.retryAfter, 'second')}.` : 'Too many messages. Try again later.';
  }
  return UNAVAILABLE;
}

const finished = (m: AssistantMessage) => m.role === 'assistant' && (m.status === 'done' || m.status === 'fallback');

const focusRing = 'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-1';

export default function Panel({ id, visible, view, onViewChange, onClose, onMinimise, page }: PanelProps) {
  const { messages, draft, setDraft, pending, error, send, conversation } = useAssistant();
  const navigate = useNavigate();
  const uid = useId();
  const pageMode = page !== undefined;
  const titleId = `${uid}-title`;
  const inputId = `${uid}-input`;
  const noticeId = `${uid}-notice`;

  const panelRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const listEndRef = useRef<HTMLDivElement>(null);
  const [announcement, setAnnouncement] = useState('');
  // Replies already finished when the panel mounted are not announced again.
  const announcedRef = useRef<Set<string> | null>(null);
  if (announcedRef.current === null) announcedRef.current = new Set(messages.filter(finished).map((m) => m.id));

  // The floating panel moves focus to its input on open. The page layout leaves focus where it is.
  useEffect(() => {
    if (visible && view === 'chat' && !pageMode) inputRef.current?.focus();
  }, [visible, view, pageMode]);

  // Announce each finished reply once, with its full text (Req 24.3).
  useEffect(() => {
    const announced = announcedRef.current as Set<string>;
    for (const m of messages) {
      if (finished(m) && !announced.has(m.id)) {
        announced.add(m.id);
        setAnnouncement(m.text);
      }
    }
  }, [messages]);

  // Clear before the next reply so an identical reply text is announced again.
  useEffect(() => {
    if (pending) setAnnouncement('');
  }, [pending]);

  useEffect(() => {
    if (visible && (!pageMode || messages.length > 0)) listEndRef.current?.scrollIntoView?.({ block: 'end' });
  }, [messages, visible, pageMode]);

  // Escape from inside the panel; stops here so page-level Escape handlers do not also act.
  function onPanelKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key === 'Escape' && !pageMode && !e.nativeEvent.isComposing) {
      e.preventDefault();
      e.stopPropagation();
      onClose();
    }
  }

  // While shown, Escape also closes from the launcher or with nothing focused (Req 2.29).
  useEffect(() => {
    if (!visible || pageMode) return undefined;
    function onDocumentKeyDown(e: globalThis.KeyboardEvent) {
      if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing) return;
      const target = e.target instanceof Element ? e.target : null;
      const inPanel = target !== null && (panelRef.current?.contains(target) ?? false);
      const onLauncher = target?.closest('[aria-controls]')?.getAttribute('aria-controls') === id;
      const active = document.activeElement;
      const nothingFocused = active === null || active === document.body;
      if (!inPanel && !onLauncher && !nothingFocused) return; // someone else's Escape
      e.preventDefault();
      onClose();
    }
    document.addEventListener('keydown', onDocumentKeyDown);
    return () => document.removeEventListener('keydown', onDocumentKeyDown);
  }, [visible, pageMode, id, onClose]);

  function submit() {
    if (pending || !draft.trim()) return;
    void send(draft);
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    submit();
  }

  function onInputKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit();
    }
  }

  function onAction(action: AssistantAction) {
    if (isSupportAction(action)) {
      onViewChange('support');
      return;
    }
    if (isSafeRoute(action.route)) navigate(action.route);
  }

  const offerSupport = error !== null && error.status !== 422;

  const frameClass = pageMode
    ? 'flex h-[min(72vh,44rem)] min-h-[24rem] flex-col overflow-hidden rounded-2xl border border-line bg-panel text-fg shadow-card'
    : `fixed inset-x-2 bottom-20 z-40 ${visible ? 'flex' : 'hidden'} max-h-[calc(100vh-6rem)] flex-col overflow-hidden rounded-2xl border border-line bg-panel text-fg shadow-xl sm:left-auto sm:right-4 sm:w-96 sm:max-w-[calc(100vw-2rem)]`;

  return (
    <div
      ref={panelRef}
      id={id}
      role="region"
      aria-labelledby={pageMode ? undefined : titleId}
      aria-label={pageMode ? page.regionLabel : undefined}
      hidden={!visible}
      onKeyDown={onPanelKeyDown}
      className={frameClass}
    >
      {!pageMode && (
        <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-line bg-chrome px-3 py-2 text-fg">
          <h2 id={titleId} className="font-heading text-base font-semibold">
            Help assistant
          </h2>
          <div className="flex gap-1">
            <button
              type="button"
              onClick={onMinimise}
              aria-label="Minimise help assistant"
              className={`inline-flex h-11 w-11 items-center justify-center rounded-lg hover:bg-hover ${focusRing}`}
            >
              <svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" d="M5 18h14" />
              </svg>
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close panel"
              className={`inline-flex h-11 w-11 items-center justify-center rounded-lg hover:bg-hover ${focusRing}`}
            >
              <svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" d="M6 6l12 12M18 6L6 18" />
              </svg>
            </button>
          </div>
        </div>
      )}

      {view === 'support' ? (
        <div className="min-h-0 flex-1 overflow-y-auto p-3">
          <SupportForm conversation={conversation} onBack={() => onViewChange('chat')} />
        </div>
      ) : (
        <>
          <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3" role="log" aria-label="Conversation">
            {messages.length === 0 && (
              <div className="text-sm text-muted">
                {pageMode ? page.greeting : 'Ask about courses, plans, credits, voice enrolment, privacy or your account.'}
              </div>
            )}
            {messages.map((m) => (
              <MessageItem key={m.id} message={m} onAction={onAction} />
            ))}
            <div ref={listEndRef} aria-hidden="true" className="h-0 list-none" />
          </div>

          <div className="flex-none space-y-2 border-t border-line p-3">
            {error && (
              <div role="alert" className="space-y-2 rounded-lg border border-danger bg-panel p-2 text-sm text-danger">
                <p>{errorText(error)}</p>
                {offerSupport && (
                  <button type="button" onClick={() => onViewChange('support')} className={`font-semibold underline ${focusRing}`}>
                    Contact support
                  </button>
                )}
              </div>
            )}
            <p id={noticeId} className="text-xs text-muted">
              Replies are AI-generated and may be wrong. Your messages are processed by an AI provider. See our{' '}
              <Link to="/legal/privacy" className={`font-semibold text-fg underline ${focusRing}`}>
                privacy policy
              </Link>
              .
            </p>
            <form onSubmit={onSubmit} className="flex items-end gap-2">
              <div className="min-w-0 flex-1">
                <label htmlFor={inputId} className="sr-only">
                  {pageMode ? page.inputLabel : 'Message'}
                </label>
                <textarea
                  ref={inputRef}
                  id={inputId}
                  rows={2}
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={onInputKeyDown}
                  aria-describedby={noticeId}
                  placeholder={pageMode ? page.placeholder : 'Type your question'}
                  className="field-input resize-none"
                />
              </div>
              <button type="submit" disabled={pending} className={`btn-primary flex-none ${focusRing}`}>
                Send
              </button>
            </form>
          </div>
        </>
      )}

      <div role="status" aria-live="polite" aria-atomic="true" className="sr-only">
        {announcement}
      </div>
    </div>
  );
}

function MessageItem({ message, onAction }: { message: AssistantMessage; onAction: (a: AssistantAction) => void }) {
  const isUser = message.role === 'user';
  const actions = (message.actions ?? []).filter((a) => isSupportAction(a) || isSafeRoute(a.route));
  const sources = message.sources ?? [];
  return (
    <div className={`flex ${isUser ? 'justify-end' : 'justify-start'}`}>
      <div
        className={`max-w-[85%] min-w-0 rounded-xl px-3 py-2 text-sm ${
          isUser ? 'bg-chrome text-nav-text' : 'bg-panel text-fg'
        }`}
      >
        <span className="sr-only">{isUser ? 'You said:' : 'Assistant said:'}</span>
        {message.status === 'streaming' && !message.text ? (
          <p className="italic text-muted">Thinking…</p>
        ) : (
          <SafeText as="p" text={message.text} />
        )}
        {actions.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-2">
            {actions.map((a) => (
              <button
                key={a.id}
                type="button"
                onClick={() => onAction(a)}
                className={`rounded-lg border border-field-border bg-panel px-3 py-1 text-sm font-semibold text-fg hover:bg-hover ${focusRing}`}
              >
                <SafeText text={a.label} />
              </button>
            ))}
          </div>
        )}
        {sources.length > 0 && <Sources sources={sources} />}
        {message.advisor && message.advisorBrief && message.advisor.recommendations.length > 0 && (
          <RecommendationCards recommendations={message.advisor.recommendations} brief={message.advisorBrief} />
        )}
      </div>
    </div>
  );
}

function Sources({ sources }: { sources: AssistantSource[] }) {
  return (
    <div className="mt-2 text-xs">
      <p className="font-semibold">Sources</p>
      <ul className="mt-1 space-y-1">
        {sources.map((s) => (
          <li key={s.kb_id}>
            {isSafeRoute(s.route) ? (
              <Link to={s.route} className={`text-fg underline ${focusRing}`}>
                <SafeText text={s.title ?? s.kb_id} />
              </Link>
            ) : (
              <SafeText text={s.title ?? s.kb_id} />
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
