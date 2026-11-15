/**
 * Pure state of the Branding_Editor (Req 25). It turns the stored branding and the unsaved edits
 * into what the view shows: the values that saving would produce, the source of each field, the
 * failure reasons and the Save decision. It makes no network calls.
 *
 * Edits are the submission the server would receive: a changed field holds its draft value, and
 * `null` clears it. A draft that matches the stored value is not an edit.
 */
import { ICON_GLYPHS } from '../../branding/defaults';
import { FIELDS, LOCKED_FIELDS, USER_OVERRIDABLE, VALUE_FIELDS } from '../../branding/fields';
import { allowedFontFamilies } from '../../branding/fonts';
import { PUBLIC_FIELDS, pairFields, resolveEffective, resolveOrg, type EffectiveBranding } from '../../branding/resolve';
import { type BrandingSnapshot, type BrandingSource } from '../../branding/snapshot';
import { hasOwn, isRecord, type Dict } from '../../branding/util';
import { LEVEL_ORG, LEVEL_USER, validateSubmission, type ValidationContext, type ValidationResult } from '../../branding/validate';

export type EditorMode = 'user' | 'org';

/** Unsaved edits by field name. `null` clears the field. */
export type Edits = Readonly<Dict>;

/** The label a field shows. `org-or-default` is used when the Org value of a cleared override is unknown. */
export type SourceLabel = BrandingSource | 'org-or-default';

export const SOURCE_TEXT: Readonly<Record<SourceLabel, string>> = {
  user: 'Your override',
  org: 'Organisation',
  default: 'Default branding',
  'org-or-default': 'Organisation or default branding',
};

/** Largest Brand_Asset the browser sends, 2 MiB (Req 23.2). The server's check is final. */
export const MAX_ASSET_BYTES = 2_097_152;
export const ASSET_MIME_TYPES: readonly string[] = ['image/png', 'image/jpeg', 'image/webp'];
export const ASSET_ACCEPT = ASSET_MIME_TYPES.join(',');

/** Stored state an edit is compared with. */
export interface EditorBase {
  mode: EditorMode;
  /** The stored version the next write must carry. */
  version: number;
  /** User: the stored override. Org: the stored Org_Branding values. Unset fields are absent. */
  stored: Readonly<Dict>;
  /** Locked_Fields. Org: the stored locks. User: the locks the Organisation sets. */
  locks: readonly string[];
  /** User only: the source of each field in the saved state. */
  sources: Readonly<Record<string, BrandingSource>>;
  /** User only: the public Org-resolved values, or `null` when they could not be read. */
  publicValues: Readonly<Dict> | null;
  /** User only: Org-level values known to this page. Used to evaluate and label a cleared field. */
  orgValues: Readonly<Dict>;
  /** Colour fields the server replaced under Req 22.10. */
  replaced: readonly string[];
  /** The bundled Default_Branding values. */
  defaults: Readonly<Dict>;
}

export interface AdminState {
  version: number;
  stored: Dict;
  locks: string[];
  replaced: string[];
}

/** `GET /api/admin/branding`: unset fields are left out of `stored`. */
export function parseAdminBody(body: unknown): AdminState | null {
  if (!isRecord(body) || !isRecord(body.fields)) return null;
  if (typeof body.version !== 'number' || !Number.isSafeInteger(body.version)) return null;
  const locks = body.locked_fields;
  if (!Array.isArray(locks) || !locks.every((name) => typeof name === 'string')) return null;
  const stored: Dict = {};
  for (const name of VALUE_FIELDS) {
    const entry = body.fields[name];
    if (isRecord(entry) && hasOwn(entry, 'value')) stored[name] = entry.value;
  }
  const replaced = Array.isArray(body.replaced_colour_fields)
    ? body.replaced_colour_fields.filter((name): name is string => typeof name === 'string')
    : [];
  return { version: body.version, stored, locks: [...(locks as string[])], replaced };
}

/** The `override` member of an effective body, as stored. */
export function overrideOf(body: unknown): Dict {
  return isRecord(body) && isRecord(body.override) ? body.override : {};
}

