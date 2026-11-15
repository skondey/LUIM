
/**
 * Pure model of the "New program" form: values, validation and the mapping to
 * POST /api/courses/generate. Kept out of the component so it is easy to unit-test.
 */
import { ApiError } from '../api/client';
import {
  PROGRAM_LIMITS,
  type CertificationOptions,
  type CourseLevel,
  type DemoEmphasis,
  type GenerateCourseRequest,
  type LabOptions,
  type RunMode,
  type VisualStyle,
  type VoiceChoice,
  type VoiceMode,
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
  { value: 'brand_gradient', title: 'Brand gradient', description: "Backgrounds in your organisation's brand colours." },
  { value: 'photo', title: 'Photo', description: 'Licensed stock photography behind titles.' },
  { value: 'solid', title: 'Solid', description: 'Plain brand-colour slides, minimal decoration.' },
];

/** The narrator choices of the Course options (`voice.mode`), in display order. */
export const VOICE_MODES: readonly VoiceMode[] = ['luim', 'profile', 'provider'];

/** Title of the narrator choice that lets the product choose. Named with the Org Product_Name. */
export const luimVoiceTitle = (productName: string): string => `Let ${productName} choose`;

/** The narrator choices with their titles. `productName` is the Org Product_Name (useOrgProductName). */
export function courseVoiceModes(
  productName: string,
): { value: VoiceMode; title: string; description: string }[] {
  return [
    {
      value: 'luim',
      title: luimVoiceTitle(productName),
      description: `${productName} picks the narrator for this course.`,
    },
    {
      value: 'profile',
      title: 'One of my voice profiles',
      description: 'Narrate with one of your active voice profiles.',
    },
    {
      value: 'provider',
      title: 'A voice from the library',
      description: 'Narrate with an ElevenLabs voice linked to one of your voice profiles.',
    },
  ];
}

export interface CourseFormValues {
  program: string;
  level: string;
  language: string;
  hours: string;
  mode: RunMode;
  /** Voice profile for narrator mode 'profile'. '' = none chosen. */
  voiceProfileId: string;
  /** ElevenLabs voice id for narrator mode 'provider'. '' = none chosen. */
  providerVoiceId: string;
  /** Narrator choice (`voice.mode`). */
  voiceMode: VoiceMode;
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
  /** Animated style for a children's course (`children_animation`). */
  childrenAnimation: boolean;
  /** Certification preparation (`certification.enabled`). */
  certification: boolean;
  /** Optional certification exam name (`certification.exam_name`). */
  examName: string;
  /**
   * The one shared lab state. It is sent as both `labs` and `include_labs`, so the two always match.
   * The "Include hands-on sandbox labs" toggle is bound to it.
   */
  sandboxLabs: boolean;
  /** Lab sub-option `lab_options.sandboxes` ("Sandbox labs"). */
  labSandboxes: boolean;
  /** Lab sub-option `lab_options.demos` ("Demo recordings"). */
  labDemos: boolean;
}

export type CourseFormErrors = Partial<Record<keyof CourseFormValues, string>>;

