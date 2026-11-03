import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../../api/client';
import { NO_BILLING_ACCOUNT, openPortal } from './billingApi';
import { HEADING_CLASS, PAGE_CLASS, PRIMARY_BUTTON_CLASS, SECONDARY_LINK_CLASS } from './CataloguePage';

export const NO_HISTORY_MESSAGE = 'You have no billing history yet.';
export const PORTAL_ERROR_MESSAGE = 'The billing portal could not be opened. Please try again.';

type Feedback = { kind: 'no_history' } | { kind: 'error' };

/**
 * Manage billing (Req 9.8): opens the Payment_Provider's hosted Customer Portal, where
 * the user updates payment details, sees invoices and cancels a subscription.
 * The API exposes no subscription-status route, so the end date is shown in the portal.
 */
export default function ManageBillingPage() {
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const open = async () => {
    setBusy(true);
    setFeedback(null);
    try {
      const { url } = await openPortal();
      window.location.assign(url);
      return; // stay busy while the browser leaves the page
    } catch (err) {
      const noHistory = err instanceof ApiError && err.status === 409 && err.code === NO_BILLING_ACCOUNT;
      setFeedback(noHistory ? { kind: 'no_history' } : { kind: 'error' });
    }
    setBusy(false);
  };

  return (
    <main className={PAGE_CLASS}>
      <h1 className={HEADING_CLASS}>Billing</h1>
      <p className="mt-2 text-slate-700">
        Update your payment details, download invoices or cancel your subscription in the billing portal.
      </p>

      <div className="mt-6">
        <button
          type="button"
          onClick={() => void open()}
          disabled={busy}
          aria-busy={busy || undefined}
          className={PRIMARY_BUTTON_CLASS}
        >
          {busy ? 'Opening billing portal…' : 'Manage billing'}
        </button>
      </div>

      {feedback?.kind === 'no_history' && (
        <p role="status" className="mt-4 rounded border border-slate-200 bg-brand-surface p-3 text-slate-800">
          <span>{NO_HISTORY_MESSAGE}</span>{' '}
          <Link to="/pricing" className={SECONDARY_LINK_CLASS}>
            See plans
          </Link>
        </p>
      )}
      {feedback?.kind === 'error' && (
        <p role="alert" className="mt-4 text-red-700">
          {PORTAL_ERROR_MESSAGE}
        </p>
      )}
    </main>
  );
}
