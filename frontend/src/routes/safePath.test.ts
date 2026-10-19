import { describe, expect, it } from 'vitest';
import { isSafeAppPath, safePath } from './safePath';

describe('safePath', () => {
  it('keeps same-app paths, including query and hash', () => {
    expect(safePath('/')).toBe('/');
    expect(safePath('/courses/new')).toBe('/courses/new');
    expect(safePath('/runs/abc?tab=log#end')).toBe('/runs/abc?tab=log#end');
    expect(safePath('/profiles/a%5Cb')).toBe('/profiles/a%5Cb');
  });

  it('rejects protocol-relative and backslash paths (open redirect vectors)', () => {
    for (const bad of ['//evil.com', '/\\evil.com', '\\\\evil.com', '\\/evil.com', '/foo\\bar', '/\t/evil.com', '/\n/evil.com']) {
      expect(isSafeAppPath(bad)).toBe(false);
      expect(safePath(bad)).toBe('/');
    }
  });

  it('rejects absolute URLs, relative paths and non-strings', () => {
    for (const bad of ['https://evil.com', 'javascript:alert(1)', 'courses', '', ' /courses', undefined, null, 42, {}]) {
      expect(safePath(bad)).toBe('/');
    }
  });

  it('uses the provided fallback', () => {
    expect(safePath('//evil.com', '/courses/new')).toBe('/courses/new');
  });
});
