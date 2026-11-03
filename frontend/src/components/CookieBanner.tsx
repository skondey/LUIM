import { useState } from 'react';
import { Link } from 'react-router-dom';
import { apiFetch } from '../api/client';

export const CONSENT_COOKIE = 'ddi_consent';
export const COOKIE_CONSENT_PATH = '/api/privacy/cookie-consent';
/** 180 days. */
const CONSENT_MAX_AGE_S = 180 * 24 * 60 * 60;

export type ConsentChoice = 'accept' | 'reject';

/**
 * Whether analytics (and so the consent prompt) is enabled. No API exposes `analytics.enabled`
 * (GET /api/legal does not), so the build sets `VITE_ANALYTICS_ENABLED=true` to match the
 * backend config; the backend answers 404 on POST /api/privacy/cookie-consent otherwise.
 */
export function analyticsEnabled(): boolean {
  return import.meta.env.VITE_ANALYTICS_ENABLED === 'true';
}

export function readConsent(): ConsentChoice | null {
  if (typeof document === 'undefined' || !document.cookie) return null;
  for (const part of document.cookie.split(';')) {
    const eq = part.indexOf('=');
    if (eq < 0 || part.slice(0, eq).trim() !== CONSENT_COOKIE) continue;
    const value = part.slice(eq + 1).trim();
    return value === 'accept' || value === 'reject' ? value : null;
  }
  return null;
}

/** Stores the choice in the strictly necessary `ddi_consent` cookie (Req 22.4). */
export function writeConsent(choice: ConsentChoice): void {
  const secure = typeof window !== 'undefined' && window.location.protocol === 'https:' ? '; Secure' : '';
  document.cookie = `${CONSENT_COOKIE}=${choice}; Path=/; Max-Age=${CONSENT_MAX_AGE_S}; SameSite=Lax${secure}`;
}

/**
 * Opt-in consent prompt shown only where analytics is enabled and no choice is stored
 * (Req 22.5). Accept and Reject are each one click; neither is pre-selected. The choice is
 * stored in a cookie and sent to the backend, which records it in the Audit_Log.
 */
export default function CookieBanner({ enabled = analyticsEnabled() }: { enabled?: boolean }) {
  const [choice, setChoice] = useState<ConsentChoice | null>(() => (enabled ? readConsent() : null));

  if (!enabled || choice) return null;

  const choose = (value: ConsentChoice) => {
    writeConsent(value);
    setChoice(value);
    apiFetch(COOKIE_CONSENT_PATH, { method: 'POST', body: JSON.stringify({ choice: value }) }).catch(() => {
      // The choice is still honoured locally; the next change from privacy settings records it again.
    });
  };

  const buttonClass =
    'rounded border border-brand-navy px-4 py-2 font-medium text-brand-navy hover:bg-brand-navy hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-gold';

  return (
    <div
      role="region"
      aria-label="Cookie consent"
      className="fixed inset-x-0 bottom-0 z-50 border-t border-slate-200 bg-white px-4 py-4 text-slate-800 shadow-lg"
    >
      <div className="mx-auto flex max-w-4xl flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-sm">
          We would like to use analytics cookies to improve the Platform. They are only set if you accept.{' '}
          <Link to="/legal/cookies" className="font-medium text-brand-navy underline">
            Cookie Policy
          </Link>
        </p>
        <div className="flex shrink-0 gap-2">
          <button type="button" className={buttonClass} onClick={() => choose('accept')}>
            Accept
          </button>
          <button type="button" className={buttonClass} onClick={() => choose('reject')}>
            Reject
          </button>
        </div>
      </div>
    </div>
  );
}
