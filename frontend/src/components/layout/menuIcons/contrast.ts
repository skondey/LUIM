/**
 * WCAG 2.1 contrast helpers for Menu_Icon tiles (Req 14.4).
 * Gradients are sampled in sRGB, which is how SVG `linearGradient` interpolates by default
 * (`color-interpolation: sRGB`).
 */

export type Rgb = readonly [number, number, number];

/** Number of evenly spaced points (t = 0, 0.1, ..., 1) checked along a gradient. */
export const GRADIENT_SAMPLE_POINTS = 11;

/** Minimum non-text contrast (WCAG 2.1 SC 1.4.11). */
export const MIN_NON_TEXT_CONTRAST = 3;

export function hexToRgb(hex: string): Rgb {
  const m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex);
  if (!m) throw new Error(`Expected #rrggbb, got ${hex}`);
  return [parseInt(m[1], 16), parseInt(m[2], 16), parseInt(m[3], 16)];
}

function channel(c: number): number {
  const s = c / 255;
  return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
}

export function relativeLuminance([r, g, b]: Rgb): number {
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

export function contrastRatio(a: Rgb, b: Rgb): number {
  const la = relativeLuminance(a);
  const lb = relativeLuminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

/** Linear sRGB-space mix: t = 0 gives `a`, t = 1 gives `b`. */
export function mix(a: Rgb, b: Rgb, t: number): Rgb {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
}

/** Alpha-composite `top` at `alpha` over an opaque `bottom`. */
export function over(top: Rgb, alpha: number, bottom: Rgb): Rgb {
  return mix(bottom, top, alpha);
}

/** Colour of an evenly spaced multi-stop gradient at position t in [0, 1]. */
export function gradientAt(stops: readonly Rgb[], t: number): Rgb {
  if (stops.length === 0) throw new Error('A gradient needs at least one stop');
  if (stops.length === 1) return stops[0];
  const scaled = Math.min(Math.max(t, 0), 1) * (stops.length - 1);
  const i = Math.min(Math.floor(scaled), stops.length - 2);
  return mix(stops[i], stops[i + 1], scaled - i);
}

/** The gradient colour at each of the `GRADIENT_SAMPLE_POINTS` sample positions. */
export function sampleGradient(stops: readonly Rgb[], points = GRADIENT_SAMPLE_POINTS): Rgb[] {
  return Array.from({ length: points }, (_, k) => gradientAt(stops, points === 1 ? 0 : k / (points - 1)));
}

/** Lowest contrast between `color` and any sample point of the gradient. */
export function minContrastAgainstGradient(color: Rgb, stops: readonly Rgb[]): number {
  return Math.min(...sampleGradient(stops).map((p) => contrastRatio(color, p)));
}

/** Index of the candidate whose worst-case contrast against the gradient is highest. */
export function pickBestContrast(candidates: readonly Rgb[], stops: readonly Rgb[]): number {
  let best = 0;
  let bestRatio = -1;
  candidates.forEach((c, i) => {
    const ratio = minContrastAgainstGradient(c, stops);
    if (ratio > bestRatio) {
      best = i;
      bestRatio = ratio;
    }
  });
  return best;
}
