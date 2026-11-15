/**
 * Logo plate rule (design Part C; Req 26.8, 27.6). Port of `ddi_ai/branding/plate.py`.
 *
 * ```text
 * logo_plate(rep, surface, candidates) =
 *     null                                     if ratio(rep, surface) >= 3.0
 *     first c in candidates with ratio(c, rep) >= 3.0, else the better of #ffffff and #000000
 * candidates = [text, background, #ffffff, #000000]   (Theme_Tokens of the branding in use)
 * ```
 *
 * `rep` is the Logo's representative colour. Ratios are unrounded. A tie between white and black
 * chooses white.
 */
import { type ColourLike, NON_TEXT_MIN, normalise, ratio } from './contrast';

export const WHITE = '#ffffff';
export const BLACK = '#000000';
export const PLATE_MIN = NON_TEXT_MIN;

/** `[text, background, #ffffff, #000000]` from the Theme_Tokens of the branding in use. */
export function plateCandidates(tokens: Readonly<Record<string, unknown>>): string[] {
  const text = tokens.text;
  const background = tokens.background;
  if (typeof text !== 'string' || typeof background !== 'string') {
    throw new Error('plate candidates need the text and background Theme_Tokens');
  }
  return [normalise(text), normalise(background), WHITE, BLACK];
}

/** The plate colour behind a Logo on `surface`, or `null` when the Logo needs no plate. */
export function logoPlate(rep: ColourLike, surface: ColourLike, candidates: readonly ColourLike[]): string | null {
  if (ratio(rep, surface) >= PLATE_MIN) return null;
  for (const colour of candidates) {
    if (ratio(colour, rep) >= PLATE_MIN) return normalise(colour);
  }
  return ratio(WHITE, rep) >= ratio(BLACK, rep) ? WHITE : BLACK;
}

/** `logoPlate` with the candidates built from `tokens`. */
export function logoPlateFor(
  rep: ColourLike,
  surface: ColourLike,
  tokens: Readonly<Record<string, unknown>>,
): string | null {
  return logoPlate(rep, surface, plateCandidates(tokens));
}
