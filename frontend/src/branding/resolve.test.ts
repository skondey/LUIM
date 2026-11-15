import { describe, expect, it } from 'vitest';
import defaultDocument from '@branding/default.json';
import { PUBLIC_FIELDS, certificateView, publicView, resolveEffective, resolveOrg, type OrgBranding } from './resolve';

const defaults: Record<string, unknown> = { ...defaultDocument.fields, locked_fields: defaultDocument.locked_fields };

describe('resolveOrg', () => {
  it('uses the Org_Branding value when set and the Default_Branding value otherwise', () => {
    const org: OrgBranding = { values: { product_name: 'Acme' }, locked_fields: [] };
    const resolved = resolveOrg(defaults, org);
    expect(resolved.values.product_name).toBe('Acme');
    expect(resolved.sources.product_name).toBe('org');
    expect(resolved.sources.tagline).toBe('default');
  });

  it('keeps a stored empty string as a set value (Req 21.11)', () => {
    const resolved = resolveOrg(defaults, { values: { workspace_label: '' }, locked_fields: [] });
    expect(resolved.values.workspace_label).toBe('');
    expect(resolved.sources.workspace_label).toBe('org');
  });

  it('resolves a list as one field', () => {
    const resolved = resolveOrg(defaults, { values: { hero_features: ['Only one'] }, locked_fields: [] });
    expect(resolved.values.hero_features).toEqual(['Only one']);
    expect(resolved.sources.hero_features).toBe('org');
  });

  it('replaces failing Org colours with the Default_Branding colours (Req 22.10 step 2)', () => {
    const resolved = resolveOrg(defaults, { values: { accent: '#1a1a1a' }, locked_fields: [] });
    expect(resolved.values.accent).toBe(defaults.accent);
    expect(resolved.sources.accent).toBe('default');
    expect(resolved.org_replaced_colour_fields).toContain('accent');
    expect(resolved.pair_failures).toEqual([]);
  });
});

describe('resolveEffective', () => {
  it('applies an overridable value over the Org_Branding value', () => {
    const org: OrgBranding = { values: { accent: '#e0b84f' }, locked_fields: [] };
    const resolved = resolveEffective(defaults, org, { accent: '#ffcc00' });
    expect(resolved.values.accent).toBe('#ffcc00');
    expect(resolved.sources.accent).toBe('user');
    expect(resolved.override).toEqual({ accent: '#ffcc00' });
  });

  it('ignores the override for a Locked_Field but keeps the stored value (Req 21.3)', () => {
    const org: OrgBranding = { values: {}, locked_fields: ['accent'] };
    const resolved = resolveEffective(defaults, org, { accent: '#ff0000' });
    expect(resolved.values.accent).toBe(defaults.accent);
    expect(resolved.sources.accent).toBe('default');
    expect(resolved.override).toEqual({ accent: '#ff0000' });
    expect(resolved.locked_fields).toEqual(['accent']);
  });

  it('ignores an override of an Org-only field', () => {
    const resolved = resolveEffective(defaults, null, { assistant_name: 'Mine' });
    expect(resolved.values.assistant_name).toBe(defaults.assistant_name);
    expect(resolved.sources.assistant_name).toBe('default');
  });

  it('replaces a failing override colour with the Org-resolved colour (Req 22.10)', () => {
    const org: OrgBranding = { values: { accent: '#e0b84f' }, locked_fields: [] };
    const resolved = resolveEffective(defaults, org, { accent: '#1a1a1a' });
    expect(resolved.replaced_colour_fields).toEqual(['accent']);
    expect(resolved.values.accent).toBe('#e0b84f');
    expect(resolved.sources.accent).toBe('org');
    expect(resolved.pair_failures).toEqual([]);
    expect(resolved.override).toEqual({ accent: '#1a1a1a' });
  });

  it('reports the failing pair instead of replacing it when the fallback is switched off', () => {
    const resolved = resolveEffective(defaults, null, { accent: '#1a1a1a' }, { contrastFallback: false });
    expect(resolved.replaced_colour_fields).toEqual([]);
    expect(resolved.pair_failures.length).toBeGreaterThan(0);
  });

  it('returns copies, so changing a result never changes the stored override', () => {
    const override = { workspace_label: 'Mine' };
    const resolved = resolveEffective(defaults, null, override);
    resolved.values.workspace_label = 'Changed';
    expect(override).toEqual({ workspace_label: 'Mine' });
  });
});

describe('public and certificate views', () => {
  it('returns the 16 public fields, Org-resolved, without any override', () => {
    const view = publicView(defaults, { values: { product_name: 'Acme' }, locked_fields: [] });
    expect(PUBLIC_FIELDS).toHaveLength(16);
    expect(Object.keys(view).sort()).toEqual([...PUBLIC_FIELDS].sort());
    expect(view.product_name).toBe('Acme');
  });

  it('returns the Certificate Wordmark and Tagline from Org_Branding, else Default_Branding', () => {
    const view = certificateView(defaults, { values: { tagline: '' }, locked_fields: [] });
    expect(view).toEqual({ product_name: defaults.product_name, wordmark_dot: defaults.wordmark_dot, tagline: '' });
  });
});
