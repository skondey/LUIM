import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  submitPracticeExam,
  type PracticeExamQuestion,
  type PracticeExamResult,
  type PracticeExamRun,
} from '../../api/practiceExam';
import PracticeExamRunner from './PracticeExamRunner';

vi.mock('../../api/practiceExam', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/practiceExam')>();
  return { ...actual, submitPracticeExam: vi.fn() };
});

const submitMock = vi.mocked(submitPracticeExam);

const QUESTIONS: PracticeExamQuestion[] = [
  {
    id: 'q1',
    type: 'multiple_choice',
    select: 'single',
    prompt: 'What is the capital of France?',
    code: null,
    options: [
      { id: 'a', text: 'Paris' },
      { id: 'b', text: 'Lyon' },
    ],
  },
];

const PASSED: PracticeExamResult = {
  run_id: 'run-1',
  status: 'submitted',
  submitted_at: '2030-01-01T12:30:00Z',
  earned: 1,
  total: 1,
  score: 1,
  pass_mark: 0.75,
  passed: true,
  results: [
    {
      question_id: 'q1',
      answered: true,
      correct: true,
      earned: 1,
      points: 1,
      correct_answer: ['a'],
      explanation: 'Paris is the capital of France.',
    },
  ],
};

function makeRun(): PracticeExamRun {
  return {
    run_id: 'run-1',
    status: 'open',
    question_count: 1,
    pass_mark: 0.75,
    questions: QUESTIONS,
  };
}

beforeEach(() => submitMock.mockReset());
afterEach(() => vi.restoreAllMocks());

describe('PracticeExamRunner', () => {
  it('shows questions without a timer or countdown and announces the start once', () => {
    render(<PracticeExamRunner slug="docker" run={makeRun()} />);

    expect(screen.getByText('What is the capital of France?')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Paris' })).not.toBeChecked();
    expect(screen.getByRole('status')).toHaveTextContent('Exam started');
    expect(screen.queryByText(/time left|countdown|minutes|automatically/i)).not.toBeInTheDocument();
    expect(submitMock).not.toHaveBeenCalled();
  });

  it('submits answers through the client and renders the server result', async () => {
    submitMock.mockResolvedValue(PASSED);
    render(<PracticeExamRunner slug="docker" run={makeRun()} />);

    fireEvent.click(screen.getByRole('radio', { name: 'Paris' }));
    fireEvent.click(screen.getByRole('button', { name: 'Submit exam' }));

    await waitFor(() => expect(screen.getByText('You passed')).toBeInTheDocument());
    expect(submitMock).toHaveBeenCalledWith('docker', 'run-1', { q1: 'a' });
    expect(screen.getByText('Correct answer: Paris')).toBeInTheDocument();
    expect(screen.getByText('Paris is the capital of France.')).toBeInTheDocument();
  });

  it('shows a short-answer reference answer only in the submitted result', () => {
    const shortResult: PracticeExamResult = {
      ...PASSED,
      results: [
        {
          question_id: 'short-1',
          answered: true,
          correct: false,
          earned: 0,
          points: 1,
          correct_answer: null,
          explanation: 'The answer should mention the core concept.',
          reference_answer: 'A concise reference answer.',
        },
      ],
    };

    const submittedRun = { ...shortResult, status: 'submitted' as const };
    render(<PracticeExamRunner slug="docker" run={submittedRun} />);

    expect(screen.getByText('Reference answer:')).toBeInTheDocument();
    expect(screen.getByText('A concise reference answer.')).toBeInTheDocument();
    expect(screen.getByText('The answer should mention the core concept.')).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(submitMock).not.toHaveBeenCalled();
  });
});
