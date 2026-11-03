/**
 * Menu_Icon contrast (Req 14.4, 14.7).
 *
 * Sidebar surfaces mirror the CSS in Layout.tsx / index.css:
 *  - `colors.primary`: design reference background for the Sidebar;
 *  - `subject_themes.technology.background_dark` (`bg-brand-night`): the <aside> fill;
 *  - `subject_themes.business.background_dark` (`brand-deep`): darkest stop of the app-shell gradient;
 *  - blue glow: desktop <aside> is brand-night at 70 % over the shell, whose top-right radial is
 *    `logo_colors.blue` at 45 % (the lightest surface a tile can sit on).
 * States: `.nav-link` adds a 10 % `colors.text_on_dark` wash on hover and on the active item; focus
 * is checked with the same wash. Collapsing the Sidebar does not change any of these colours.
 * Tile and glyph colours are explicit SVG attributes, so item state never recolours them
 * (asserted in MenuIcon.test.tsx).
 */
import { describe, expect, it } from 'vitest';
import { ACTIVE_INDICATOR_KEY, brandColor, PLACEHOLDER_FILL_KEY, SIDEBAR_BACKGROUND_KEY } from './brandTokens';
import {
  contrastRatio,
  GRADIENT_SAMPLE_POINTS,
  hexToRgb,
  MIN_NON_TEXT_CONTRAST,
  over,
  sampleGradient,
  type Rgb,
} from './contrast';
import { glyphColorKeyFor } from './MenuIcon';
import { MENU_ICONS, NAV_ITEM_IDS } from './registry';

const rgb = (key: string) => hexToRgb(brandColor(key));

const night = rgb('subject_themes.technology.background_dark');
const SURFACES: Record<string, Rgb> = {
  primary: rgb(SIDEBAR_BACKGROUND_KEY),
  night,
  deep: rgb('subject_themes.business.background_dark'),
  'blue glow': over(night, 0.7, over(rgb('logo_colors.blue'), 0.45, night)),
};

const WASH = rgb('colors.text_on_dark');
const STATES: Record<string, (surface: Rgb) => Rgb> = {
  default: (s) => s,
  hover: (s) => over(WASH, 0.1, s),
  'keyboard-focus': (s) => over(WASH, 0.1, s),
  active: (s) => over(WASH, 0.1, s),
};

const backgrounds = Object.entries(SURFACES).flatMap(([surface, base]) =>
  Object.entries(STATES).map(([state, apply]) => ({ name: `${surface}/${state}`, color: apply(base) })),
);

const tileSamples = (id: (typeof NAV_ITEM_IDS)[number]) => sampleGradient(MENU_ICONS[id].fill.map(rgb));

describe('contrast helpers', () => {
  it('match WCAG reference values', () => {
    expect(contrastRatio([255, 255, 255], [0, 0, 0])).toBeCloseTo(21, 5);
    expect(contrastRatio([0x77, 0x77, 0x77], [255, 255, 255])).toBeCloseTo(4.48, 2);
    expect(contrastRatio([10, 20, 30], [10, 20, 30])).toBe(1);
  });

  it('samples a gradient at 11 points including both ends', () => {
    const samples = sampleGradient([
      [0, 0, 0],
      [200, 100, 50],
    ]);
    expect(GRADIENT_SAMPLE_POINTS).toBe(11);
    expect(samples).toHaveLength(11);
    expect(samples[0]).toEqual([0, 0, 0]);
    expect(samples[5]).toEqual([100, 50, 25]);
    expect(samples[10]).toEqual([200, 100, 50]);
  });
});

describe.each(NAV_ITEM_IDS)('Menu_Icon %s', (id) => {
  it.each(backgrounds)('tile has >= 3:1 against the Sidebar ($name) at every gradient point', ({ color }) => {
    for (const point of tileSamples(id)) {
      expect(contrastRatio(point, color)).toBeGreaterThanOrEqual(MIN_NON_TEXT_CONTRAST);
    }
  });

  it('glyph has >= 3:1 against every gradient point of its tile', () => {
    const glyph = rgb(glyphColorKeyFor(MENU_ICONS[id].fill));
    const samples = tileSamples(id);
    expect(samples).toHaveLength(GRADIENT_SAMPLE_POINTS);
    for (const point of samples) {
      expect(contrastRatio(glyph, point)).toBeGreaterThanOrEqual(MIN_NON_TEXT_CONTRAST);
    }
  });
});

describe('Sidebar cues', () => {
  it.each(backgrounds)('placeholder tile has >= 3:1 against the Sidebar ($name)', ({ color }) => {
    expect(contrastRatio(rgb(PLACEHOLDER_FILL_KEY), color)).toBeGreaterThanOrEqual(MIN_NON_TEXT_CONTRAST);
  });

  it.each(backgrounds)('active indicator bar has >= 3:1 against the Sidebar ($name)', ({ color }) => {
    expect(contrastRatio(rgb(ACTIVE_INDICATOR_KEY), color)).toBeGreaterThanOrEqual(MIN_NON_TEXT_CONTRAST);
  });
});
