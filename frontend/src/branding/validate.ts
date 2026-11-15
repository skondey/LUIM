/**
 * Validation of branding submissions (design Part A, steps 1-4). Port of `ddi_ai/branding/validate.py`.
 *
 * The browser uses this for the cache check and the Branding_Editor preview. The server stays
 * authoritative: it repeats the same checks on every save (Req 22.6, 22.7).
 *
 * A submission is a partial map of field names to values. A missing key leaves the stored value
 * unchanged, `null` clears it, and any other value sets it.
 *
 * Asset references: the browser has no access to the `brand_assets` table. When
 * `ctx.lookupAsset` is not supplied, an asset reference is checked for shape (`{asset_id}` with a
 * UUID) only. Ownership and deletion are checked on the server.
 */
import { normalise as normaliseColour } from './contrast';
import {
  COLOUR_FIELDS,
  FIELD_KIND,
  FIELDS,
  LOCKED_FIELDS,
  ORG_ONLY,
  TOPIC_KEYS,
  USER_OVERRIDABLE,
  type FieldSpec,
  hasField,
  isColour,
} from './fields';
import { type PairResult } from './pairs';
import { type OrgBranding, type EffectiveBranding, pairFields, resolveEffective, resolveOrg } from './resolve';
import * as textRules from './text';
import { hasOwn, isRecord } from './util';

export type Level = 'org' | 'user';
export const LEVEL_ORG: Level = 'org';
export const LEVEL_USER: Level = 'user';

// Rule codes, as sent in the `rule` field of a problem.
export const RULE_UNKNOWN_FIELD = 'unknown_field';
export const RULE_ORG_ONLY_FIELD = 'org_only_field';
export const RULE_LOCKED_FIELD = 'locked_field';
export const RULE_INVALID_TYPE = 'invalid_type';
export const RULE_INVALID_COLOUR = 'invalid_colour';
export const RULE_FONT_NOT_ALLOWED = 'font_not_allowed';
export const RULE_GLYPH_NOT_ALLOWED = 'glyph_not_allowed';
export const RULE_TOO_FEW_ITEMS = 'too_few_items';
export const RULE_TOO_MANY_ITEMS = 'too_many_items';
export const RULE_DUPLICATE_ITEMS = 'duplicate_items';
export const RULE_NOT_LOCKABLE = 'not_lockable';
export const RULE_ASSET_UNAVAILABLE = 'asset_unavailable';

export const ASSET_REF_KEY = 'asset_id';

/** What validation needs to know about a `brand_assets` row. */
export interface AssetInfo {
  owner_kind: 'org' | 'user';
  owner_user_id: string | null;
  role: string;
  deleted?: boolean;
}

export interface ValidationContext {
  /** Default_Branding values, plus `locked_fields` when present. */
  readonly default: Readonly<Record<string, unknown>>;
  /** Stored Org_Branding. `null` when no row exists. */
  readonly org?: OrgBranding | null;
  /** The submitting user's stored override. Ignored for Org submissions. */
  readonly override?: Readonly<Record<string, unknown>> | null;
  readonly userId?: string | null;
  readonly allowedFonts?: readonly string[];
  readonly allowedGlyphs?: readonly string[];
  /** Maps a canonical asset id to its row, or `null` when there is none. */
  readonly lookupAsset?: (assetId: string) => AssetInfo | null;
}

export interface FieldProblem {
  name: string;
  rule: string;
  message: string;
}

export interface ValidationResult {
  level: Level;
  /** True when there are no problems and no failing pairs. */
  ok: boolean;
  problems: FieldProblem[];
  pairs: PairResult[];
  /** Normalised submitted values (`null` for a clear) of the fields that passed. */
  values: Record<string, unknown>;
  stored_values: Record<string, unknown>;
  stored_locks: string[];
  effective: EffectiveBranding | null;
}

/** A value that breaks one rule. */
export class BrandingValueError extends Error {
  readonly rule: string;

