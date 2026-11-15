import { describe, expect, it } from 'vitest';
import defaultDocument from '@branding/default.json';
import { ICON_GLYPHS } from './defaults';
import { type AssetInfo, type ValidationContext, validateSubmission } from './validate';
import { type OrgBranding } from './resolve';

const defaults: Record<string, unknown> = { ...defaultDocument.fields, locked_fields: defaultDocument.locked_fields };
const ALLOWED_FONTS = ['DM Sans', 'Manrope', 'Inter', 'Fraunces', 'Georgia', 'Arial'];

function ctx(overrides: Partial<ValidationContext> = {}): ValidationContext {
  return { default: defaults, allowedFonts: ALLOWED_FONTS, allowedGlyphs: ICON_GLYPHS, ...overrides };
}

const problemNames = (problems: { name: string; rule: string }[]) => problems.map((p) => `${p.name}:${p.rule}`);

describe('validateSubmission: Org_Branding', () => {
  it('accepts a valid colour and stores it lower-case', () => {
    const result = validateSubmission('org', { accent: '#EDCF8B' }, ctx());
    expect(result.ok).toBe(true);
    expect(result.stored_values.accent).toBe('#edcf8b');
    expect(result.effective?.values.accent).toBe('#edcf8b');
  });

  it('reports every failing field, not only the first', () => {
    const result = validateSubmission(
      'org',
      { accent: 'nope', product_name: '', hero_features: 'x' },
      ctx(),
    );
    expect(result.ok).toBe(false);
    expect(problemNames(result.problems)).toEqual([
      'accent:invalid_colour',
      'product_name:too_short',
      'hero_features:invalid_type',
    ]);
    expect(result.stored_values).toEqual({});
  });

  it('rejects an unknown field name', () => {
    const result = validateSubmission('org', { not_a_field: 'x' }, ctx());
    expect(problemNames(result.problems)).toEqual(['not_a_field:unknown_field']);
  });

  it('applies the text rules: placeholders, control characters and NFC normalisation', () => {
    expect(problemNames(validateSubmission('org', { greeting: 'Hi {first}' }, ctx()).problems)).toEqual([
      'greeting:placeholder',
    ]);
    expect(validateSubmission('org', { greeting: 'Hi {name}' }, ctx()).ok).toBe(true);
    expect(problemNames(validateSubmission('org', { tagline: 'Learn\u0007' }, ctx()).problems)).toEqual([
      'tagline:control_characters',
    ]);
    const composed = validateSubmission('org', { workspace_label: 'Cafe\u0301' }, ctx());
    expect(composed.stored_values.workspace_label).toBe('Caf\u00e9');
  });

  it('checks fonts against the Allowed_Font_List and topic glyphs against the Allowed_Icon_Set', () => {
    expect(problemNames(validateSubmission('org', { font_body: 'Comic Sans' }, ctx()).problems)).toEqual([
      'font_body:font_not_allowed',
    ]);
    const topics = [{ label: 'Music', glyph: '?', tint: '#183d35' }];
    expect(problemNames(validateSubmission('org', { inspiration_topics: topics }, ctx()).problems)).toEqual([
      'inspiration_topics:glyph_not_allowed',
    ]);
  });

  it('reports a failing Contrast_Pair when every colour in it is well formed (Req 22.7)', () => {
    const result = validateSubmission('org', { accent: '#1a1a1a' }, ctx());
    expect(result.ok).toBe(false);
    expect(result.problems).toEqual([]);
    expect(result.pairs.some((p) => p.foreground === 'accent' && p.background === 'background')).toBe(true);
  });

  it('leaves out failing pairs that depend on a colour that failed its own check', () => {
    const result = validateSubmission('org', { background: '#zzzzzz', accent: '#1a1a1a' }, ctx());
    expect(problemNames(result.problems)).toEqual(['background:invalid_colour']);
    expect(result.pairs.some((p) => p.foreground === 'accent' && p.background === 'background')).toBe(false);
  });

  it('treats null as a clear and leaves absent keys unchanged', () => {
    const stored: OrgBranding = { values: { tagline: 'Old line' }, locked_fields: [] };
    const cleared = validateSubmission('org', { tagline: null }, ctx({ org: stored }));
    expect(cleared.ok).toBe(true);
    expect(cleared.stored_values).not.toHaveProperty('tagline');
    const untouched = validateSubmission('org', {}, ctx({ org: stored }));
    expect(untouched.ok).toBe(true);
    expect(untouched.stored_values).toEqual({ tagline: 'Old line' });
  });
});

describe('validateSubmission: User_Branding_Override', () => {
  it('refuses Org-only fields with or without a value', () => {
    expect(problemNames(validateSubmission('user', { assistant_name: 'Other' }, ctx()).problems)).toEqual([
      'assistant_name:org_only_field',
    ]);
    expect(problemNames(validateSubmission('user', { assistant_name: null }, ctx()).problems)).toEqual([
      'assistant_name:org_only_field',
    ]);
  });

  it('refuses a Locked_Field even when the value is null (decision c)', () => {
    const org: OrgBranding = { values: {}, locked_fields: ['accent'] };
    expect(problemNames(validateSubmission('user', { accent: null }, ctx({ org })).problems)).toEqual([
      'accent:locked_field',
    ]);
  });

  it('accepts an overridable colour and returns the would-be effective branding', () => {
    const result = validateSubmission('user', { accent: '#ffcc00' }, ctx({ userId: 'u1' }));
    expect(result.ok).toBe(true);
    expect(result.stored_values).toEqual({ accent: '#ffcc00' });
    expect(result.effective?.sources.accent).toBe('user');
  });

  it('checks Brand_Asset references for shape, and ownership when a lookup is supplied', () => {
    const assetId = '3f2504e0-4f89-41d3-9a0c-0305e82c3301';
    expect(problemNames(validateSubmission('user', { logo: { asset_id: 'not-a-uuid' } }, ctx()).problems)).toEqual([
      'logo:asset_unavailable',
    ]);
    expect(problemNames(validateSubmission('user', { logo: { file: 'x.png' } }, ctx()).problems)).toEqual([
      'logo:invalid_type',
    ]);
    const owned = (info: AssetInfo | null) => ctx({ userId: 'u1', lookupAsset: () => info });
    expect(validateSubmission('user', { logo: { asset_id: assetId } }, owned(null)).problems[0]?.rule).toBe(
      'asset_unavailable',
    );
    const foreign: AssetInfo = { owner_kind: 'user', owner_user_id: 'u2', role: 'logo' };
    expect(validateSubmission('user', { logo: { asset_id: assetId } }, owned(foreign)).problems[0]?.rule).toBe(
      'asset_unavailable',
    );
    const mine: AssetInfo = { owner_kind: 'user', owner_user_id: 'u1', role: 'logo' };
    expect(validateSubmission('user', { logo: { asset_id: assetId } }, owned(mine)).ok).toBe(true);
  });
});
