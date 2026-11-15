/**
 * Branding resolution (design Part A; Req 21.2-21.8, 21.11, 22.10, 24.1, 24.2, 27.1).
 * Port of `ddi_ai/branding/resolve.py`. Every function is pure: nothing passed in is modified and
 * every returned value is a copy.
 *
 * Rules per Branding_Field:
 * - A Locked_Field resolves from Org_Branding, else Default_Branding. The stored override value is
 *   ignored but kept (Req 21.3).
 * - Otherwise an override value wins, then an Org_Branding value, then the Default_Branding (Req 21.2).
 * - A stored `""` or `[]` is a set value; only a missing key is unset (Req 21.11).
 * - `hero_features` and `inspiration_topics` resolve as whole lists.
 *
 * Contrast fallback (Req 22.10, decision d). When resolved colours fail the Contrast_Check:
 * 1. the colour fields a failing pair depends on that came from the upper level are resolved from
 *    the level below;
 * 2. if pairs still fail, every colour field from the upper level is resolved from the level below.
 */
import { type DerivedPalette, derivePalette, type PaletteRole, type TopicInput } from './derive';
import { COLOUR_FIELDS, LOCKED_FIELDS, THEME_TOKENS, USER_OVERRIDABLE, VALUE_FIELDS } from './fields';
import { checkPairs, type PairResult } from './pairs';
import { cloneValue, hasOwn, type Dict } from './util';

export type Source = 'user' | 'org' | 'default';

/** Colour fields in report order: the Theme_Tokens, then `inspiration_topics`. */
export const COLOUR_FIELD_ORDER: readonly string[] = [...THEME_TOKENS, 'inspiration_topics'];

/** The 16 public fields of Req 24.1, in that order. */
export const PUBLIC_FIELDS: readonly string[] = [
  'product_name',
  'wordmark_dot',
  'logo',
  'logo_alt',
  'brand_mark',
  'brand_mark_alt',
  ...THEME_TOKENS,
  'font_body',
  'font_heading',
  'font_wordmark',
];

/** Certificate branding (Req 17.2, decision e): Org-resolved. */
export const CERTIFICATE_FIELDS: readonly string[] = ['product_name', 'wordmark_dot', 'tagline'];

/** Render_Branding_Snapshot fields (Req 27.1), Org-resolved. */
export const RENDER_FIELDS: readonly string[] = [
  'product_name',
  'tagline',
  'logo',
  'brand_mark',
  'accent',
  'accent_2',
  'background',
  'text',
  'font_heading',
  'font_body',
  'use_subject_themes',
];

/**
 * Theme_Tokens each palette role is computed from (derive.ts). A failing pair is attributed to
 * every colour field either of its roles reads (Req 22.10 step 1).
 */
export const ROLE_TOKENS: Readonly<Record<PaletteRole, readonly string[]>> = {
  background: ['background'],
  panel: ['panel'],
  line: ['line'],
  text: ['text'],
  muted: ['muted'],
  accent: ['accent'],
  accent_2: ['accent_2'],
  chrome: ['background'],
  panel_to: ['panel', 'background', 'text', 'muted', 'accent'],
  hover: ['background', 'line'],
  nav_text: ['muted', 'text'],
  label: ['muted', 'background'],
  label_panel: ['muted', 'panel'],
  field_border: ['line', 'panel', 'muted'],
  on_accent: ['background', 'text', 'accent', 'accent_2'],
  active_from: ['accent_2', 'background'],
  active_to: ['background', 'line'],
  active_text: ['text', 'accent', 'accent_2', 'background', 'line'],
  active_border: ['accent_2', 'background'],
  progress_track: ['line'],
  focus: ['accent'],
  toast_bg: ['text', 'accent'],
  danger: ['panel', 'text'],
};

/** Colour fields a palette role (or `inspiration_topics[i].tint`) is computed from. */
export function roleFields(role: string): Set<string> {
  if (role.startsWith('inspiration_topics[')) return new Set(['inspiration_topics']);
  const tokens = ROLE_TOKENS[role as PaletteRole];
  if (!tokens) throw new Error(`unknown palette role '${role}'`);
  return new Set(tokens);
}

/** Colour fields the two colours of a Contrast_Pair result are computed from. */
export function pairFields(result: PairResult): Set<string> {
  return new Set([...roleFields(result.foreground), ...roleFields(result.background)]);
}

