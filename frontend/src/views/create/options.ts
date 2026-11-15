/**
 * The Create view options (Req 11.2 to 11.5, 11.8) and the values the Create view hands to the
 * Program_Builder. The level and learning style lists come from the Program_Builder, so both
 * views offer the same values (Req 9.3).
 */
import {
  COURSE_VOICE_MODES,
  DEFAULT_COURSE_FORM,
  DEMO_EMPHASIS,
  LEVELS,
  validateCourseForm,
  type CourseFormValues,
} from '../../pages/newCourseForm';
import { PROGRAM_LIMITS } from '../../api/courses';
import { isRecord } from '../../branding/util';

export interface Choice {
  value: string;
  label: string;
}

/** Beginner, Intermediate, Advanced (Req 11.2). */
export const LEVEL_OPTIONS: readonly Choice[] = LEVELS.map((level) => ({ value: level, label: level }));

/** Empty leaves the Program_Builder `hours` field empty; the rest are hours (Req 11.3). */
export const LENGTH_HOURS = ['2', '5', '10', '20'] as const;
export const LENGTH_OPTIONS: readonly Choice[] = [
  { value: '', label: 'Let the Program_Builder decide' },
  ...LENGTH_HOURS.map((hours) => ({ value: hours, label: `${hours} hours` })),
];

/** The Program_Builder demo emphasis values, labelled as there (Req 11.4). */
export const STYLE_OPTIONS: readonly Choice[] = DEMO_EMPHASIS.map((option) => ({
  value: option.value,
  label: option.title,
}));

export interface LearningChoices {
  level: string;
  length: string;
  style: string;
}

/** Beginner, the stock length and Demo heavy (Req 11.2, 11.3, 11.4). */
export const DEFAULT_CHOICES: LearningChoices = {
  level: DEFAULT_COURSE_FORM.level,
  length: DEFAULT_COURSE_FORM.hours,
  style: DEFAULT_COURSE_FORM.demoEmphasis,
};

/** The Program_Builder message for a learning goal, or `null` when the goal is valid (Req 11.8). */
export function goalProblem(goal: string): string | null {
  return validateCourseForm({ ...DEFAULT_COURSE_FORM, program: goal }).program ?? null;
}

/** The values that open the Program_Builder pre-filled from the Create view (Req 11.5). */
export function buildPrefill(goal: string, choices: LearningChoices): Partial<CourseFormValues> {
  return {
    program: goal.trim(),
    level: choices.level,
    hours: choices.length,
    demoEmphasis: choices.style as CourseFormValues['demoEmphasis'],
  };
}

/** Code points, as the backend counts them, so one emoji is one character. */
const codePointCount = (text: string) => [...text].length;

/** The audience from the router state, trimmed, or `null` when it is blank, not text or too long. */
function audienceFromState(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const audience = value.trim();
  if (!audience || codePointCount(audience) > PROGRAM_LIMITS.audience) return null;
  return audience;
}

/**
 * The goals from the router state, as the form stores them (one goal per line). Blank goals are
 * skipped. The whole list is dropped when it has more than the allowed count, a goal that is too
 * long, a goal with a line break (it would split when the form reads it back), or no goal.
 */
function goalsFromState(value: unknown): string | null {
  if (!Array.isArray(value)) return null;
  const goals: string[] = [];
  for (const item of value) {
    if (typeof item !== 'string') return null;
    const goal = item.trim();
    if (!goal) continue;
    if (/[\r\n]/.test(goal) || codePointCount(goal) > PROGRAM_LIMITS.goalLength) return null;
    goals.push(goal);
  }
  if (goals.length === 0 || goals.length > PROGRAM_LIMITS.goals) return null;
  return goals.join('\n');
}

/** A voice id from the router state, trimmed, or `null` when it is not text or is blank. */
function voiceIdFromState(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const id = value.trim();
  return id || null;
}

