// Feature: paid-access-security-and-assistant, Property 10: Playback speed fallback
// **Validates: Requirements 4.1, 4.5**
import fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { initialSpeed, SPEEDS } from './speed';

const allowed = SPEEDS as readonly number[];

// Values close to (or textual forms of) the offered speeds, plus arbitrary data.
const stored = fc.oneof(
  fc.anything(),
  fc.constantFrom<unknown>(...SPEEDS),
  fc.constantFrom<unknown>(
    1.0000001,
    0.9999999,
    0.7500001,
    1.2499999,
    0.5,
    1.5,
    2,
    0,
    -1,
    -0,
    NaN,
    Infinity,
    -Infinity,
    '1',
    '1.25',
    '0.75',
    '1.00',
    '',
    null,
    undefined,
    true,
    [1],
    { playback_speed: 1.25 },
  ),
  fc.double(),
  fc.integer(),
  fc.string(),
);

describe('initialSpeed', () => {
  it('returns the stored value iff it is an offered speed, otherwise 1', () => {
    fc.assert(
      fc.property(stored, (value) => {
        const result = initialSpeed(value);
        expect(allowed).toContain(result);
        if (typeof value === 'number' && allowed.includes(value)) {
          expect(result).toBe(value);
        } else {
          expect(result).toBe(1);
        }
      }),
      { numRuns: 100 },
    );
  });
});
