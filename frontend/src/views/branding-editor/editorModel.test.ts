import { describe, expect, it } from 'vitest';
import { USER_OVERRIDABLE, VALUE_FIELDS } from '../../branding/fields';
import { type BrandingSnapshot, parseEffective, snapshotToBody } from '../../branding/snapshot';
import { testDefaultSnapshot } from '../../test/defaultFixture';
import {
  FIELD_LABELS,
  MAX_ASSET_BYTES,
  SECTIONS,
  addItem,
  buildOrgBase,
  buildUserBase,
  currentLocks,
  draftOf,
  evaluate,
  labelFor,
  moveItem,
  pairMessage,
  parseAdminBody,
  removeItem,
  setEdit,
  toggleLock,
  validateAssetFile,
  visibleFields,
  type EditorBase,
} from './editorModel';

/**
 * The Default_Branding as a snapshot at `version`. The test fixture sets `icon_owner`, which the
 * shipped file leaves empty until the operator sets it (design Open Question 1).
 */
function defaultSnapshot(version = 3): BrandingSnapshot {
  const snapshot = testDefaultSnapshot();
  if (snapshot === null) throw new Error('the Default_Branding fixture must pass its checks');
  return { ...snapshot, version };
}

function userBase(snapshot: BrandingSnapshot = defaultSnapshot(), publicValues: Record<string, unknown> | null = null): EditorBase {
  const defaults = defaultSnapshot().values;
  return buildUserBase({ effective: snapshot, override: {}, publicValues, defaults });
}

describe('parseAdminBody', () => {
  it('keeps set values and leaves unset fields out of the stored values', () => {
    const parsed = parseAdminBody({
      fields: { product_name: { value: 'Acme' }, tagline: { unset: true } },
      locked_fields: ['accent'],
      version: 2,
      replaced_colour_fields: [],
    });
    expect(parsed).not.toBeNull();
    expect(parsed?.stored).toEqual({ product_name: 'Acme' });
    expect(parsed?.locks).toEqual(['accent']);
    expect(parsed?.version).toBe(2);
  });

  it('rejects a body without a version or a fields object', () => {
    expect(parseAdminBody({ fields: {}, locked_fields: [], version: 'x' })).toBeNull();
    expect(parseAdminBody({ locked_fields: [], version: 1 })).toBeNull();
  });
});

describe('user edits and source labels', () => {
  it('labels untouched fields with their saved source and a typed value as the user override', () => {
    const base = userBase();
    expect(labelFor(base, {}, 'panel')).toBe('default');
    const edits = setEdit(base, {}, 'product_name', 'Acme');
    expect(labelFor(base, edits, 'product_name')).toBe('user');
    expect(evaluate(base, edits, 'user-1').values.product_name).toBe('Acme');
  });

  it('allows Save for a valid edit and blocks it when a Contrast_Pair fails with its ratio', () => {
    const base = userBase();
    const valid = evaluate(base, setEdit(base, {}, 'product_name', 'Acme'), 'user-1');
    expect(valid.dirty).toBe(true);
    expect(valid.canSave).toBe(true);

    // Text the same colour as the background has a ratio of 1:1, far below 4.5:1.
    const failing = evaluate(base, setEdit(base, {}, 'text', defaultSnapshot().values.background), 'user-1');
    expect(failing.validation.ok).toBe(false);
    expect(failing.canSave).toBe(false);
    const reasons = failing.messages.text ?? [];
    expect(reasons.some((reason) => /^Text on Background is \d+\.\d{2}:1\. It needs at least 4\.5:1\.$/.test(reason))).toBe(true);
  });

  it('reports a malformed colour on its field and blocks Save', () => {
    const base = userBase();
    const result = evaluate(base, setEdit(base, {}, 'text', 'zzz'), 'user-1');
    expect(result.canSave).toBe(false);
    expect(result.messages.text).toContain('Must be # followed by six hexadecimal digits.');
  });

  it('treats a clear of a field with no override as no edit at all', () => {
    const base = userBase();
    const edits = setEdit(base, {}, 'product_name', null);
    expect(edits).toEqual({});
    expect(evaluate(base, edits, 'user-1').dirty).toBe(false);
  });

  it('labels a cleared override as the organisation value when it is known to differ from the default', () => {
    const snapshot = defaultSnapshot();
    const overridden: BrandingSnapshot = {
      ...snapshot,
      values: { ...snapshot.values, product_name: 'Acme' },
      sources: { ...snapshot.sources, product_name: 'user' },
    };
    const base = buildUserBase({
      effective: overridden,
      override: { product_name: 'Acme' },
      publicValues: { product_name: 'Org Name' },
      defaults: defaultSnapshot().values,
    });
    const edits = setEdit(base, {}, 'product_name', null);
    expect(labelFor(base, edits, 'product_name')).toBe('org');
    expect(evaluate(base, edits, 'user-1').values.product_name).toBe('Org Name');
  });

  it('labels a cleared override as organisation or default branding when the organisation value is unknown', () => {
    const snapshot = defaultSnapshot();
    const overridden: BrandingSnapshot = {
      ...snapshot,
      values: { ...snapshot.values, product_name: 'Acme' },
      sources: { ...snapshot.sources, product_name: 'user' },
    };
    const base = buildUserBase({
      effective: overridden,
      override: { product_name: 'Acme' },
      publicValues: null,
      defaults: defaultSnapshot().values,
    });
    expect(labelFor(base, setEdit(base, {}, 'product_name', null), 'product_name')).toBe('org-or-default');
  });
});

