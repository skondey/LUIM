// Feature: luim-rebrand-and-custom-branding, Property 56: Logo plate decision
// **Validates: Requirements 26.8, 27.6**
import fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { normalise, ratio, toHex } from './contrast';
import { BLACK, PLATE_MIN, WHITE, logoPlate, logoPlateFor, plateCandidates } from './plate';

const NUM_RUNS = 100;

const byte = fc.integer({ min: 0, max: 255 });
const hexArb: fc.Arbitrary<string> = fc.tuple(byte, byte, byte).map((rgb) => toHex(rgb));

/** The same colour with its letters randomly upper- or lower-cased, as a user or a file might write it. */
const mixedCaseHexArb: fc.Arbitrary<string> = fc
  .tuple(hexArb, fc.array(fc.boolean(), { minLength: 6, maxLength: 6 }))
  .map(([hex, upper]) => {
    const digits = hex.slice(1).split('');
    return `#${digits.map((d, i) => (upper[i] ? d.toUpperCase() : d)).join('')}`;
  });

/** Theme_Tokens of a branding value set. Only `text` and `background` feed the plate candidates. */
const tokensArb: fc.Arbitrary<Record<string, string>> = fc
  .tuple(hexArb, hexArb, hexArb)
  .map(([text, background, accent]) => ({ text, background, accent }));

/**
 * Independent restatement of the plate rule (Req 26.8). The plate is absent when the representative
 * colour reaches 3:1 on the surface. Otherwise it is the first candidate reaching 3:1 against the
 * representative colour, in the order text, background, white, black. When none reaches 3:1, it is
 * the better of white and black, and white wins a tie.
 */
function oracle(rep: string, surface: string, tokens: Record<string, string>): string | null {
  if (ratio(rep, surface) >= 3) return null;
  const candidates = [tokens.text, tokens.background, WHITE, BLACK].map((c) => normalise(c));
  const first = candidates.find((c) => ratio(c, rep) >= 3);
  if (first !== undefined) return first;
  return ratio(WHITE, rep) >= ratio(BLACK, rep) ? WHITE : BLACK;
}

describe('Property 56: logo plate decision', () => {
  it('uses the 3:1 threshold of Req 26.8', () => {
    expect(PLATE_MIN).toBe(3);
  });

  it('returns no plate if and only if the representative colour reaches 3:1 on the surface', () => {
    fc.assert(
      fc.property(hexArb, hexArb, tokensArb, (rep, surface, tokens) => {
        const plate = logoPlateFor(rep, surface, tokens);
        expect(plate === null).toBe(ratio(rep, surface) >= 3);
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('returns the first passing candidate, or the better of white and black when no token passes', () => {
    fc.assert(
      fc.property(hexArb, hexArb, tokensArb, (rep, surface, tokens) => {
        expect(logoPlateFor(rep, surface, tokens)).toBe(oracle(rep, surface, tokens));
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('returns a candidate that reaches 3:1 whenever one of the candidates does', () => {
    fc.assert(
      fc.property(hexArb, hexArb, tokensArb, (rep, surface, tokens) => {
        fc.pre(ratio(rep, surface) < 3);
        const candidates = plateCandidates(tokens);
        const plate = logoPlate(rep, surface, candidates);
        if (candidates.some((c) => ratio(c, rep) >= 3)) {
          expect(ratio(plate as string, rep)).toBeGreaterThanOrEqual(3);
        } else {
          expect([WHITE, BLACK]).toContain(plate);
        }
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('does not depend on the letter case of the colours', () => {
    fc.assert(
      fc.property(mixedCaseHexArb, mixedCaseHexArb, tokensArb, (rep, surface, tokens) => {
        const upper = {
          text: tokens.text.toUpperCase(),
          background: tokens.background.toUpperCase(),
          accent: tokens.accent.toUpperCase(),
        };
        const lower = {
          text: tokens.text.toLowerCase(),
          background: tokens.background.toLowerCase(),
          accent: tokens.accent.toLowerCase(),
        };
        const fromMixed = logoPlateFor(rep, surface, tokens);
        expect(logoPlateFor(rep.toUpperCase(), surface.toUpperCase(), upper)).toBe(fromMixed);
        expect(logoPlateFor(rep.toLowerCase(), surface.toLowerCase(), lower)).toBe(fromMixed);
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('returns a lower-case #rrggbb colour, or null', () => {
    fc.assert(
      fc.property(mixedCaseHexArb, mixedCaseHexArb, tokensArb, (rep, surface, tokens) => {
        const plate = logoPlateFor(rep, surface, tokens);
        if (plate !== null) expect(plate).toMatch(/^#[0-9a-f]{6}$/);
      }),
      { numRuns: NUM_RUNS },
    );
  });
});