function sameJson(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/**
 * The Org-level values a user's evaluation needs. Public fields come from the public view, which is
 * already Org-resolved. Other fields are known only when the saved state shows them as Organisation
 * values. The rest fall back to the defaults, which the server also does when no Org value exists.
 */
function knownOrgValues(
  effective: BrandingSnapshot,
  publicValues: Readonly<Dict> | null,
): Dict {
  const orgValues: Dict = {};
  if (publicValues) {
    for (const name of PUBLIC_FIELDS) {
      if (hasOwn(publicValues, name)) orgValues[name] = publicValues[name];
    }
  }
  for (const name of VALUE_FIELDS) {
    if (effective.sources[name] === 'org') orgValues[name] = effective.values[name];
  }
  return orgValues;
}

/** Base state of a user's override, from `GET /api/branding/effective` and the public view. */
export function buildUserBase(input: {
  effective: BrandingSnapshot;
  override: Readonly<Dict>;
  publicValues: Readonly<Dict> | null;
  defaults: Readonly<Dict>;
}): EditorBase {
  const { effective, override, publicValues, defaults } = input;
  return {
    mode: 'user',
    version: effective.version,
    stored: { ...override },
    locks: [...effective.locked_fields],
    sources: { ...effective.sources },
    publicValues,
    orgValues: knownOrgValues(effective, publicValues),
    replaced: [...effective.replaced_colour_fields],
    defaults,
  };
}

/** Base state of Org_Branding, from `GET /api/admin/branding`. */
export function buildOrgBase(admin: AdminState, defaults: Readonly<Dict>): EditorBase {
  return {
    mode: 'org',
    version: admin.version,
    stored: admin.stored,
    locks: admin.locks,
    sources: {},
    publicValues: null,
    orgValues: {},
    replaced: admin.replaced,
    defaults,
  };
}

function contextFor(base: EditorBase, userId: string | null): ValidationContext {
  const common = { default: base.defaults, allowedFonts: allowedFontFamilies(), allowedGlyphs: ICON_GLYPHS };
  if (base.mode === 'user') {
    return {
      ...common,
      org: { values: base.orgValues, locked_fields: [...base.locks] },
      override: base.stored,
      userId,
    };
  }
  return { ...common, org: { values: base.stored, locked_fields: [...base.locks] } };
}

/** The stored values with the accepted edits applied. A `null` removes the field. */
export function applyAccepted(stored: Readonly<Dict>, accepted: Readonly<Dict>): Dict {
  const out: Dict = { ...stored };
  for (const [name, value] of Object.entries(accepted)) {
    if (name === LOCKED_FIELDS) continue;
    if (value === null) delete out[name];
    else out[name] = value;
  }
  return out;
}

/** The branding that the accepted edits would store, resolved the way the server resolves it. */
function resolvedFor(base: EditorBase, accepted: Readonly<Dict>): EffectiveBranding {
  if (base.mode === 'user') {
    return resolveEffective(
      base.defaults,
      { values: base.orgValues, locked_fields: [...base.locks] },
      applyAccepted(base.stored, accepted),
      { contrastFallback: false },
    );
  }
  const locks = hasOwn(accepted, LOCKED_FIELDS) ? (accepted[LOCKED_FIELDS] as string[]) : base.locks;
  return resolveOrg(
    base.defaults,
    { values: applyAccepted(base.stored, accepted), locked_fields: [...locks] },
    { contrastFallback: false },
  );
}

const ROLE_NAMES: Readonly<Record<string, string>> = {
  background: 'Background',
  panel: 'Panel',
  line: 'Line',
  text: 'Text',
  muted: 'Muted text',
  accent: 'Accent',
  accent_2: 'Accent 2',
  chrome: 'Chrome',
  panel_to: 'Panel gradient',
  hover: 'Hover',
  nav_text: 'Navigation text',
  label: 'Label',
  label_panel: 'Label on panel',
  field_border: 'Field border',
  on_accent: 'Button text',
  active_from: 'Active item start',
  active_to: 'Active item end',
  active_text: 'Active item text',
  active_border: 'Active item border',
  progress_track: 'Progress track',
  focus: 'Focus ring',
  toast_bg: 'Toast background',
  danger: 'Error text',
};

/** A palette role as the editor names it. */
export function roleLabel(role: string): string {
  const topic = /^inspiration_topics\[(\d+)\]\.tint$/.exec(role);
  if (topic) return `Inspiration topic ${Number(topic[1]) + 1} tint`;
  return ROLE_NAMES[role] ?? role;
}

/** The failure reason of one Contrast_Pair, with its rounded ratio and the required ratio (Req 25.3). */
export function pairMessage(foreground: string, background: string, ratio: number, required: number): string {
  return `${roleLabel(foreground)} on ${roleLabel(background)} is ${ratio.toFixed(2)}:1. It needs at least ${required}:1.`;
}

/** Failure reasons by field name. A failing pair is listed under each field it reads. */
export function messagesOf(validation: ValidationResult): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  const add = (name: string, message: string) => {
    (out[name] ??= []).push(message);
  };
  for (const problem of validation.problems) add(problem.name, problem.message);
  for (const pair of validation.pairs) {
    const message = pairMessage(pair.foreground, pair.background, pair.ratio_2dp, pair.required);
    for (const field of pairFields(pair)) add(field, message);
  }
  return out;
}

