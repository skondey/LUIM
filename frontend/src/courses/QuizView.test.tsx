import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  submitQuizResponses,
  type QuizQuestionResult,
  type QuizScore as ServerQuizScore,
} from '../api/courses';
import QuizView from './QuizView';
import { scoreQuiz, type Quiz, type QuizQuestion } from './quiz';

// Feature: luim-advisor-and-course-creation
// **Validates: Requirements 13.2, 13.5**

vi.mock('../api/courses', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/courses')>();
  return { ...actual, submitQuizResponses: vi.fn() };
});

vi.mock('./quiz', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./quiz')>();
  return { ...actual, scoreQuiz: vi.fn(actual.scoreQuiz) };
});

const submitMock = vi.mocked(submitQuizResponses);
const scoreQuizMock = vi.mocked(scoreQuiz);

const shortAnswer = 'Run docker ps -a. It shows stopped containers too.';
const reviewExplanation = 'Stopped containers are included when the -a flag is used.';

function question(overrides: Partial<QuizQuestion>): QuizQuestion {
  return {
    id: 'question-1',
    type: 'multiple_choice',
    kind: 'single',
    text: 'Which option is correct?',
    options: [
      { id: 'a', text: 'The correct choice' },
      { id: 'b', text: 'A distractor' },
    ],
    correctIds: [],
    correctOrder: [],
    acceptedAnswers: [],
    rubric: [],
    points: 1,
    ...overrides,
  };
}

const quiz: Quiz = {
  id: 's01-quiz',
  title: 'Docker basics',
  questions: [
    question({ id: 'choice-1' }),
    question({
      id: 'short-1',
      type: 'short_answer',
      kind: 'text',
      text: 'What command shows stopped containers too?',
      options: [],
    }),
  ],
};

const serverResults: QuizQuestionResult[] = [
  {
    question_id: 'choice-1',
    answered: true,
    correct: true,
    earned: 1,
    points: 1,
    needs_review: false,
    correct_answer: ['a'],
    explanation: 'The first option is correct.',
  },
  {
    question_id: 'short-1',
    answered: true,
    correct: false,
    earned: 0,
    points: 1,
    needs_review: false,
    // The server releases the short-answer reference answer only in the review response.
    correct_answer: [shortAnswer],
    explanation: reviewExplanation,
  },
];

const serverScore: ServerQuizScore = {
  quiz_id: 's01-quiz',
  earned: 1,
  total: 2,
  score: 0.5,
  passed: false,
  pass_threshold: 0.8,
  results: serverResults,
  unknown_question_ids: [],
};

describe('QuizView server-side grading', () => {
  beforeEach(() => {
    submitMock.mockReset();
    scoreQuizMock.mockClear();
  });

  it('submits responses, shows the server score and review data, and never grades locally', async () => {
    submitMock.mockResolvedValue(serverScore);
    const onSubmitted = vi.fn();
    render(<QuizView slug="docker" quizId="s01-quiz" quiz={quiz} onSubmitted={onSubmitted} />);

    // Review answers and explanations are not exposed before the server submission.
    expect(screen.queryByText(shortAnswer)).not.toBeInTheDocument();
    expect(screen.queryByText(reviewExplanation)).not.toBeInTheDocument();
    expect(screen.queryByText(/Quiz score:/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('radio', { name: 'The correct choice' }));
    fireEvent.change(screen.getByRole('textbox', { name: /What command shows stopped containers too/ }), {
      target: { value: 'docker ps' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Check answers' }));

    await waitFor(() => expect(submitMock).toHaveBeenCalledWith('docker', 's01-quiz', {
      'choice-1': ['a'],
      'short-1': 'docker ps',
    }));

    expect(scoreQuizMock).not.toHaveBeenCalled();
    expect(onSubmitted).toHaveBeenCalledWith(serverScore);
    expect(screen.getByText('Quiz score: 1 / 2 points (50%). Not passed yet (pass mark 80%).')).toBeInTheDocument();
    expect(screen.getByText('Correct.', { exact: true })).toBeInTheDocument();
    expect(screen.getByText('Not quite.', { exact: true })).toBeInTheDocument();
    expect(screen.getAllByText('The correct choice')).toHaveLength(2);
    expect(screen.getByText(shortAnswer)).toBeInTheDocument();
    expect(screen.getByText('The first option is correct.')).toBeInTheDocument();
    expect(screen.getByText(reviewExplanation)).toBeInTheDocument();
  });
});
