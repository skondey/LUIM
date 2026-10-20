import { describe, expect, it } from 'vitest';
import {
  hasPassed,
  initialOrder,
  isAnswerCorrect,
  moveItem,
  normalizeQuiz,
  quizPathForSeason,
  scoreQuiz,
  type QuizQuestion,
} from './quiz';

/** Trimmed copy of storage/courses/docker/quizzes/s01-quiz.json (+ a short answer from s04). */
const S01_FIXTURE = {
  id: 's01-quiz',
  kind: 'season',
  course_slug: 'docker',
  scope_id: 's01',
  title: 'Season 1 quiz: Docker Basics and Installation',
  questions: [
    {
      id: 's01-quiz-q01',
      type: 'multiple_choice',
      select: 'single',
      stem: 'Which problem does Docker address here?',
      code: null,
      options: [
        { id: 'a', text: 'The environment around the application differs between machines' },
        { id: 'b', text: 'The application source code is too large to copy' },
      ],
      correct_option_ids: ['a'],
      correct_order: [],
      rubric: [],
      reference_answer: null,
      explanation: 'Docker tackles the consistency problem.',
      learning_outcome_id: 'lo-what-is-docker',
      difficulty: 'easy',
      source: { lesson_id: 's01e01', section: 'Concept' },
      points: 1,
    },
    {
      id: 's01-quiz-q02',
      type: 'code_output',
      select: 'single',
      stem: 'Which port on the host machine is mapped to port 80 inside the container?',
      code: { code: 'docker run --detach --name my-app --publish 8080:80 my-image', language: 'bash' },
      options: [
        { id: 'b', text: '80' },
        { id: 'a', text: '8080' },
      ],
      correct_option_ids: ['a'],
      correct_order: [],
      rubric: [],
      reference_answer: null,
      explanation: 'The publish format is host:container.',
      learning_outcome_id: 'lo-what-is-docker',
      difficulty: 'medium',
      points: 1,
    },
    {
      id: 's01-quiz-q03',
      type: 'true_false',
      select: 'single',
      stem: 'True or false: an image is a running instance of a container.',
      code: null,
      options: [
        { id: 'a', text: 'True' },
        { id: 'b', text: 'False' },
      ],
      correct_option_ids: ['b'],
      correct_order: [],
      rubric: [],
      reference_answer: null,
      explanation: 'It is the other way round.',
      difficulty: 'easy',
      points: 1,
    },
    {
      id: 's01-quiz-q07',
      type: 'ordering',
      select: 'single',
      stem: 'Put the steps for installing Docker in the correct order.',
      code: null,
      options: [
        { id: 'b', text: 'Install following the official Docker documentation' },
        { id: 'c', text: 'Verify from the command line' },
        { id: 'a', text: 'Choose Docker Desktop or Docker Engine based on your operating system' },
      ],
      correct_option_ids: [],
      correct_order: ['a', 'b', 'c'],
      rubric: [],
      reference_answer: null,
      explanation: 'The decision depends on the operating system, so it comes first.',
      difficulty: 'easy',
      points: 1,
    },
    {
      id: 's04-quiz-q06',
      type: 'short_answer',
      select: 'single',
      stem: 'docker ps does not list app1. What command could you try next?',
      code: null,
      options: [],
      correct_option_ids: [],
      correct_order: [],
      rubric: [
        { criterion: 'Names docker ps with the -a flag', points: 1, keywords: ['docker ps -a', '-a', 'all'] },
        { criterion: 'Explains that it shows stopped containers', points: 1, keywords: ['stopped', 'exited'] },
      ],
      reference_answer: 'Run docker ps -a. It shows stopped containers too.',
      explanation: 'docker ps shows only running containers.',
      difficulty: 'hard',
      points: 1,
    },
    {
      id: 's05-quiz-q07',
      type: 'multiple_choice',
      select: 'multiple',
      stem: 'Which two mechanisms keep data beyond a container?',
      code: null,
      options: [
        { id: 'a', text: 'Volumes' },
        { id: 'b', text: 'Bind mounts' },
        { id: 'c', text: 'Image layers' },
      ],
      correct_option_ids: ['a', 'b'],
      correct_order: [],
      rubric: [],
      reference_answer: null,
      difficulty: 'medium',
      points: 1,
    },
  ],
  pass_threshold: 0.8,
  seed: 2837422881,
};

const quiz = normalizeQuiz(S01_FIXTURE);
const byId = (id: string): QuizQuestion => {
  const q = quiz.questions.find((x) => x.id === id);
  if (!q) throw new Error(`missing ${id}`);
  return q;
};