/** Org_Branding: the stored set fields plus `locked_fields`. */
export interface OrgBranding {
  values: Readonly<Dict>;
  locked_fields: readonly string[];
}

export interface ResolvedField {
  value: unknown;
  source: Source;
}

export interface EffectiveBranding {
  /** The resolved value of every value field, plus `locked_fields`. */
  values: Dict;
  sources: Record<string, Source>;
  /** The stored override's set fields (copied). */
  override: Dict;
  locked_fields: string[];
  /** Override fields resolved from Org_Branding under Req 22.10. */
  replaced_colour_fields: string[];
  /** Org_Branding fields resolved from Default_Branding because stored Org colours fail. */
  org_replaced_colour_fields: string[];
  palette: DerivedPalette;
  pair_failures: PairResult[];
}

export interface ResolveOptions {
  /** Switch the Req 22.10 fallback. Default true. */
  contrastFallback?: boolean;
}

function requireDefaults(defaults: Readonly<Dict>): void {
  const missing = VALUE_FIELDS.filter((name) => !hasOwn(defaults, name));
  if (missing.length > 0) {
    throw new Error(`Default_Branding is missing fields: ${missing.join(', ')}`);
  }
}

function cleanLocks(locks: Iterable<unknown>): string[] {
  const out: string[] = [];
  for (const name of locks) {
    if (typeof name === 'string' && USER_OVERRIDABLE.has(name) && !out.includes(name)) out.push(name);
  }
  return out;
}

function defaultLocks(defaults: Readonly<Dict>): string[] {
  const locks = defaults[LOCKED_FIELDS];
  return cleanLocks(Array.isArray(locks) ? locks : []);
}

function paletteOf(values: Readonly<Dict>): DerivedPalette {
  const tokens: Record<string, unknown> = {};
  for (const name of THEME_TOKENS) tokens[name] = values[name];
  return derivePalette(tokens, values.inspiration_topics as TopicInput[]);
}

function orderedColours(names: Iterable<string>): string[] {
  const set = new Set(names);
  return COLOUR_FIELD_ORDER.filter((name) => set.has(name));
}

interface FallbackOutcome {
  replaced: string[];
  palette: DerivedPalette;
  failures: PairResult[];
}

/**
 * Req 22.10 steps 1 and 2. `upper` holds the colour fields that may be replaced. `values` and
 * `sources` are updated in place.
 */
function applyContrastFallback(
  values: Dict,
  sources: Record<string, Source>,
  upper: ReadonlySet<string>,
  lowerValues: Readonly<Dict>,
  lowerSources: Readonly<Record<string, Source>>,
): FallbackOutcome {
  let palette = paletteOf(values);
  let failures = checkPairs(palette);
  const replaced = new Set<string>();

  const replace = (names: Iterable<string>): void => {
    for (const name of names) {
      values[name] = cloneValue(lowerValues[name]);
      sources[name] = lowerSources[name] ?? 'default';
      replaced.add(name);
    }
  };

  if (failures.length > 0 && upper.size > 0) {
    const step1 = new Set<string>();
    for (const failure of failures) {
      for (const field of pairFields(failure)) {
        if (upper.has(field)) step1.add(field);
      }
    }
    if (step1.size > 0) {
      replace(step1);
      palette = paletteOf(values);
      failures = checkPairs(palette);
    }
    if (failures.length > 0) {
      const rest = [...upper].filter((name) => !replaced.has(name));
      if (rest.length > 0) {
        replace(rest);
        palette = paletteOf(values);
        failures = checkPairs(palette);
      }
    }
  }
  return { replaced: orderedColours(replaced), palette, failures };
}

/**
 * Org-resolved branding: the Org_Branding value when set, else the Default_Branding value.
 * No override takes part.
 */
