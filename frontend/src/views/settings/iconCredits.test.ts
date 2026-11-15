import { describe, expect, it } from 'vitest';
import { BUNDLED_CREDITS, creditLinks, httpLicenceUrl } from './iconCredits';

describe('httpLicenceUrl', () => {
  it('accepts a non-empty http or https URL and trims it', () => {
    expect(httpLicenceUrl(' https://example.com/licence ')).toBe('https://example.com/licence');
    expect(httpLicenceUrl('http://example.com')).toBe('http://example.com');
  });

  it('rejects absent, empty, non-string and non-web values', () => {
    expect(httpLicenceUrl(undefined)).toBeNull();
    expect(httpLicenceUrl('   ')).toBeNull();
    expect(httpLicenceUrl(42)).toBeNull();
    expect(httpLicenceUrl('javascript:alert(1)')).toBeNull();
    expect(httpLicenceUrl('not a url')).toBeNull();
  });
});

describe('creditLinks', () => {
  it('shows no link for the bundled project-authored glyphs', () => {
    expect(BUNDLED_CREDITS.length).toBeGreaterThan(0);
    expect(creditLinks(BUNDLED_CREDITS)).toEqual([]);
  });

  it('keeps only the entries with a web licence URL', () => {
    const links = creditLinks([
      { icon: 'a', source: 's', licence: 'l', licence_url: 'https://example.com/a' },
      { icon: 'b', source: 's', licence: 'l', licence_url: '' },
      { icon: 'c', source: 's', licence: 'l' },
    ]);
    expect(links).toEqual([{ icon: 'a', url: 'https://example.com/a' }]);
  });
});
