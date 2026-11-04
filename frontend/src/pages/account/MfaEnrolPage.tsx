import { useState, type FormEvent } from 'react';
import { QRCodeSVG } from 'qrcode.react';
import { Link, useNavigate } from 'react-router-dom';
import { apiFetch, setAccessToken } from '../../api/client';
import PageHero from '../../components/layout/PageHero';
import { accountError, copyText, Field, RecoveryCodesPanel } from './accountUi';

/**
 * MFA enrolment (Req 17.3, 17.5, 17.9).
 *
 * `POST /api/auth/mfa/enrol` returns `{secret, otpauth_uri}`; `POST /api/auth/mfa/enrol/confirm`
 * with `{code}` returns the 10 recovery codes once. For a restricted `mfa_enrolment`
 * Session the confirm response also carries a new full-Session access token (the
 * server swaps the cookies), so after the codes are saved the app is reloaded to
 * pick up the full Session.
 *
 * The `otpauth://` URI is shown as a QR code rendered locally in the browser with
 * qrcode.react (`QRCodeSVG`, inline SVG). The secret and URI are never sent to an
 * external QR service or image URL. The setup key (with a copy button), the
 * `otpauth://` link (opens an authenticator app on devices that register the scheme)
 * and the full link text remain as fallbacks. A URI that does not start with
 * `otpauth://` gets no QR code and no link.
 */

interface Enrolment {
  secret: string;
  otpauth_uri: string;
}

interface ConfirmResponse {
  status?: string;
  access_token?: string;
  recovery_codes: string[];
}

export const QR_LABEL = 'QR code for setting up your authenticator app';

/** Groups of four characters, easier to type into an authenticator app. */
export function groupSecret(secret: string): string {
  return secret.replace(/\s+/g, '').replace(/(.{4})(?=.)/g, '$1 ');
}

export default function MfaEnrolPage() {
  const navigate = useNavigate();
  const [enrolment, setEnrolment] = useState<Enrolment | null>(null);
  const [code, setCode] = useState('');
  const [codes, setCodes] = useState<string[] | null>(null);
  const [sessionSwapped, setSessionSwapped] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState('');

  async function start() {
    setBusy(true);
    setError(null);
    try {
      setEnrolment(await apiFetch<Enrolment>('/api/auth/mfa/enrol', { method: 'POST' }));
    } catch (err) {
      setError(accountError(err, 'Could not start MFA setup.'));
    } finally {
      setBusy(false);
    }
  }

  async function confirm(e: FormEvent) {
    e.preventDefault();
    const trimmed = code.replace(/\s+/g, '');
    if (!trimmed) {
      setError('Enter the 6-digit code from your authenticator app.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const body = await apiFetch<ConfirmResponse>('/api/auth/mfa/enrol/confirm', {
        method: 'POST',
        body: JSON.stringify({ code: trimmed }),
      });
      if (body.access_token) {
        setAccessToken(body.access_token);
        setSessionSwapped(true);
      }
      setEnrolment(null);
      setCode('');
      setCodes(Array.isArray(body.recovery_codes) ? body.recovery_codes : []);
    } catch (err) {
      setCode('');
      setError(accountError(err, 'That code did not work. Try the current code.'));
    } finally {
      setBusy(false);
    }
  }

  function finish() {
    setCodes(null);
    if (sessionSwapped) {
      // Full load so the app restores the new full Session from the refresh cookie.
      window.location.assign('/');
    } else {
      navigate('/account');
    }
  }

  async function copySecret() {
    if (!enrolment) return;
    setCopied((await copyText(enrolment.secret)) ? 'Setup key copied.' : 'Copy failed. Type the key manually.');
  }

  const uriIsOtpauth = enrolment ? enrolment.otpauth_uri.startsWith('otpauth://') : false;

  return (
    <section aria-labelledby="mfa-enrol-heading">
      <PageHero
        headingId="mfa-enrol-heading"
        eyebrow="Account security"
        title="Set up two-factor authentication"
        lead="Use an authenticator app to add a 6-digit code to every sign-in."
      />

      {error && (
        <p role="alert" className="mb-4 text-sm text-red-800">
          {error}
        </p>
      )}

      {codes ? (
        <RecoveryCodesPanel codes={codes} onDone={finish} />
      ) : enrolment ? (
        <form onSubmit={confirm} noValidate className="card space-y-5" aria-labelledby="mfa-setup-title">
          <h2 id="mfa-setup-title" className="section-title">
            Add this account to your authenticator
          </h2>
          <ol className="list-decimal space-y-4 pl-5 text-sm text-slate-700">
            {uriIsOtpauth && (
              <li>
                <figure role="img" aria-label={QR_LABEL} className="inline-flex flex-col items-start gap-2">
                  {/* Black on white keeps the contrast scanners need; generated in the browser only. */}
                  <QRCodeSVG
                    value={enrolment.otpauth_uri}
                    size={192}
                    level="M"
                    marginSize={4}
                    fgColor="#000000"
                    bgColor="#FFFFFF"
                    aria-hidden="true"
                    focusable="false"
                    className="rounded-lg border border-brand-navy/20"
                  />
                  <figcaption className="font-medium text-brand-navy">Scan this QR code with your authenticator app.</figcaption>
                </figure>
              </li>
            )}
            <li>
              <p>
                {uriIsOtpauth
                  ? 'If you cannot scan the code, enter this setup key in your authenticator app instead (time-based, 6 digits):'
                  : 'Enter this setup key in your authenticator app (time-based, 6 digits):'}
              </p>
              <p className="mt-2 flex flex-wrap items-center gap-3">
                <code aria-label="Setup key" className="rounded-lg bg-brand-surface px-3 py-1.5 font-mono text-base text-brand-ink">
                  {groupSecret(enrolment.secret)}
                </code>
                <button type="button" onClick={copySecret} className="btn-secondary">
                  Copy key
                </button>
                <span role="status">{copied}</span>
              </p>
              {uriIsOtpauth && (
                <p className="mt-2">
                  On this device you can instead{' '}
                  <a href={enrolment.otpauth_uri} className="font-medium text-brand-navy underline">
                    open the setup link in your authenticator app
                  </a>
                  .
                </p>
              )}
              <details className="mt-2">
                <summary className="cursor-pointer">Show the full setup link</summary>
                <p className="mt-1 break-all font-mono text-xs text-slate-600">{enrolment.otpauth_uri}</p>
              </details>
            </li>
            <li>Enter the code the app shows to finish.</li>
          </ol>
          <Field
            id="mfa-code"
            label="Authentication code"
            value={code}
            onChange={setCode}
            autoComplete="one-time-code"
            inputMode="numeric"
          />
          <button type="submit" disabled={busy} className="btn-primary">
            {busy ? 'Checking…' : 'Turn on two-factor authentication'}
          </button>
        </form>
      ) : (
        <div className="card space-y-4">
          <p className="text-sm text-slate-700">
            You will need an authenticator app such as a password manager or a TOTP app on your phone.
          </p>
          <div className="flex flex-wrap gap-3">
            <button type="button" onClick={start} disabled={busy} className="btn-primary">
              {busy ? 'Starting…' : 'Start setup'}
            </button>
            <Link to="/account" className="btn-secondary">
              Back to account
            </Link>
          </div>
        </div>
      )}
    </section>
  );
}
