// Feature: luim-advisor-and-course-creation, Property 8: Prefill round trip and stated options only
// **Validates: Requirements 3.1, 3.4**
import fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { PROGRAM_LIMITS, type CertificationOptions, type VoiceChoice } from '../api/courses';
import { prefillFromState } from '../views/create/options';
import {
  buildAdvisorPrefill,
  type AdvisorBrief,
  type AdvisorPrefill,
  type AdvisorRecommendation,
  type AdvisorStatedOptions,
} from './prefill';

const RUNS = { numRuns: 100 };
const TEXT_PIECES = ['a', 'B', 'é', '😀', '1', '-', ' ', '.', '_'];

/** Non-blank, line-free text within the limit used by the advisor prefill fields. */
const textArb = (maxCodePoints: number): fc.Arbitrary<string> =>
  fc
    .array(fc.constantFrom(...TEXT_PIECES), { minLength: 1, maxLength: Math.min(maxCodePoints, 32) })
    .map((pieces) => pieces.join(''))
    .filter((value) => value.trim().length > 0);

const voiceArb: fc.Arbitrary<VoiceChoice> = fc.constantFrom<VoiceChoice>(
  { mode: 'luim' },
  { mode: 'profile', profile_id: 'profile-1' },
  { mode: 'provider', provider: 'elevenlabs', provider_voice_id: 'voice-1' },
);

const certificationArb: fc.Arbitrary<CertificationOptions> = fc.record({
  enabled: fc.boolean(),
  exam_name: fc.option(textArb(40), { nil: null }),
});

type OptionalValue<T> = readonly [present: boolean, value: T];

/** Generates stated options with both absent options and explicitly stated false values. */
const statedOptionsArb: fc.Arbitrary<AdvisorStatedOptions> = fc
  .record({
    childrenAnimation: fc.tuple(fc.boolean(), fc.boolean()) as fc.Arbitrary<OptionalValue<boolean>>,
    labs: fc.tuple(fc.boolean(), fc.boolean()) as fc.Arbitrary<OptionalValue<boolean>>,
    voice: fc.tuple(fc.boolean(), voiceArb) as fc.Arbitrary<OptionalValue<VoiceChoice>>,
    certification: fc.tuple(fc.boolean(), certificationArb) as fc.Arbitrary<OptionalValue<CertificationOptions>>,
  })
  .map(({ childrenAnimation, labs, voice, certification }) => {
    const options: AdvisorStatedOptions = {};
    if (childrenAnimation[0]) options.children_animation = childrenAnimation[1];
    if (labs[0]) options.labs = labs[1];
    if (voice[0]) options.voice = voice[1];
    if (certification[0]) options.certification = certification[1];
    return options;
  });

const briefArb: fc.Arbitrary<AdvisorBrief> = fc.record({
  learning_topic: textArb(120),
  learning_reason: fc.option(textArb(50), { nil: null }),
  professional_goal: fc.option(textArb(50), { nil: null }),
  audience: fc.option(textArb(200), { nil: null }),
  goals: fc.array(textArb(200), { maxLength: 10 }),
  stated_options: statedOptionsArb,
  offered_slugs: fc.array(textArb(30), { maxLength: 5 }),
});

const recommendationArb: fc.Arbitrary<AdvisorRecommendation> = fc.record({
  slug: textArb(40),
  title: textArb(200),
  reason: textArb(80),
});

const optionKeys = ['children_animation', 'voice', 'certification', 'labs'] as const;
type OptionKey = (typeof optionKeys)[number];

function expectedTextFields(prefill: AdvisorPrefill): Record<string, string> {
  const expected: Record<string, string> = { program: prefill.program };
  if (prefill.audience !== undefined) expected.audience = prefill.audience;
  if (prefill.goals !== undefined) expected.goals = prefill.goals.join('\n');
  return expected;
}

/**
 * The narrator fields for a stated voice. A `luim` voice gives only its mode. A `profile` voice
 * needs a `profile_id` that is non-blank text, and a library voice needs `provider` `elevenlabs`
 * and a non-blank `provider_voice_id`. The id is trimmed. A voice that fails these rules gives no
 * fields, and its mode is dropped with it. Ids that belong to another mode are never copied.
 */
function expectedVoiceFields(voice: VoiceChoice | undefined): Record<string, unknown> {
  if (voice === undefined) return {};
  const trimmedId = (value: unknown): string | null => {
    if (typeof value !== 'string') return null;
    const trimmed = value.trim();
    return trimmed === '' ? null : trimmed;
  };
  if (voice.mode === 'luim') return { voiceMode: 'luim' };
  if (voice.mode === 'profile') {
    const profileId = trimmedId(voice.profile_id);
    return profileId === null ? {} : { voiceMode: 'profile', voiceProfileId: profileId };
  }
  if (voice.mode === 'provider' && voice.provider === 'elevenlabs') {
    const providerVoiceId = trimmedId(voice.provider_voice_id);
    return providerVoiceId === null ? {} : { voiceMode: 'provider', providerVoiceId };
  }
  return {};
}

