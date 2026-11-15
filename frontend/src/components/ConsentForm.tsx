import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  addYears,
  buildConsentPayload,
  CONSENT_USES,
  defaultConsentValues,
  hasErrors,
  MAX_CONSENT_YEARS,
  toIsoDate,
  validateConsent,
  type ConsentErrors,
  type ConsentFormValues,
  type ConsentPayload,
  type ConsentUse,
} from '../consent/validation';
import { useOrgProductName } from '../branding/useOrgProductName';
import SignatureField from './SignatureField';

interface ConsentFormProps {
  onSubmit: (payload: ConsentPayload) => Promise<void>;
}

const FIELD_IDS: Record<keyof ConsentFormValues, string> = {
  fullName: 'consent-full-name',
  uses: 'consent-use-course_narration',
  courseScope: 'consent-scope-all',
  courseIds: 'consent-course-ids',
  expiresOn: 'consent-expires-on',
  acknowledgeRevocation: 'consent-revocation',
  agree: 'consent-agree',
  signatureDataUrl: 'consent-signature',
  signatureMethod: 'consent-signature',
};

export default function ConsentForm({ onSubmit }: ConsentFormProps) {
  const [values, setValues] = useState<ConsentFormValues>(() => defaultConsentValues());
  const [errors, setErrors] = useState<ConsentErrors>({});
  const [submitted, setSubmitted] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const summaryRef = useRef<HTMLDivElement | null>(null);
  const productName = useOrgProductName();

  const today = new Date();
  const minDate = toIsoDate(new Date(today.getFullYear(), today.getMonth(), today.getDate() + 1));
  const maxDate = toIsoDate(addYears(today, MAX_CONSENT_YEARS));

  // After the first submit attempt, re-validate live so errors clear as they are fixed.
  useEffect(() => {
    if (submitted) setErrors(validateConsent(values));
  }, [values, submitted]);

  const update = <K extends keyof ConsentFormValues>(key: K, value: ConsentFormValues[K]) => {
    setValues((prev) => ({ ...prev, [key]: value }));
  };

  const toggleUse = (use: ConsentUse, checked: boolean) => {
    update('uses', checked ? [...values.uses, use] : values.uses.filter((u) => u !== use));
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setSubmitted(true);
    const found = validateConsent(values);
    setErrors(found);
    if (hasErrors(found)) {
      // Move focus to the error summary so screen reader users hear what to fix.
      requestAnimationFrame(() => summaryRef.current?.focus());
      return;
    }
    setSubmitting(true);
    try {
      await onSubmit(buildConsentPayload(values));
    } finally {
      setSubmitting(false);
    }
  };

  const errorId = (key: keyof ConsentFormValues) => `${FIELD_IDS[key]}-error`;
  const errorEntries = Object.entries(errors) as [keyof ConsentFormValues, string][];

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-6">
      {errorEntries.length > 0 && (
        <div
          ref={summaryRef}
          tabIndex={-1}
          role="alert"
          aria-labelledby="consent-error-title"
          className="rounded-md border-2 border-red-700 bg-red-50 p-4"
        >
          <h2 id="consent-error-title" className="font-sans text-base font-semibold text-red-800">
            Please fix the following before signing
          </h2>
          <ul className="mt-2 list-disc pl-5 text-sm text-red-800">
            {errorEntries.map(([key, msg]) => (
              <li key={key}>
                <a href={`#${FIELD_IDS[key]}`} className="underline">
                  {msg}
                </a>
              </li>
            ))}
          </ul>
        </div>
      )}

      <section aria-labelledby="terms-title" className="card space-y-3 text-sm leading-relaxed">
        <h2 id="terms-title" className="text-xl">
          Voice consent terms
        </h2>
        <p>
          <strong>What we create.</strong> {productName} will build a synthetic model of your voice from the
          recordings you provide. The model is used only for the purposes you select below.
        </p>
        <p>
          <strong>Scope.</strong> Your voice may only narrate the courses and uses you choose on this form. It will not
          be used for other people&apos;s content, advertising, or any purpose you have not selected.
        </p>
        <p>
          <strong>Expiry.</strong> Consent ends on the expiry date you set. After that date no new audio is generated
          with your voice until you sign again.
        </p>
        <p>
          <strong>Your right to revoke.</strong> You can withdraw consent at any time from your voice profile settings.
          Revoking stops all new synthesis immediately and schedules your voice model and enrollment recordings for
          deletion.
        </p>
      </section>

      <div className="card space-y-6">
        <div>
          <label htmlFor={FIELD_IDS.fullName} className="field-label">
            Full legal name
          </label>
          <input
            id={FIELD_IDS.fullName}
            type="text"
            autoComplete="name"
            className="field-input"
            value={values.fullName}
            onChange={(e) => update('fullName', e.target.value)}
            aria-invalid={!!errors.fullName || undefined}
            aria-describedby={errors.fullName ? errorId('fullName') : undefined}
          />
          {errors.fullName && (
            <p id={errorId('fullName')} className="field-error">
              {errors.fullName}
            </p>
          )}
        </div>

        <fieldset aria-describedby={errors.uses ? errorId('uses') : undefined}>
          <legend className="field-label">Permitted uses of my voice</legend>
          <div className="space-y-2">
            {CONSENT_USES.map((u) => (
              <label key={u.value} className="flex items-start gap-2 text-sm">
                <input
                  id={`consent-use-${u.value}`}
                  type="checkbox"
                  className="mt-0.5 h-4 w-4"
                  checked={values.uses.includes(u.value)}
                  onChange={(e) => toggleUse(u.value, e.target.checked)}
                />
                {u.label}
              </label>
            ))}
          </div>
          {errors.uses && (
            <p id={errorId('uses')} className="field-error">
              {errors.uses}
            </p>
          )}
        </fieldset>

        <fieldset>
          <legend className="field-label">Which courses</legend>
          <div className="space-y-2 text-sm">
            <label className="flex items-center gap-2">
              <input
                id={FIELD_IDS.courseScope}
                type="radio"
                name="course-scope"
                className="h-4 w-4"
                checked={values.courseScope === 'all_my_courses'}
                onChange={() => update('courseScope', 'all_my_courses')}
              />
              All courses I author
            </label>
            <label className="flex items-center gap-2">
              <input
                type="radio"
                name="course-scope"
                className="h-4 w-4"
                checked={values.courseScope === 'specific_courses'}
                onChange={() => update('courseScope', 'specific_courses')}
              />
              Only specific courses
            </label>
          </div>
          {values.courseScope === 'specific_courses' && (
            <div className="mt-3">
              <label htmlFor={FIELD_IDS.courseIds} className="field-label">
                Course IDs
              </label>
              <textarea
                id={FIELD_IDS.courseIds}
                rows={3}
                className="field-input"
                value={values.courseIds}
                onChange={(e) => update('courseIds', e.target.value)}
                aria-invalid={!!errors.courseIds || undefined}
                aria-describedby={`consent-course-ids-hint${errors.courseIds ? ` ${errorId('courseIds')}` : ''}`}
              />
              <p id="consent-course-ids-hint" className="field-hint">
                Separate IDs with commas or new lines.
              </p>
              {errors.courseIds && (
                <p id={errorId('courseIds')} className="field-error">
                  {errors.courseIds}
                </p>
              )}
            </div>
          )}
        </fieldset>

        <div>
          <label htmlFor={FIELD_IDS.expiresOn} className="field-label">
            Consent expires on
          </label>
          <input
            id={FIELD_IDS.expiresOn}
            type="date"
            className="field-input max-w-xs"
            min={minDate}
            max={maxDate}
            value={values.expiresOn}
            onChange={(e) => update('expiresOn', e.target.value)}
            aria-invalid={!!errors.expiresOn || undefined}
            aria-describedby={`consent-expires-hint${errors.expiresOn ? ` ${errorId('expiresOn')}` : ''}`}
          />
          <p id="consent-expires-hint" className="field-hint">
            Up to {MAX_CONSENT_YEARS} years from today.
          </p>
          {errors.expiresOn && (
            <p id={errorId('expiresOn')} className="field-error">
              {errors.expiresOn}
            </p>
          )}
        </div>

        <div>
          <span className="field-label" id="consent-signature-label">
            Signature
          </span>
          <SignatureField
            id={FIELD_IDS.signatureDataUrl}
            value={values.signatureDataUrl}
            typedName={values.fullName}
            invalid={!!errors.signatureDataUrl}
            describedBy={errors.signatureDataUrl ? errorId('signatureDataUrl') : undefined}
            onChange={(dataUrl, method) => {
              setValues((prev) => ({ ...prev, signatureDataUrl: dataUrl, signatureMethod: method }));
            }}
          />
          {errors.signatureDataUrl && (
            <p id={errorId('signatureDataUrl')} className="field-error">
              {errors.signatureDataUrl}
            </p>
          )}
        </div>

        <div className="space-y-3 text-sm">
          <div>
            <label className="flex items-start gap-2">
              <input
                id={FIELD_IDS.acknowledgeRevocation}
                type="checkbox"
                className="mt-0.5 h-4 w-4"
                checked={values.acknowledgeRevocation}
                onChange={(e) => update('acknowledgeRevocation', e.target.checked)}
                aria-invalid={!!errors.acknowledgeRevocation || undefined}
                aria-describedby={errors.acknowledgeRevocation ? errorId('acknowledgeRevocation') : undefined}
              />
              I understand I can revoke this consent at any time and that revoking stops new synthesis.
            </label>
            {errors.acknowledgeRevocation && (
              <p id={errorId('acknowledgeRevocation')} className="field-error">
                {errors.acknowledgeRevocation}
              </p>
            )}
          </div>
          <div>
            <label className="flex items-start gap-2">
              <input
                id={FIELD_IDS.agree}
                type="checkbox"
                className="mt-0.5 h-4 w-4"
                checked={values.agree}
                onChange={(e) => update('agree', e.target.checked)}
                aria-invalid={!!errors.agree || undefined}
                aria-describedby={errors.agree ? errorId('agree') : undefined}
              />
              I am the person whose voice will be recorded, and I agree to the terms above.
            </label>
            {errors.agree && (
              <p id={errorId('agree')} className="field-error">
                {errors.agree}
              </p>
            )}
          </div>
        </div>

        <button type="submit" className="btn-primary" disabled={submitting}>
          {submitting ? 'Saving consent…' : 'Sign and save consent'}
        </button>
      </div>
    </form>
  );
}
