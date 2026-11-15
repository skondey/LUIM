/// <reference types="node" />
/**
 * Shared contrast vectors: the TypeScript side of Property 11 and Property 56.
 *
 * `tests/fixtures/branding/contrast_vectors.json` is written by `scripts/gen_contrast_vectors.py`
 * and read by the Python suite too. Each section asserts every case in one expectation, so a
 * failure lists every differing case.
 *
 * The fixture is read at run time, not imported, because the Docker build copies no `tests/`
 * folder and runs `tsc` over `src/`.
 */
import { describe, expect, it } from 'vitest';
import { adjustToPass, dim, hslToRgb, luminance, mix, over, ratio, ratio2dp, rgbToHsl } from './contrast';
import { cssVariables, derivePalette, topicCssVariables, type DerivedPalette, type TopicInput } from './derive';
import { evaluatePairs } from './pairs';
import { logoPlate } from './plate';

interface PairVector {
  a: string;
  b: string;
  luminance_a: number;
  luminance_b: number;
  ratio: number;
  ratio_2dp: number;
}

interface AdjustVector {
  fg: string;
  bg: string;
  minimum: number;
  result: string | null;
}

interface DimVector {
  colour: string;
  points: number;
  surface: string;
  result: string;
}

interface MixVector {
  a: string;
  b: string;
  t: number;
  mix: string;
  over: string;
}

interface HslVector {
  colour: string;
  hsl: [number, number, number];
  round_trip: string;
}

interface TableBVector {
  reference: string;
  surface: string;
  required: number;
  ratio_before: number;
  adjusted: string;
  ratio_after: number;
}

interface PlateVector {
  rep: string;
  surface: string;
  candidates: string[];
  result: string | null;
}

interface PaletteVector {
  tokens: Record<string, string>;
  topics: string[];
  palette: DerivedPalette;
  css_variables: Record<string, string>;
  topic_css_variables: Record<string, string>[];
  pairs: ReturnType<typeof evaluatePairs>;
}

interface Vectors {
  schema_version: number;
  pairs: PairVector[];
  adjust_to_pass: AdjustVector[];
  dim: DimVector[];
  mix: MixVector[];
  hsl: HslVector[];
  table_b: TableBVector[];
  logo_plate: PlateVector[];
  palettes: { default: PaletteVector; test_org: PaletteVector };
}

const vectorFiles = import.meta.glob('../../../tests/fixtures/branding/contrast_vectors.json', {
  eager: true,
  import: 'default',
}) as Record<string, Vectors>;
const vectors = Object.values(vectorFiles)[0];
if (!vectors) throw new Error('tests/fixtures/branding/contrast_vectors.json was not found');

describe('shared contrast vectors (contrast_vectors.json)', () => {
  it('has every section populated', () => {
    expect(vectors.schema_version).toBe(1);
    for (const section of [
      vectors.pairs,
      vectors.adjust_to_pass,
      vectors.dim,
      vectors.mix,
      vectors.hsl,
      vectors.table_b,
      vectors.logo_plate,
    ]) {
      expect(section.length).toBeGreaterThan(0);
    }
  });

  it('pairs: luminance, unrounded ratio and rounded ratio match every case', () => {
    const bad = vectors.pairs.flatMap((v) => {
      const out: string[] = [];
      if (luminance(v.a) !== v.luminance_a) out.push(`luminance(${v.a})`);
      if (luminance(v.b) !== v.luminance_b) out.push(`luminance(${v.b})`);
      if (ratio(v.a, v.b) !== v.ratio) out.push(`ratio(${v.a}, ${v.b})`);
      if (ratio2dp(ratio(v.a, v.b)) !== v.ratio_2dp) out.push(`ratio_2dp(${v.a}, ${v.b})`);
      if (ratio(v.b, v.a) !== v.ratio) out.push(`symmetry(${v.a}, ${v.b})`);
      return out;
    });
    expect(bad).toEqual([]);
  });

  it('adjust_to_pass: every case returns the vector result (null when no lightness passes)', () => {
    const bad = vectors.adjust_to_pass
      .filter((v) => adjustToPass(v.fg, v.bg, v.minimum) !== v.result)
      .map((v) => `${v.fg} on ${v.bg} at ${v.minimum}`);
    expect(bad).toEqual([]);
  });

  it('dim: every case returns the vector result', () => {
    const bad = vectors.dim
      .filter((v) => dim(v.colour, v.points, v.surface) !== v.result)
      .map((v) => `${v.colour} by ${v.points} toward ${v.surface}`);
    expect(bad).toEqual([]);
  });

  it('mix and over: every case returns the vector results', () => {
    const bad = vectors.mix.flatMap((v) => {
      const out: string[] = [];
      if (mix(v.a, v.b, v.t) !== v.mix) out.push(`mix(${v.a}, ${v.b}, ${v.t})`);
      if (over(v.a, v.t, v.b) !== v.over) out.push(`over(${v.a}, ${v.t}, ${v.b})`);
      return out;
    });
    expect(bad).toEqual([]);
  });

  it('hsl: conversion and round trip match every case', () => {
    const bad = vectors.hsl.flatMap((v) => {
      const out: string[] = [];
      if (JSON.stringify(rgbToHsl(v.colour)) !== JSON.stringify(v.hsl)) out.push(`rgbToHsl(${v.colour})`);
      const [h, s, l] = v.hsl;
      if (hslToRgb(h, s, l) !== v.round_trip) out.push(`hslToRgb(${v.colour})`);
      return out;
    });
    expect(bad).toEqual([]);
  });

  it('Table B: the reference colours adjust to the rendered values in the design', () => {
    const bad = vectors.table_b.flatMap((v) => {
      const out: string[] = [];
      if (ratio2dp(ratio(v.reference, v.surface)) !== v.ratio_before) out.push(`ratio_before ${v.reference}`);
      if (adjustToPass(v.reference, v.surface, v.required) !== v.adjusted) out.push(`adjusted ${v.reference}`);
      if (ratio2dp(ratio(v.adjusted, v.surface)) !== v.ratio_after) out.push(`ratio_after ${v.reference}`);
      return out;
    });
    expect(bad).toEqual([]);
  });

  it('logo plate: every case returns the vector result', () => {
    const bad = vectors.logo_plate
      .filter((v) => logoPlate(v.rep, v.surface, v.candidates) !== v.result)
      .map((v) => `${v.rep} on ${v.surface}`);
    expect(bad).toEqual([]);
  });

  for (const name of ['default', 'test_org'] as const) {
    describe(`derived palette: ${name}`, () => {
      const vector = vectors.palettes[name];

      it('matches the palette, topic tints and Contrast_Pair results', () => {
        const palette = derivePalette(vector.tokens, vector.topics as TopicInput[]);
        expect(palette).toEqual(vector.palette);
        expect(evaluatePairs(palette)).toEqual(vector.pairs);
      });

      it('matches the css_variables and topic_css_variables the shell sets', () => {
        const palette = derivePalette(vector.tokens, vector.topics as TopicInput[]);
        expect(cssVariables(palette)).toEqual(vector.css_variables);
        expect(topicCssVariables(palette)).toEqual(vector.topic_css_variables);
      });
    });
  }

  it('mix weights outside [0, 1] are refused, as in the Python module', () => {
    expect(() => mix('#000000', '#ffffff', 1.5)).toThrow();
  });
});
