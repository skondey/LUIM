import { describe, expect, it } from 'vitest';
import { RULE_CONTROL_CHARS } from '../../branding/text';
import { checkMilestone, firstWord, greetingText, parseWeeklyGoal, weekPercent } from './goals';

describe('greeting', () => {
  it('replaces every {name} with the first word of the Display_Name', () => {
    expect(greetingText('Good to see you, {name}', 'Ada Lovelace')).toBe('Good to see you, Ada');
    expect(greetingText('{name}, {name}!', '  Grace  ')).toBe('Grace, Grace!');
    expect(firstWord('')).toBe('');
  });
});

describe('weekPercent', () => {
  it('rounds the share of the Weekly_Goal down and caps it at 100', () => {
    expect(weekPercent(3, 7)).toBe(42);
    expect(weekPercent(7, 7)).toBe(100);
    expect(weekPercent(9, 7)).toBe(100);
    expect(weekPercent(0, 7)).toBe(0);
  });
});

describe('parseWeeklyGoal', () => {
  it('accepts whole numbers from 1 to 7 only', () => {
    expect(parseWeeklyGoal('1')).toBe(1);
    expect(parseWeeklyGoal(' 7 ')).toBe(7);
    for (const text of ['', '0', '8', '2.5', 'abc', '-1']) {
      expect(parseWeeklyGoal(text)).toBeNull();
    }
  });
});

describe('checkMilestone', () => {
  it('trims and normalises the text', () => {
    expect(checkMilestone('  Read daily  ')).toEqual({ value: 'Read daily' });
  });

  it('rejects empty text, text over 120 code points and control characters with a named reason', () => {
    expect(checkMilestone('   ')).toEqual({ error: 'The milestone cannot be empty.' });
    expect(checkMilestone('a'.repeat(121))).toEqual({ error: 'The milestone must be 120 characters or fewer.' });
    expect(checkMilestone('a'.repeat(120))).toEqual({ value: 'a'.repeat(120) });
    expect(checkMilestone('bad\u0007text')).toEqual({ error: 'The milestone cannot contain control characters.' });
    expect(RULE_CONTROL_CHARS).toBe('control_characters');
  });
});
