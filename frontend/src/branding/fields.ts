/**
 * Branding_Field registry (Req 21.1). Port of `ddi_ai/branding/fields.py`.
 *
 * Names, kinds, levels and limits must match the Python registry. Both sides check the same
 * Default_Branding file and the same submissions, so a difference here would show up as a
 * client/server disagreement.
 */
import { hasOwn } from './util';

export const FIELD_KIND = {
  TEXT: 'text',
  BOOL: 'bool',
  COLOUR: 'colour',
  FONT: 'font',
  ASSET: 'asset',
  TEXT_LIST: 'text_list',
  TOPICS: 'topics',
  LOCKS: 'locks',
} as const;

export type FieldKind = (typeof FIELD_KIND)[keyof typeof FIELD_KIND];

export interface FieldSpec {
  readonly name: string;
  readonly kind: FieldKind;
  /** Settable in Org_Branding. */
  readonly org: boolean;
  /** Settable in a User_Branding_Override. */
  readonly user: boolean;
  /** TEXT: code points after NFC normalisation. */
  readonly min_len?: number;
  readonly max_len?: number;
  /** TEXT_LIST and TOPICS. */
  readonly min_items?: number;
  readonly max_items?: number;
  readonly item_min_len?: number;
  readonly item_max_len?: number;
  /** TEXT: only "{name}" may appear in braces (the greeting). */
  readonly placeholders?: boolean;
}

/** "#" and exactly six hexadecimal digits, either letter case on input (Req 21.1, 22.1). */
export const COLOUR_PATTERN = /^#[0-9a-fA-F]{6}$/;

/** Theme_Tokens, in the order of Req 3.3. */
export const THEME_TOKENS = ['background', 'panel', 'line', 'text', 'muted', 'accent', 'accent_2'] as const;
export type ThemeToken = (typeof THEME_TOKENS)[number];

export const ASSET_FIELDS = ['logo', 'brand_mark', 'hero_art'] as const;
export const FONT_FIELDS = ['font_body', 'font_heading', 'font_wordmark'] as const;

export const LOCKED_FIELDS = 'locked_fields';
export const TOPIC_LABEL_MIN = 1;
export const TOPIC_LABEL_MAX = 40;
export const TOPIC_KEYS: ReadonlySet<string> = new Set(['label', 'glyph', 'tint']);

function text(name: string, min: number, max: number, options: { user?: boolean; placeholders?: boolean } = {}): FieldSpec {
  return {
    name,
    kind: FIELD_KIND.TEXT,
    org: true,
    user: options.user ?? true,
    min_len: min,
    max_len: max,
    placeholders: options.placeholders ?? false,
  };
}

function plain(name: string, kind: FieldKind, user = true): FieldSpec {
  return { name, kind, org: true, user };
}

const SPECS: readonly FieldSpec[] = [
  text('product_name', 1, 40),
  plain('wordmark_dot', FIELD_KIND.BOOL),
  text('workspace_label', 0, 40),
  text('workspace_subtitle', 0, 40),
  text('tagline', 0, 80),
  text('footer_text', 0, 120),
  text('greeting', 0, 60, { placeholders: true }),
  text('hero_eyebrow', 0, 40),
  text('hero_headline', 0, 40),
  text('hero_highlight', 0, 40),
  text('hero_lead', 0, 200),
  {
    name: 'hero_features',
    kind: FIELD_KIND.TEXT_LIST,
    org: true,
    user: true,
    min_items: 0,
    max_items: 4,
    item_min_len: 1,
    item_max_len: 30,
  },
  text('promo_kicker', 0, 40),
  text('promo_title', 0, 60),
  text('promo_body', 0, 120),
  text('promo_cta', 1, 40),
  ...ASSET_FIELDS.map((name) => plain(name, FIELD_KIND.ASSET)),
  text('logo_alt', 1, 120),
  text('brand_mark_alt', 1, 120),
  ...THEME_TOKENS.map((name) => plain(name, FIELD_KIND.COLOUR)),
  ...FONT_FIELDS.map((name) => plain(name, FIELD_KIND.FONT)),
  {
    name: 'inspiration_topics',
    kind: FIELD_KIND.TOPICS,
    org: true,
    user: true,
    min_items: 0,
    max_items: 12,
    item_min_len: TOPIC_LABEL_MIN,
    item_max_len: TOPIC_LABEL_MAX,
  },
  text('quote_text', 0, 280),
  text('quote_attribution', 0, 80),
  text('milestone_default', 1, 120, { user: false }),
  text('assistant_name', 1, 30, { user: false }),
  text('icon_owner', 1, 80, { user: false }),
  plain('use_subject_themes', FIELD_KIND.BOOL, false),
  plain(LOCKED_FIELDS, FIELD_KIND.LOCKS, false),
];

/** Every Branding_Field of Req 21.1, in the table's order. */
export const FIELDS: Readonly<Record<string, FieldSpec>> = Object.freeze(
  Object.fromEntries(SPECS.map((spec) => [spec.name, spec])),
);

/** Fields that hold a branding value. `locked_fields` is a setting, not a value. */
export const VALUE_FIELDS: readonly string[] = SPECS.map((spec) => spec.name).filter(
  (name) => name !== LOCKED_FIELDS,
);

/** Org_Branding-only fields (Req 22.1). */
export const ORG_ONLY: ReadonlySet<string> = new Set(SPECS.filter((spec) => !spec.user).map((spec) => spec.name));

/** Fields a User_Branding_Override may set, and the only valid `locked_fields` items. */
export const USER_OVERRIDABLE: ReadonlySet<string> = new Set(
  SPECS.filter((spec) => spec.user).map((spec) => spec.name),
);

/** Fields that carry colours and take part in the Req 22.10 fallback (decision d). */
export const COLOUR_FIELDS: ReadonlySet<string> = new Set<string>([...THEME_TOKENS, 'inspiration_topics']);

export function hasField(name: string): boolean {
  return hasOwn(FIELDS, name);
}

export function isColour(value: unknown): value is string {
  return typeof value === 'string' && COLOUR_PATTERN.test(value);
}
