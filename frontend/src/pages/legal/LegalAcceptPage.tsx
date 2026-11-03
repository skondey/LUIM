import { useEffect, useState, type FormEvent } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { ApiError, apiFetch } from '../../api/client';
import { isSafeAppPath, safePath } from '../../routes/safePath';
import { LegalShell } from './LegalDocumentPage';
import { LEGAL_ACCEPT_PATH, LEGAL_PENDING_PATH, legalHref, legalTitle, type LegalDocumentView } from './legal';

export const DEFAULT_AFTER_ACCEPT = '/courses';

type State =
  | { kind: 'loading' }
  | { kind: 'ready'; pending: LegalDocumentView[] }
  | { kind: 'signed-out' }
  | { kind: 'error' };

function keyOf(doc: LegalDocumentView): string {
  return `${doc.type}@${doc.version}`;
}

/** `/legal/accept`: accept the terms/privacy versions the Access_Gate is waiting for (Req 22.7, 22.8). */
export default function LegalAcceptPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const [params] = useSearchParams();
  const [state, setState] = useState<State>({ kind: 'loading' });
  const [ticked, setTicked] = useState<Record<string, boolean>>({});
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  // `?next=` wins; RequireAccess hands the blocked page over in `state.from`.
  const fromState = (location.state as { from?: unknown } | null)?.from;
  const next = safePath(params.get('next'), isSafeAppPath(fromState) ? fromState : DEFAULT_AFTER_ACCEPT);
  const target = next.startsWith('/legal/accept') ? DEFAULT_AFTER_ACCEPT : next;

  useEffect(() => {
    let cancelled = false;
    apiFetch<{ needs_terms?: boolean; pending?: LegalDocumentView[] }>(LEGAL_PENDING_PATH)
      .then((body) => {
        if (cancelled) return;
        const pending = Array.isArray(body?.pending) ? body.pending : [];
        setState({ kind: 'ready', pending });
        setTicked({});
      })
      .catch((err) => {
        if (cancelled) return;
        setState(err instanceof ApiError && err.status === 401 ? { kind: 'signed-out' } : { kind: 'error' });
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const pending = state.kind === 'ready' ? state.pending : [];
  const allTicked = pending.length > 0 && pending.every((doc) => ticked[keyOf(doc)]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!allTicked || submitting) return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      await apiFetch(LEGAL_ACCEPT_PATH, {
        method: 'POST',
        body: JSON.stringify({ documents: pending.map((doc) => ({ type: doc.type, version: doc.version })) }),
      });
      navigate(target, { replace: true });
    } catch (err) {
      setSubmitting(false);
      if (err instanceof ApiError && err.code === 'legal_version_not_current') {
        setSubmitError('A newer version was published. Reload this page to review it.');
      } else {
        setSubmitError(err instanceof ApiError && err.message ? err.message : 'Could not record your acceptance. Try again.');
      }
    }
  }

  return (
    <LegalShell>
      <h1 className="font-heading text-2xl font-semibold text-brand-navy">Review updated terms</h1>
      {state.kind === 'loading' && (
        <p role="status" className="mt-4 text-slate-600">
          Loading…
        </p>
      )}
      {state.kind === 'signed-out' && (
        <p role="alert" className="mt-4">
          Sign in to review the updated documents.{' '}
          <Link to={`/sign-in?next=${encodeURIComponent('/legal/accept')}`} className="font-medium text-brand-navy underline">
            Sign in
          </Link>
        </p>
      )}
      {state.kind === 'error' && (
        <p role="alert" className="mt-4">
          Could not load the documents to accept. Try again in a moment.
        </p>
      )}
      {state.kind === 'ready' && pending.length === 0 && (
        <div className="mt-4">
          <p role="status">There is nothing to accept.</p>
          <Link to={target} className="mt-4 inline-block font-medium text-brand-navy underline">
            Continue
          </Link>
        </div>
      )}
      {state.kind === 'ready' && pending.length > 0 && (
        <form onSubmit={onSubmit} className="mt-4 space-y-4" noValidate>
          <p>Read and accept the following documents to continue using the Platform.</p>
          <ul className="space-y-3">
            {pending.map((doc) => {
              const key = keyOf(doc);
              const id = `accept-${doc.type}`;
              const title = legalTitle(doc.type);
              return (
                <li key={key} className="flex items-start gap-2">
                  <input
                    id={id}
                    type="checkbox"
                    checked={Boolean(ticked[key])}
                    onChange={(e) => setTicked((t) => ({ ...t, [key]: e.target.checked }))}
                    className="mt-1 h-4 w-4"
                  />
                  <label htmlFor={id}>
                    I accept the {title} (version {doc.version}, effective{' '}
                    <time dateTime={doc.effective_date}>{doc.effective_date}</time>).{' '}
                  </label>
                  <Link
                    to={legalHref(doc)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="font-medium text-brand-navy underline"
                  >
                    Read the {title}
                  </Link>
                </li>
              );
            })}
          </ul>
          {submitError && (
            <p role="alert" className="text-sm text-red-700">
              {submitError}
            </p>
          )}
          <button
            type="submit"
            disabled={!allTicked || submitting}
            className="rounded bg-brand-navy px-4 py-2 font-medium text-white hover:bg-brand-navy/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-gold disabled:opacity-60"
          >
            {submitting ? 'Saving…' : 'Accept'}
          </button>
        </form>
      )}
    </LegalShell>
  );
}
