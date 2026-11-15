import { describe, expect, it } from 'vitest';
import {
  DEFAULT_CHOICES,
  LENGTH_OPTIONS,
  LEVEL_OPTIONS,
  STYLE_OPTIONS,
  buildPrefill,
  goalFromState,
  goalProblem,
  prefillFromState,
} from './options';

describe('Create view options', () => {
  it('offers the Program_Builder levels, the stock length and the demo emphasis values', () => {
    expect(LEVEL_OPTIONS.map((o) => o.label)).toEqual(['Beginner', 'Intermediate', 'Advanced']);
    expect(LENGTH_OPTIONS.map((o) => o.value)).toEqual(['', '2', '5', '10', '20']);
    expect(LENGTH_OPTIONS[1].label).toBe('2 hours');
    expect(STYLE_OPTIONS.map((o) => [o.value, o.label])).toEqual([
      ['demo_heavy', 'Demo heavy'],
      ['balanced', 'Balanced'],
    ]);
    expect(DEFAULT_CHOICES).toEqual({ level: 'Beginner', length: '', style: 'demo_heavy' });
  });
});

describe('goalProblem', () => {
  it('reports the Program_Builder message for an empty or too long goal', () => {
    expect(goalProblem('   ')).toBe('Enter a program name.');
    expect(goalProblem('x'.repeat(201))).toBe('Keep the program name under 200 characters.');
  });

  it('accepts a goal of 1 to 200 characters after trimming', () => {
    expect(goalProblem('  Cloud engineering  ')).toBeNull();
    expect(goalProblem('x'.repeat(200))).toBeNull();
  });
});

describe('prefill', () => {
  it('builds the Program_Builder values from the trimmed goal and the selects', () => {
    expect(buildPrefill('  Learn SQL ', { level: 'Advanced', length: '10', style: 'balanced' })).toEqual({
      program: 'Learn SQL',
      level: 'Advanced',
      hours: '10',
      demoEmphasis: 'balanced',
    });
  });

  it('reads only valid pre-fill values from the router state', () => {
    expect(prefillFromState({ prefill: { program: 'SQL', level: 'Expert', hours: '3', demoEmphasis: 'balanced' } })).toEqual({
      program: 'SQL',
      demoEmphasis: 'balanced',
    });
    expect(prefillFromState({ prefill: { level: 'Beginner' } })).toBeNull();
    expect(prefillFromState(null)).toBeNull();
  });

  it('reads an Inspiration_Topic goal from the router state', () => {
    expect(goalFromState({ goal: 'Cybersecurity' })).toBe('Cybersecurity');
    expect(goalFromState({ goal: 3 })).toBeNull();
  });
});

