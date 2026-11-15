/**
 * Shared contrast algorithm (design Part B; Req 22.4, 22.8, 22.9, 29.2).
 *
 * Port of `ddi_ai/branding/contrast.py` with the same order of operations, so both produce the
 * same IEEE-754 doubles. The sRGB-to-linear table is read from `config/branding/srgb_linear.json`
 * because `Math.pow` is not guaranteed to round like the Python `**` operator.
 *
 * Colours are `#rrggbb` strings (either letter case) or `[r, g, b]` tuples of 0..255 integers.
 * Functions that return a colour return a lower-case `#rrggbb` string.
 */
import srgbLinearTable from '@branding/srgb_linear.json';

export type Rgb = readonly [number, number, number];
export type ColourLike = string | Rgb;
/** Hue in degrees [0, 360); saturation and lightness in percent. */
export type Hsl = readonly [number, number, number];

export const COEFF_R = 0.2126;
export const COEFF_G = 0.7152;
export const COEFF_B = 0.0722;
export const FLARE = 0.05;

/** Required ratios (Req 22.4, 22.5). */
export const TEXT_MIN = 4.5;
export const NON_TEXT_MIN = 3.0;

export const TABLE_SIZE = 256;

const HEX = /^#[0-9a-fA-F]{6}$/;

export function parseHex(colour: string): Rgb {
  if (typeof colour !== 'string' || !HEX.test(colour)) {
    throw new Error(`not a #rrggbb colour: ${String(colour)}`);
  }
  return [parseInt(colour.slice(1, 3), 16), parseInt(colour.slice(3, 5), 16), parseInt(colour.slice(5, 7), 16)];
}

function checkChannels(rgb: unknown): Rgb {
  if (!Array.isArray(rgb) || rgb.length !== 3) {
    throw new Error(`not an (r, g, b) colour: ${JSON.stringify(rgb)}`);
  }
  for (const c of rgb) {
    if (typeof c !== 'number' || !Number.isInteger(c) || c < 0 || c > 255) {
      throw new Error(`channel out of range 0..255: ${JSON.stringify(rgb)}`);
    }
  }
  return [rgb[0], rgb[1], rgb[2]];
}

export function asRgb(colour: ColourLike): Rgb {
  return typeof colour === 'string' ? parseHex(colour) : checkChannels(colour);
}

function hex2(n: number): string {
  return n.toString(16).padStart(2, '0');
}

export function toHex(rgb: Rgb): string {
  const [r, g, b] = checkChannels(rgb);
  return `#${hex2(r)}${hex2(g)}${hex2(b)}`;
}

/** Lower-case `#rrggbb` form of a colour. */
export function normalise(colour: ColourLike): string {
  return toHex(asRgb(colour));
}

/** The CSS `-rgb` triplet: `#edcf8b` becomes `"237 207 139"`. */
export function rgbTriplet(colour: ColourLike): string {
  const [r, g, b] = asRgb(colour);
  return `${r} ${g} ${b}`;
}

function clampChannel(v: number): number {
  return v < 0 ? 0 : v > 255 ? 255 : v;
}

function clampPercent(v: number): number {
  return v < 0 ? 0 : v > 100 ? 100 : v;
}

// ------------------------------------------------------------- linearisation

/** Check a table: 256 finite numbers in [0, 1], non-decreasing, 0 first and 1 last. */
export function validateLinearTable(data: unknown): readonly number[] {
  if (!Array.isArray(data) || data.length !== TABLE_SIZE) {
    throw new Error(`expected a list of ${TABLE_SIZE} numbers`);
  }
  const table: number[] = [];
  data.forEach((value: unknown, i: number) => {
    if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 1) {
      throw new Error(`entry ${i} is outside [0, 1]`);
    }
    if (table.length > 0 && value < table[table.length - 1]) {
      throw new Error(`entry ${i} is smaller than entry ${i - 1}`);
    }
    table.push(value);
  });
  if (table[0] !== 0 || table[TABLE_SIZE - 1] !== 1) {
    throw new Error('entry 0 must be 0 and entry 255 must be 1');
  }
  return table;
}

let cachedTable: readonly number[] | undefined;

/** The table in use, read from `config/branding/srgb_linear.json` and checked once. */
export function linearTable(): readonly number[] {
  cachedTable ??= validateLinearTable(srgbLinearTable);
  return cachedTable;
}

// ----------------------------------------------------------- luminance, ratio

/** WCAG 2.1 relative luminance, by table lookup. */
export function luminance(colour: ColourLike): number {
  const [r, g, b] = asRgb(colour);
  const lin = linearTable();
  return COEFF_R * lin[r] + COEFF_G * lin[g] + COEFF_B * lin[b];
}

