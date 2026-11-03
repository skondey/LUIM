import { useEffect, useState } from 'react';
import PageHero from '../../components/layout/PageHero';
import SafeText from '../../components/SafeText';
import { acknowledgeAlert, adminErrorMessage, listAlerts, type AdminAlert } from './adminApi';

/**
 * Admin_Console alerts (Req 23.1, 23.9): newest first. Unacknowledged alerts stay
 * listed until an Admin acknowledges them; acknowledged ones show when asked.
 */

function when(iso: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

function payloadText(payload: unknown): string {
  if (payload === null || payload === undefined) return '';
  try {
    return JSON.stringify(payload);
  } catch {
    return String(payload);
  }
}

export default function AlertsPage() {
  const [showAcknowledged, setShowAcknowledged] = useState(false);
  const [alerts, setAlerts] = useState<AdminAlert[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    setError(null);
    listAlerts(showAcknowledged)
      .then((list) => live && setAlerts(list))
      .catch((err) => {
        if (!live) return;
        setAlerts(null);
        setError(adminErrorMessage(err));
      });
    return () => {
      live = false;
    };
  }, [showAcknowledged]);

  async function onAcknowledge(id: string) {
    setBusyId(id);
    setError(null);
    try {
      const updated = await acknowledgeAlert(id);
      setAlerts((prev) =>
        (prev ?? []).flatMap((a) => (a.id !== id ? [a] : showAcknowledged ? [updated] : [])),
      );
    } catch (err) {
      setError(adminErrorMessage(err));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <section aria-labelledby="admin-alerts-heading">
      <PageHero
        headingId="admin-alerts-heading"
        eyebrow="Admin_Console"
        title="Alerts"
        lead="Security and cost alerts sent to Admins. Acknowledge an alert once it has been handled."
      />
      <div className="card space-y-4">
        <label className="flex items-center gap-2 text-sm text-brand-ink">
          <input type="checkbox" checked={showAcknowledged} onChange={(e) => setShowAcknowledged(e.target.checked)} />
          Show acknowledged alerts
        </label>
        {error && (
          <div role="alert">
            <SafeText as="p" className="text-sm text-red-700" text={error} />
          </div>
        )}
        {alerts === null && !error && <p className="text-sm text-slate-700">Loading…</p>}
        {alerts && alerts.length === 0 && <p className="text-sm text-slate-700">No alerts.</p>}
        {alerts && alerts.length > 0 && (
          <ul aria-label="Alerts" className="space-y-3">
            {alerts.map((a) => (
              <li key={a.id} className="space-y-1 border-b border-slate-200 pb-3 text-sm">
                <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
                  <SafeText className="font-semibold text-brand-ink" text={a.kind} />
                  <SafeText className="text-slate-700" text={when(a.created_at)} />
                  <SafeText
                    className="text-slate-700"
                    text={a.email_sent_at ? `Email sent ${when(a.email_sent_at)}` : `Email not sent (${a.email_attempts} attempts)`}
                  />
                </div>
                <SafeText as="p" className="break-all font-mono text-xs text-slate-800" text={payloadText(a.payload)} />
                {a.acknowledged_at ? (
                  <SafeText as="p" className="text-slate-700" text={`Acknowledged ${when(a.acknowledged_at)}`} />
                ) : (
                  <button type="button" className="btn-secondary" disabled={busyId === a.id} onClick={() => onAcknowledge(a.id)}>
                    Acknowledge
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
