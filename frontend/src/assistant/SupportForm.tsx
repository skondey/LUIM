import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { ApiError, apiFetch } from '../api/client';
import type { AssistantConversation } from './AssistantContext';

/**
 * Support_Handoff contact form, posted to `POST /api/support` (ddi_ai/api/routers/assistant.py).
 *
 * The transcript consent checkbox starts unticked (Req 27.7); the conversation id and
 * token are sent only when it is ticked (Req 27.8). A failed submission keeps every
 * value, including the checkbox, and says the request was not sent (Req 27.10).
 */

export const SUPPORT_PATH = '/api/support';
const NOT_SENT = 'Your request was not sent. Please try again.';
const SENT = 'Your request was sent. Our support team will reply by email.';
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export interface SupportFormProps {
  conversation: AssistantConversation;
  /** Leave the form and go back to the chat. */
  onBack: () => void;
}

interface SupportReceipt {
  status?: string;
  message?: string;
}

type FieldErrors = Partial<Record<'contact_email' | 'message', string>>;

function fieldText(name: string, rule: string): string {
  if (name === 'contact_email') return rule === 'required' ? 'Enter your email address.' : 'Enter a valid email address.';
  if (name === 'message') return rule === 'required' ? 'Enter a message.' : 'Your message is too long.';
  return 'Check this field.';
}

function submitError(err: unknown): string {
  if (err instanceof ApiError && err.status === 429) {
    const wait = err.retryAfter
      ? `in ${err.retryAfter} second${err.retryAfter === 1 ? '' : 's'}`
      : 'later';
    return `Your request was not sent. Too many requests. Try again ${wait}.`;
  }
  return NOT_SENT;
}

export default function SupportForm({ conversation, onBack }: SupportFormProps) {
  const id = useId();
  const emailId = `${id}-email`;
  const messageId = `${id}-message`;
  const consentId = `${id}-consent`;

  const emailRef = useRef<HTMLInputElement>(null);
  const messageRef = useRef<HTMLTextAreaElement>(null);
  const sentRef = useRef<HTMLParagraphElement>(null);

  const [email, setEmail] = useState('');
  const [message, setMessage] = useState('');
  const [attach, setAttach] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<string | null>(null);

  useEffect(() => {
    emailRef.current?.focus();
  }, []);

  useEffect(() => {
    if (sent) sentRef.current?.focus();
  }, [sent]);

  function focusFirstInvalid(errors: FieldErrors) {
    if (errors.contact_email) emailRef.current?.focus();
    else if (errors.message) messageRef.current?.focus();
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    const errors: FieldErrors = {};
    const trimmedEmail = email.trim();
    if (!trimmedEmail) errors.contact_email = fieldText('contact_email', 'required');
    else if (!EMAIL_RE.test(trimmedEmail)) errors.contact_email = fieldText('contact_email', 'email');
    if (!message.trim()) errors.message = fieldText('message', 'required');
    setFieldErrors(errors);
    if (errors.contact_email || errors.message) {
      setError(null);
      focusFirstInvalid(errors);
      return;
    }

    const body: Record<string, unknown> = { contact_email: trimmedEmail, message, attach_transcript: attach };
    if (attach && conversation.id) {
      body.conversation_id = conversation.id;
      if (conversation.token) body.conversation_token = conversation.token;
    }

    setBusy(true);
    setError(null);
    try {
      const receipt = await apiFetch<SupportReceipt>(SUPPORT_PATH, { method: 'POST', body: JSON.stringify(body) });
      setSent(typeof receipt?.message === 'string' && receipt.message ? receipt.message : SENT);
    } catch (err) {
      // Keep every value and the checkbox state so the user can retry (Req 27.10).
      const serverFields: FieldErrors = {};
      if (err instanceof ApiError && err.fields) {
        for (const f of err.fields) {
          if (f.name === 'contact_email' || f.name === 'message') serverFields[f.name] = fieldText(f.name, f.rule);
        }
      }
      setFieldErrors(serverFields);
      setError(submitError(err));
    } finally {
      setBusy(false);
    }
  }

  if (sent) {
    return (
      <div className="space-y-4">
        <p ref={sentRef} tabIndex={-1} className="rounded-lg bg-green-50 p-3 text-sm text-green-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-gold">
          {sent}
        </p>
        <button type="button" onClick={onBack} className="btn-secondary">
          Back to chat
        </button>
      </div>
    );
  }

  return (
    <form onSubmit={onSubmit} noValidate className="space-y-4" aria-label="Contact support">
      <h3 className="font-heading text-base font-semibold text-brand-navy">Contact support</h3>
      <div>
        <label htmlFor={emailId} className="field-label">
          Your email
        </label>
        <input
          ref={emailRef}
          id={emailId}
          type="email"
          autoComplete="email"
          spellCheck={false}
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          aria-invalid={fieldErrors.contact_email ? true : undefined}
          aria-describedby={fieldErrors.contact_email ? `${emailId}-error` : undefined}
          className="field-input"
        />
        {fieldErrors.contact_email && (
          <p id={`${emailId}-error`} className="field-error">
            {fieldErrors.contact_email}
          </p>
        )}
      </div>
      <div>
        <label htmlFor={messageId} className="field-label">
          How can we help?
        </label>
        <textarea
          ref={messageRef}
          id={messageId}
          rows={4}
          required
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          aria-invalid={fieldErrors.message ? true : undefined}
          aria-describedby={fieldErrors.message ? `${messageId}-error` : undefined}
          className="field-input"
        />
        {fieldErrors.message && (
          <p id={`${messageId}-error`} className="field-error">
            {fieldErrors.message}
          </p>
        )}
      </div>
      <div className="flex items-start gap-2">
        <input
          id={consentId}
          type="checkbox"
          checked={attach}
          onChange={(e) => setAttach(e.target.checked)}
          aria-describedby={`${consentId}-hint`}
          className="mt-1 h-4 w-4 shrink-0 rounded border-slate-500 text-brand-navy focus-visible:ring-2 focus-visible:ring-brand-gold"
        />
        <div>
          <label htmlFor={consentId} className="text-sm font-medium text-brand-ink">
            Attach this conversation's transcript
          </label>
          <p id={`${consentId}-hint`} className="field-hint">
            Email addresses, phone numbers and card numbers in it are masked.
          </p>
        </div>
      </div>
      {error && (
        <p role="alert" className="text-sm text-red-800">
          {error}
        </p>
      )}
      <div className="flex flex-wrap gap-3">
        <button type="submit" disabled={busy} className="btn-primary">
          {busy ? 'Sending…' : 'Send request'}
        </button>
        <button type="button" onClick={onBack} className="btn-secondary">
          Back to chat
        </button>
      </div>
    </form>
  );
}
