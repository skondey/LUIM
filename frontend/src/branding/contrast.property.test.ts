// Feature: luim-rebrand-and-custom-branding, Property 11: Contrast computation model
// **Validates: Requirements 22.8, 22.9**
// Feature: luim-rebrand-and-custom-branding, Property 12: Lightness adjustment
// **Validates: Requirements 22.4, 22.8, 29.2**
import fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { adjustToPass, asRgb, hslToRgb, luminance, normalise, passes, ratio, ratio2dp, rgbToHsl, toHex, type ColourLike } from './contrast';

const NUM_RUNS = 100;

const byte = fc.integer({ min: 0, max: 255 });
const hexArb: fc.Arbitrary<string> = fc.tuple(byte, byte, byte).map((rgb) => toHex(rgb));
const minimumArb: fc.Arbitrary<number> = fc.oneof(fc.constantFrom(3, 4.5), fc.double({ min: 1, max: 21, noNaN: true }));

// ---------------------------------------------------------------- Property 11

describe('Property 11: contrast computation model', () => {
  it('ratio and its 2-decimal report are symmetric in the two colours', () => {
    fc.assert(
      fc.property(hexArb, hexArb, (a, b) => {
        expect(ratio(a, b)).toBe(ratio(b, a));
        expect(ratio2dp(ratio(a, b))).toBe(ratio2dp(ratio(b, a)));
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('the unrounded ratio lies in [1, 21] and is exactly 1 for identical colours', () => {
    fc.assert(
      fc.property(hexArb, hexArb, (a, b) => {
        const r = ratio(a, b);
        expect(r).toBeGreaterThanOrEqual(1);
        expect(r).toBeLessThanOrEqual(21);
        expect(ratio(a, a)).toBe(1);
        expect(ratio2dp(ratio(a, a))).toBe(1);
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('the reported value is the ratio rounded down to 2 decimal places', () => {
    fc.assert(
      fc.property(hexArb, hexArb, (a, b) => {
        const r = ratio(a, b);
        const reported = ratio2dp(r);
        // Rounded down: never above the true value, and less than one hundredth below it.
        expect(reported).toBeLessThanOrEqual(r);
        expect(r - reported).toBeLessThan(0.01);
        // Exactly two decimal places.
        expect(Math.abs(reported * 100 - Math.round(reported * 100))).toBeLessThan(1e-9);
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('pass or fail is decided on the unrounded ratio, not on the reported value', () => {
    fc.assert(
      fc.property(hexArb, hexArb, minimumArb, (a, b, minimum) => {
        expect(passes(a, b, minimum)).toBe(ratio(a, b) >= minimum);
        const reported = ratio2dp(ratio(a, b));
        // The reported value passes, and the next hundredth above it fails, because the unrounded
        // ratio is below that hundredth.
        expect(passes(a, b, reported)).toBe(true);
        expect(passes(a, b, reported + 0.01)).toBe(false);
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('black on white is exactly 21 and white on white is exactly 1', () => {
    expect(ratio('#000000', '#ffffff')).toBe(21);
    expect(ratio2dp(ratio('#ffffff', '#000000'))).toBe(21);
    expect(ratio('#ffffff', '#ffffff')).toBe(1);
  });
});

// ---------------------------------------------------------------- Property 12

/**
 * Independent oracle for the first passing lightness step (Req 29.2). It walks 1 to 100 points in
 * the contrast-raising direction: up when the foreground is at least as luminous as the background,
 * down otherwise. Lightness is clamped to 0..100.
 */
function firstPassingStep(
  fg: ColourLike,
  bg: ColourLike,
  minimum: number,
): { colour: string; steps: number; target: number } | null {
  const [hue, sat, light] = rgbToHsl(fg);
  const step = luminance(fg) >= luminance(bg) ? 1 : -1;
  for (let steps = 1; steps <= 100; steps += 1) {
    const target = Math.min(100, Math.max(0, light + step * steps));
    const colour = hslToRgb(hue, sat, target);
    if (ratio(colour, bg) >= minimum) return { colour, steps, target };
  }
  return null;
}

/** Unrounded RGB on a 0..255 scale, from the CSS Color 4 HSL formula, used for the 8-bit check. */
function unroundedRgb(hue: number, sat: number, light: number): number[] {
  const s = sat / 100;
  const l = light / 100;
  const a = s * Math.min(l, 1 - l);
  const channel = (n: number): number => {
    const k = (n + hue / 30) % 12;
    return 255 * (l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1)));
  };
  return [channel(0), channel(8), channel(4)];
}

/** A foreground, a background and a minimum that the foreground already reaches. */
const passingCaseArb = fc
  .tuple(hexArb, hexArb)
  .chain(([fg, bg]) =>
    fc.double({ min: 1, max: ratio(fg, bg), noNaN: true }).map((minimum) => ({ fg, bg, minimum })),
  );

describe('Property 12: lightness adjustment', () => {
  it('returns the foreground unchanged when it already passes', () => {
    fc.assert(
      fc.property(passingCaseArb, ({ fg, bg, minimum }) => {
        expect(ratio(fg, bg)).toBeGreaterThanOrEqual(minimum);
        expect(adjustToPass(fg, bg, minimum)).toBe(normalise(fg));
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('returns the smallest passing lightness step in the contrast-raising direction, or null', () => {
    fc.assert(
      fc.property(hexArb, hexArb, minimumArb, (fg, bg, minimum) => {
        const result = adjustToPass(fg, bg, minimum);
        const expected = firstPassingStep(fg, bg, minimum);
        if (ratio(fg, bg) >= minimum) {
          expect(result).toBe(normalise(fg));
          return;
        }
        if (expected === null) {
          expect(result).toBeNull();
          return;
        }
        expect(result).toBe(expected.colour);
        expect(ratio(expected.colour, bg)).toBeGreaterThanOrEqual(minimum);
        // Every smaller step in the same direction fails.
        const [hue, sat, light] = rgbToHsl(fg);
        const step = luminance(fg) >= luminance(bg) ? 1 : -1;
        for (let k = 1; k < expected.steps; k += 1) {
          const lower = hslToRgb(hue, sat, Math.min(100, Math.max(0, light + step * k)));
          expect(ratio(lower, bg)).toBeLessThan(minimum);
        }
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('keeps hue and saturation within 8-bit rounding, and moves lightness by the chosen whole points', () => {
    fc.assert(
      fc.property(hexArb, hexArb, minimumArb, (fg, bg, minimum) => {
        fc.pre(ratio(fg, bg) < minimum);
        const result = adjustToPass(fg, bg, minimum);
        const expected = firstPassingStep(fg, bg, minimum);
        fc.pre(result !== null && expected !== null);
        const [hue, sat, light] = rgbToHsl(fg);
        const [, , resultLight] = rgbToHsl(result as string);
        // Each channel is within half an 8-bit step of the unrounded colour that has the input's hue
        // and saturation at the target lightness.
        const unrounded = unroundedRgb(hue, sat, (expected as { target: number }).target);
        asRgb(result as string).forEach((value, i) => {
          expect(Math.abs(value - unrounded[i])).toBeLessThanOrEqual(0.5 + 1e-9);
        });
        // The lightness moved by the chosen number of points, within 8-bit rounding, in the
        // contrast-raising direction.
        const step = luminance(fg) >= luminance(bg) ? 1 : -1;
        expect(Math.abs(resultLight - (expected as { target: number }).target)).toBeLessThanOrEqual(0.5);
        expect(Math.sign(resultLight - light)).toBe(step);
      }),
      { numRuns: NUM_RUNS },
    );
  });
});