/** Unrounded contrast ratio in [1, 21]. Pass or fail always uses this value (Req 22.4). */
export function ratio(a: ColourLike, b: ColourLike): number {
  const la = luminance(a);
  const lb = luminance(b);
  return (Math.max(la, lb) + FLARE) / (Math.min(la, lb) + FLARE);
}

/** A ratio rounded down to 2 decimal places, as reported (decision k). */
export function ratio2dp(x: number): number {
  return Math.floor(x * 100) / 100;
}

export function passes(a: ColourLike, b: ColourLike, minimum: number): boolean {
  return ratio(a, b) >= minimum;
}

export function minRatio(colour: ColourLike, surfaces: readonly ColourLike[]): number {
  return Math.min(...surfaces.map((surface) => ratio(colour, surface)));
}

// ------------------------------------------------------------ mixing

/** Per channel `floor(a + (b - a) * t + 0.5)`: `t = 0` gives `a`, `t = 1` gives `b`. */
export function mix(a: ColourLike, b: ColourLike, t: number): string {
  if (!(t >= 0 && t <= 1)) {
    throw new Error(`mix weight must be in [0, 1], got ${String(t)}`);
  }
  const ca = asRgb(a);
  const cb = asRgb(b);
  const channel = (i: 0 | 1 | 2): number => clampChannel(Math.floor(ca[i] + (cb[i] - ca[i]) * t + 0.5));
  return toHex([channel(0), channel(1), channel(2)]);
}

/** `top` drawn at opacity `alpha` over an opaque `bottom`. */
export function over(top: ColourLike, alpha: number, bottom: ColourLike): string {
  return mix(bottom, top, alpha);
}

// ------------------------------------------------------------------- HSL

/** CSS Color 4 conversion on unrounded floats. Achromatic colours get hue 0. */
export function rgbToHsl(colour: ColourLike): Hsl {
  const [r8, g8, b8] = asRgb(colour);
  const red = r8 / 255;
  const green = g8 / 255;
  const blue = b8 / 255;
  const mx = Math.max(red, green, blue);
  const mn = Math.min(red, green, blue);
  let hue = 0;
  let sat = 0;
  const light = (mn + mx) / 2;
  const d = mx - mn;
  if (d !== 0) {
    sat = light === 0 || light === 1 ? 0 : (mx - light) / Math.min(light, 1 - light);
    if (mx === red) {
      hue = (green - blue) / d + (green < blue ? 6 : 0);
    } else if (mx === green) {
      hue = (blue - red) / d + 2;
    } else {
      hue = (red - green) / d + 4;
    }
    hue = hue * 60;
  }
  if (sat < 0) {
    hue += 180;
    sat = Math.abs(sat);
  }
  if (hue >= 360) {
    hue -= 360;
  }
  return [hue, sat * 100, light * 100];
}

/** CSS Color 4 `hslToRgb`; each channel is rounded with `floor(x * 255 + 0.5)`. */
export function hslToRgb(hue: number, sat: number, light: number): string {
  const s = sat / 100;
  const lt = light / 100;
  const channel = (n: number): number => {
    const k = (n + hue / 30) % 12;
    const a = s * Math.min(lt, 1 - lt);
    const x = lt - a * Math.max(-1, Math.min(k - 3, 9 - k, 1));
    return clampChannel(Math.floor(x * 255 + 0.5));
  };
  return toHex([channel(0), channel(8), channel(4)]);
}

// ------------------------------------------------------ lightness (Req 29.2)

/** Move the HSL lightness of `colour` by `points` toward `surface` (darker on dark themes). */
export function dim(colour: ColourLike, points: number, surface: ColourLike): string {
  const [h, s, lt] = rgbToHsl(colour);
  const toward = luminance(colour) >= luminance(surface) ? -1 : 1;
  return hslToRgb(h, s, clampPercent(lt + toward * points));
}

/**
 * The nearest colour of `fg`'s hue and saturation that reaches `minimum` on `bg` (Req 29.2).
 *
 * 1. `fg` itself when it already passes.
 * 2. Otherwise lightness moves in 1-point steps: up when `fg` is at least as luminous as `bg`,
 *    down otherwise.
 * 3. The first candidate whose unrounded ratio passes is returned.
 * 4. `null` when the clamp (0 or 100) is reached without a pass.
 */
export function adjustToPass(fg: ColourLike, bg: ColourLike, minimum: number): string | null {
  const fgRgb = asRgb(fg);
  const bgRgb = asRgb(bg);
  if (passes(fgRgb, bgRgb, minimum)) return toHex(fgRgb);
  const [h, s, lt] = rgbToHsl(fgRgb);
  const step = luminance(fgRgb) >= luminance(bgRgb) ? 1 : -1;
  for (let k = 1; ; k++) {
    const lk = clampPercent(lt + step * k);
    const candidate = hslToRgb(h, s, lk);
    if (passes(candidate, bgRgb, minimum)) return candidate;
    if (lk === 0 || lk === 100) return null;
  }
}