export function resolveOrg(
  defaults: Readonly<Dict>,
  org: OrgBranding | null = null,
  options: ResolveOptions = {},
): EffectiveBranding {
  requireDefaults(defaults);
  const contrastFallback = options.contrastFallback ?? true;
  const orgValues = org?.values ?? {};
  const values: Dict = {};
  const sources: Record<string, Source> = {};
  for (const name of VALUE_FIELDS) {
    if (hasOwn(orgValues, name)) {
      values[name] = cloneValue(orgValues[name]);
      sources[name] = 'org';
    } else {
      values[name] = cloneValue(defaults[name]);
      sources[name] = 'default';
    }
  }
  const locks = org ? cleanLocks(org.locked_fields) : defaultLocks(defaults);
  values[LOCKED_FIELDS] = [...locks];
  sources[LOCKED_FIELDS] = org ? 'org' : 'default';

  let replaced: string[] = [];
  let palette: DerivedPalette;
  let failures: PairResult[];
  if (contrastFallback) {
    const upper = new Set([...COLOUR_FIELDS].filter((name) => sources[name] === 'org'));
    const defaultSources: Record<string, Source> = {};
    for (const name of VALUE_FIELDS) defaultSources[name] = 'default';
    ({ replaced, palette, failures } = applyContrastFallback(values, sources, upper, defaults, defaultSources));
  } else {
    palette = paletteOf(values);
    failures = checkPairs(palette);
  }

  return {
    values,
    sources,
    override: {},
    locked_fields: locks,
    replaced_colour_fields: [],
    org_replaced_colour_fields: replaced,
    palette,
    pair_failures: failures,
  };
}

/**
 * A user's Effective_Branding (Req 21.2, 21.3, 21.8, 21.11, 22.10, 24.2).
 *
 * `override` holds the stored override's set fields. Org-only and unknown names are ignored.
 * Locked fields keep their stored value but resolve from the Org-resolved branding.
 */
export function resolveEffective(
  defaults: Readonly<Dict>,
  org: OrgBranding | null = null,
  override: Readonly<Dict> | null = null,
  options: ResolveOptions = {},
): EffectiveBranding {
  const contrastFallback = options.contrastFallback ?? true;
  const orgResolved = resolveOrg(defaults, org);
  const stored = cloneValue((override ?? {}) as Dict);
  const locks = new Set(orgResolved.locked_fields);

  const values: Dict = cloneValue(orgResolved.values);
  const sources: Record<string, Source> = { ...orgResolved.sources };
  for (const name of VALUE_FIELDS) {
    if (USER_OVERRIDABLE.has(name) && !locks.has(name) && hasOwn(stored, name)) {
      values[name] = cloneValue(stored[name]);
      sources[name] = 'user';
    }
  }

  let replaced: string[] = [];
  let palette: DerivedPalette;
  let failures: PairResult[];
  if (contrastFallback) {
    const upper = new Set([...COLOUR_FIELDS].filter((name) => sources[name] === 'user'));
    ({ replaced, palette, failures } = applyContrastFallback(
      values,
      sources,
      upper,
      orgResolved.values,
      orgResolved.sources,
    ));
  } else {
    palette = paletteOf(values);
    failures = checkPairs(palette);
  }

  return {
    values,
    sources,
    override: stored,
    locked_fields: [...orgResolved.locked_fields],
    replaced_colour_fields: replaced,
    org_replaced_colour_fields: orgResolved.org_replaced_colour_fields,
    palette,
    pair_failures: failures,
  };
}

function pick(resolved: EffectiveBranding, names: readonly string[]): Dict {
  const out: Dict = {};
  for (const name of names) out[name] = cloneValue(resolved.values[name]);
  return out;
}

/** The 16 public fields of Req 24.1, Org-resolved, values only. */
export function publicView(defaults: Readonly<Dict>, org: OrgBranding | null = null): Dict {
  return pick(resolveOrg(defaults, org), PUBLIC_FIELDS);
}

/** `product_name`, `wordmark_dot` and `tagline`, Org-resolved (Req 17.2, decision e). */
export function certificateView(defaults: Readonly<Dict>, org: OrgBranding | null = null): Dict {
  return pick(resolveOrg(defaults, org), CERTIFICATE_FIELDS);
}

/** The Render_Branding_Snapshot fields (Req 27.1) with their sources, Org-resolved. */
export function renderFields(
  defaults: Readonly<Dict>,
  org: OrgBranding | null = null,
): Record<string, ResolvedField> {
  const resolved = resolveOrg(defaults, org);
  const out: Record<string, ResolvedField> = {};
  for (const name of RENDER_FIELDS) {
    out[name] = { value: cloneValue(resolved.values[name]), source: resolved.sources[name] };
  }
  return out;
}
