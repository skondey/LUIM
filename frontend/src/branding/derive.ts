/**
 * Derived palette (design Part B; Req 7.4, 7.5, 21.10, 29.2). Port of `ddi_ai/branding/derive.py`.
 *
 * Every colour the Dashboard_Shell draws is computed here from the seven Theme_Tokens and the
 * Inspiration_Topic tints, so component and style code uses CSS custom properties only.
 *
 * Fallbacks when the Req 29.2 procedure finds no passing lightness follow the Python module:
 * `label`, `label_panel` and `field_border` use `muted`; `active_text`, `danger` and each
 * `tint_muted` use `text`.
 */
import {
  NON_TEXT_MIN,
  TEXT_MIN,
  adjustToPass,
  dim,
  hslToRgb,
  luminance,
  minRatio,
  mix,
  normalise,
  over,
  ratio,
  rgbTriplet,
} from './contrast';
import { THEME_TOKENS } from './fields';

// Formula constants of the Part B table.
const PANEL_TO_WEIGHT = 0.33;
const HOVER_WEIGHT = 0.5;
const NAV_TEXT_WEIGHT = 0.25;
const LABEL_DIM_POINTS = 15;
const ACTIVE_FROM_ALPHA = 0.25;
const ACTIVE_TEXT_WEIGHT = 0.5;
const ACTIVE_BORDER_ALPHA = 0.5;
const TOAST_WEIGHT = 0.5;
const DANGER_HSL: readonly [number, number, number] = [0, 70, 60]; // hsl(0deg 70% 60%), raised to 4.5:1 on panel

export interface TopicColours {
  tint: string;
  tint_muted: string;
}

/** Every derived role of the Part B table, plus the topic colours. Keys match the vector file. */
export interface DerivedPalette {
  background: string;
  panel: string;
  line: string;
  text: string;
  muted: string;
  accent: string;
  accent_2: string;
  chrome: string;
  panel_to: string;
  hover: string;
  nav_text: string;
  label: string;
  label_panel: string;
  field_border: string;
  on_accent: string;
  active_from: string;
  active_to: string;
  active_text: string;
  active_border: string;
  progress_track: string;
  focus: string;
  toast_bg: string;
  danger: string;
  topics: TopicColours[];
}

export type PaletteRole = Exclude<keyof DerivedPalette, 'topics'>;

/** Colour roles in the order of the Part B table. */
export const PALETTE_ROLES: readonly PaletteRole[] = [
  'background',
  'panel',
  'line',
  'text',
  'muted',
  'accent',
  'accent_2',
  'chrome',
  'panel_to',
  'hover',
  'nav_text',
  'label',
  'label_panel',
  'field_border',
  'on_accent',
  'active_from',
  'active_to',
  'active_text',
  'active_border',
  'progress_track',
  'focus',
  'toast_bg',
  'danger',
];

/** `:root` custom property and the palette role it carries, in Part B order. */
export const CSS_VARIABLES: ReadonlyArray<readonly [string, PaletteRole]> = [
  ['--luim-bg', 'background'],
  ['--luim-panel', 'panel'],
  ['--luim-line', 'line'],
  ['--luim-text', 'text'],
  ['--luim-muted', 'muted'],
  ['--luim-accent', 'accent'],
  ['--luim-accent-2', 'accent_2'],
  ['--luim-chrome', 'chrome'],
  ['--luim-panel-to', 'panel_to'],
  ['--luim-hover', 'hover'],
  ['--luim-nav-text', 'nav_text'],
  ['--luim-label', 'label'],
  ['--luim-label-panel', 'label_panel'],
  ['--luim-field-border', 'field_border'],
  ['--luim-on-accent', 'on_accent'],
  ['--luim-active-from', 'active_from'],
  ['--luim-active-to', 'active_to'],
  ['--luim-active-text', 'active_text'],
  ['--luim-active-border', 'active_border'],
  ['--luim-progress-track', 'progress_track'],
  ['--luim-focus', 'focus'],
  ['--luim-toast-bg', 'toast_bg'],
  ['--luim-danger', 'danger'],
];

/** An Inspiration_Topic: an object with a `tint`, or a bare tint string. */
export type TopicInput = string | { readonly tint: unknown };

export function isPaletteRole(role: string): role is PaletteRole {
  return (PALETTE_ROLES as readonly string[]).includes(role);
}

function tintOf(topic: TopicInput, index: number): string {
  const tint = typeof topic === 'string' ? topic : topic.tint;
  if (typeof tint !== 'string') {
    throw new Error(`inspiration_topics[${index}]: missing tint`);
  }
  return normalise(tint);
}

