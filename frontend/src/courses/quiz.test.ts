import { describe, expect, it } from 'vitest';
import { initialOrder, isAnswerCorrect, moveItem, quizPathForSeason, scoreQuiz, type QuizQuestion } from './quiz';

const opts = [
  { id: 'a', text: 'Alpha' },
  { id: 'b', text: 'Beta' },
  { id: 'c', text: 'Gamma' },
];

const questions: QuizQuestion[] = [
  { id: 'q1', type: 'multiple_choice', options: opts, correct_option_ids: ['b'] },
  { id: 'q2', type: 'multiple_choice', options: opts, correct_option_ids: ['a', 'c'] },
  { id: 'q3', type: 'true_false', options: [{ id: 't', text: 'True' }, { id: 'f', text: 'False' }], correct_option_ids: ['t'] },
  { id: 'q4', type: 'ordering', options: opts, correct_option_ids: ['a', 'b', 'c'] },
  { id: 'q5', type: 'short_answer', accepted_answers: ['Docker Compose'] },
  { id: 'q6', type: 'code_output', options: [{ id: 'o', text: '42' }], correct_option_ids: ['o'] },
];

describe('scoreQuiz', () => {
  it('scores a fully correct attempt', () => {
    const s = scoreQuiz(questions, {
      q1: ['b'], q2: ['c', 'a'], q3: ['t'], q4: ['a', 'b', 'c'], q5: '  docker   compose ', q6: '42',
    });
    expect(s).toMatchObject({ correct: 6, total: 6, percent: 100 });
  });

  it('marks wrong, partial and missing answers incorrect', () => {
    const s = scoreQuiz(questions, { q1: ['a'], q2: ['a'], q4: ['b', 'a', 'c'], q5: '' });
    expect(s.correct).toBe(0);
    expect(s.percent).toBe(0);
    expect(s.results).toEqual({ q1: false, q2: false, q3: false, q4: false, q5: false, q6: false });
  });

  it('rounds the percentage and handles empty quizzes', () => {
    expect(scoreQuiz(questions.slice(0, 3), { q1: ['b'] }).percent).toBe(33);
    expect(scoreQuiz([], {})).toMatchObject({ correct: 0, total: 0, percent: 0 });
  });

  it('rejects extra selections', () => {
    expect(isAnswerCorrect(questions[0], ['b', 'c'])).toBe(false);
  });
});

describe('moveItem (keyboard ordering)', () => {
  it('moves items up and down without mutating the input', () => {
    const items = ['a', 'b', 'c'];
    expect(moveItem(items, 1, -1)).toEqual(['b', 'a', 'c']);
    expect(moveItem(items, 1, 1)).toEqual(['a', 'c', 'b']);
    expect(items).toEqual(['a', 'b', 'c']);
  });

  it('ignores moves past either end', () => {
    expect(moveItem(['a', 'b'], 0, -1)).toEqual(['a', 'b']);
    expect(moveItem(['a', 'b'], 1, 1)).toEqual(['a', 'b']);
    expect(moveItem(['a'], 5, 1)).toEqual(['a']);
  });

  it('can reach the correct order from the initial order', () => {
    let order = initialOrder(questions[3]);
    expect(order).toEqual(['b', 'c', 'a']);
    order = moveItem(order, 2, -1);
    order = moveItem(order, 1, -1);
    expect(isAnswerCorrect(questions[3], order)).toBe(true);
  });
});

it('builds zero-padded quiz paths', () => {
  expect(quizPathForSeason(1)).toBe('quizzes/s01-quiz.json');
  expect(quizPathForSeason(12)).toBe('quizzes/s12-quiz.json');
});
