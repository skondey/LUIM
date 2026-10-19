import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../api/client';
import { createConsent } from '../api/voice';
import ConsentForm from '../components/ConsentForm';
import { useConsent } from '../consent/ConsentContext';
import type { ConsentPayload, StoredConsent } from '../consent/validation';

const uploadPath = (consentId: string) => `/enroll/upload?consent_id=${encodeURIComponent(consentId)}`;

async function copyText(text: string): Promise<boolean> {
  try {
    const clipboard: Clipboard | undefined = navigator.clipboard;
    if (clipboard && typeof clipboard.writeText === 'function') {
      await clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall through to the legacy path (e.g. insecure context)
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  try {
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    document.body.removeChild(area);
  }
}

function SignedCard({ consent }: { consent: StoredConsent }) {
  const [copied, setCopied] = useState<boolean | null>(null);

  return (
    <section role="status" aria-labelledby="consent-signed-title" className="card space-y-4">
      <h2 id="consent-signed-title" className="text-xl">
        Consent signed
      </h2>
      <p className="text-sm">
        Thank you, {consent.fullName}. Your consent is valid until {consent.expiresOn}. Next, give us samples of
        your voice.
      </p>
      <div className="space-y-1">
        <p className="field-label">Consent ID</p>
        <div className="flex flex-wrap items-center gap-2">
          <code className="rounded border border-slate-300 bg-slate-50 px-2 py-1 font-mono text-sm break-all">
            {consent.consentId}
          </code>
          <button
            type="button"
            className="btn-secondary"
            onClick={async () => setCopied(await copyText(consent.consentId))}
          >
            Copy ID
          </button>
          <span aria-live="polite" className="text-sm text-slate-600">
            {copied === true && 'Copied to clipboard.'}
            {copied === false && 'Copy failed; select the ID and copy it manually.'}
          </span>
        </div>
      </div>
      <div className="flex flex-wrap gap-3">
        <Link to={uploadPath(consent.consentId)} className="btn-primary">
          Upload a recording (recommended)
        </Link>
        <Link to="/enroll/microphone" className="btn-secondary">
          Record with microphone
        </Link>
      </div>
    </section>
  );
}

export default function ConsentPage() {
  const { consent, hasActiveConsent, setConsent } = useConsent();
  const [error, setError] = useState<string | null>(null);
  const [signed, setSigned] = useState<StoredConsent | null>(null);

  const handleSubmit = async (payload: ConsentPayload) => {
    setError(null);
    try {
      const res = await createConsent(payload);
      const stored: StoredConsent = {
        consentId: res.consent_id,
        fullName: payload.full_name,
        expiresOn: res.expires_on ?? payload.expires_on,
        signedAt: payload.signed_at,
      };
      setConsent(stored);
      setSigned(stored);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Consent could not be saved. Please try again.');
    }
  };

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-3xl">Voice consent</h1>
        <p className="mt-2 max-w-2xl text-slate-700">
          Your voice is only cloned after you give explicit, signed consent.
        </p>
      </header>

      {signed ? (
        <SignedCard consent={signed} />
      ) : (
        <>
          {hasActiveConsent && consent && (
            <div role="status" className="card text-sm">
              Consent on file for {consent.fullName}, valid until {consent.expiresOn}.{' '}
              <Link to={uploadPath(consent.consentId)} className="font-semibold text-brand-navy underline">
                Upload a recording
              </Link>{' '}
              or{' '}
              <Link to="/enroll/microphone" className="font-semibold text-brand-navy underline">
                record with microphone
              </Link>
              .
            </div>
          )}

          {error && (
            <div role="alert" className="rounded-md border-2 border-red-700 bg-red-50 p-4 text-sm text-red-900">
              {error}
            </div>
          )}

          <ConsentForm onSubmit={handleSubmit} />
        </>
      )}
    </div>
  );
}