function luminanceBetween(colour: string, a: string, b: string): boolean {
  const la = luminance(a);
  const lb = luminance(b);
  const lc = luminance(colour);
  return Math.min(la, lb) <= lc && lc <= Math.max(la, lb);
}

/**
 * Every derived colour of the Part B table from the seven Theme_Tokens and the topic tints.
 * Throws an Error that names a missing or malformed token.
 */
export function derivePalette(
  tokens: Readonly<Record<string, unknown>>,
  topics: ReadonlyArray<TopicInput> = [],
): DerivedPalette {
  const t: Record<string, string> = {};
  for (const name of THEME_TOKENS) {
    const value = tokens[name];
    if (typeof value !== 'string') {
      throw new Error(`missing Theme_Token '${name}'`);
    }
    try {
      t[name] = normalise(value);
    } catch (err) {
      throw new Error(`Theme_Token '${name}': ${(err as Error).message}`);
    }
  }
  const bg = t.background;
  const panel = t.panel;
  const line = t.line;
  const text = t.text;
  const muted = t.muted;
  const accent = t.accent;
  const accent2 = t.accent_2;

  // The panel gradient end keeps text on colours between panel and background.
  const panelTo =
    [text, muted, accent].some((c) => luminanceBetween(c, bg, panel)) ? panel : mix(panel, bg, PANEL_TO_WEIGHT);

  const hover = mix(bg, line, HOVER_WEIGHT);
  const navText = mix(muted, text, NAV_TEXT_WEIGHT);
  const label = adjustToPass(dim(muted, LABEL_DIM_POINTS, bg), bg, TEXT_MIN) ?? muted;
  const labelPanel = adjustToPass(dim(muted, LABEL_DIM_POINTS, panel), panel, TEXT_MIN) ?? muted;
  const fieldBorder = adjustToPass(line, panel, NON_TEXT_MIN) ?? muted;

  // Primary-button text: background or text, whichever has the higher minimum ratio against
  // both gradient ends. Background wins a tie.
  const accentStops = [accent, accent2];
  const onAccent = minRatio(bg, accentStops) >= minRatio(text, accentStops) ? bg : text;

  const activeFrom = over(accent2, ACTIVE_FROM_ALPHA, bg);
  const activeTo = hover;
  const activeBase = mix(text, accent, ACTIVE_TEXT_WEIGHT);
  const worseStop = ratio(activeBase, activeFrom) <= ratio(activeBase, activeTo) ? activeFrom : activeTo;
  const activeText = adjustToPass(activeBase, worseStop, TEXT_MIN) ?? text;
  const activeBorder = over(accent2, ACTIVE_BORDER_ALPHA, bg);

  const toastBg = mix(text, accent, TOAST_WEIGHT);
  const danger = adjustToPass(hslToRgb(...DANGER_HSL), panel, TEXT_MIN) ?? text;

  const topicColours: TopicColours[] = topics.map((topic, index) => {
    const tint = tintOf(topic, index);
    return { tint, tint_muted: adjustToPass(muted, tint, TEXT_MIN) ?? text };
  });

  return {
    background: bg,
    panel,
    line,
    text,
    muted,
    accent,
    accent_2: accent2,
    chrome: bg,
    panel_to: panelTo,
    hover,
    nav_text: navText,
    label,
    label_panel: labelPanel,
    field_border: fieldBorder,
    on_accent: onAccent,
    active_from: activeFrom,
    active_to: activeTo,
    active_text: activeText,
    active_border: activeBorder,
    progress_track: line,
    focus: accent,
    toast_bg: toastBg,
    danger,
    topics: topicColours,
  };
}

/** `:root` custom properties: each `--luim-*` value followed by its `-rgb` triplet. */
export function cssVariables(palette: DerivedPalette): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [name, role] of CSS_VARIABLES) {
    const value = palette[role];
    out[name] = value;
    out[`${name}-rgb`] = rgbTriplet(value);
  }
  return out;
}

/** Per idea card `--tint` and `--tint-muted` properties, in topic order. */
export function topicCssVariables(palette: DerivedPalette): Record<string, string>[] {
  return palette.topics.map((topic) => ({
    '--tint': topic.tint,
    '--tint-rgb': rgbTriplet(topic.tint),
    '--tint-muted': topic.tint_muted,
    '--tint-muted-rgb': rgbTriplet(topic.tint_muted),
  }));
}