/**
 * The narrator from the router state (`voice`, the shape of `VoiceChoice`), as the form stores it.
 * The mode must be one of the narrator choices of the form. A profile needs a `profile_id`, and a
 * library voice needs `provider` `elevenlabs` and a `provider_voice_id`. Any other input gives `null`.
 * Ids that do not belong to the mode are not copied.
 */
function voiceFromState(
  value: unknown,
): Partial<Pick<CourseFormValues, 'voiceMode' | 'voiceProfileId' | 'providerVoiceId'>> | null {
  if (!isRecord(value)) return null;
  const mode = COURSE_VOICE_MODES.find((option) => option.value === value.mode)?.value;
  if (mode === 'luim') return { voiceMode: 'luim' };
  if (mode === 'profile') {
    const profileId = voiceIdFromState(value.profile_id);
    return profileId === null ? null : { voiceMode: 'profile', voiceProfileId: profileId };
  }
  if (mode === 'provider' && value.provider === 'elevenlabs') {
    const voiceId = voiceIdFromState(value.provider_voice_id);
    return voiceId === null ? null : { voiceMode: 'provider', providerVoiceId: voiceId };
  }
  return null;
}

/**
 * The exam name from the router state, trimmed, or `null` when it is not text, is blank or is
 * longer than the exam name limit (counted in code points, as `validateCourseForm` counts it).
 */
function examNameFromState(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const examName = value.trim();
  if (!examName || codePointCount(examName) > PROGRAM_LIMITS.examName) return null;
  return examName;
}

/**
 * The certification from the router state (`certification`, the shape of `CertificationOptions`).
 * `enabled` must be a boolean. An invalid `exam_name` is left out and `enabled` is still read.
 */
function certificationFromState(
  value: unknown,
): Partial<Pick<CourseFormValues, 'certification' | 'examName'>> | null {
  if (!isRecord(value) || typeof value.enabled !== 'boolean') return null;
  const certification: Partial<Pick<CourseFormValues, 'certification' | 'examName'>> = {
    certification: value.enabled,
  };
  const examName = examNameFromState(value.exam_name);
  if (examName !== null) certification.examName = examName;
  return certification;
}

/**
 * Reads the pre-fill from the router state. Anything that is not a valid pre-fill gives `null`.
 * An invalid `audience`, `goals` or course option is left out, as an invalid level or hours value
 * is, so the form keeps its default for that field.
 */
export function prefillFromState(state: unknown): Partial<CourseFormValues> | null {
  if (!isRecord(state) || !isRecord(state.prefill)) return null;
  const raw = state.prefill;
  if (typeof raw.program !== 'string') return null;
  const prefill: Partial<CourseFormValues> = { program: raw.program };
  if (typeof raw.level === 'string' && LEVELS.some((level) => level === raw.level)) prefill.level = raw.level;
  if (typeof raw.hours === 'string' && LENGTH_OPTIONS.some((option) => option.value === raw.hours)) {
    prefill.hours = raw.hours;
  }
  if (raw.demoEmphasis === 'demo_heavy' || raw.demoEmphasis === 'balanced') prefill.demoEmphasis = raw.demoEmphasis;
  const audience = audienceFromState(raw.audience);
  if (audience !== null) prefill.audience = audience;
  const goals = goalsFromState(raw.goals);
  if (goals !== null) prefill.goals = goals;
  if (typeof raw.children_animation === 'boolean') prefill.childrenAnimation = raw.children_animation;
  // `sandboxLabs` is the one lab state of the form. toRequest sends it as `include_labs` and
  // toCourseOptions sends it as `labs`, so both fields carry the same value.
  if (typeof raw.labs === 'boolean') prefill.sandboxLabs = raw.labs;
  const voice = voiceFromState(raw.voice);
  if (voice !== null) Object.assign(prefill, voice);
  const certification = certificationFromState(raw.certification);
  if (certification !== null) Object.assign(prefill, certification);
  return prefill;
}

/** A learning goal passed in the router state, for example by an Inspiration_Topic card. */
export function goalFromState(state: unknown): string | null {
  if (!isRecord(state) || typeof state.goal !== 'string') return null;
  return state.goal;
}
