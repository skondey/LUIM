import { describe, expect, it } from 'vitest';
import { ApiError } from '../api/client';
import { bundledDefault } from '../branding/bundled';
import { productNameOf } from '../branding/strings';
import {
  DEFAULT_COURSE_FORM,
  courseOptionErrors,
  courseVoiceModes,
  firstErrorField,
  parseList,
  toCourseOptions,
  toGenerateRequest,
  toRequest,
  toVoiceChoice,
  validateCourseForm,
  type CourseFormValues,
} from './newCourseForm';

/** The Product_Name the form resolves before any Org value arrives: the bundled Default_Branding name. */
const productName = productNameOf(bundledDefault()?.values ?? {});

const form = (over: Partial<CourseFormValues> = {}): CourseFormValues => ({
  ...DEFAULT_COURSE_FORM,
  program: 'Docker',
  ...over,
});

const apiError = (status: number, message: string, fields?: { name: string; rule: string }[]) =>
  new ApiError(status, 'Request failed', { error: 'invalid_input', message, ...(fields ? { fields } : {}) });

describe('parseList', () => {
  it('trims, drops blanks and case-insensitive duplicates', () => {
    expect(parseList('  Ship it \n\nship IT\nWrite   docs ')).toEqual(['Ship it', 'Write docs']);
  });

  it('splits topics on commas, semicolons and newlines; goals only on newlines', () => {
    expect(parseList('Compose, networking;volumes\nSwarm', { commas: true })).toEqual([
      'Compose',
      'networking',
      'volumes',
      'Swarm',
    ]);
    expect(parseList('Build, ship and run')).toEqual(['Build, ship and run']);
  });
});

describe('course option defaults', () => {
  it('starts with Luim as narrator, no animation, no certification and sandbox labs on', () => {
    expect(DEFAULT_COURSE_FORM).toMatchObject({
      childrenAnimation: false,
      voiceMode: 'luim',
      voiceProfileId: '',
      providerVoiceId: '',
      certification: false,
      examName: '',
      sandboxLabs: true,
    });
  });

  it('lists the three narrator choices in the order Luim, profile, library', () => {
    expect(courseVoiceModes(productName).map((m) => [m.value, m.title])).toEqual([
      ['luim', `Let ${productName} choose`],
      ['profile', 'One of my voice profiles'],
      ['provider', 'A voice from the library'],
    ]);
  });
});

describe('toRequest', () => {
  it('maps the defaults to a minimal body with explicit option flags and no course options', () => {
    expect(toRequest(form({ program: '  Docker  ' }))).toEqual({
      program: 'Docker',
      level: 'beginner',
      language: 'en',
      mode: 'review',
      include_quizzes: true,
      include_labs: true,
      demo_emphasis: 'demo_heavy',
      visual_style: 'brand_gradient',
    });
  });

  it('maps every program option to the API field names', () => {
    const body = toRequest(
      form({
        level: 'Advanced',
        language: 'pt',
        hours: '12.5',
        mode: 'auto',
        costCap: '4.5',
        audience: ' Junior sysadmins ',
        goals: 'Containerise an app\nRun Compose stacks\n',
        prerequisites: ' Linux shell ',
        focusTopics: 'Compose, Networking',
        excludeTopics: 'Swarm',
        includeQuizzes: false,
        sandboxLabs: false,
        demoEmphasis: 'balanced',
        visualStyle: 'solid',
      }),
    );
    expect(body).toEqual({
      program: 'Docker',
      level: 'advanced',
      language: 'pt',
      mode: 'auto',
      hours: 12.5,
      cost_cap: 4.5,
      audience: 'Junior sysadmins',
      goals: ['Containerise an app', 'Run Compose stacks'],
      prerequisites: 'Linux shell',
      focus_topics: ['Compose', 'Networking'],
      exclude_topics: ['Swarm'],
      include_quizzes: false,
      include_labs: false,
      demo_emphasis: 'balanced',
      visual_style: 'solid',
    });
  });

  it('omits blank optional text and empty lists', () => {
    const body = toRequest(form({ audience: '   ', goals: '\n \n', focusTopics: ' , ' }));
    expect(body).not.toHaveProperty('audience');
    expect(body).not.toHaveProperty('goals');
    expect(body).not.toHaveProperty('focus_topics');
  });

  it('never sends the legacy voice_profile_id', () => {
    expect(toRequest(form({ voiceMode: 'profile', voiceProfileId: '7d3c2b8e-0000-4000-8000-000000000001' }))).not.toHaveProperty(
      'voice_profile_id',
    );
  });
});