describe('prefillFromState', () => {
  it('returns null without a prefill object, or without a program', () => {
    expect(prefillFromState({})).toBeNull();
    expect(prefillFromState({ prefill: ['SQL'] })).toBeNull();
    expect(prefillFromState({ prefill: { program: 42 } })).toBeNull();
    expect(prefillFromState({ prefill: { audience: 'Analysts', goals: ['Write queries'] } })).toBeNull();
  });

  it('reads the audience, trimmed, and the goals, one per line, with blank goals skipped', () => {
    expect(
      prefillFromState({
        prefill: { program: 'SQL', audience: '  Junior analysts ', goals: ['  ', 'Write queries', '', ' Tune indexes '] },
      }),
    ).toEqual({ program: 'SQL', audience: 'Junior analysts', goals: 'Write queries\nTune indexes' });
  });

  it('drops the whole goal list when one goal has a line break', () => {
    expect(prefillFromState({ prefill: { program: 'SQL', goals: ['Write queries', 'Tune\nindexes'] } })).toEqual({
      program: 'SQL',
    });
    expect(prefillFromState({ prefill: { program: 'SQL', goals: ['Write\r\nqueries'] } })).toEqual({ program: 'SQL' });
  });

  it('drops the whole goal list when it has more than 10 goals, and keeps exactly 10', () => {
    const goals = Array.from({ length: 11 }, (_, i) => `Goal ${i + 1}`);
    expect(prefillFromState({ prefill: { program: 'SQL', goals } })).toEqual({ program: 'SQL' });
    expect(prefillFromState({ prefill: { program: 'SQL', goals: goals.slice(0, 10) } })).toEqual({
      program: 'SQL',
      goals: goals.slice(0, 10).join('\n'),
    });
  });

  it('drops the whole goal list when one goal is over 200 characters, and keeps a goal of exactly 200', () => {
    expect(prefillFromState({ prefill: { program: 'SQL', goals: ['Short', 'x'.repeat(201)] } })).toEqual({
      program: 'SQL',
    });
    expect(prefillFromState({ prefill: { program: 'SQL', goals: ['x'.repeat(200)] } })).toEqual({
      program: 'SQL',
      goals: 'x'.repeat(200),
    });
  });

  it('drops goals that are not a list of text, or that hold only blank goals', () => {
    expect(prefillFromState({ prefill: { program: 'SQL', goals: 'Write queries' } })).toEqual({ program: 'SQL' });
    expect(prefillFromState({ prefill: { program: 'SQL', goals: ['Write queries', 3] } })).toEqual({ program: 'SQL' });
    expect(prefillFromState({ prefill: { program: 'SQL', goals: ['  ', ''] } })).toEqual({ program: 'SQL' });
  });

  it('drops an audience that is blank, not text, or over 200 characters, and keeps one of exactly 200', () => {
    expect(prefillFromState({ prefill: { program: 'SQL', audience: '   ' } })).toEqual({ program: 'SQL' });
    expect(prefillFromState({ prefill: { program: 'SQL', audience: 7 } })).toEqual({ program: 'SQL' });
    expect(prefillFromState({ prefill: { program: 'SQL', audience: 'x'.repeat(201) } })).toEqual({ program: 'SQL' });
    expect(prefillFromState({ prefill: { program: 'SQL', audience: 'x'.repeat(200) } })).toEqual({
      program: 'SQL',
      audience: 'x'.repeat(200),
    });
  });

  it('keeps level, hours and demoEmphasis as before, and drops values outside their options', () => {
    expect(
      prefillFromState({ prefill: { program: 'SQL', level: 'Intermediate', hours: '20', demoEmphasis: 'balanced' } }),
    ).toEqual({ program: 'SQL', level: 'Intermediate', hours: '20', demoEmphasis: 'balanced' });
    expect(prefillFromState({ prefill: { program: 'SQL', hours: '' } })).toEqual({ program: 'SQL', hours: '' });
    expect(
      prefillFromState({ prefill: { program: 'SQL', level: 'beginner', hours: 10, demoEmphasis: 'Balanced' } }),
    ).toEqual({ program: 'SQL' });
    expect(prefillFromState({ prefill: { program: 'SQL', hours: '3' } })).toEqual({ program: 'SQL' });
  });
});

describe('prefillFromState course options', () => {
  it('reads children_animation and labs as booleans, and labs sets the one shared lab state', () => {
    expect(prefillFromState({ prefill: { program: 'SQL', children_animation: true, labs: false } })).toEqual({
      program: 'SQL',
      childrenAnimation: true,
      sandboxLabs: false,
    });
    expect(prefillFromState({ prefill: { program: 'SQL', children_animation: 'yes', labs: 0 } })).toEqual({
      program: 'SQL',
    });
  });

  it('reads a profile or library narrator with its id, and drops a narrator that does not validate', () => {
    expect(
      prefillFromState({ prefill: { program: 'SQL', voice: { mode: 'profile', profile_id: ' profile-1 ' } } }),
    ).toEqual({ program: 'SQL', voiceMode: 'profile', voiceProfileId: 'profile-1' });
    expect(
      prefillFromState({
        prefill: { program: 'SQL', voice: { mode: 'provider', provider: 'elevenlabs', provider_voice_id: 'voice-1' } },
      }),
    ).toEqual({ program: 'SQL', voiceMode: 'provider', providerVoiceId: 'voice-1' });
    expect(prefillFromState({ prefill: { program: 'SQL', voice: { mode: 'luim', profile_id: 'profile-1' } } })).toEqual({
      program: 'SQL',
      voiceMode: 'luim',
    });
    for (const voice of [
      { mode: 'profile' },
      { mode: 'provider', provider_voice_id: 'voice-1' },
      { mode: 'provider', provider: 'other', provider_voice_id: 'voice-1' },
      { mode: 'studio' },
      null,
    ]) {
      expect(prefillFromState({ prefill: { program: 'SQL', voice } })).toEqual({ program: 'SQL' });
    }
  });

  it('reads certification and its exam name, and drops an exam name that is too long', () => {
    expect(
      prefillFromState({ prefill: { program: 'SQL', certification: { enabled: true, exam_name: '  AZ-900 ' } } }),
    ).toEqual({ program: 'SQL', certification: true, examName: 'AZ-900' });
    expect(
      prefillFromState({ prefill: { program: 'SQL', certification: { enabled: false, exam_name: null } } }),
    ).toEqual({ program: 'SQL', certification: false });
    expect(
      prefillFromState({ prefill: { program: 'SQL', certification: { enabled: true, exam_name: 'x'.repeat(201) } } }),
    ).toEqual({ program: 'SQL', certification: true });
    expect(prefillFromState({ prefill: { program: 'SQL', certification: { enabled: 'yes' } } })).toEqual({
      program: 'SQL',
    });
  });
});
