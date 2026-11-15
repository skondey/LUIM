/**
 * The bundled Default_Branding as a snapshot, and the URLs of its images (Req 3.1, 3.2, 26.2).
 *
 * `config/branding/default.json` is checked with the browser port of the server's loader, once,
 * on first use. When the check fails, `bundledDefault()` returns `null` and the page keeps the
 * stylesheet's own values. The image files are read by glob, so a missing file gives no URL
 * instead of a failed build.
 */
import { BUNDLED_DEFAULT_DOCUMENT, loadDefaultBranding } from './defaults';
import { ASSET_FIELDS, VALUE_FIELDS } from './fields';
import { allowedFontFamilies } from './fonts';
import { isRecord } from './util';
import { type BrandingSnapshot } from './snapshot';

/** The repository's design images, by file name. Eager, so the URLs exist before the first render. */
const BUNDLED_IMAGES = import.meta.glob('../../../design/luim/assets/*', {
  eager: true,
  query: '?url',
  import: 'default',
}) as Record<string, string>;

let cached: BrandingSnapshot | null | undefined;

function computeBundled(): BrandingSnapshot | null {
  const checked = loadDefaultBranding(BUNDLED_DEFAULT_DOCUMENT, { allowedFonts: allowedFontFamilies() });
  if (!checked.ok) return null;
  const values: Record<string, unknown> = {};
  const sources: Record<string, 'default'> = {};
  for (const name of VALUE_FIELDS) {
    values[name] = (ASSET_FIELDS as readonly string[]).includes(name) ? { kind: 'default', field: name } : checked.fields[name];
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

/** The bundled Default_Branding snapshot, or `null` when `default.json` fails its checks. */
export function bundledDefault(): BrandingSnapshot | null {
  if (cached === undefined) cached = computeBundled();
  return cached;
}

/** The file reference of a bundled image field, such as `design/luim/assets/logo.png`. */
function bundledFile(field: string): string | null {
  const doc: unknown = BUNDLED_DEFAULT_DOCUMENT;
  if (!isRecord(doc) || !isRecord(doc.fields)) return null;
  const reference = doc.fields[field];
  if (!isRecord(reference) || typeof reference.file !== 'string') return null;
  return reference.file;
}

/** The text of a bundled Default field such as `brand_mark_alt`, or `null` when the document has none. */
export function bundledText(field: string): string | null {
  const doc: unknown = BUNDLED_DEFAULT_DOCUMENT;
  if (!isRecord(doc) || !isRecord(doc.fields)) return null;
  const value = doc.fields[field];
  return typeof value === 'string' ? value : null;
}

/** The URL of a bundled image field, or `null` when its file is not in the design folder. */
export function bundledImageUrl(field: string): string | null {
  const file = bundledFile(field);
  if (file === null) return null;
  const name = file.split('/').pop() ?? file;
  const match = Object.keys(BUNDLED_IMAGES).find((key) => key.endsWith(`/${name}`));
  return match === undefined ? null : BUNDLED_IMAGES[match];
}
