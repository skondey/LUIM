import { describe, expect, it } from 'vitest';
import {
  buildConsentPayload,
  CONSENT_TEXT_VERSION,
  defaultConsentValues,
  hasErrors,
  isConsentActive,
  parseCourseIds,
  validateConsent,
  type ConsentFormValues,
} from './validation';

const TODAY = new Date(2025, 0, 15); // 15 Jan 2025, local time
const SIG = 'data:image/png;base64,iVBORw0KGgo=';

function valid(overrides: Partial<ConsentFormValues> = {}): ConsentFormValues {
  return {
    ...defaultConsentValues(TODAY),
    fullName: 'Jane Doe',
    uses: ['course_narration'],
    acknowledgeRevocation: true,
    agree: true,
    signatureDataUrl: SIG,
    ...overrides,
  };
}

describe('validateConsent', () => {
  it('accepts a complete form', () => {
    expect(validateConsent(valid(), TODAY)).toEqual({});
  });

  it('defaults expiry to one year ahead', () => {
    expect(defaultConsentValues(TODAY).expiresOn).toBe('2026-01-15');
  });

  it('flags every missing field on an empty form', () => {
    const errors = validateConsent(defaultConsentValues(TODAY), TODAY);
    expect(Object.keys(errors).sort()).toEqual(
      ['acknowledgeRevocation', 'agree', 'fullName', 'signatureDataUrl', 'uses'].sort(),
    );
    expect(hasErrors(errors)).toBe(true);
  });

  it('requires a real name', () => {
    expect(validateConsent(valid({ fullName: ' J ' }), TODAY).fullName).toBeDefined();
    expect(validateConsent(valid({ fullName: '12345' }), TODAY).fullName).toBeDefined();
    expect(validateConsent(valid({ fullName: 'José Álvarez' }), TODAY).fullName).toBeUndefined();
  });

  it('requires course IDs when scope is specific', () => {
    expect(validateConsent(valid({ courseScope: 'specific_courses', courseIds: ' , ' }), TODAY).courseIds).toBeDefined();
    expect(
      validateConsent(valid({ courseScope: 'specific_courses', courseIds: 'course-1' }), TODAY).courseIds,
    ).toBeUndefined();
  });

  it('requires an expiry date in the future and within the max window', () => {
    expect(validateConsent(valid({ expiresOn: '2025-01-15' }), TODAY).expiresOn).toBeDefined(); // today
    expect(validateConsent(valid({ expiresOn: '2024-12-31' }), TODAY).expiresOn).toBeDefined();
    expect(validateConsent(valid({ expiresOn: '2025-01-16' }), TODAY).expiresOn).toBeUndefined();
    expect(validateConsent(valid({ expiresOn: '2030-01-15' }), TODAY).expiresOn).toBeUndefined();
    expect(validateConsent(valid({ expiresOn: '2030-01-16' }), TODAY).expiresOn).toBeDefined();
    expect(validateConsent(valid({ expiresOn: '2025-02-30' }), TODAY).expiresOn).toBeDefined();
    expect(validateConsent(valid({ expiresOn: '' }), TODAY).expiresOn).toBeDefined();
  });

  it('requires a PNG data URL signature', () => {
    expect(validateConsent(valid({ signatureDataUrl: null }), TODAY).signatureDataUrl).toBeDefined();
    expect(validateConsent(valid({ signatureDataUrl: 'data:image/png;base64,' }), TODAY).signatureDataUrl).toBeDefined();
    expect(validateConsent(valid({ signatureDataUrl: 'data:image/jpeg;base64,abc' }), TODAY).signatureDataUrl).toBeDefined();
  });

  it('requires both checkboxes', () => {
    expect(validateConsent(valid({ agree: false }), TODAY).agree).toBeDefined();
    expect(validateConsent(valid({ acknowledgeRevocation: false }), TODAY).acknowledgeRevocation).toBeDefined();
  });
});

describe('parseCourseIds', () => {
  it('splits on commas/newlines, trims and de-duplicates', () => {
    expect(parseCourseIds('a, b\n c,,a')).toEqual(['a', 'b', 'c']);
  });
});

describe('buildConsentPayload', () => {
  it('produces the API body with timestamp and terms version', () => {
    const signedAt = new Date('2025-01-15T10:00:00.000Z');
    const payload = buildConsentPayload(
      valid({ fullName: '  Jane Doe ', courseScope: 'specific_courses', courseIds: 'c1, c2' }),
      signedAt,
    );
    expect(payload).toMatchObject({
      full_name: 'Jane Doe',
      uses: ['course_narration'],
      course_scope: 'specific_courses',
      course_ids: ['c1', 'c2'],
      expires_on: '2026-01-15',
      signature_png: SIG,
      signature_method: 'drawn',
      signed_at: '2025-01-15T10:00:00.000Z',
      consent_text_version: CONSENT_TEXT_VERSION,
      agreed: true,
      revocation_acknowledged: true,
    });
  });

  it('omits course IDs when all courses are allowed', () => {
    expect(buildConsentPayload(valid({ courseIds: 'ignored' })).course_ids).toEqual([]);
  });
});

describe('isConsentActive', () => {
  const stored = { consentId: 'c-1', fullName: 'Jane', expiresOn: '2025-06-01', signedAt: '2025-01-01T00:00:00Z' };
  it('is active before expiry and inactive on/after it', () => {
    expect(isConsentActive(stored, TODAY)).toBe(true);
    expect(isConsentActive(stored, new Date(2025, 5, 1))).toBe(false);
    expect(isConsentActive(null, TODAY)).toBe(false);
  });
});