  constructor(rule: string, message: string) {
    super(message);
    this.name = 'BrandingValueError';
    this.rule = rule;
  }
}

function textMessage(rule: string, min: number, max: number): string {
  switch (rule) {
    case textRules.RULE_CONTROL_CHARS:
      return 'Must not contain control characters.';
    case textRules.RULE_TOO_SHORT:
      return `Must be at least ${min} characters.`;
    case textRules.RULE_TOO_LONG:
      return `Must be at most ${max} characters.`;
    case textRules.RULE_PLACEHOLDER:
      return 'Only the {name} placeholder is allowed.';
    default:
      return 'Invalid text.';
  }
}

const UUID_HYPHENATED = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const UUID_COMPACT = /^[0-9a-f]{32}$/i;

/** The lower-case hyphenated form of a UUID, or `null` when the value is not one. */
export function canonicalUuid(value: string): string | null {
  if (UUID_HYPHENATED.test(value)) return value.toLowerCase();
  if (UUID_COMPACT.test(value)) {
    const c = value.toLowerCase();
    return `${c.slice(0, 8)}-${c.slice(8, 12)}-${c.slice(12, 16)}-${c.slice(16, 20)}-${c.slice(20)}`;
  }
  return null;
}

function sameId(a: string, b: string): boolean {
  return (canonicalUuid(a) ?? a) === (canonicalUuid(b) ?? b);
}

function textValue(value: unknown, min: number, max: number, where = '', placeholders = false): string {
  if (typeof value !== 'string') {
    throw new BrandingValueError(RULE_INVALID_TYPE, `${where}Must be text.`);
  }
  const rule = textRules.textProblem(value, min, max, placeholders);
  if (rule !== null) {
    throw new BrandingValueError(rule, where + textMessage(rule, min, max));
  }
  return textRules.normalise(value);
}

function colourValue(value: unknown, where = ''): string {
  if (!isColour(value)) {
    throw new BrandingValueError(RULE_INVALID_COLOUR, `${where}Must be # followed by six hexadecimal digits.`);
  }
  return normaliseColour(value);
}

function listValue(value: unknown, spec: FieldSpec): unknown[] {
  if (!Array.isArray(value)) {
    throw new BrandingValueError(RULE_INVALID_TYPE, 'Must be a list.');
  }
  if (spec.min_items !== undefined && value.length < spec.min_items) {
    throw new BrandingValueError(RULE_TOO_FEW_ITEMS, `Must have at least ${spec.min_items} items.`);
  }
  if (spec.max_items !== undefined && value.length > spec.max_items) {
    throw new BrandingValueError(RULE_TOO_MANY_ITEMS, `Must have at most ${spec.max_items} items.`);
  }
  return value;
}

function sameKeys(obj: Record<string, unknown>, keys: ReadonlySet<string>): boolean {
  return Object.keys(obj).length === keys.size && Object.keys(obj).every((key) => keys.has(key));
}

function topicValue(item: unknown, index: number, spec: FieldSpec, glyphs: readonly string[]) {
  const where = `Item ${index + 1}: `;
  if (!isRecord(item) || !sameKeys(item, TOPIC_KEYS)) {
    throw new BrandingValueError(RULE_INVALID_TYPE, `${where}Must have exactly label, glyph and tint.`);
  }
  const label = textValue(item.label, spec.item_min_len ?? 0, spec.item_max_len ?? 0, where);
  const glyph = item.glyph;
  if (typeof glyph !== 'string' || !glyphs.includes(glyph)) {
    throw new BrandingValueError(RULE_GLYPH_NOT_ALLOWED, `${where}Glyph must be from the Allowed_Icon_Set.`);
  }
  return { label, glyph, tint: colourValue(item.tint, where) };
}