describe('admin base and locks', () => {
  it('toggles Locked_Fields in registry order and drops the edit when the stored locks come back', () => {
    const base = buildOrgBase({ version: 1, stored: {}, locks: [], replaced: [] }, defaultSnapshot().values);
    const first = toggleLock(base, {}, 'accent');
    const second = toggleLock(base, first, 'background');
    expect(currentLocks(base, second)).toEqual(['background', 'accent']);
    expect(toggleLock(base, second, 'accent')).toEqual({ locked_fields: ['background'] });
    expect(toggleLock(base, first, 'accent')).toEqual({});
  });

  it('labels an admin edit as organisation and a cleared org field as default branding', () => {
    const base = buildOrgBase({ version: 1, stored: { tagline: 'Hi' }, locks: [], replaced: [] }, defaultSnapshot().values);
    expect(labelFor(base, {}, 'tagline')).toBe('org');
    expect(labelFor(base, {}, 'footer_text')).toBe('default');
    expect(labelFor(base, setEdit(base, {}, 'tagline', null), 'tagline')).toBe('default');
    expect(labelFor(base, setEdit(base, {}, 'footer_text', 'Hello'), 'footer_text')).toBe('org');
  });
});

describe('sections and labels', () => {
  it('places every branding value in exactly one section and gives it a label', () => {
    const names = SECTIONS.flatMap((section) => section.fields);
    for (const name of VALUE_FIELDS) {
      expect(names.filter((item) => item === name)).toHaveLength(1);
      expect(FIELD_LABELS[name]).toBeTruthy();
    }
  });

  it('shows a user only the user-overridable fields', () => {
    const identity = SECTIONS.find((section) => section.id === 'identity');
    expect(identity).toBeDefined();
    const shown = visibleFields(identity!, 'user');
    expect(shown).not.toContain('assistant_name');
    expect(shown).not.toContain('icon_owner');
    expect(shown).toContain('logo');
    for (const name of shown) expect(USER_OVERRIDABLE.has(name)).toBe(true);
  });
});

describe('draft values and list edits', () => {
  it('shows the draft when one is pending and the saved value otherwise', () => {
    const values = { product_name: 'Luim' };
    expect(draftOf({}, values, 'product_name')).toBe('Luim');
    expect(draftOf({ product_name: 'Acme' }, values, 'product_name')).toBe('Acme');
    expect(draftOf({ product_name: null }, values, 'product_name')).toBe('Luim');
  });

  it('moves, removes and adds list items within their bounds', () => {
    expect(moveItem(['a', 'b', 'c'], 0, 1)).toEqual(['b', 'a', 'c']);
    expect(moveItem(['a', 'b'], 0, -1)).toEqual(['a', 'b']);
    expect(removeItem(['a', 'b', 'c'], 1)).toEqual(['a', 'c']);
    expect(addItem(['a'], 'b', 2)).toEqual(['a', 'b']);
    expect(addItem(['a', 'b'], 'c', 2)).toEqual(['a', 'b']);
  });

  it('builds the pair message with the ratio rounded down and the required ratio', () => {
    expect(pairMessage('text', 'background', 3.1, 4.5)).toBe('Text on Background is 3.10:1. It needs at least 4.5:1.');
  });
});

describe('asset file check', () => {
  it('accepts a PNG, JPEG or WebP image up to 2 MB', () => {
    expect(validateAssetFile({ type: 'image/png', size: 1000 })).toBeNull();
    expect(validateAssetFile({ type: 'image/jpeg', size: 10 })).toBeNull();
    expect(validateAssetFile({ type: 'image/webp', size: MAX_ASSET_BYTES })).toBeNull();
  });

  it('rejects another type, an oversize file and an empty file', () => {
    expect(validateAssetFile({ type: 'image/svg+xml', size: 10 })).toBe('Choose a PNG, JPEG or WebP image.');
    expect(validateAssetFile({ type: 'image/png', size: MAX_ASSET_BYTES + 1 })).toMatch(/larger than 2 MB/);
    expect(validateAssetFile({ type: 'image/png', size: 0 })).toMatch(/empty/);
  });
});

describe('effective body round trip', () => {
  it('reads back the body the server returns for the defaults', () => {
    const body = { ...snapshotToBody(defaultSnapshot(5)), override: {} };
    const parsed = parseEffective(body);
    expect(parsed?.version).toBe(5);
    expect(parsed?.sources.product_name).toBe('default');
  });
});
