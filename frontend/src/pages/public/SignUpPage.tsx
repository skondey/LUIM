import { useEffect, useState, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { apiFetch } from '../../api/client';
import { createAccountHeading } from '../../branding/strings';
import { usePublicProductName } from '../../components/PublicHeader';
import { AuthShell, BUTTON_CLASS, FormAlert, LINK_CLASS, TextField, errorMessage, fieldErrors } from './authUi';

export const REGISTER_PATH = '/api/auth/register';
export const LEGAL_PATH = '/api/legal';

interface LegalDocumentView {
  type: string;
  version: string;
  effective_date: string;
  url: string;
}

interface RegisterBody {
  email: string;
  password: string;
  display_name?: string;
  terms_version?: string;
  privacy_version?: string;
}

const KNOWN_FIELDS = new Set(['email', 'password', 'display_name', 'legal']);

/**
 * Self sign-up (Req 5.1, 5.6, 5.7, 5.9). The server answers 202 for new and
 * existing addresses alike, so success always leads to `/verify-pending`.
 * On an error the email and display name stay, the password is cleared.
 */
export default function SignUpPage() {
  const navigate = useNavigate();
  const productName = usePublicProductName();
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  const [termsAccepted, setTermsAccepted] = useState(false);
  const [privacyAccepted, setPrivacyAccepted] = useState(false);
  const [versions, setVersions] = useState<{ terms?: string; privacy?: string }>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    let cancelled = false;
    apiFetch<{ documents?: LegalDocumentView[] }>(LEGAL_PATH, { skipAuth: true })
      .then((body) => {
        if (cancelled) return;
        const docs = Array.isArray(body?.documents) ? body.documents : [];
        setVersions({
          terms: docs.find((d) => d.type === 'terms')?.version,
          privacy: docs.find((d) => d.type === 'privacy')?.version,
        });
      })
      .catch(() => {
        // Without versions the server reports the legal field as missing.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setErrors({});
    setFormError(null);
    const body: RegisterBody = { email: email.trim(), password };
    if (displayName.trim()) body.display_name = displayName.trim();
    if (termsAccepted && privacyAccepted && versions.terms && versions.privacy) {
      body.terms_version = versions.terms;
      body.privacy_version = versions.privacy;
    }
    try {
      await apiFetch(REGISTER_PATH, { method: 'POST', body: JSON.stringify(body), skipAuth: true });
      navigate('/verify-pending', { replace: true, state: { email: body.email } });
    } catch (err) {
      setPassword('');
      const perField = fieldErrors(err);
      setErrors(perField);
      const hasKnown = Object.keys(perField).some((k) => KNOWN_FIELDS.has(k));
      if (!hasKnown) setFormError(errorMessage(err, 'Sign-up failed. Try again.'));
      setSubmitting(false);
    }
  }

  const legalErrorId = 'sign-up-legal-error';

  return (
    <AuthShell title={createAccountHeading(productName)}>
      <form onSubmit={onSubmit} noValidate className="space-y-4">
        <TextField
          id="sign-up-display-name"
          label="Display name (optional)"
          type="text"
          autoComplete="nickname"
          maxLength={100}
          value={displayName}
          onChange={setDisplayName}
          error={errors.display_name}
        />
        <TextField
          id="sign-up-email"
          label="Email"
          type="email"
          autoComplete="email"
          required
          maxLength={254}
          value={email}
          onChange={setEmail}
          error={errors.email}
        />
        <TextField
          id="sign-up-password"
          label="Password (12 to 128 characters)"
          type="password"
          autoComplete="new-password"
          required
          maxLength={128}
          value={password}
          onChange={setPassword}
          error={errors.password}
        />
        <fieldset aria-describedby={errors.legal ? legalErrorId : undefined} className="space-y-2">
          <legend className="sr-only">Legal agreements</legend>
          <div className="flex items-start gap-2">
            <input
              id="sign-up-terms"
              type="checkbox"
              checked={termsAccepted}
              onChange={(e) => setTermsAccepted(e.target.checked)}
              className="mt-1"
            />
            <label htmlFor="sign-up-terms" className="text-sm text-fg">
              I accept the{' '}
              <Link to="/legal/terms" target="_blank" rel="noopener noreferrer" className={LINK_CLASS}>
                terms of service
              </Link>
            </label>
          </div>
          <div className="flex items-start gap-2">
            <input
              id="sign-up-privacy"
              type="checkbox"
              checked={privacyAccepted}
              onChange={(e) => setPrivacyAccepted(e.target.checked)}
              className="mt-1"
            />
            <label htmlFor="sign-up-privacy" className="text-sm text-fg">
              I accept the{' '}
              <Link to="/legal/privacy" target="_blank" rel="noopener noreferrer" className={LINK_CLASS}>
                privacy policy
              </Link>
            </label>
          </div>
          {errors.legal && (
            <p id={legalErrorId} role="alert" className="text-sm text-danger">
              {errors.legal}
            </p>
          )}
        </fieldset>
        <FormAlert message={formError} />
        <button type="submit" disabled={submitting} className={BUTTON_CLASS}>
          {submitting ? 'Creating account…' : 'Create account'}
        </button>
      </form>
      <p className="mt-6 text-center text-sm text-fg">
        Already registered?{' '}
        <Link to="/sign-in" className={LINK_CLASS}>
          Sign in
        </Link>
      </p>
    </AuthShell>
  );
}
