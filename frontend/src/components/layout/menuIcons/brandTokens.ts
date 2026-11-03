/**
 * Brand_Kit colour tokens for Menu_Icons, read from discovery/brand_kit.json (alias `@brandkit`).
 * No colour literals live in this folder: every colour is addressed by its dotted Brand_Kit key,
 * e.g. `colors.accent` or `subject_themes.technology.accent` (Req 14.2).
 */
import brandKit from '@brandkit';

/** Dotted path to a hex colour in brand_kit.json, e.g. `subject_themes.science.accent`. */
export type BrandColorKey = string;

const HEX = /^#[0-9a-f]{6}$/i;

function collectColors(node: unknown, prefix: string, out: Record<BrandColorKey, string>): Record<BrandColorKey, string> {
  if (typeof node === 'string') {
    if (HEX.test(node) && prefix) out[prefix] = node.toLowerCase();
  } else if (node && typeof node === 'object' && !Array.isArray(node)) {
    for (const [key, value] of Object.entries(node as Record<string, unknown>)) {
      collectColors(value, prefix ? `${prefix}.${key}` : key, out);
    }
  }
  return out;
}

/** Every `#rrggbb` value in the Brand_Kit, keyed by its dotted path (values lower-cased). */
export const BRAND_COLORS: Readonly<Record<BrandColorKey, string>> = Object.freeze(collectColors(brandKit, '', {}));

export function isBrandColorKey(key: string): boolean {
  return Object.prototype.hasOwnProperty.call(BRAND_COLORS, key);
}

/** Resolve a Brand_Kit colour key to its hex value; throws on unknown keys. */
export function brandColor(key: BrandColorKey): string {
  if (!isBrandColorKey(key)) throw new Error(`Unknown Brand_Kit colour key: ${key}`);
  return BRAND_COLORS[key];
}

/** Sidebar background the tiles are designed against (design: Part C). */
export const SIDEBAR_BACKGROUND_KEY: BrandColorKey = 'colors.primary';

/** Colour of the 4 px active-item indicator bar (Req 14.7). */
export const ACTIVE_INDICATOR_KEY: BrandColorKey = 'colors.accent';

/** Neutral fill of the placeholder tile shown when a Menu_Icon fails to render (Req 14.11). */
export const PLACEHOLDER_FILL_KEY: BrandColorKey = 'subject_themes.engineering.accent_2';

/** Glyph stroke candidates; MenuIcon picks the one with the best worst-case contrast per tile. */
export const GLYPH_COLOR_KEYS: readonly BrandColorKey[] = ['colors.text_on_dark', 'colors.primary'];
