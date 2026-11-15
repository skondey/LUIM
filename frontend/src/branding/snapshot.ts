/**
 * The browser's copy of an Effective_Branding or of the public view (Req 26.6).
 *
 * `parseEffective` and `parsePublicFields` check a response body or a cache record with the
 * server's rules: every value passes `checkValue` at Org level, asset references have the presented
 * shape, and the derived palette passes every Contrast_Pair. A body that fails any check returns
 * `null`, and the caller keeps the branding it already has. Neither function throws.
 */
import { ICON_GLYPHS } from './defaults';
import { ASSET_FIELDS, VALUE_FIELDS, isColour } from './fields';
import { allowedFontFamilies } from './fonts';
import { checkPairs } from './pairs';
import { PUBLIC_FIELDS } from './resolve';
import { isRecord } from './util';
import { checkValue, LEVEL_ORG, type ValidationContext } from './validate';
import { paletteFromValues } from './apply';

export type BrandingSource = 'user' | 'org' | 'default';

/** Path prefix of a stored Brand_Asset, as the API presents it (`url`). */
export const BRANDING_ASSET_PATH = '/api/branding/assets/';

const SOURCES: ReadonlySet<string> = new Set<BrandingSource>(['user', 'org', 'default']);

export interface BrandingSnapshot {
  /** Presented value of every branding field. Asset fields hold the presented asset shape. */
  values: Record<string, unknown>;
  sources: Record<string, BrandingSource>;
  locked_fields: string[];
  replaced_colour_fields: string[];
  version: number;
  default_version: string;
}

function checkContext(): ValidationContext {
  return { default: {}, allowedFonts: allowedFontFamilies(), allowedGlyphs: ICON_GLYPHS };
}

/**
 * The presented shape of one asset reference, with only the known keys kept, or `null` when the
 * value has neither the default nor the uploaded shape.
 */
export function presentedAsset(name: string, value: unknown): Record<string, unknown> | null {
  if (!isRecord(value)) return null;
  let out: Record<string, unknown> | null = null;
  if (value.kind === 'default' && value.field === name) {
    out = { kind: 'default', field: name };
  } else if (
    value.kind === 'asset' &&
    typeof value.asset_id === 'string' &&
    typeof value.url === 'string' &&
    value.url.startsWith(BRANDING_ASSET_PATH)
  ) {
    out = { kind: 'asset', asset_id: value.asset_id, url: value.url };
  }
  if (out === null) return null;
  if (name === 'logo') {
    if (isColour(value.rep_color)) out.rep_color = value.rep_color;
    if (typeof value.opaque === 'boolean') out.opaque = value.opaque;
  }
  return out;
}

/** The checked, presented value of one field. Throws when the value is not valid. */
function checkField(name: string, value: unknown, ctx: ValidationContext): unknown {
  if ((ASSET_FIELDS as readonly string[]).includes(name)) {
    const asset = presentedAsset(name, value);
    if (asset === null) throw new Error(`${name}: not an image reference`);
    return asset;
  }
  return checkValue(name, value, LEVEL_ORG, ctx);
}

function stringList(value: unknown): string[] | null {
  if (!Array.isArray(value) || !value.every((item) => typeof item === 'string')) return null;
  return [...(value as string[])];
}

function isSource(value: unknown): value is BrandingSource {
  return typeof value === 'string' && SOURCES.has(value);
}

/** True when the Theme_Tokens and topic tints in `values` derive a palette that passes every pair. */
function palettePasses(values: Readonly<Record<string, unknown>>): boolean {
  return checkPairs(paletteFromValues(values)).length === 0;
}

/** Parses a `GET /api/branding/effective` body, or a cache record's `effective` copy of one. */
export function parseEffective(body: unknown): BrandingSnapshot | null {
  try {
    if (!isRecord(body)) return null;
    const fields = body.fields;
    if (!isRecord(fields)) return null;
    const version = body.version;
    if (typeof version !== 'number' || !Number.isSafeInteger(version) || version < 0) return null;
    const locked = stringList(body.locked_fields);
    if (locked === null) return null;
    const replaced = stringList(body.replaced_colour_fields) ?? [];
    const defaultVersion = typeof body.default_version === 'string' ? body.default_version : '';

    const ctx = checkContext();
    const values: Record<string, unknown> = {};
    const sources: Record<string, BrandingSource> = {};
    for (const name of VALUE_FIELDS) {
      const entry = fields[name];
      if (!isRecord(entry) || !isSource(entry.source)) return null;
      values[name] = checkField(name, entry.value, ctx);
      sources[name] = entry.source;
    }
    if (!palettePasses(values)) return null;
    return {
      values,
      sources,
      locked_fields: locked,
      replaced_colour_fields: replaced,
      version,
      default_version: defaultVersion,
    };
  } catch {
    return null;
  }
}

/**
 * Parses a `GET /api/branding/public` body into the 16 public values. The result holds every public
 * field, and the caller merges it over the bundled Default. Returns `null` when any field fails.
 */
export function parsePublicFields(body: unknown): Record<string, unknown> | null {
  try {
    if (!isRecord(body)) return null;
    const fields = body.fields;
    if (!isRecord(fields)) return null;
    const ctx = checkContext();
    const values: Record<string, unknown> = {};
    for (const name of PUBLIC_FIELDS) {
      values[name] = checkField(name, fields[name], ctx);
    }
    return palettePasses(values) ? values : null;
  } catch {
    return null;
  }
}

/** The response-body form of a snapshot. `parseEffective` reads it back unchanged. */
export function snapshotToBody(snapshot: BrandingSnapshot): Record<string, unknown> {
  const fields: Record<string, { value: unknown; source: BrandingSource }> = {};
  for (const name of VALUE_FIELDS) {
    fields[name] = { value: snapshot.values[name], source: snapshot.sources[name] ?? 'default' };
  }
  return {
    fields,
    locked_fields: snapshot.locked_fields,
    replaced_colour_fields: snapshot.replaced_colour_fields,
    version: snapshot.version,
    default_version: snapshot.default_version,
  };
}

/** A stable text form of a snapshot, used to tell whether a fetched body changed anything. */
export function snapshotSignature(snapshot: BrandingSnapshot): string {
  return JSON.stringify([
    snapshot.values,
    snapshot.sources,
    snapshot.locked_fields,
    snapshot.replaced_colour_fields,
    snapshot.version,
    snapshot.default_version,
  ]);
}