/**
 * The certification fields for a stated certification. `certification` is the `enabled` flag and
 * needs a boolean, so `false` is kept. `examName` is the trimmed `exam_name` when it is non-blank
 * text within the exam name limit. It is read whether or not certification is enabled, and is
 * left out when `exam_name` is `null`.
 */
function expectedCertificationFields(certification: CertificationOptions | undefined): Record<string, unknown> {
  if (certification === undefined || typeof certification.enabled !== 'boolean') return {};
  const expected: Record<string, unknown> = { certification: certification.enabled };
  const examName = certification.exam_name;
  if (typeof examName === 'string') {
    const trimmed = examName.trim();
    if (trimmed !== '' && [...trimmed].length <= PROGRAM_LIMITS.examName) expected.examName = trimmed;
  }
  return expected;
}

/**
 * The stated option fields `prefillFromState` reads back. A stated boolean is kept even when it is
 * `false`. `children_animation` maps to `childrenAnimation` and `labs` maps to `sandboxLabs`.
 */
function expectedOptionFields(options: AdvisorStatedOptions): Record<string, unknown> {
  const expected: Record<string, unknown> = {};
  if (typeof options.children_animation === 'boolean') expected.childrenAnimation = options.children_animation;
  if (typeof options.labs === 'boolean') expected.sandboxLabs = options.labs;
  Object.assign(expected, expectedVoiceFields(options.voice));
  Object.assign(expected, expectedCertificationFields(options.certification));
  return expected;
}

function statedOptionKeySet(options: AdvisorStatedOptions): OptionKey[] {
  return optionKeys.filter((key) => Object.prototype.hasOwnProperty.call(options, key));
}

type InvalidMutation =
  | { field: 'audience'; value: unknown }
  | { field: 'goals'; value: unknown };

const invalidMutationArb: fc.Arbitrary<InvalidMutation> = fc.oneof(
  fc.constantFrom<InvalidMutation>(
    { field: 'audience', value: '' },
    { field: 'audience', value: ' '.repeat(3) },
    { field: 'audience', value: 42 },
    { field: 'audience', value: 'x'.repeat(201) },
  ),
  fc.constantFrom<InvalidMutation>(
    { field: 'goals', value: null },
    { field: 'goals', value: 'one goal' },
    { field: 'goals', value: ['valid goal', 42] },
    { field: 'goals', value: ['line\nbreak'] },
    { field: 'goals', value: ['x'.repeat(201)] },
    { field: 'goals', value: Array.from({ length: 11 }, () => 'goal') },
    { field: 'goals', value: ['  ', ''] },
  ),
);

describe('advisor prefill round trip (Property 8)', () => {
  it('round-trips supported text and preserves only options the learner stated', () => {
    fc.assert(
      fc.property(briefArb, recommendationArb, (brief, recommendation) => {
        const prefill = buildAdvisorPrefill(brief, recommendation);
        const parsed = prefillFromState({ prefill });

        expect(parsed).toEqual({ ...expectedTextFields(prefill), ...expectedOptionFields(prefill) });
        expect(statedOptionKeySet(prefill)).toEqual(statedOptionKeySet(brief.stated_options));
        for (const key of optionKeys) {
          if (Object.prototype.hasOwnProperty.call(brief.stated_options, key)) {
            expect(prefill[key]).toEqual(brief.stated_options[key]);
          } else {
            expect(prefill).not.toHaveProperty(key);
          }
        }

        const navigationUrl = new URL('/courses/new?builder=1', 'https://luim.example');
        expect([...navigationUrl.searchParams.keys()]).toEqual(['builder']);
        expect(navigationUrl.searchParams.get('builder')).toBe('1');
        expect(navigationUrl.searchParams.has('prefill')).toBe(false);
      }),
      RUNS,
    );
  });

  it('drops invalid supported values and ignores extra router-state values', () => {
    fc.assert(
      fc.property(briefArb, recommendationArb, invalidMutationArb, (brief, recommendation, mutation) => {
        const prefill = buildAdvisorPrefill(brief, recommendation);
        const invalidState = {
          prefill: {
            ...prefill,
            [mutation.field]: mutation.value,
            unexpected: 'ignored',
            children_animation: 'not-a-boolean',
            voice: null,
            certification: { unexpected: true },
          },
        };
        const parsed = prefillFromState(invalidState);
        const expected: Record<string, unknown> = { ...expectedTextFields(prefill) };
        delete expected[mutation.field];
        // The invalid state overrides children_animation, voice and certification, so prefillFromState
        // drops all three. The labs value is spread from the builder output and stays a valid boolean.
        if (typeof prefill.labs === 'boolean') expected.sandboxLabs = prefill.labs;

        expect(parsed).toEqual(expected);
      }),
      RUNS,
    );
  });
});
