/**
 * Default_Branding for the browser (design Part A; Req 3.1, 3.3, 3.5). Port of the field and
 * Contrast_Check steps of `ddi_ai/branding/defaults.py`.
 *
 * The bundled `config/branding/default.json` gives the first frame before any API call. This
 * module checks it with the same rules as the server:
 * - top-level keys and `schema_version`;
 * - every Branding_Field, in registry order, through `checkValue`;
 * - `locked_fields`;
 * - the Contrast_Check on the Theme_Tokens and topic tints.
 *
 * Image files (existence, size, decoding, dimensions, frames, trailing data) are server checks
 * (`ddi_ai/branding/check_images.py`). This module checks the image reference shape and path rules
 * only.
 *
 * The Allowed_Font_List is passed in by the caller, because the font manifest is read from
 * `assets/fonts/fonts.json` by the font loader and not bundled here.
 */
import defaultDocument from '@branding/default.json';
import iconSetDocument from '@branding/icon_set.json';
import { contrastCheck, type PairResult } from './pairs';
import { ASSET_FIELDS, LOCKED_FIELDS, THEME_TOKENS, VALUE_FIELDS } from './fields';
import { COLOUR_FIELD_ORDER, pairFields } from './resolve';
import { BrandingValueError, checkValue, LEVEL_ORG, type ValidationContext } from './validate';
import { hasOwn, isRecord } from './util';

export const DEFAULT_SCHEMA_VERSION = 1;
export const IMAGE_KEY = 'file';
export const IMAGE_EXTENSIONS: readonly string[] = ['.png', '.jpg', '.jpeg', '.webp'];
/** An animated GIF is allowed for the logo field only (as in the server loader). */
export const GIF_EXTENSION = '.gif';

const TOP_LEVEL_KEYS: readonly string[] = ['schema_version', 'fields', LOCKED_FIELDS];

/** The Allowed_Icon_Set glyphs (`config/branding/icon_set.json`). */
export const ICON_GLYPHS: readonly string[] = iconSetDocument.glyphs;

/** The bundled Default_Branding document. Not yet checked; pass it to `loadDefaultBranding`. */
export const BUNDLED_DEFAULT_DOCUMENT: unknown = defaultDocument;

export interface DefaultProblem {
  /** The field the problem belongs to, or `null` for the file as a whole. */
  field: string | null;
  rule: string;
  message: string;
}

export interface DefaultBrandingOptions {
  /** Allowed_Font_List family names, from `assets/fonts/fonts.json`. */
  allowedFonts: readonly string[];
  /** Allowed_Icon_Set glyphs. Defaults to the bundled `icon_set.json`. */
  allowedGlyphs?: readonly string[];
}

export type DefaultBrandingResult =
  | { ok: true; fields: Record<string, unknown>; locked_fields: string[] }
  | { ok: false; problems: DefaultProblem[] };

/**
 * Path rules for an image reference, as in the server loader. Returns a reason or `null`.
 * `allowGif` is true only for the logo, the one field that may be an animated GIF.
 */
export function imagePathProblem(file: string, allowGif = false): string | null {
  if (file === '') return 'path is empty';
  if (file.includes('\\')) return 'path must use /';
  if (file.startsWith('/') || /^[A-Za-z]:/.test(file)) return 'path must be relative';
  if (file.split('/').some((segment) => segment === '' || segment === '.' || segment === '..')) {
    return 'path must not contain empty, "." or ".." segments';
  }
  const extensions = allowGif ? [...IMAGE_EXTENSIONS, GIF_EXTENSION] : IMAGE_EXTENSIONS;
  if (!extensions.some((ext) => file.toLowerCase().endsWith(ext))) {
    return allowGif
      ? 'extension must be .png, .jpg, .jpeg, .webp or .gif'
      : 'extension must be .png, .jpg, .jpeg or .webp';
  }
  return null;
}

function imageReference(value: unknown, allowGif: boolean): { file: string } | string {
  if (!isRecord(value) || Object.keys(value).length !== 1 || !hasOwn(value, IMAGE_KEY)) {
    return `must be an object with only a "${IMAGE_KEY}" path`;
  }
  const file = value[IMAGE_KEY];
  if (typeof file !== 'string') return 'path must be text';
  const problem = imagePathProblem(file, allowGif);
  return problem ?? { file };
}

