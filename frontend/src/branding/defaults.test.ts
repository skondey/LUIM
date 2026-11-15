import { describe, expect, it } from 'vitest';
import defaultDocument from '@branding/default.json';
import { BUNDLED_DEFAULT_DOCUMENT, ICON_GLYPHS, imagePathProblem, loadDefaultBranding } from './defaults';

interface FontManifest {
  families: { family: string }[];
}

// Read through Vite so the test does not depend on the working directory or on Node types.
const fontManifests = import.meta.glob('../../../assets/fonts/fonts.json', {
  eager: true,
  import: 'default',
}) as Record<string, FontManifest>;
const fontManifest = Object.values(fontManifests)[0];
if (!fontManifest) throw new Error('assets/fonts/fonts.json was not found');
const ALLOWED_FONTS = fontManifest.families.map((family) => family.family);

const options = { allowedFonts: ALLOWED_FONTS, allowedGlyphs: ICON_GLYPHS };

function withEdits(edit: (doc: Record<string, unknown>) => void): Record<string, unknown> {
  const doc = structuredClone(defaultDocument) as Record<string, unknown>;
  edit(doc);
  return doc;
}

describe('bundled Default_Branding', () => {
  it('passes every field and Contrast_Check rule except icon_owner, which the operator sets (Open Question 1)', () => {
    const result = loadDefaultBranding(BUNDLED_DEFAULT_DOCUMENT, options);
    const problems = result.ok ? [] : result.problems;
    expect(problems.filter((problem) => problem.field !== 'icon_owner')).toEqual([]);
  });

  it('uses the Reference_Design values for colours, fonts and the greeting (Req 3.2, 3.3)', () => {
    expect(defaultDocument.fields.background).toBe('#070a10');
    expect(defaultDocument.fields.accent).toBe('#edcf8b');
    expect(defaultDocument.fields.font_body).toBe('DM Sans');
    expect(defaultDocument.fields.font_heading).toBe('Manrope');
    expect(defaultDocument.fields.greeting).toBe('Good to see you, {name}');
    expect(defaultDocument.fields.inspiration_topics).toHaveLength(8);
  });
});

describe('loadDefaultBranding', () => {
  it('rejects an unknown top-level key', () => {
    const result = loadDefaultBranding(withEdits((doc) => (doc.extra = true)), options);
    expect(result.ok).toBe(false);
    if (!result.ok) expect(result.problems[0]).toMatchObject({ field: 'extra', rule: 'schema' });
  });

  it('rejects an unsupported schema_version', () => {
    const result = loadDefaultBranding(withEdits((doc) => (doc.schema_version = 2)), options);
    expect(result.ok).toBe(false);
    if (!result.ok) expect(result.problems[0]?.field).toBe('schema_version');
  });

  it('reports a Contrast_Check failure against a colour field', () => {
    const result = loadDefaultBranding(
      withEdits((doc) => ((doc.fields as Record<string, unknown>).accent = '#1a1a1a')),
      options,
    );
    expect(result.ok).toBe(false);
    if (!result.ok) expect(result.problems.some((problem) => problem.rule === 'contrast')).toBe(true);
  });

  it('reports a missing field and a field set to null', () => {
    const missing = loadDefaultBranding(
      withEdits((doc) => delete (doc.fields as Record<string, unknown>).tagline),
      options,
    );
    expect(missing.ok).toBe(false);
    if (!missing.ok) expect(missing.problems).toContainEqual(expect.objectContaining({ field: 'tagline', rule: 'field' }));

    const nulled = loadDefaultBranding(
      withEdits((doc) => ((doc.fields as Record<string, unknown>).tagline = null)),
      options,
    );
    expect(nulled.ok).toBe(false);
    if (!nulled.ok) expect(nulled.problems).toContainEqual(expect.objectContaining({ field: 'tagline' }));
  });

  it('rejects image references that leave the asset root or have a wrong extension', () => {
    const escaping = loadDefaultBranding(
      withEdits((doc) => ((doc.fields as Record<string, unknown>).logo = { file: '../secret/logo.png' })),
      options,
    );
    expect(escaping.ok).toBe(false);
    if (!escaping.ok) expect(escaping.problems).toContainEqual(expect.objectContaining({ field: 'logo', rule: 'reference' }));
    expect(imagePathProblem('design/luim/assets/logo.gif')).toMatch(/extension/);
    expect(imagePathProblem('design/luim/assets/logo.gif', true)).toBeNull(); // the logo field only
    expect(imagePathProblem('design/luim/assets/brand.gif', false)).toMatch(/extension/);
    expect(imagePathProblem('design/luim/assets/logo.png')).toBeNull();
  });
});
