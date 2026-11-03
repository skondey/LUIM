import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ApiError } from '../../api/client';
import { getPurchase, type Purchase } from './billingApi';
import { HEADING_CLASS, PAGE_CLASS, SECONDARY_LINK_CLASS } from './CataloguePage';

/** Poll `GET /api/billing/purchases/{id}` this often while the purchase is pending (Req 8.6). */
export const POLL_INTERVAL_MS = 2_000;
/** Stop polling and show the still-processing message after this long (Req 8.6). */
export const POLL_TIMEOUT_MS = 10 * 60 * 1_000;
/** Support_Handoff target. */
export const SUPPORT_PATH = '/support';

export const NO_PAYMENT_MESSAGE = 'Checkout was cancelled. No payment was taken.';
export const PENDING_MESSAGE = 'Confirming your payment…';
export const CONFIRMED_MESSAGE = 'Payment confirmed. Your access is ready.';
export const PROCESSING_MESSAGE =
  'Your payment is still processing. We will grant access as soon as it is confirmed.';
export const FAILED_MESSAGE = 'The payment failed. No access was granted and no payment was taken.';
export const EXPIRED_MESSAGE = 'This checkout expired before payment was completed. No payment was taken.';
export const REFUNDED_MESSAGE = 'This purchase was refunded and its access has ended.';
export const DISPUTED_MESSAGE = 'This payment is under review.';
export const NOT_FOUND_MESSAGE = 'We could not find this purchase.';

type View =
  | { kind: 'cancelled' }
  | { kind: 'pending' }
  | { kind: 'confirmed'; purchase: Purchase }
  | { kind: 'processing' }
  | { kind: 'failed' }
  | { kind: 'expired' }
  | { kind: 'refunded' }
  | { kind: 'disputed' }
  | { kind: 'not_found' };

/** The final view for a purchase, or null while it is still waiting for the webhook. */
function outcomeOf(purchase: Purchase): View | null {
  switch (purchase.status) {
    case 'failed':
      return { kind: 'failed' };
    case 'expired':
      return { kind: 'expired' };
    case 'cancelled':
      return { kind: 'cancelled' };
    case 'refunded':
      return { kind: 'refunded' };
    case 'disputed':
      return { kind: 'disputed' };
    default:
      // Only a verified webhook sets `confirmed`; a redirect alone never grants access.
      return purchase.confirmed ? { kind: 'confirmed', purchase } : null;
  }
}

function SupportLink() {
  return (
    <Link to={SUPPORT_PATH} className={SECONDARY_LINK_CLASS}>
      Contact support
    </Link>
  );
}

function PricingLink() {
  return (
    <Link to="/pricing" className={SECONDARY_LINK_CLASS}>
      Back to pricing
    </Link>
  );
}

const BOX_CLASS = 'mt-4 rounded border border-slate-200 bg-brand-surface p-4 text-slate-800';

/**
 * Hosted checkout return page: `/billing/return?purchase=<id>[&cancelled=1]`
 * (success and cancel URLs from ddi_ai/billing/checkout.py). Shows "pending" and polls
 * every 2 s until the purchase is confirmed by a verified webhook; after 10 minutes it
 * stops and offers support (Req 8.6, 8.7).
 */
export default function CheckoutReturnPage() {
  const [params] = useSearchParams();
  const purchaseId = params.get('purchase') ?? '';
  const cancelled = params.get('cancelled') === '1';

  const [view, setView] = useState<View>(() =>
    cancelled ? { kind: 'cancelled' } : purchaseId ? { kind: 'pending' } : { kind: 'not_found' },
  );

  useEffect(() => {
    if (cancelled) {
      setView({ kind: 'cancelled' });
      return;
    }
    if (!purchaseId) {
      setView({ kind: 'not_found' });
      return;
    }
    setView({ kind: 'pending' });
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const startedAt = Date.now();

    const schedule = () => {
      if (stopped) return;
      if (Date.now() - startedAt >= POLL_TIMEOUT_MS) {
        setView({ kind: 'processing' });
        return;
      }
      timer = setTimeout(() => void poll(), POLL_INTERVAL_MS);
    };

    const poll = async () => {
      try {
        const purchase = await getPurchase(purchaseId);
        if (stopped) return;
        const outcome = outcomeOf(purchase);
        if (outcome) {
          setView(outcome);
          return;
        }
      } catch (err) {
        if (stopped) return;
        if (err instanceof ApiError && err.status === 404) {
          setView({ kind: 'not_found' });
          return;
        }
        // Transient failure: keep polling until the deadline.
      }
      schedule();
    };

    void poll();
    return () => {
      stopped = true;
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [cancelled, purchaseId]);

  return (
    <main className={PAGE_CLASS}>
      <h1 className={HEADING_CLASS}>Checkout</h1>

      {view.kind === 'cancelled' && (
        <div role="status" className={BOX_CLASS}>
          <p>{NO_PAYMENT_MESSAGE}</p>
          <p className="mt-3">
            <PricingLink />
          </p>
        </div>
      )}

      {view.kind === 'pending' && (
        <p role="status" aria-live="polite" className={BOX_CLASS}>
          {PENDING_MESSAGE}
        </p>
      )}

      {view.kind === 'confirmed' && (
        <div role="status" className={BOX_CLASS}>
          <p>{CONFIRMED_MESSAGE}</p>
          <p className="mt-3">
            <Link to={view.purchase.plan_type === 'credit_pack' ? '/billing' : '/my-courses'} className={SECONDARY_LINK_CLASS}>
              {view.purchase.plan_type === 'credit_pack' ? 'Go to billing' : 'Go to my courses'}
            </Link>
          </p>
        </div>
      )}

      {view.kind === 'processing' && (
        <div role="status" className={BOX_CLASS}>
          <p>{PROCESSING_MESSAGE}</p>
          <p className="mt-3">
            If access does not appear soon, <SupportLink />.
          </p>
        </div>
      )}

      {view.kind === 'failed' && (
        <div role="alert" className={BOX_CLASS}>
          <p>{FAILED_MESSAGE}</p>
          <p className="mt-3">
            <PricingLink />
          </p>
        </div>
      )}

      {view.kind === 'expired' && (
        <div role="alert" className={BOX_CLASS}>
          <p>{EXPIRED_MESSAGE}</p>
          <p className="mt-3">
            <PricingLink />
          </p>
        </div>
      )}

      {view.kind === 'refunded' && (
        <div role="alert" className={BOX_CLASS}>
          <p>{REFUNDED_MESSAGE}</p>
          <p className="mt-3">
            <SupportLink />
          </p>
        </div>
      )}

      {view.kind === 'disputed' && (
        <div role="alert" className={BOX_CLASS}>
          <p>{DISPUTED_MESSAGE}</p>
          <p className="mt-3">
            <SupportLink />
          </p>
        </div>
      )}

      {view.kind === 'not_found' && (
        <div role="alert" className={BOX_CLASS}>
          <p>{NOT_FOUND_MESSAGE}</p>
          <p className="mt-3">
            <PricingLink />
          </p>
        </div>
      )}
    </main>
  );
}
