import { describe, expect, it } from 'vitest';
import { DEFAULT_COURSE_FORM, parseList, toRequest, validateCourseForm, type CourseFormValues } from './newCourseForm';

const form = (over: Partial<CourseFormValues> = {}): CourseFormValues => ({
  ...DEFAULT_COURSE_FORM,
  program: 'Docker',
  ...over,
});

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

describe('toRequest', () => {
  it('maps the defaults to a minimal body with explicit option flags', () => {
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

  it('maps every option to the API field names', () => {
    const body = toRequest(
      form({
        level: 'Advanced',
        language: 'pt',
        hours: '12.5',
        mode: 'auto',
        voiceProfileId: '7d3c2b8e-0000-4000-8000-000000000001',
        costCap: '4.5',
        audience: ' Junior sysadmins ',
        goals: 'Containerise an app\nRun Compose stacks\n',
        prerequisites: ' Linux shell ',
        focusTopics: 'Compose, Networking',
        excludeTopics: 'Swarm',
        includeQuizzes: false,
        includeLabs: false,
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
      voice_profile_id: '7d3c2b8e-0000-4000-8000-000000000001',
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

  it('omits blank optional text and empty lists (stock voice = no voice_profile_id)', () => {
    const body = toRequest(form({ audience: '   ', goals: '\n \n', focusTopics: ' , ', voiceProfileId: '' }));
    expect(body).not.toHaveProperty('audience');
    expect(body).not.toHaveProperty('goals');
    expect(body).not.toHaveProperty('focus_topics');
    expect(body).not.toHaveProperty('voice_profile_id');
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
});