function assetReference(value: unknown, name: string, level: Level, ctx: ValidationContext): { asset_id: string } {
  if (!isRecord(value) || Object.keys(value).length !== 1 || !hasOwn(value, ASSET_REF_KEY) || typeof value[ASSET_REF_KEY] !== 'string') {
    throw new BrandingValueError(RULE_INVALID_TYPE, 'Must be a Brand_Asset reference.');
  }
  const unavailable = () => new BrandingValueError(RULE_ASSET_UNAVAILABLE, 'The Brand_Asset is not available.');
  const assetId = canonicalUuid(value[ASSET_REF_KEY]);
  if (assetId === null) throw unavailable();
  if (ctx.lookupAsset) {
    const info = ctx.lookupAsset(assetId);
    if (!info || info.deleted || info.role !== name) throw unavailable();
    if (level === LEVEL_ORG) {
      if (info.owner_kind !== 'org') throw unavailable();
    } else if (
      info.owner_kind !== 'user' ||
      !ctx.userId ||
      !info.owner_user_id ||
      !sameId(info.owner_user_id, ctx.userId)
    ) {
      throw unavailable();
    }
  }
  return { asset_id: assetId };
}

function locksValue(value: unknown): string[] {
  if (!Array.isArray(value) || !value.every((item) => typeof item === 'string')) {
    throw new BrandingValueError(RULE_INVALID_TYPE, 'Must be a list of field names.');
  }
  const names = value as string[];
  if (new Set(names).size !== names.length) {
    throw new BrandingValueError(RULE_DUPLICATE_ITEMS, 'Must not repeat a field.');
  }
  if (!names.every((name) => USER_OVERRIDABLE.has(name))) {
    throw new BrandingValueError(RULE_NOT_LOCKABLE, 'Only user-overridable fields can be locked.');
  }
  return names;
}

/**
 * Steps 2 and 3 for one non-null value of a known field: the normalised value.
 * Throws `BrandingValueError` naming the broken rule.
 */
export function checkValue(name: string, value: unknown, level: Level, ctx: ValidationContext): unknown {
  const spec = FIELDS[name];
  if (!spec) throw new BrandingValueError(RULE_UNKNOWN_FIELD, 'Not a branding field.');
  const glyphs = ctx.allowedGlyphs ?? [];
  switch (spec.kind) {
    case FIELD_KIND.TEXT:
      return textValue(value, spec.min_len ?? 0, spec.max_len ?? 0, '', spec.placeholders ?? false);
    case FIELD_KIND.BOOL:
      if (typeof value !== 'boolean') throw new BrandingValueError(RULE_INVALID_TYPE, 'Must be true or false.');
      return value;
    case FIELD_KIND.COLOUR:
      return colourValue(value);
    case FIELD_KIND.FONT:
      if (typeof value !== 'string' || !(ctx.allowedFonts ?? []).includes(value)) {
        throw new BrandingValueError(RULE_FONT_NOT_ALLOWED, 'Font must be from the Allowed_Font_List.');
      }
      return value;
    case FIELD_KIND.ASSET:
      return assetReference(value, name, level, ctx);
    case FIELD_KIND.TEXT_LIST: {
      const items = listValue(value, spec);
      return items.map((item, i) => textValue(item, spec.item_min_len ?? 0, spec.item_max_len ?? 0, `Item ${i + 1}: `));
    }
    case FIELD_KIND.TOPICS: {
      const items = listValue(value, spec);
      return items.map((item, i) => topicValue(item, i, spec, glyphs));
    }
    case FIELD_KIND.LOCKS:
      return locksValue(value);
    default:
      throw new Error(`unhandled field kind for ${name}`);
  }
}

function currentLocks(ctx: ValidationContext): ReadonlySet<string> {
  if (ctx.org) return new Set(ctx.org.locked_fields);
  const locks = ctx.default[LOCKED_FIELDS];
  return new Set(Array.isArray(locks) ? locks.filter((item): item is string => typeof item === 'string') : []);
}

