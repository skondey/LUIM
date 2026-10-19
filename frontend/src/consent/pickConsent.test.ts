import { describe, expect, it } from 'vitest';
import type { ConsentListItem } from '../api/voice';
import { formatConsentExpiry, pickDefaultConsent, usableConsents } from './pickConsent';
import type { StoredConsent } from './validation';

const today = new Date(2030, 0, 1);

function item(id: string, signedAt: string, extra: Partial<ConsentListItem> = {}): ConsentListItem {
  return {
    consent_id: id,
    speaker_name: 'Jane Lecturer',
    signed_at: signedAt,
    expires_at: '2031-01-01T00:00:00+00:00',
    status: 'in_force',
    linked_profile_id: null,
    ...extra,
  };
}

const list: ConsentListItem[] = [
  item('old', '2029-06-01T10:00:00+00:00'),
  item('linked', '2029-12-30T10:00:00+00:00', { linked_profile_id: 'p1' }),
  item('expired', '2029-12-31T10:00:00+00:00', { status: 'expired' }),
  item('newest', '2029-12-15T10:00:00+00:00'),
  item('revoked', '2029-12-20T10:00:00+00:00', { status: 'revoked' }),
];

const session: StoredConsent = {
  consentId: 'session',
  fullName: 'Jane Lecturer',
  expiresOn: '2031-01-01',
  signedAt: '2029-12-31T09:00:00Z',
};

describe('usableConsents', () => {
  it('keeps unlinked in-force consents, newest first', () => {
    expect(usableConsents(list).map((c) => c.consent_id)).toEqual(['newest', 'old']);
  });
});

describe('pickDefaultConsent', () => {
  it('prefers the URL parameter over everything else', () => {
    expect(pickDefaultConsent({ urlConsentId: ' from-url ', context: session, consents: list, today })).toBe(
      'from-url',
    );
  });

  it('uses the session consent when active and not known to be unusable', () => {
    expect(pickDefaultConsent({ urlConsentId: null, context: session, consents: [], today })).toBe('session');
    expect(pickDefaultConsent({ context: session, consents: [...list, item('session', session.signedAt)], today })).toBe(
      'session',
    );
  });

  it('skips a session consent that is expired or already linked', () => {
    const expired = { ...session, expiresOn: '2029-12-31' };
    expect(pickDefaultConsent({ context: expired, consents: list, today })).toBe('newest');
    const linked = [...list, item('session', session.signedAt, { linked_profile_id: 'p2' })];
    expect(pickDefaultConsent({ context: session, consents: linked, today })).toBe('newest');
  });

  it('falls back to the newest usable consent, else empty', () => {
    expect(pickDefaultConsent({ urlConsentId: '', context: null, consents: list, today })).toBe('newest');
    expect(pickDefaultConsent({ consents: list.filter((c) => c.status !== 'in_force'), today })).toBe('');
    expect(pickDefaultConsent({})).toBe('');
  });
});

describe('formatConsentExpiry', () => {
  it('shows the date part or "no expiry"', () => {
    expect(formatConsentExpiry('2031-01-01T00:00:00+00:00')).toBe('2031-01-01');
    expect(formatConsentExpiry(null)).toBe('no expiry');
  });
});