function contrastReason(result: PairResult): string {
  return (
    `${result.foreground} ${result.foreground_colour} on ${result.background} ${result.background_colour} ` +
    `is ${result.ratio_2dp.toFixed(2)}:1, needs ${result.required}:1`
  );
}

function contrastField(result: PairResult): string {
  const fields = pairFields(result);
  return COLOUR_FIELD_ORDER.find((name) => fields.has(name)) ?? 'inspiration_topics';
}

/**
 * Check a parsed Default_Branding document. Returns the checked values, or every problem found.
 * Problems are reported in the server's order, so the first one names the same field.
 */
export function loadDefaultBranding(doc: unknown, options: DefaultBrandingOptions): DefaultBrandingResult {
  const glyphs = options.allowedGlyphs ?? ICON_GLYPHS;
  if (!isRecord(doc)) {
    return { ok: false, problems: [{ field: null, rule: 'schema', message: 'the file must hold a JSON object' }] };
  }
  for (const key of Object.keys(doc)) {
    if (!TOP_LEVEL_KEYS.includes(key)) {
      return { ok: false, problems: [{ field: key, rule: 'schema', message: 'unknown top-level key' }] };
    }
  }
  if (!hasOwn(doc, 'schema_version')) {
    return { ok: false, problems: [{ field: 'schema_version', rule: 'schema', message: 'missing' }] };
  }
  if (doc.schema_version !== DEFAULT_SCHEMA_VERSION) {
    return {
      ok: false,
      problems: [
        {
          field: 'schema_version',
          rule: 'schema',
          message: `unsupported schema version ${JSON.stringify(doc.schema_version)} (supported: ${DEFAULT_SCHEMA_VERSION})`,
        },
      ],
    };
  }
  const raw = doc.fields;
  if (!isRecord(raw)) {
    return { ok: false, problems: [{ field: 'fields', rule: 'schema', message: 'must be an object' }] };
  }

  const problems: DefaultProblem[] = [];
  for (const name of Object.keys(raw)) {
    if (!VALUE_FIELDS.includes(name)) {
      problems.push({
        field: name,
        rule: 'field',
        message:
          name === LOCKED_FIELDS
            ? 'locked_fields belongs at the top level, beside fields'
            : 'unknown field (not in the Branding_Field registry)',
      });
    }
  }

  const ctx: ValidationContext = { default: {}, allowedFonts: options.allowedFonts, allowedGlyphs: glyphs };
  const values: Record<string, unknown> = {};
  for (const name of VALUE_FIELDS) {
    if (!hasOwn(raw, name)) {
      problems.push({ field: name, rule: 'field', message: 'missing: every Branding_Field needs a value' });
      continue;
    }
    const value = raw[name];
    if ((ASSET_FIELDS as readonly string[]).includes(name)) {
      const reference = imageReference(value, name === 'logo');
      if (typeof reference === 'string') {
        problems.push({ field: name, rule: 'reference', message: reference });
      } else {
        values[name] = reference;
      }
      continue;
    }
    if (value === null) {
      problems.push({ field: name, rule: 'field', message: 'missing: null is not a value' });
      continue;
    }
    try {
      values[name] = checkValue(name, value, LEVEL_ORG, ctx);
    } catch (err) {
      if (!(err instanceof BrandingValueError)) throw err;
      problems.push({ field: name, rule: err.rule, message: err.message });
    }
  }

  let locks: string[] = [];
  if (!hasOwn(doc, LOCKED_FIELDS)) {
    problems.push({ field: LOCKED_FIELDS, rule: 'field', message: 'missing: use [] for no locks' });
  } else {
    try {
      locks = checkValue(LOCKED_FIELDS, doc[LOCKED_FIELDS], LEVEL_ORG, ctx) as string[];
    } catch (err) {
      if (!(err instanceof BrandingValueError)) throw err;
      problems.push({ field: LOCKED_FIELDS, rule: err.rule, message: err.message });
    }
  }

  // The Contrast_Check runs only when every colour field passed.
  if (COLOUR_FIELD_ORDER.every((name) => hasOwn(values, name))) {
    const tokens: Record<string, unknown> = {};
    for (const name of THEME_TOKENS) {
      tokens[name] = values[name];
    }
    for (const failure of contrastCheck(tokens, values.inspiration_topics as { tint: unknown }[])) {
      problems.push({ field: contrastField(failure), rule: 'contrast', message: contrastReason(failure) });
    }
  }

  if (problems.length > 0) return { ok: false, problems };
  return { ok: true, fields: values, locked_fields: locks };
}