export const DEFAULT_COURSE_FORM: CourseFormValues = {
  program: '',
  level: 'Beginner',
  language: 'en',
  hours: '',
  mode: 'review',
  voiceProfileId: '',
  providerVoiceId: '',
  voiceMode: 'luim',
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
  childrenAnimation: false,
  certification: false,
  examName: '',
  sandboxLabs: true,
  labSandboxes: true,
  labDemos: true,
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

/** Count code points, as the backend does, so one emoji is one character. */
const codePoints = (text: string) => [...text].length;

/** Narrator-specific checks: a profile or a library voice has to be chosen. */
function voiceErrors(v: CourseFormValues): CourseFormErrors {
  if (v.voiceMode === 'profile' && !v.voiceProfileId) return { voiceProfileId: 'Choose one of your voice profiles.' };
  if (v.voiceMode === 'provider' && !v.providerVoiceId) return { providerVoiceId: 'Choose a voice from the library.' };
  return {};
}

/** Pure validation so the rules are easy to reason about and reuse (mirrors the backend). */
export function validateCourseForm(v: CourseFormValues): CourseFormErrors {
  const errors: CourseFormErrors = {};
  const program = v.program.trim();
  if (!program) errors.program = 'Enter a program name.';
  // Count code points, as the backend does, so one emoji is one character (Req 11.8).
  else if (codePoints(program) > PROGRAM_LIMITS.program) errors.program = 'Keep the program name under 200 characters.';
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
  Object.assign(errors, voiceErrors(v));
  if (v.certification && codePoints(v.examName.trim()) > PROGRAM_LIMITS.examName) {
    errors.examName = `Keep the exam name under ${PROGRAM_LIMITS.examName} characters.`;
  }
  return errors;
}

/** Program fields of the request (no course options). Optional text and lists are omitted when empty. */
export function toRequest(v: CourseFormValues): GenerateCourseRequest {
  const body: GenerateCourseRequest = {
    program: v.program.trim(),
    // The API only accepts lower-case levels ("beginner" ...); the form shows capitalised labels.
    level: v.level.toLowerCase() as CourseLevel,
    language: v.language,
    mode: v.mode,
    include_quizzes: v.includeQuizzes,
    // Same shared lab state as `labs` in toCourseOptions, so the two lab flags always match.
    include_labs: v.sandboxLabs,
    demo_emphasis: v.demoEmphasis,
    visual_style: v.visualStyle,
  };
  if (v.hours.trim()) body.hours = Number(v.hours);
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

/** The `voice` of the request: only the fields the chosen mode uses. */
export function toVoiceChoice(v: CourseFormValues): VoiceChoice {
  if (v.voiceMode === 'profile') return { mode: 'profile', profile_id: v.voiceProfileId };
  if (v.voiceMode === 'provider') {
    return { mode: 'provider', provider: 'elevenlabs', provider_voice_id: v.providerVoiceId };
  }
  return { mode: 'luim' };
}

/** The `certification` of the request. The exam name is only sent when certification is on. */
export function toCertification(v: CourseFormValues): CertificationOptions {
  if (!v.certification) return { enabled: false, exam_name: null };
  return { enabled: true, exam_name: v.examName.trim() || null };
}

/** The lab sub-options of the request. Both keys are always sent, from the sub-option state. */
export function toLabOptions(v: CourseFormValues): LabOptions {
  return { sandboxes: v.labSandboxes, demos: v.labDemos };
}

/**
 * The course options of the generate request (`children_animation`, `voice`, `certification`,
 * `labs`, `lab_options`). `children_animation` stays top-level and is not a lab option.
 */
export function toCourseOptions(v: CourseFormValues): Pick<
  GenerateCourseRequest,
  'children_animation' | 'voice' | 'certification' | 'labs' | 'lab_options'
> {
  return {
    children_animation: v.childrenAnimation,
    voice: toVoiceChoice(v),
    certification: toCertification(v),
    labs: v.sandboxLabs,
    lab_options: toLabOptions(v),
  };
}

/** Body of POST /api/courses/generate: the program fields plus the course options. */
export function toGenerateRequest(v: CourseFormValues): GenerateCourseRequest {
  return { ...toRequest(v), ...toCourseOptions(v) };
}

/**
 * Server field names of the course options, most specific first. A server field name matches
 * an entry when it equals the entry or starts with it followed by a dot.
 */
const SERVER_FIELD_KEYS: [string, keyof CourseFormValues][] = [
  ['voice.profile_id', 'voiceProfileId'],
  ['voice.provider_voice_id', 'providerVoiceId'],
  ['voice', 'voiceMode'],
  ['certification.exam_name', 'examName'],
  ['certification', 'certification'],
  ['labs', 'sandboxLabs'],
  ['children_animation', 'childrenAnimation'],
];

function formKeyFor(serverField: string): keyof CourseFormValues | null {
  const hit = SERVER_FIELD_KEYS.find(([prefix]) => serverField === prefix || serverField.startsWith(`${prefix}.`));
  return hit ? hit[1] : null;
}

/** The control a voice-related error belongs to: the select of the chosen narrator, else the mode group. */
function narratorKey(mode: VoiceMode): keyof CourseFormValues {
  if (mode === 'profile') return 'voiceProfileId';
  if (mode === 'provider') return 'providerVoiceId';
  return 'voiceMode';
}

const VOICE_MESSAGE = /voice|narrat|elevenlabs|profile/i;

/**
 * Errors of a failed generate call that belong to the course options, keyed by form field. A 422
 * names each field it rejected; a 403 or 422 without field names counts as a narrator error when a
 * non-Luim voice is chosen and the server message talks about voices. Returns `null` when the error
 * is not about these options, so the caller shows its generic message.
 */
export function courseOptionErrors(err: unknown, v: CourseFormValues): CourseFormErrors | null {
  if (!(err instanceof ApiError)) return null;
  const out: CourseFormErrors = {};
  for (const field of err.fields ?? []) {
    const key = formKeyFor(field.name);
    if (key && !out[key]) out[key] = `${err.message} (${field.rule.replace(/_/g, ' ')})`;
  }
  if (Object.keys(out).length) return out;
  const narratorChosen = v.voiceMode !== 'luim';
  if (narratorChosen && (err.status === 403 || err.status === 422) && VOICE_MESSAGE.test(err.message)) {
    return { [narratorKey(v.voiceMode)]: err.message };
  }
  return null;
}

/** The first field, in form order, that has an error. Used to focus the control. */
export function firstErrorField(errors: CourseFormErrors): keyof CourseFormValues | undefined {
  return FIELD_ORDER.find((key) => errors[key]);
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
  childrenAnimation: 'course',
  voiceMode: 'course',
  voiceProfileId: 'course',
  providerVoiceId: 'course',
  certification: 'course',
  examName: 'course',
  sandboxLabs: 'course',
  labSandboxes: 'course',
  labDemos: 'course',
  visualStyle: 'voice',
  costCap: 'budget',
};

export type StepId = 'program' | 'audience' | 'content' | 'course' | 'voice' | 'budget';

export const STEPS: { id: StepId; title: string; hint: string }[] = [
  { id: 'program', title: 'Program', hint: 'What to teach and how the run proceeds.' },
  { id: 'audience', title: 'Audience & goals', hint: 'Who it is for and what they should achieve.' },
  { id: 'content', title: 'Content', hint: 'Topics to stress or skip, length and practice.' },
  { id: 'course', title: 'Course options', hint: 'Narrator, certification, sandbox labs and animation.' },
  { id: 'voice', title: 'Visual style', hint: 'The look of the lesson slides.' },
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
  'childrenAnimation',
  'voiceMode',
  'voiceProfileId',
  'providerVoiceId',
  'certification',
  'examName',
  'sandboxLabs',
  'labSandboxes',
  'labDemos',
  'visualStyle',
  'costCap',
];