describe('toVoiceChoice', () => {
  it('sends only the fields of the chosen narrator mode', () => {
    expect(toVoiceChoice(form())).toEqual({ mode: 'luim' });
    expect(toVoiceChoice(form({ voiceMode: 'profile', voiceProfileId: 'p-1', providerVoiceId: 'stale' }))).toEqual({
      mode: 'profile',
      profile_id: 'p-1',
    });
    expect(toVoiceChoice(form({ voiceMode: 'provider', providerVoiceId: 'AbCdEfGh1234', voiceProfileId: 'p-1' }))).toEqual({
      mode: 'provider',
      provider: 'elevenlabs',
      provider_voice_id: 'AbCdEfGh1234',
    });
  });
});

describe('toCourseOptions and toGenerateRequest', () => {
  it('sends the course options with their server defaults', () => {
    expect(toCourseOptions(form())).toEqual({
      children_animation: false,
      voice: { mode: 'luim' },
      certification: { enabled: false, exam_name: null },
      labs: true,
      lab_options: { sandboxes: true, demos: true },
    });
  });

  it('sends the certification exam name only when certification is on', () => {
    expect(toCourseOptions(form({ certification: true, examName: '  AZ-900 ' })).certification).toEqual({
      enabled: true,
      exam_name: 'AZ-900',
    });
    expect(toCourseOptions(form({ certification: true, examName: '  ' })).certification).toEqual({
      enabled: true,
      exam_name: null,
    });
    expect(toCourseOptions(form({ certification: false, examName: 'AZ-900' })).certification).toEqual({
      enabled: false,
      exam_name: null,
    });
  });

  it('builds the full generate body: program fields plus course options', () => {
    const body = toGenerateRequest(
      form({
        childrenAnimation: true,
        voiceMode: 'profile',
        voiceProfileId: 'p-1',
        certification: true,
        examName: 'AZ-900',
        sandboxLabs: false,
        labSandboxes: false,
        labDemos: true,
      }),
    );
    expect(body).toEqual({
      program: 'Docker',
      level: 'beginner',
      language: 'en',
      mode: 'review',
      include_quizzes: true,
      include_labs: false,
      demo_emphasis: 'demo_heavy',
      visual_style: 'brand_gradient',
      children_animation: true,
      voice: { mode: 'profile', profile_id: 'p-1' },
      certification: { enabled: true, exam_name: 'AZ-900' },
      labs: false,
      lab_options: { sandboxes: false, demos: true },
    });
    expect(body).not.toHaveProperty('voice_profile_id');
  });

  it('sends labs and include_labs with the same value for both states of the shared lab control', () => {
    for (const sandboxLabs of [true, false]) {
      const body = toGenerateRequest(form({ sandboxLabs }));
      expect(body.labs).toBe(sandboxLabs);
      expect(body.include_labs).toBe(body.labs);
    }
  });

  it('sends lab_options from the sub-option state, with only the keys sandboxes and demos', () => {
    const body = toGenerateRequest(form({ sandboxLabs: true, labSandboxes: false, labDemos: true }));
    expect(body.lab_options).toEqual({ sandboxes: false, demos: true });
    expect(Object.keys(body.lab_options ?? {}).sort()).toEqual(['demos', 'sandboxes']);
  });

  it('sends children_animation unchanged and never inside lab_options', () => {
    for (const childrenAnimation of [true, false]) {
      const body = toGenerateRequest(form({ childrenAnimation, sandboxLabs: false }));
      expect(body.children_animation).toBe(childrenAnimation);
      expect(body.lab_options).not.toHaveProperty('children_animation');
    }
  });
});

