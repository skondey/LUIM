/**
 * Pure model of the "New program" form: values, validation and the mapping to
 * POST /api/courses/generate. Kept out of the component so it is easy to unit-test.
 */
import {
  PROGRAM_LIMITS,
  type CourseLevel,
  type DemoEmphasis,
  type GenerateCourseRequest,
  type RunMode,
  type VisualStyle,
} from '../api/courses';

export const LEVELS = ['Beginner', 'Intermediate', 'Advanced'] as const;

export const LANGUAGES = [
  { value: 'en', label: 'English' },
  { value: 'es', label: 'Spanish' },
  { value: 'fr', label: 'French' },
  { value: 'de', label: 'German' },
  { value: 'pt', label: 'Portuguese' },
] as const;

export const MODES: { value: RunMode; title: string; description: string }[] = [
  { value: 'plan', title: 'Plan only', description: 'Builds the outline and spec, then stops so you can review it.' },
  {
    value: 'review',
    title: 'Review checkpoints',
    description: 'Pauses after planning and waits for your approval before producing content.',
  },
  { value: 'auto', title: 'Fully automatic', description: 'Runs every phase end to end and delivers the finished course.' },
];

export const DEMO_EMPHASIS: { value: DemoEmphasis; title: string; description: string }[] = [
  { value: 'demo_heavy', title: 'Demo heavy', description: 'Most lessons are screen demos and walkthroughs.' },
  { value: 'balanced', title: 'Balanced', description: 'An even mix of explanation and demonstration.' },
];

export const VISUAL_STYLES: { value: VisualStyle; title: string; description: string }[] = [
  { value: 'brand_gradient', title: 'Brand gradient', description: 'Navy and gold Desert Diamond backgrounds.' },
  { value: 'photo', title: 'Photo', description: 'Licensed stock photography behind titles.' },
  { value: 'solid', title: 'Solid', description: 'Plain brand-colour slides, minimal decoration.' },
];

export interface CourseFormValues {
  program: string;
  level: string;
  language: string;
  hours: string;
  mode: RunMode;
  /** '' = stock voice. */
  voiceProfileId: string;
  costCap: string;
  audience: string;
  /** One goal per line. */
  goals: string;
  prerequisites: string;
  /** Comma or newline separated. */
  focusTopics: string;
  excludeTopics: string;
  includeQuizzes: boolean;
  includeLabs: boolean;
  demoEmphasis: DemoEmphasis;
  visualStyle: VisualStyle;
}

export type CourseFormErrors = Partial<Record<keyof CourseFormValues, string>>;

export const DEFAULT_COURSE_FORM: CourseFormValues = {
  program: '',
  level: 'Beginner',
  language: 'en',
  hours: '',
  mode: 'review',
  voiceProfileId: '',
  costCap: '',
  audience: '',
  goals: '',
  prerequisites: '',
  focusTopics: '',
  excludeTopics: '',
  includeQuizzes: true,
  includeLabs: true,
  demoEmphasis: 'demo_heavy',
  visualStyle: 'brand_gradient',
};

/**
 * Split free text into a clean list: trimmed, blanks dropped, case-insensitive duplicates
 * removed (first spelling wins). `commas` also splits on commas (topics, not goals).
 */
export function parseList(text: string, { commas = false }: { commas?: boolean } = {}): string[] {
  const parts = text.split(commas ? /[\n,;]/ : /\n/);
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of parts) {
    const item = raw.trim().replace(/\s+/g, ' ');
    if (!item) continue;
    const key = item.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(item);
  }
  return out;
}

function listError(items: string[], max: number, maxLength: number, noun: string): string | undefined {
  if (items.length > max) return `Add at most ${max} ${noun}.`;
  const tooLong = items.find((i) => i.length > maxLength);
  if (tooLong) return `Keep each ${noun.replace(/s$/, '')} under ${maxLength} characters.`;
  return undefined;
}

