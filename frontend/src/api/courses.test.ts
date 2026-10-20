import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setAuthTokenGetter } from './client';
import {
  approveRun,
  diffCourseMeta,
  generateCourse,
  getCourseMeta,
  getRun,
  runEventsUrl,
  updateCourse,
  type GenerateCourseRequest,
} from './courses';

describe('diffCourseMeta', () => {
  const original = { title: 'Docker', subtitle: 'Old', description: null, level: 'beginner', language: 'en' } as const;
  const edited = { title: 'Docker', subtitle: 'Old', description: '', level: 'beginner', language: 'en' };

  it('returns an empty object when nothing changed (whitespace ignored)', () => {
    expect(diffCourseMeta(original, { ...edited, title: ' Docker ' })).toEqual({});
  });

  it('includes only changed fields and maps cleared text to null', () => {
    expect(diffCourseMeta(original, { ...edited, subtitle: '  ', description: 'Hands-on', level: 'advanced' })).toEqual({
      subtitle: null,
      description: 'Hands-on',
      level: 'advanced',
    });
  });
});

function res(status: number, body: unknown) {
  return { status, ok: status >= 200 && status < 300, text: async () => JSON.stringify(body) } as Response;
}

describe('runEventsUrl', () => {
  it('uses ws:// on http pages and passes the token as a query param', () => {
    expect(runEventsUrl('abc', 't/k+n', { protocol: 'http:', host: 'localhost:5173' })).toBe(
      'ws://localhost:5173/api/runs/abc/events?token=t%2Fk%2Bn',
    );
  });

  it('uses wss:// on https pages and omits an empty token', () => {
    expect(runEventsUrl('a b', null, { protocol: 'https:', host: 'ddi.example.com' })).toBe(
      'wss://ddi.example.com/api/runs/a%20b/events',
    );
  });

  it('defaults to window.location', () => {
    expect(runEventsUrl('r1', 'x')).toBe(`ws://${window.location.host}/api/runs/r1/events?token=x`);
  });
});

describe('run API calls', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    setAuthTokenGetter(() => 'tok');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('generateCourse POSTs the request body as JSON with the bearer token', async () => {
    const reply = {
      run_id: 'r1',
      status: 'queued',
      mode: 'review',
      status_url: '/api/runs/r1',
      events_url: '/api/runs/r1/events',
    };
    fetchMock.mockResolvedValueOnce(res(202, reply));
    const body = { program: 'Medical Assistant', level: 'beginner', language: 'en', mode: 'review', cost_cap: 5 } as const;

    await expect(generateCourse(body)).resolves.toEqual(reply);

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/courses/generate');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string)).toEqual(body);
    const headers = new Headers(init.headers);
    expect(headers.get('Authorization')).toBe('Bearer tok');
    expect(headers.get('Content-Type')).toBe('application/json');
  });

  it('getRun normalises the decimal-string cost to a number', async () => {
    fetchMock.mockResolvedValueOnce(res(200, { id: 'r1', status: 'running', cost_usd: '1.25', logs: [] }));
    const run = await getRun('r1');
    expect(fetchMock.mock.calls[0][0]).toBe('/api/runs/r1');
    expect(run.cost_usd).toBe(1.25);
  });

  it('generateCourse sends the program options unchanged', async () => {
    fetchMock.mockResolvedValueOnce(res(202, { run_id: 'r2' }));
    const body: GenerateCourseRequest = {
      program: 'Docker',
      audience: 'Sysadmins',
      goals: ['Ship it'],
      focus_topics: ['Compose'],
      exclude_topics: ['Swarm'],
      include_quizzes: false,
      include_labs: true,
      demo_emphasis: 'balanced',
      visual_style: 'photo',
    };
    await generateCourse(body);
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(init.body as string)).toEqual(body);
  });

  it('updateCourse PATCHes only the given fields and getCourseMeta reads /meta', async () => {
    const meta = { slug: 'my-course', title: 'New', subtitle: null, description: null, level: 'advanced', language: 'en' };
    fetchMock.mockResolvedValueOnce(res(200, meta));
    await expect(updateCourse('my-course', { title: 'New', level: 'advanced' })).resolves.toEqual(meta);
    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/courses/my-course');
    expect(init.method).toBe('PATCH');
    expect(JSON.parse(init.body as string)).toEqual({ title: 'New', level: 'advanced' });

    fetchMock.mockResolvedValueOnce(res(200, meta));
    await getCourseMeta('my-course');
    expect(fetchMock.mock.calls[1][0]).toBe('/api/courses/my-course/meta');
  });

  it('approveRun POSTs to the approve endpoint', async () => {
    fetchMock.mockResolvedValueOnce(res(202, { run_id: 'r1', status: 'running', events_url: '/api/runs/r1/events' }));
    await approveRun('r1');
    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/runs/r1/approve');
    expect(init.method).toBe('POST');
  });
});