describe('validateCourseForm', () => {
  it('accepts the defaults with a program name', () => {
    expect(validateCourseForm(form())).toEqual({});
  });

  it('requires a program name within 200 characters', () => {
    expect(validateCourseForm(form({ program: '  ' })).program).toBeDefined();
    expect(validateCourseForm(form({ program: 'x'.repeat(201) })).program).toBeDefined();
  });

  it('checks numeric ranges', () => {
    expect(validateCourseForm(form({ hours: '0' })).hours).toBeDefined();
    expect(validateCourseForm(form({ hours: '501' })).hours).toBeDefined();
    expect(validateCourseForm(form({ costCap: '-1' })).costCap).toBeDefined();
    expect(validateCourseForm(form({ hours: '40', costCap: '2' }))).toEqual({});
  });

  it('enforces the backend limits on the program options', () => {
    expect(validateCourseForm(form({ audience: 'a'.repeat(201) })).audience).toBeDefined();
    expect(validateCourseForm(form({ prerequisites: 'p'.repeat(501) })).prerequisites).toBeDefined();
    const elevenGoals = Array.from({ length: 11 }, (_, i) => `goal ${i}`).join('\n');
    expect(validateCourseForm(form({ goals: elevenGoals })).goals).toBeDefined();
    const topics = Array.from({ length: 21 }, (_, i) => `t${i}`).join(',');
    expect(validateCourseForm(form({ focusTopics: topics })).focusTopics).toBeDefined();
    expect(validateCourseForm(form({ excludeTopics: topics })).excludeTopics).toBeDefined();
  });

  it('rejects a topic that is both focused and excluded', () => {
    const errors = validateCourseForm(form({ focusTopics: 'Swarm, Compose', excludeTopics: 'swarm' }));
    expect(errors.excludeTopics).toContain('swarm');
  });

  it('requires a profile in profile mode and a library voice in library mode', () => {
    expect(validateCourseForm(form({ voiceMode: 'profile' })).voiceProfileId).toBeDefined();
    expect(validateCourseForm(form({ voiceMode: 'provider' })).providerVoiceId).toBeDefined();
    expect(validateCourseForm(form({ voiceMode: 'luim', voiceProfileId: '' }))).toEqual({});
  });

  it('limits the exam name to 200 characters only when certification is on', () => {
    expect(validateCourseForm(form({ certification: true, examName: 'x'.repeat(201) })).examName).toBeDefined();
    expect(validateCourseForm(form({ certification: false, examName: 'x'.repeat(201) }))).toEqual({});
  });
});

describe('courseOptionErrors', () => {
  it('puts each rejected field on its own control (422 with field names)', () => {
    const errors = courseOptionErrors(
      apiError(422, 'Some input is not valid.', [
        { name: 'voice.provider_voice_id', rule: 'string_pattern_mismatch' },
        { name: 'certification.exam_name', rule: 'string_too_long' },
        { name: 'labs', rule: 'bool_parsing' },
        { name: 'children_animation', rule: 'bool_parsing' },
      ]),
      form({ voiceMode: 'provider' }),
    );
    expect(errors).toEqual({
      providerVoiceId: 'Some input is not valid. (string pattern mismatch)',
      examName: 'Some input is not valid. (string too long)',
      sandboxLabs: 'Some input is not valid. (bool parsing)',
      childrenAnimation: 'Some input is not valid. (bool parsing)',
    });
  });

  it('shows a 403 ownership hint next to the library voice', () => {
    const hint = 'this ElevenLabs voice is not one of your voice profiles; link it to a profile first';
    expect(courseOptionErrors(apiError(403, hint), form({ voiceMode: 'provider', providerVoiceId: 'v1' }))).toEqual({
      providerVoiceId: hint,
    });
  });

  it('puts a voice error from a profile choice on the profile select', () => {
    expect(
      courseOptionErrors(apiError(422, 'profile is not active'), form({ voiceMode: 'profile', voiceProfileId: 'p1' })),
    ).toEqual({ voiceProfileId: 'profile is not active' });
  });

  it('returns null for a 403 when Luim narrates, so the generic message shows instead', () => {
    expect(courseOptionErrors(apiError(403, 'this ElevenLabs voice is not one of your voice profiles'), form())).toBeNull();
  });

  it('returns null for a field error on a field that is not a course option', () => {
    expect(courseOptionErrors(apiError(422, 'Some input is not valid.', [{ name: 'program', rule: 'missing' }]), form())).toBeNull();
  });

  it('returns null for errors that are not API errors', () => {
    expect(courseOptionErrors(new Error('network down'), form({ voiceMode: 'provider' }))).toBeNull();
  });
});

describe('firstErrorField', () => {
  it('returns the first field with an error in form order', () => {
    expect(firstErrorField({ sandboxLabs: 'x', voiceMode: 'y', program: 'z' })).toBe('program');
    expect(firstErrorField({ examName: 'x', childrenAnimation: 'y' })).toBe('childrenAnimation');
    expect(firstErrorField({})).toBeUndefined();
  });
});