describe('normalizeQuiz (backend schema)', () => {
  it('maps quiz metadata and keeps every question', () => {
    expect(quiz.title).toBe('Season 1 quiz: Docker Basics and Installation');
    expect(quiz.passThreshold).toBe(0.8);
    expect(quiz.questions).toHaveLength(6);
  });

  it('reads stem, difficulty, explanation and the code object', () => {
    const q1 = byId('s01-quiz-q01');
    expect(q1).toMatchObject({ text: 'Which problem does Docker address here?', kind: 'single', difficulty: 'easy' });
    expect(q1.code).toBeUndefined();
    expect(q1.learningOutcomeId).toBe('lo-what-is-docker');
    const q2 = byId('s01-quiz-q02');
    expect(q2.code).toEqual({ code: 'docker run --detach --name my-app --publish 8080:80 my-image', language: 'bash' });
    expect(q2.kind).toBe('single'); // code_output with options is answered by choosing
    expect(q2.explanation).toBe('The publish format is host:container.');
  });

  it('maps select, correct_order, reference_answer and rubric', () => {
    expect(byId('s05-quiz-q07').kind).toBe('multiple');
    expect(byId('s01-quiz-q03').kind).toBe('single');
    expect(byId('s01-quiz-q07')).toMatchObject({ kind: 'ordering', correctOrder: ['a', 'b', 'c'] });
    const sa = byId('s04-quiz-q06');
    expect(sa.kind).toBe('text');
    expect(sa.referenceAnswer).toBe('Run docker ps -a. It shows stopped containers too.');
    expect(sa.acceptedAnswers).toContain('Run docker ps -a. It shows stopped containers too.');
    expect(sa.rubric.map((r) => r.criterion)).toEqual(['Names docker ps with the -a flag', 'Explains that it shows stopped containers']);
  });

  it('still reads the legacy prompt/accepted_answers schema', () => {
    const legacy = normalizeQuiz({
      questions: [
        { id: 'l1', type: 'short_answer', prompt: 'Tool for multi-container apps?', accepted_answers: ['Docker Compose'] },
        { id: 'l2', type: 'multiple_choice', question: 'Pick two', options: [{ id: 'x', text: 'X' }, { id: 'y', text: 'Y' }], correct_option_ids: ['x', 'y'] },
      ],
    });
    expect(legacy.questions[0]).toMatchObject({ text: 'Tool for multi-container apps?', kind: 'text' });
    expect(legacy.questions[1].kind).toBe('multiple');
    expect(isAnswerCorrect(legacy.questions[0], '  docker   COMPOSE ')).toBe(true);
  });

  it('tolerates garbage input', () => {
    expect(normalizeQuiz(null).questions).toEqual([]);
    expect(normalizeQuiz({ questions: [null, 3, { id: 'empty' }] }).questions).toEqual([]);
  });
});

describe('scoring', () => {
  it('scores single and multiple select', () => {
    expect(isAnswerCorrect(byId('s01-quiz-q01'), ['a'])).toBe(true);
    expect(isAnswerCorrect(byId('s01-quiz-q01'), ['b'])).toBe(false);
    expect(isAnswerCorrect(byId('s05-quiz-q07'), ['b', 'a'])).toBe(true);
    expect(isAnswerCorrect(byId('s05-quiz-q07'), ['a'])).toBe(false);
    expect(isAnswerCorrect(byId('s05-quiz-q07'), ['a', 'b', 'c'])).toBe(false);
  });

  it('scores ordering against correct_order', () => {
    const q = byId('s01-quiz-q07');
    expect(isAnswerCorrect(q, ['a', 'b', 'c'])).toBe(true);
    expect(isAnswerCorrect(q, initialOrder(q))).toBe(false);
  });

  it('scores short answers against reference_answer or rubric keywords', () => {
    const q = byId('s04-quiz-q06');
    expect(isAnswerCorrect(q, '  run DOCKER ps -a.   it shows stopped containers too. ')).toBe(true);
    expect(isAnswerCorrect(q, 'docker ps -a lists exited containers')).toBe(true);
    expect(isAnswerCorrect(q, 'docker ps -a')).toBe(false); // misses the second criterion
    expect(isAnswerCorrect(q, '')).toBe(false);
    expect(isAnswerCorrect(q, undefined)).toBe(false);
  });

  it('summarises a full attempt and the pass mark', () => {
    const all = scoreQuiz(quiz.questions, {
      's01-quiz-q01': ['a'],
      's01-quiz-q02': ['a'],
      's01-quiz-q03': ['b'],
      's01-quiz-q07': ['a', 'b', 'c'],
      's04-quiz-q06': 'docker ps -a shows stopped ones',
      's05-quiz-q07': ['a', 'b'],
    });
    expect(all).toMatchObject({ correct: 6, total: 6, percent: 100 });
    expect(hasPassed(all, 0.8)).toBe(true);
    const some = scoreQuiz(quiz.questions, { 's01-quiz-q01': ['a'], 's01-quiz-q03': ['a'] });
    expect(some).toMatchObject({ correct: 1, total: 6, percent: 17 });
    expect(some.results['s01-quiz-q03']).toBe(false);
    expect(hasPassed(some, 0.8)).toBe(false);
    expect(scoreQuiz([], {})).toMatchObject({ correct: 0, total: 0, percent: 0 });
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

  it('keeps the stored shuffle and never starts solved', () => {
    expect(initialOrder(byId('s01-quiz-q07'))).toEqual(['b', 'c', 'a']);
    const solved = normalizeQuiz({
      questions: [{ id: 'o', type: 'ordering', stem: 'Order', options: [{ id: 'a', text: 'A' }, { id: 'b', text: 'B' }], correct_order: ['a', 'b'] }],
    }).questions[0];
    let order = initialOrder(solved);
    expect(order).toEqual(['b', 'a']);
    order = moveItem(order, 1, -1);
    expect(isAnswerCorrect(solved, order)).toBe(true);
  });
});

it('builds zero-padded quiz paths', () => {
  expect(quizPathForSeason(1)).toBe('quizzes/s01-quiz.json');
  expect(quizPathForSeason(12)).toBe('quizzes/s12-quiz.json');
});
