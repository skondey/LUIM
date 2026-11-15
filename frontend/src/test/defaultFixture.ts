/**
 * Test-only Default_Branding snapshot.
 *
 * `config/branding/default.json` ships with an empty `icon_owner` until the operator supplies the
 * owner (design Open Question 1), so the bundled Default fails its own checks and `bundledDefault()`
 * returns `null`. Tests that need a valid Default use this fixture instead: the real file, checked
 * by the real loader, with only `icon_owner` set to a value the tests own.
 */
import { BUNDLED_DEFAULT_DOCUMENT, loadDefaultBranding } from '../branding/defaults';
import { ASSET_FIELDS, VALUE_FIELDS } from '../branding/fields';
import { allowedFontFamilies } from '../branding/fonts';
import { type BrandingSnapshot } from '../branding/snapshot';
import { isRecord } from '../branding/util';

export const TEST_ICON_OWNER = 'Test Owner';

/** The real Default_Branding with the test owner filled in, or `null` if the checks still fail. */
export function testDefaultSnapshot(): BrandingSnapshot | null {
  const doc = BUNDLED_DEFAULT_DOCUMENT;
  if (!isRecord(doc) || !isRecord(doc.fields)) return null;
  const withOwner = { ...doc, fields: { ...doc.fields, icon_owner: TEST_ICON_OWNER } };
  const checked = loadDefaultBranding(withOwner, { allowedFonts: allowedFontFamilies() });
  if (!checked.ok) return null;
  const values: Record<string, unknown> = {};
  const sources: Record<string, 'default'> = {};
  for (const name of VALUE_FIELDS) {
    values[name] = (ASSET_FIELDS as readonly string[]).includes(name)
      ? { kind: 'default', field: name }
      : checked.fields[name];
    sources[name] = 'default';
  }
  return {
    values,
    sources,
    locked_fields: checked.locked_fields,
    replaced_colour_fields: [],
    version: 0,
    default_version: '',
  };
}