/** Stored values with the accepted submission applied: `null` removes a key. */
function applySubmission(stored: Readonly<Record<string, unknown>>, accepted: Readonly<Record<string, unknown>>) {
  const out: Record<string, unknown> = structuredClone(stored) as Record<string, unknown>;
  for (const [name, value] of Object.entries(accepted)) {
    if (name === LOCKED_FIELDS) continue;
    if (value === null) {
      delete out[name];
    } else {
      out[name] = structuredClone(value);
    }
  }
  return out;
}

/** Check a whole submission and report every failing field and Contrast_Pair. */
export function validateSubmission(
  level: Level,
  fields: Readonly<Record<string, unknown>>,
  ctx: ValidationContext,
): ValidationResult {
  if (level !== LEVEL_ORG && level !== LEVEL_USER) {
    throw new Error(`level must be 'org' or 'user', got ${String(level)}`);
  }
  const locksNow = currentLocks(ctx);
  const problems: FieldProblem[] = [];
  const accepted: Record<string, unknown> = {};
  const badValues = new Set<string>();

  for (const [name, value] of Object.entries(fields)) {
    // Step 1: names.
    if (value === undefined) continue; // an absent key, as in the Python module
    if (!hasField(name)) {
      problems.push({ name, rule: RULE_UNKNOWN_FIELD, message: 'Not a branding field.' });
      continue;
    }
    if (level === LEVEL_USER) {
      if (ORG_ONLY.has(name)) {
        problems.push({ name, rule: RULE_ORG_ONLY_FIELD, message: 'Only the organisation branding can set this field.' });
        continue;
      }
      if (locksNow.has(name)) {
        problems.push({ name, rule: RULE_LOCKED_FIELD, message: 'This field is locked by the organisation.' });
        continue;
      }
    }
    // A null clears the field. Clearing locked_fields leaves no locks.
    if (value === null) {
      accepted[name] = name === LOCKED_FIELDS ? [] : null;
      continue;
    }
    // Steps 2 and 3: the value.
    try {
      accepted[name] = checkValue(name, value, level, ctx);
    } catch (err) {
      if (!(err instanceof BrandingValueError)) throw err;
      problems.push({ name, rule: err.rule, message: err.message });
      badValues.add(name);
    }
  }

  // Step 4: the would-be branding, without the Req 22.10 fallback.
  let storedValues: Record<string, unknown>;
  let storedLocks: string[];
  let effective: EffectiveBranding;
  if (level === LEVEL_ORG) {
    const storedOrg: OrgBranding = ctx.org ?? {
      values: {},
      locked_fields: Array.isArray(ctx.default[LOCKED_FIELDS]) ? (ctx.default[LOCKED_FIELDS] as string[]) : [],
    };
    storedValues = applySubmission(storedOrg.values, accepted);
    storedLocks = LOCKED_FIELDS in accepted ? (accepted[LOCKED_FIELDS] as string[]) : [...storedOrg.locked_fields];
    effective = resolveOrg(ctx.default, { values: storedValues, locked_fields: storedLocks }, { contrastFallback: false });
  } else {
    storedValues = applySubmission(ctx.override ?? {}, accepted);
    storedLocks = [];
    effective = resolveEffective(ctx.default, ctx.org ?? null, storedValues, { contrastFallback: false });
  }

  // Req 22.7: a failing pair is reported only when none of its colours came from a value that
  // failed step 2.
  const badColours = [...badValues].filter((name) => COLOUR_FIELDS.has(name));
  const pairs: PairResult[] = effective.pair_failures.filter(
    (result) => ![...pairFields(result)].some((field) => badColours.includes(field)),
  );

  const ok = problems.length === 0 && pairs.length === 0;
  return {
    level,
    ok,
    problems,
    pairs,
    values: accepted,
    stored_values: ok ? storedValues : {},
    stored_locks: ok ? storedLocks : [],
    effective: ok ? effective : null,
  };
}
