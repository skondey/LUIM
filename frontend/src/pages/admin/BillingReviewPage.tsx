import { useEffect, useState } from 'react';
import PageHero from '../../components/layout/PageHero';
import SafeText from '../../components/SafeText';
import { adminErrorMessage, listBillingReview, type BillingReviewItem } from './adminApi';

/**
 * Admin_Console billing review (Req 9.10): payment-provider webhook events that
 * matched no user, Plan or purchase, newest first.
 */

function when(iso: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export default function BillingReviewPage() {
  const [includeResolved, setIncludeResolved] = useState(false);
  const [items, setItems] = useState<BillingReviewItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    setError(null);
    listBillingReview(includeResolved)
      .then((list) => live && setItems(list))
      .catch((err) => {
        if (!live) return;
        setItems(null);
        setError(adminErrorMessage(err));
      });
    return () => {
      live = false;
    };
  }, [includeResolved]);

  return (
    <section aria-labelledby="admin-billing-review-heading">
      <PageHero
        headingId="admin-billing-review-heading"
        eyebrow="Admin_Console"
        title="Billing review"
        lead="Payment events that could not be matched to a user, Plan or purchase. Check each one with the payment provider."
      />
      <div className="card space-y-4">
        <label className="flex items-center gap-2 text-sm text-brand-ink">
          <input type="checkbox" checked={includeResolved} onChange={(e) => setIncludeResolved(e.target.checked)} />
          Show resolved events
        </label>
        {error && (
          <div role="alert">
            <SafeText as="p" className="text-sm text-red-700" text={error} />
          </div>
        )}
        {items === null && !error && <p className="text-sm text-slate-700">Loading…</p>}
        {items && items.length === 0 && <p className="text-sm text-slate-700">No events need review.</p>}
        {items && items.length > 0 && (
          <div className="overflow-x-auto">
            <table className="min-w-full text-left text-sm">
              <caption className="sr-only">Unmatched payment events</caption>
              <thead>
                <tr className="border-b border-slate-300">
                  <th scope="col" className="py-2 pr-4">Event id</th>
                  <th scope="col" className="py-2 pr-4">Type</th>
                  <th scope="col" className="py-2 pr-4">Unmatched reference</th>
                  <th scope="col" className="py-2 pr-4">Received</th>
                  <th scope="col" className="py-2 pr-4">Resolved</th>
                </tr>
              </thead>
              <tbody>
                {items.map((i) => (
                  <tr key={i.event_id} className="border-b border-slate-200">
                    <td className="py-2 pr-4 font-mono"><SafeText text={i.event_id} /></td>
                    <td className="py-2 pr-4"><SafeText text={i.event_type} /></td>
                    <td className="py-2 pr-4 font-mono"><SafeText text={i.unmatched_ref ?? '—'} /></td>
                    <td className="py-2 pr-4"><SafeText text={when(i.created_at)} /></td>
                    <td className="py-2 pr-4"><SafeText text={when(i.resolved_at)} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
