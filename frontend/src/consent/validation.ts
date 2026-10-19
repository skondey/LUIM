/** Pure consent-form model, validation and payload building (Requirements 11.1, 11.4, 11.5). */

export const CONSENT_TEXT_VERSION = 'voice-consent-v1';
/** Longest expiry the form accepts. Adjust to match the organisation's policy. */
export const MAX_CONSENT_YEARS = 5;

export type ConsentUse = 'course_narration' | 'previews' | 'corrections';
export type CourseScope = 'all_my_courses' | 'specific_courses';
export type SignatureMethod = 'drawn' | 'typed';

export const CONSENT_USES: ReadonlyArray<{ value: ConsentUse; label: string }> = [
  { value: 'course_narration', label: 'Narrating lessons in courses I author' },
  { value: 'previews', label: 'Generating voice previews and samples for my review' },
  { value: 'corrections', label: 'Re-generating individual lines when I request corrections' },
];

export interface ConsentFormValues {
  fullName: string;
  uses: ConsentUse[];
  courseScope: CourseScope;
  /** Comma or newline separated course IDs, only used for specific_courses. */
  courseIds: string;
  /** YYYY-MM-DD */
  expiresOn: string;
  acknowledgeRevocation: boolean;
  agree: boolean;
  signatureDataUrl: string | null;
  signatureMethod: SignatureMethod;
}

export type ConsentErrors = Partial<Record<keyof ConsentFormValues, string>>;

export interface ConsentPayload {
  full_name: string;
  uses: ConsentUse[];
  course_scope: CourseScope;
  course_ids: string[];
  expires_on: string;
  revocation_acknowledged: true;
  agreed: true;
  signature_png: string;
  signature_method: SignatureMethod;
  signed_at: string;
  consent_text_version: string;
}

const PNG_DATA_URL_PREFIX = 'data:image/png;base64,';
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

/** Local calendar date as YYYY-MM-DD. */
export function toIsoDate(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

export function addYears(d: Date, years: number): Date {
  const out = new Date(d.getTime());
  out.setFullYear(out.getFullYear() + years);
  return out;
}

function isRealDate(iso: string): boolean {
  if (!ISO_DATE.test(iso)) return false;
  const [y, m, d] = iso.split('-').map(Number);
  const dt = new Date(y, m - 1, d);
  return dt.getFullYear() === y && dt.getMonth() === m - 1 && dt.getDate() === d;
}

export function parseCourseIds(raw: string): string[] {
  const ids = raw
    .split(/[\n,]/)
    .map((s) => s.trim())
    .filter(Boolean);
  return [...new Set(ids)];
}

export function defaultConsentValues(today: Date = new Date()): ConsentFormValues {
  return {
    fullName: '',
    uses: [],
    courseScope: 'all_my_courses',
    courseIds: '',
    expiresOn: toIsoDate(addYears(today, 1)),
    acknowledgeRevocation: false,
    agree: false,
    signatureDataUrl: null,
    signatureMethod: 'drawn',
  };
}

export function validateConsent(values: ConsentFormValues, today: Date = new Date()): ConsentErrors {
  const errors: ConsentErrors = {};

  const name = values.fullName.trim();
  if (name.length < 2) {
    errors.fullName = 'Enter your full legal name.';
  } else if (name.length > 120) {
    errors.fullName = 'Name must be 120 characters or fewer.';
  } else if (!/\p{L}/u.test(name)) {
    errors.fullName = 'Name must contain letters.';
  }

  if (values.uses.length === 0) {
    errors.uses = 'Choose at least one way your voice may be used.';
  }

  if (values.courseScope === 'specific_courses' && parseCourseIds(values.courseIds).length === 0) {
    errors.courseIds = 'List at least one course ID, or allow all courses you author.';
  }

  const todayIso = toIsoDate(today);
  const maxIso = toIsoDate(addYears(today, MAX_CONSENT_YEARS));
  if (!isRealDate(values.expiresOn)) {
    errors.expiresOn = 'Enter a valid expiry date.';
  } else if (values.expiresOn <= todayIso) {
    errors.expiresOn = 'Expiry date must be in the future.';
  } else if (values.expiresOn > maxIso) {
    errors.expiresOn = `Expiry date can be at most ${MAX_CONSENT_YEARS} years from today.`;
  }

  if (!values.acknowledgeRevocation) {
    errors.acknowledgeRevocation = 'Confirm that you understand how to revoke consent.';
  }
  if (!values.agree) {
    errors.agree = 'You must agree to the terms to continue.';
  }

  const sig = values.signatureDataUrl;
  if (!sig || !sig.startsWith(PNG_DATA_URL_PREFIX) || sig.length <= PNG_DATA_URL_PREFIX.length) {
    errors.signatureDataUrl = 'Add your signature.';
  }

  return errors;
}

export function hasErrors(errors: ConsentErrors): boolean {
  return Object.keys(errors).length > 0;
}

/** Build the POST /api/voice/consent body. Call only after validateConsent returns no errors. */
export function buildConsentPayload(values: ConsentFormValues, signedAt: Date = new Date()): ConsentPayload {
  return {
    full_name: values.fullName.trim(),
    uses: [...values.uses],
    course_scope: values.courseScope,
    course_ids: values.courseScope === 'specific_courses' ? parseCourseIds(values.courseIds) : [],
    expires_on: values.expiresOn,
    revocation_acknowledged: true,
    agreed: true,
    signature_png: values.signatureDataUrl ?? '',
    signature_method: values.signatureMethod,
    signed_at: signedAt.toISOString(),
    consent_text_version: CONSENT_TEXT_VERSION,
  };
}

export interface StoredConsent {
  consentId: string;
  fullName: string;
  expiresOn: string;
  signedAt: string;
}

/** A stored consent is usable for enrollment only while it has not expired. */
export function isConsentActive(consent: StoredConsent | null, today: Date = new Date()): consent is StoredConsent {
  return !!consent && !!consent.consentId && consent.expiresOn > toIsoDate(today);
}
