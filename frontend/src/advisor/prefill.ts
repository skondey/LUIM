/**
 * Builds the router state `prefill` that opens the Create_Course_Form from a Course_Brief and one
 * Recommendation (Requirements 3.1 and 3.4). The reader is `prefillFromState` in
 * `frontend/src/views/create/options.ts`. Values the reader would drop are left out here, so the
 * form reads back what was built. Stated options are copied under their brief keys, and an
 * unstated option has no key. The function is pure.
 */
import { PROGRAM_LIMITS, type CertificationOptions, type VoiceChoice } from '../api/courses';

/** The options a Learner stated. An unstated option is absent, not null (Requirement 3.4). */
export interface AdvisorStatedOptions {
  children_animation?: boolean;
  voice?: VoiceChoice;
  certification?: CertificationOptions;
  labs?: boolean;
}

/** A Course_Brief as the browser holds it. Mirrors `CourseBrief` in `ddi_ai/advisor/brief.py`. */
export interface AdvisorBrief {
  learning_topic: string;
  learning_reason: string | null;
  professional_goal: string | null;
  audience: string | null;
  goals: string[];
  stated_options: AdvisorStatedOptions;
  offered_slugs: string[];
}

/** A listed course the Luim_Advisor offers, with the reason text it shows. */
export interface AdvisorRecommendation {
  slug: string;
  title: string;
  reason: string;
}

/** The router state `prefill`. Option keys appear only for the options the Learner stated. */
export interface AdvisorPrefill extends AdvisorStatedOptions {
  program: string;
  audience?: string;
  /** One item per goal. The reader joins them with a line break, as the form stores them. */
  goals?: string[];
}

/** Code points, as the server counts them, so one emoji is one character. */
const codePointCount = (text: string) => [...text].length;

/** The text trimmed, or `null` when it is blank or longer than `max` code points. */
function trimmedWithin(text: string, max: number): string | null {
  const trimmed = text.trim();
  return trimmed && codePointCount(trimmed) <= max ? trimmed : null;
}

/**
 * The brief goals trimmed, with blank goals skipped. `null` when the list is empty, has more
 * goals than the form allows, or holds a goal that is too long or has a line break. The reader
 * drops the whole list in those cases, so the builder does too.
 */
function goalsWithin(goals: string[]): string[] | null {
  const kept: string[] = [];
  for (const item of goals) {
    const goal = item.trim();
    if (!goal) continue;
    if (/[\r\n]/.test(goal) || codePointCount(goal) > PROGRAM_LIMITS.goalLength) return null;
    kept.push(goal);
  }
  return kept.length > 0 && kept.length <= PROGRAM_LIMITS.goals ? kept : null;
}

/**
 * The router state for the Create_Course_Form. `program` is the recommendation title, or the
 * Learning_Topic when the title is blank or too long for the form. `audience` and `goals` come
 * from the brief and are left out when the form would not accept them.
 */
export function buildAdvisorPrefill(brief: AdvisorBrief, recommendation: AdvisorRecommendation): AdvisorPrefill {
  const prefill: AdvisorPrefill = {
    program: trimmedWithin(recommendation.title, PROGRAM_LIMITS.program) ?? brief.learning_topic.trim(),
  };

  const audience = brief.audience ? trimmedWithin(brief.audience, PROGRAM_LIMITS.audience) : null;
  if (audience !== null) prefill.audience = audience;

  const goals = goalsWithin(brief.goals);
  if (goals !== null) prefill.goals = goals;

  const stated = brief.stated_options;
  if (typeof stated.children_animation === 'boolean') prefill.children_animation = stated.children_animation;
  if (typeof stated.labs === 'boolean') prefill.labs = stated.labs;
  if (stated.voice) prefill.voice = { ...stated.voice };
  if (stated.certification) prefill.certification = { ...stated.certification };

  return prefill;
}