export interface Evaluation {
  validation: ValidationResult;
  /** The branding that saving the edits would produce from the values that pass. */
  values: Dict;
  /** True when at least one edit is pending. */
  dirty: boolean;
  /** True when there is a pending edit and no failure remains (Req 25.3). */
  canSave: boolean;
  messages: Readonly<Record<string, readonly string[]>>;
}

/** Checks the unsaved edits against the stored base. */
export function evaluate(base: EditorBase, edits: Edits, userId: string | null): Evaluation {
  const validation = validateSubmission(base.mode === 'user' ? LEVEL_USER : LEVEL_ORG, edits, contextFor(base, userId));
  const dirty = Object.keys(edits).length > 0;
  return {
    validation,
    values: resolvedFor(base, validation.values).values,
    dirty,
    canSave: dirty && validation.ok,
    messages: messagesOf(validation),
  };
}

/** The source label of a field, given the pending edits (Req 25.5). */
export function labelFor(base: EditorBase, edits: Edits, name: string): SourceLabel {
  const edited = hasOwn(edits, name);
  if (base.mode === 'org') {
    if (edited) return edits[name] === null ? 'default' : 'org';
    return hasOwn(base.stored, name) ? 'org' : 'default';
  }
  if (edited) {
    if (edits[name] !== null) return 'user';
    // A cleared override falls back to the Organisation value, or to the LUIM default when none is set.
    const org = base.orgValues;
    if (hasOwn(org, name) && !sameJson(org[name], base.defaults[name])) return 'org';
    return 'org-or-default';
  }
  return base.sources[name] ?? 'default';
}

/** True when `value` is what the stored state already has. Such a draft is not an edit. */
function matchesStored(base: EditorBase, name: string, value: unknown): boolean {
  if (name === LOCKED_FIELDS) return sameSet(value, base.locks);
  const stored = hasOwn(base.stored, name);
  if (value === null) return !stored;
  return stored && sameJson(value, base.stored[name]);
}

function sameSet(a: unknown, b: readonly string[]): boolean {
  if (!Array.isArray(a)) return false;
  const left = [...a].sort();
  const right = [...b].sort();
  return sameJson(left, right);
}

/** Records a draft value. A draft equal to the stored value removes the edit. */
export function setEdit(base: EditorBase, edits: Edits, name: string, value: unknown): Edits {
  const next: Dict = { ...edits };
  if (matchesStored(base, name, value)) delete next[name];
  else next[name] = value;
  return next;
}

/** Adds or removes a Locked_Field. The list keeps the registry order. */
export function toggleLock(base: EditorBase, edits: Edits, name: string): Edits {
  const current = currentLocks(base, edits);
  const next = current.includes(name) ? current.filter((item) => item !== name) : [...current, name];
  const ordered = [...USER_OVERRIDABLE].filter((item) => next.includes(item));
  return setEdit(base, edits, LOCKED_FIELDS, ordered);
}

/** The Locked_Fields after the pending edits. */
export function currentLocks(base: EditorBase, edits: Edits): string[] {
  return hasOwn(edits, LOCKED_FIELDS) ? [...(edits[LOCKED_FIELDS] as string[])] : [...base.locks];
}

/** The value a field shows: the draft when one is pending, otherwise the value the saved state gives. */
export function draftOf(edits: Edits, values: Readonly<Dict>, name: string): unknown {
  if (hasOwn(edits, name) && edits[name] !== null) return edits[name];
  return values[name];
}

export interface Section {
  id: string;
  title: string;
  fields: readonly string[];
}

/** The editor sections of Req 25.1, in order. Locks are added for an Admin by the view. */
export const SECTIONS: readonly Section[] = [
  {
    id: 'identity',
    title: 'Identity',
    fields: [
      'product_name',
      'wordmark_dot',
      'workspace_label',
      'workspace_subtitle',
      'tagline',
      'footer_text',
      'logo',
      'logo_alt',
      'brand_mark',
      'brand_mark_alt',
      'assistant_name',
      'icon_owner',
    ],
  },
  {
    id: 'colours',
    title: 'Colours',
    fields: ['background', 'panel', 'line', 'text', 'muted', 'accent', 'accent_2', 'use_subject_themes'],
  },
  { id: 'fonts', title: 'Fonts', fields: ['font_body', 'font_heading', 'font_wordmark'] },
  {
    id: 'home',
    title: 'Home content',
    fields: [
      'greeting',
      'hero_eyebrow',
      'hero_headline',
      'hero_highlight',
      'hero_lead',
      'hero_features',
      'hero_art',
      'promo_kicker',
      'promo_title',
      'promo_body',
      'promo_cta',
      'milestone_default',
    ],
  },
  { id: 'topics', title: 'Inspiration topics', fields: ['inspiration_topics'] },
  { id: 'quote', title: 'Quote', fields: ['quote_text', 'quote_attribution'] },
];

