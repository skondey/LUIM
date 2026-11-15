import { describe, expect, it } from 'vitest';
import { initials, resolveDisplayName, uploadCandidate } from './identity';

describe('uploadCandidate', () => {
  it('trims the value and keeps it when it has 1 to 80 code points', () => {
    expect(uploadCandidate('  Ada  ')).toBe('Ada');
    expect(uploadCandidate('😀'.repeat(80))).toBe('😀'.repeat(80));
  });

  it('rejects empty, too long and control-character values', () => {
    expect(uploadCandidate('   ')).toBeNull();
    expect(uploadCandidate('a'.repeat(81))).toBeNull();
    expect(uploadCandidate('Ada\u0007')).toBeNull();
    expect(uploadCandidate(null)).toBeNull();
  });
});

describe('initials', () => {
  it('uses the first character of the first two words, uppercased', () => {
    expect(initials('ada lovelace')).toBe('AL');
    expect(initials('  grace   brewster hopper ')).toBe('GB');
    expect(initials('ada')).toBe('A');
    expect(initials('élan vital')).toBe('ÉV');
  });
});

describe('resolveDisplayName', () => {
  const email = 'ada.lovelace@example.com';

  it('prefers the Display_Name stored on the server', () => {
    expect(
      resolveDisplayName({ serverName: 'Ada L', stored: true, localName: 'Other', email }),
    ).toBe('Ada L');
  });

  it('shows a valid local name while the server holds none', () => {
    expect(
      resolveDisplayName({ serverName: 'ada.lovelace', stored: false, localName: ' Ada ', email }),
    ).toBe('Ada');
  });

  it('falls back to the email local part when no name is stored or valid', () => {
    expect(resolveDisplayName({ serverName: null, stored: false, localName: '  ', email })).toBe('ada.lovelace');
    expect(resolveDisplayName({ serverName: 'ada.lovelace', stored: false, localName: null, email })).toBe(
      'ada.lovelace',
    );
  });
});
