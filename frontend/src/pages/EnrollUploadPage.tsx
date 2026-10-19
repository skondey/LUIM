import { useEffect, useId, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ApiError } from '../api/client';
import { listConsents, type ConsentListItem } from '../api/voice';
import VoiceUpload from '../components/upload/VoiceUpload';
import { useConsent } from '../consent/ConsentContext';
import { formatConsentExpiry, isUsableConsent, pickDefaultConsent, usableConsents } from '../consent/pickConsent';

function unusableReason(c: ConsentListItem): string | null {
  if (c.status === 'expired') return 'This consent has expired. Choose another one or sign a new consent.';
  if (c.status === 'revoked') return 'This consent was revoked. Choose another one or sign a new consent.';
  if (c.linked_profile_id) return 'This consent is already used by a voice profile. Each consent serves one profile.';
  return null;
}

/** Enroll a voice from an existing recording (task 31.2). Consent comes first (Req 11.1). */
export default function EnrollUploadPage() {
  const id = useId();
  const [params] = useSearchParams();
  const urlConsentId = params.get('consent_id');
  const { consent: sessionConsent } = useConsent();

  // URL > consent signed this session; refined to the newest unused consent once the list loads.
  const [consentId, setConsentId] = useState(() => pickDefaultConsent({ urlConsentId, context: sessionConsent }));
  const touched = useRef(false);
  const [consents, setConsents] = useState<ConsentListItem[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [manual, setManual] = useState(false);
  const [profileName, setProfileName] = useState('');

  useEffect(() => {
    const ctrl = new AbortController();
    setLoadError(null);
    listConsents(ctrl.signal)
      .then((list) => {
        setConsents(list);
        if (touched.current) return;
        const picked = pickDefaultConsent({ urlConsentId, context: sessionConsent, consents: list });
        setConsentId(picked);
        // An id from the URL/session that is not in the usable list stays visible in the manual field.
        setManual(!!picked && !list.some((c) => c.consent_id === picked && isUsableConsent(c)));
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setConsents([]);
        setLoadError(err instanceof ApiError ? err.message : 'Could not load your consents.');
        setManual(true);
      });
    return () => ctrl.abort();
  }, [urlConsentId, sessionConsent]);

  const usable = usableConsents(consents ?? []);
  const inList = usable.some((c) => c.consent_id === consentId);
  // In list mode only a listed consent is sent; while loading, the URL/session default is used.
  const effectiveConsentId = manual || consents === null ? consentId : inList ? consentId : '';
  const listed = consents?.find((c) => c.consent_id === effectiveConsentId) ?? null;

  function choose(value: string) {
    touched.current = true;
    setConsentId(value.trim());
  }

  let summary: string | null = null;
  if (listed) summary = `${listed.speaker_name}, valid until ${formatConsentExpiry(listed.expires_at)}`;
  else if (effectiveConsentId && sessionConsent?.consentId === effectiveConsentId)
    summary = `${sessionConsent.fullName}, valid until ${sessionConsent.expiresOn}`;
  const warning = listed ? unusableReason(listed) : null;

  return (
    <div className="space-y-4">
      <h1 className="text-3xl">Upload a recording</h1>
      <div className="card space-y-3 text-sm">
        <p>
          Upload a lecture, podcast or video in which you speak. It is cleaned, cut into 5–15 second clips and
          scored. Listen to the clips and approve the ones that contain only your voice.
        </p>
        <p>
          Background noise is reduced automatically, but a quiet recording works best. No microphone session is
          needed.
        </p>

        <fieldset className="space-y-2">
          <legend className="field-label">Signed consent</legend>
          {consents === null && <p aria-live="polite">Loading your consents…</p>}
          {loadError && (
            <p role="alert" className="text-red-700">
              {loadError} Enter the consent ID manually.
            </p>
          )}

          {!manual && consents !== null && usable.length > 0 && (
            <label htmlFor={`${id}-consent-select`} className="block">
              Consent to use
              <select
                id={`${id}-consent-select`}
                className="field-input"
                value={inList ? consentId : ''}
                onChange={(e) => choose(e.target.value)}
                required
              >
                {!inList && <option value="">Choose a consent…</option>}
                {usable.map((c) => (
                  <option key={c.consent_id} value={c.consent_id}>
                    {c.speaker_name} · signed {c.signed_at.slice(0, 10)} · valid until{' '}
                    {formatConsentExpiry(c.expires_at)}
                  </option>
                ))}
              </select>
            </label>
          )}

          {!manual && consents !== null && usable.length === 0 && (
            <p>
              You have no unused consent in force.{' '}
              <Link to="/consent" className="font-semibold text-brand-navy underline">
                Sign a new consent
              </Link>
            </p>
          )}

          {manual && (
            <label htmlFor={`${id}-consent`} className="block">
              Consent ID
              <input
                id={`${id}-consent`}
                className="field-input font-mono"
                value={consentId}
                onChange={(e) => choose(e.target.value)}
                autoComplete="off"
                spellCheck={false}
                aria-describedby={`${id}-consent-hint`}
                required
              />
              <span id={`${id}-consent-hint`} className="field-hint block">
                Shown on the confirmation after signing the consent form.
              </span>
            </label>
          )}

          {summary && (
            <p aria-live="polite">
              Selected: <span className="font-semibold">{summary}</span>{' '}
              <span className="font-mono text-xs text-slate-600">({effectiveConsentId})</span>
            </p>
          )}
          {warning && <p className="text-red-700">{warning}</p>}

          <div className="flex flex-wrap gap-3">
            {manual && usable.length > 0 ? (
              <button
                type="button"
                className="text-brand-navy underline"
                onClick={() => {
                  setManual(false);
                  if (!inList) choose(usable[0].consent_id);
                }}
              >
                Choose from my consents
              </button>
            ) : (
              !manual && (
                <button
                  type="button"
                  className="text-brand-navy underline"
                  onClick={() => {
                    touched.current = true;
                    setManual(true);
                  }}
                >
                  Enter ID manually
                </button>
              )
            )}
            {usable.length > 0 && (
              <Link to="/consent" className="text-brand-navy underline">
                Sign a new consent
              </Link>
            )}
          </div>
        </fieldset>

        <label htmlFor={`${id}-name`} className="block">
          Voice profile name
          <input
            id={`${id}-name`}
            className="field-input"
            value={profileName}
            maxLength={255}
            onChange={(e) => setProfileName(e.target.value)}
            required
          />
        </label>
      </div>
      <VoiceUpload consentId={effectiveConsentId} profileName={profileName} />
    </div>
  );
}
