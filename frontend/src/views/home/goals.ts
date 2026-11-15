/**
 * Home helpers: the greeting, the weekly progress and the rules of the Edit learning goal form
 * (Req 9.1, 10.4 to 10.6, 10.11).
 */
import { textProblem, RULE_CONTROL_CHARS, RULE_TOO_LONG, RULE_TOO_SHORT } from '../../branding/text';

export const WEEKLY_GOAL_MIN = 1;
export const WEEKLY_GOAL_MAX = 7;
export const MILESTONE_MAX = 120;

/** The first whitespace-separated word of a Display_Name, or an empty string. */
export function firstWord(displayName: string): string {
  return displayName.trim().split(/\s+/)[0] ?? '';
}

/** The greeting with every `{name}` replaced by the first word of the Display_Name (Req 9.1). */
export function greetingText(template: string, displayName: string): string {
  return template.split('{name}').join(firstWord(displayName));
}

/** Share of the Weekly_Goal reached, rounded down and capped at 100 (Req 10.4). */
export function weekPercent(days: number, goal: number): number {
  if (goal <= 0 || days <= 0) return 0;
  return Math.min(100, Math.floor((days * 100) / goal));
}

/** A whole number from 1 to 7, or `null` for anything else (Req 10.5, 10.6). */
export function parseWeeklyGoal(text: string): number | null {
  const trimmed = text.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const value = Number(trimmed);
  return value >= WEEKLY_GOAL_MIN && value <= WEEKLY_GOAL_MAX ? value : null;
}

export const WEEKLY_GOAL_MESSAGE = `The goal must be a whole number from ${WEEKLY_GOAL_MIN} to ${WEEKLY_GOAL_MAX}.`;

const MILESTONE_MESSAGES: Readonly<Record<string, string>> = {
  [RULE_TOO_SHORT]: 'The milestone cannot be empty.',
  [RULE_TOO_LONG]: `The milestone must be ${MILESTONE_MAX} characters or fewer.`,
  [RULE_CONTROL_CHARS]: 'The milestone cannot contain control characters.',
};

/**
 * The trimmed, NFC-normalised milestone, or an error message that names the failed rule. Leading
 * and trailing whitespace is removed before the length and control character checks (Req 10.7, 10.11).
 */
export function checkMilestone(text: string): { value: string } | { error: string } {
  const value = text.normalize('NFC').trim();
  const problem = textProblem(value, 1, MILESTONE_MAX);
  if (problem !== null) return { error: MILESTONE_MESSAGES[problem] ?? 'The milestone is not valid.' };
  return { value };
}