/** Pure validation so the rules are easy to reason about and reuse (mirrors the backend). */
export function validateCourseForm(v: CourseFormValues): CourseFormErrors {
  const errors: CourseFormErrors = {};
  const program = v.program.trim();
  if (!program) errors.program = 'Enter a program name.';
  else if (program.length > PROGRAM_LIMITS.program) errors.program = 'Keep the program name under 200 characters.';
  if (!v.level) errors.level = 'Choose a level.';
  if (!v.language) errors.language = 'Choose a language.';
  if (v.hours.trim()) {
    const h = Number(v.hours);
    if (!Number.isFinite(h) || h <= 0 || h > PROGRAM_LIMITS.hours) {
      errors.hours = 'Hours must be a number between 0 and 500.';
    }
  }
  if (v.costCap.trim()) {
    const c = Number(v.costCap);
    if (!Number.isFinite(c) || c <= 0) errors.costCap = 'Cost cap must be a positive amount in USD.';
  }
  if (v.audience.trim().length > PROGRAM_LIMITS.audience) {
    errors.audience = `Keep the audience under ${PROGRAM_LIMITS.audience} characters.`;
  }
  if (v.prerequisites.trim().length > PROGRAM_LIMITS.prerequisites) {
    errors.prerequisites = `Keep prerequisites under ${PROGRAM_LIMITS.prerequisites} characters.`;
  }
  const goals = listError(parseList(v.goals), PROGRAM_LIMITS.goals, PROGRAM_LIMITS.goalLength, 'goals');
  if (goals) errors.goals = goals;
  const focus = parseList(v.focusTopics, { commas: true });
  const exclude = parseList(v.excludeTopics, { commas: true });
  const focusErr = listError(focus, PROGRAM_LIMITS.topics, PROGRAM_LIMITS.topicLength, 'topics');
  if (focusErr) errors.focusTopics = focusErr;
  const excludeErr = listError(exclude, PROGRAM_LIMITS.topics, PROGRAM_LIMITS.topicLength, 'topics');
  if (excludeErr) errors.excludeTopics = excludeErr;
  else {
    const focused = new Set(focus.map((t) => t.toLowerCase()));
    const clash = exclude.filter((t) => focused.has(t.toLowerCase()));
    if (clash.length) errors.excludeTopics = `A topic cannot be both focused and excluded: ${clash.join(', ')}.`;
  }
  return errors;
}

/** Form values -> request body. Optional text/lists are omitted when empty. */
export function toRequest(v: CourseFormValues): GenerateCourseRequest {
  const body: GenerateCourseRequest = {
    program: v.program.trim(),
    // The API only accepts lower-case levels ("beginner" ...); the form shows capitalised labels.
    level: v.level.toLowerCase() as CourseLevel,
    language: v.language,
    mode: v.mode,
    include_quizzes: v.includeQuizzes,
    include_labs: v.includeLabs,
    demo_emphasis: v.demoEmphasis,
    visual_style: v.visualStyle,
  };
  if (v.hours.trim()) body.hours = Number(v.hours);
  if (v.voiceProfileId) body.voice_profile_id = v.voiceProfileId;
  if (v.costCap.trim()) body.cost_cap = Number(v.costCap);
  const audience = v.audience.trim();
  if (audience) body.audience = audience;
  const prerequisites = v.prerequisites.trim();
  if (prerequisites) body.prerequisites = prerequisites;
  const goals = parseList(v.goals);
  if (goals.length) body.goals = goals;
  const focus = parseList(v.focusTopics, { commas: true });
  if (focus.length) body.focus_topics = focus;
  const exclude = parseList(v.excludeTopics, { commas: true });
  if (exclude.length) body.exclude_topics = exclude;
  return body;
}

/** Which step card each field lives in (to focus/scroll to the first error). */
export const FIELD_STEP: Record<keyof CourseFormValues, StepId> = {
  program: 'program',
  level: 'program',
  language: 'program',
  mode: 'program',
  audience: 'audience',
  goals: 'audience',
  prerequisites: 'audience',
  focusTopics: 'content',
  excludeTopics: 'content',
  hours: 'content',
  includeQuizzes: 'content',
  includeLabs: 'content',
  demoEmphasis: 'content',
  voiceProfileId: 'voice',
  visualStyle: 'voice',
  costCap: 'budget',
};

export type StepId = 'program' | 'audience' | 'content' | 'voice' | 'budget';

export const STEPS: { id: StepId; title: string; hint: string }[] = [
  { id: 'program', title: 'Program', hint: 'What to teach and how the run proceeds.' },
  { id: 'audience', title: 'Audience & goals', hint: 'Who it is for and what they should achieve.' },
  { id: 'content', title: 'Content', hint: 'Topics to stress or skip, length and practice.' },
  { id: 'voice', title: 'Voice & style', hint: 'Narration voice and the visual look.' },
  { id: 'budget', title: 'Budget', hint: 'An optional spending limit for this run.' },
];

/** Keys in the form's DOM order, used to focus the first invalid field. */
export const FIELD_ORDER: (keyof CourseFormValues)[] = [
  'program',
  'level',
  'language',
  'mode',
  'audience',
  'goals',
  'prerequisites',
  'focusTopics',
  'excludeTopics',
  'hours',
  'includeQuizzes',
  'includeLabs',
  'demoEmphasis',
  'voiceProfileId',
  'visualStyle',
  'costCap',
];
