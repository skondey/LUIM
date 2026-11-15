import { describe, expect, it } from 'vitest';
import { assistantGreeting, assistantInputLabel } from './assistantCopy';

describe('assistantGreeting', () => {
  it('addresses the user by the first word of the Display_Name only', () => {
    expect(assistantGreeting('Ada Lovelace')).toBe(
      'Hi Ada. Ask about a topic, or a question about lessons, demos and labs.',
    );
  });

  it('falls back to a plain greeting when the Display_Name is blank', () => {
    expect(assistantGreeting('   ')).toMatch(/^Hello\./);
  });
});

describe('assistantInputLabel', () => {
  it('names the input after the Assistant_Name', () => {
    expect(assistantInputLabel('Luim')).toBe('Message Luim');
  });
});
