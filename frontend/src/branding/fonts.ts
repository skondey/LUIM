/**
 * Allowed_Font_List for the browser (Req 31.8). The families come from `assets/fonts/fonts.json`,
 * imported through the `@fonts` alias. The list is never extended here: a family that is not in
 * the manifest is not available to a branding value.
 *
 * Each family maps to a CSS fallback stack that ends in a generic family, so a family whose
 * files fail to load still renders in a serif or sans-serif face.
 */
import fontsManifest from '@fonts/fonts.json';
import { isRecord } from './util';

export interface FontFamily {
  readonly family: string;
  /** The generic family that ends the stack, `serif` or `sans-serif`. */
  readonly generic: string;
  /** Named fallback families from the manifest, in order. */
  readonly fallbacks: readonly string[];
}

const GENERIC_FAMILIES: ReadonlySet<string> = new Set(['serif', 'sans-serif']);
const DEFAULT_GENERIC = 'sans-serif';
/** Family names are letters, digits, spaces, dots and hyphens. Anything else cannot enter a CSS value. */
const SAFE_FAMILY = /^[A-Za-z0-9][A-Za-z0-9 .-]*$/;

function parseFamilies(doc: unknown): FontFamily[] {
  if (!isRecord(doc) || !Array.isArray(doc.families)) return [];
  const out: FontFamily[] = [];
  for (const entry of doc.families) {
    if (!isRecord(entry) || typeof entry.family !== 'string' || !SAFE_FAMILY.test(entry.family)) continue;
    const generic =
      typeof entry.generic_fallback === 'string' && GENERIC_FAMILIES.has(entry.generic_fallback)
        ? entry.generic_fallback
        : DEFAULT_GENERIC;
    const fallbacks = Array.isArray(entry.fallbacks)
      ? entry.fallbacks.filter((name): name is string => typeof name === 'string' && SAFE_FAMILY.test(name))
      : [];
    out.push({ family: entry.family, generic, fallbacks });
  }
  return out;
}

/** The families of the Allowed_Font_List, in manifest order. */
export const FONT_FAMILIES: readonly FontFamily[] = parseFamilies(fontsManifest);

/** Family names, the `allowedFonts` input of the Default_Branding and submission checks. */
export function allowedFontFamilies(): string[] {
  return FONT_FAMILIES.map((entry) => entry.family);
}

function quoted(name: string): string {
  return `"${name}"`;
}

/**
 * The CSS font-family value for one family: the family, its manifest fallbacks and the generic
 * family, e.g. `"DM Sans", "Arial", sans-serif`. An unknown family gets the generic stack only.
 */
export function fontStack(family: string): string {
  const entry = FONT_FAMILIES.find((candidate) => candidate.family === family);
  if (!entry) return DEFAULT_GENERIC;
  return [quoted(entry.family), ...entry.fallbacks.map(quoted), entry.generic].join(', ');
}
