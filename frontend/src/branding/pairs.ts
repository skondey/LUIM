/**
 * Contrast_Pairs and the Contrast_Check (design Part B; Req 22.4, 22.5, 22.7).
 * Port of `ddi_ai/branding/pairs.py`.
 *
 * A pair passes only when its unrounded ratio reaches the required ratio. The reported ratio is
 * rounded down to two decimal places.
 */
import { NON_TEXT_MIN, TEXT_MIN, ratio, ratio2dp } from './contrast';
import { type DerivedPalette, derivePalette, isPaletteRole, type TopicInput } from './derive';

export type PairKind = 'text' | 'non-text';

export interface ContrastPair {
  /** A palette role, e.g. `text`. */
  readonly foreground: string;
  /** A palette role, or `inspiration_topics[i].tint`. */
  readonly background: string;
  readonly required: number;
  readonly kind: PairKind;
}

/** Result of one pair. Field names match the shared vector file and the 422 body. */
export interface PairResult {
  foreground: string;
  background: string;
  foreground_colour: string;
  background_colour: string;
  required: number;
  kind: PairKind;
  /** Unrounded ratio. */
  ratio: number;
  /** Ratio rounded down to two decimal places. */
  ratio_2dp: number;
  passes: boolean;
}

const text = (fg: string, bg: string): ContrastPair => ({ foreground: fg, background: bg, required: TEXT_MIN, kind: 'text' });
const nonText = (fg: string, bg: string): ContrastPair => ({
  foreground: fg,
  background: bg,
  required: NON_TEXT_MIN,
  kind: 'non-text',
});

/** Fixed pairs in the order of Req 22.4 then 22.5. Topic pairs come from `pairsFor`. */
export const CONTRAST_PAIRS: readonly ContrastPair[] = [
  // Req 22.4: text pairs, 4.5:1.
  text('text', 'background'),
  text('text', 'panel'),
  text('muted', 'background'),
  text('muted', 'panel'),
  text('accent', 'background'),
  text('accent', 'panel'),
  text('on_accent', 'accent'),
  text('on_accent', 'accent_2'),
  text('active_text', 'active_from'),
  text('active_text', 'active_to'),
  // Req 22.5: non-text pairs, 3:1.
  nonText('focus', 'background'),
  nonText('focus', 'panel'),
  nonText('field_border', 'panel'),
  nonText('accent_2', 'progress_track'),
  nonText('accent', 'progress_track'),
];

const TOPIC_ROLE = /^inspiration_topics\[(\d+)\]\.tint$/;

export function topicRole(index: number): string {
  return `inspiration_topics[${index}].tint`;
}

/** The fixed pairs plus `text` on each Inspiration_Topic tint. */
export function pairsFor(palette: DerivedPalette): ContrastPair[] {
  const topicPairs = palette.topics.map((_, i) => text('text', topicRole(i)));
  return [...CONTRAST_PAIRS, ...topicPairs];
}

/** The colour of a role or topic tint role. Throws for an unknown role. */
export function paletteColour(palette: DerivedPalette, role: string): string {
  const topic = TOPIC_ROLE.exec(role);
  if (topic) {
    const entry = palette.topics[Number(topic[1])];
    if (!entry) throw new Error(`no Inspiration_Topic at index ${topic[1]}`);
    return entry.tint;
  }
  if (!isPaletteRole(role)) throw new Error(`unknown palette role '${role}'`);
  return palette[role];
}

/** Every Contrast_Pair with its colours and unrounded ratio, in `pairsFor` order. */
export function evaluatePairs(palette: DerivedPalette): PairResult[] {
  return pairsFor(palette).map((pair) => {
    const fg = paletteColour(palette, pair.foreground);
    const bg = paletteColour(palette, pair.background);
    const r = ratio(fg, bg);
    return {
      foreground: pair.foreground,
      background: pair.background,
      foreground_colour: fg,
      background_colour: bg,
      required: pair.required,
      kind: pair.kind,
      ratio: r,
      ratio_2dp: ratio2dp(r),
      passes: r >= pair.required,
    };
  });
}

/** The failing Contrast_Pairs. Empty when the palette passes the Contrast_Check. */
export function checkPairs(palette: DerivedPalette): PairResult[] {
  return evaluatePairs(palette).filter((result) => !result.passes);
}

/** The 422 `pairs` item (Req 22.7): foreground, background, rounded ratio and required ratio. */
export function pairBody(result: PairResult): { foreground: string; background: string; ratio: number; required: number } {
  return {
    foreground: result.foreground,
    background: result.background,
    ratio: result.ratio_2dp,
    required: result.required,
  };
}

/** Derive the palette of `tokens` and `topics`, then return its failing pairs. */
export function contrastCheck(
  tokens: Readonly<Record<string, unknown>>,
  topics: ReadonlyArray<TopicInput> = [],
): PairResult[] {
  return checkPairs(derivePalette(tokens, topics));
}
