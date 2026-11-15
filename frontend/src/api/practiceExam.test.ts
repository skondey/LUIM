import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setAccessToken } from './client';
import {
  PracticeExamError,
  reloadPracticeExam,
  startPracticeExam,
  submitPracticeExam,
  type PracticeExamResult,
  type PracticeExamRun,
} from './practiceExam';

function response(status: number, body: unknown): Response {
  return {
    status,
    ok: status >= 200 && status < 300,
    text: async () => JSON.stringify(body),
  } as Response;
}

const openRun: PracticeExamRun = {
  run_id: 'run/1',
  status: 'open',
  question_count: 20,
  pass_mark: 0.75,
  questions: [],
};

const submittedRun: PracticeExamResult = {
  run_id: 'run/1',
  status: 'submitted',
  submitted_at: '2030-01-01T00:00:00+00:00',
  earned: 1,
  total: 1,
  score: 1,
  pass_mark: 0.75,
  passed: true,
  results: [],
};

describe('practice exam API client', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    setAccessToken('test-token');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    setAccessToken(null);
  });

  it('starts a run with POST and returns learner-safe questions', async () => {
    fetchMock.mockResolvedValueOnce(response(201, openRun));

    await expect(startPracticeExam('course/name')).resolves.toEqual(openRun);

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/courses/course%2Fname/practice-exam/runs');
    expect(init.method).toBe('POST');
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer test-token');
  });

  it('reloads the server-owned open or submitted state without drawing locally', async () => {
    fetchMock.mockResolvedValueOnce(response(200, openRun)).mockResolvedValueOnce(response(200, submittedRun));

    await expect(reloadPracticeExam('course', 'run/1')).resolves.toEqual(openRun);
    await expect(reloadPracticeExam('course', 'run/1')).resolves.toEqual(submittedRun);

    expect(fetchMock.mock.calls[0][0]).toBe('/api/courses/course/practice-exam/runs/run%2F1');
    expect(fetchMock.mock.calls[1][0]).toBe('/api/courses/course/practice-exam/runs/run%2F1');
    expect(fetchMock.mock.calls[0][1]).toBeDefined();
  });

  it('submits answers to the server and returns its score and review', async () => {
    fetchMock.mockResolvedValueOnce(response(200, submittedRun));
    const answers = { q1: 'option-a', q2: ['item-2', 'item-1'] };

    await expect(submitPracticeExam('course', 'run-1', answers)).resolves.toEqual(submittedRun);

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/courses/course/practice-exam/runs/run-1/submission');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string)).toEqual({ answers });
  });

  it('maps the server conflict code to a typed practice-exam error', async () => {
    fetchMock.mockResolvedValueOnce(response(409, { error: 'exam_already_submitted', message: 'Already submitted.' }));

    const error = await startPracticeExam('course').catch((value: unknown) => value);
    expect(error).toBeInstanceOf(PracticeExamError);
    expect(error).toMatchObject({ code: 'exam_already_submitted', status: 409 });
  });
});