/** The fields a mode shows. A user sees only the user-overridable fields (Req 25.1). */
export function visibleFields(section: Section, mode: EditorMode): string[] {
  return section.fields.filter((name) => mode === 'org' || FIELDS[name]?.user === true);
}

export const FIELD_LABELS: Readonly<Record<string, string>> = {
  product_name: 'Product name',
  wordmark_dot: 'Show the wordmark dot',
  workspace_label: 'Workspace label',
  workspace_subtitle: 'Workspace subtitle',
  tagline: 'Tagline',
  footer_text: 'Footer text',
  logo: 'Logo',
  logo_alt: 'Logo text for screen readers',
  brand_mark: 'Brand mark',
  brand_mark_alt: 'Brand mark text for screen readers',
  assistant_name: 'Assistant name',
  icon_owner: 'Icon owner',
  background: 'Background',
  panel: 'Panel',
  line: 'Line',
  text: 'Text',
  muted: 'Muted text',
  accent: 'Accent',
  accent_2: 'Accent 2',
  use_subject_themes: 'Use subject themes',
  font_body: 'Body font',
  font_heading: 'Heading font',
  font_wordmark: 'Wordmark font',
  greeting: 'Greeting',
  hero_eyebrow: 'Hero eyebrow',
  hero_headline: 'Hero headline',
  hero_highlight: 'Hero highlight',
  hero_lead: 'Hero lead',
  hero_features: 'Hero features',
  hero_art: 'Hero image',
  promo_kicker: 'Promotion kicker',
  promo_title: 'Promotion title',
  promo_body: 'Promotion text',
  promo_cta: 'Promotion button',
  milestone_default: 'Default milestone',
  inspiration_topics: 'Inspiration topics',
  quote_text: 'Quote',
  quote_attribution: 'Quote attribution',
};

/** Short guidance shown under a field. */
export const FIELD_HINTS: Readonly<Record<string, string>> = {
  greeting: 'Use {name} where the first name goes. No other braces.',
  logo_alt: 'Read aloud in place of the logo.',
  brand_mark_alt: 'Read aloud in place of the brand mark.',
  hero_art: 'Decorative. Screen readers skip it.',
  hero_features: 'Up to 4 short items. Their order is kept.',
  inspiration_topics: 'Up to 12 topics. Each has a label, an icon and a tint.',
  icon_owner: 'Named in the icon credits in Settings.',
};

/** Human-readable value of a field, for read-only display. */
export function summaryOf(name: string, value: unknown): string {
  if (typeof value === 'boolean') return value ? 'On' : 'Off';
  if (typeof value === 'string') return value === '' ? 'Empty' : value;
  if (Array.isArray(value)) {
    if (FIELDS[name]?.kind === 'topics') {
      return value.map((item) => (isRecord(item) && typeof item.label === 'string' ? item.label : '')).join('; ');
    }
    return value.map((item) => (typeof item === 'string' ? item : '')).join('; ');
  }
  if (isRecord(value) && value.kind === 'default') return 'Default branding image';
  if (isRecord(value) && value.kind === 'asset') return 'Uploaded image';
  return '';
}

export function moveItem<T>(list: readonly T[], index: number, delta: -1 | 1): T[] {
  const target = index + delta;
  if (target < 0 || target >= list.length) return [...list];
  const next = [...list];
  [next[index], next[target]] = [next[target] as T, next[index] as T];
  return next;
}

export function removeItem<T>(list: readonly T[], index: number): T[] {
  return list.filter((_, position) => position !== index);
}

export function replaceItem<T>(list: readonly T[], index: number, item: T): T[] {
  return list.map((current, position) => (position === index ? item : current));
}

/** Appends `item` unless the list already holds `max` entries. */
export function addItem<T>(list: readonly T[], item: T, max: number): T[] {
  return list.length >= max ? [...list] : [...list, item];
}

/** Browser check of a file before it is sent. The server's check is final (Req 23.2). */
export function validateAssetFile(file: { type: string; size: number }): string | null {
  if (!ASSET_MIME_TYPES.includes(file.type)) return 'Choose a PNG, JPEG or WebP image.';
  if (file.size > MAX_ASSET_BYTES) return 'The image is larger than 2 MB. Choose a smaller file.';
  if (file.size === 0) return 'The file is empty. Choose another image.';
  return null;
}

/** Labels of the colour fields that the server replaced under Req 22.10. */
export function replacedLabels(names: readonly string[]): string {
  return names.map((name) => FIELD_LABELS[name] ?? name).join(', ');
}
