import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CSRF_HEADER, setAccessToken } from '../api/client';
import { FIRST_EVENT_TIMEOUT_MS, MESSAGES_PATH, sendMessage, type SendMessageHandlers } from './sse';

function sse(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${typeof data === 'string' ? data : JSON.stringify(data)}\n\n`;
}

/** A 200 response whose body streams `text` in byte chunks of `size`. */
function streamRes(text: string, size = Infinity): Response {
  const bytes = new TextEncoder().encode(text);
  const step = Number.isFinite(size) ? size : bytes.length || 1;
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (let i = 0; i < bytes.length; i += step) controller.enqueue(bytes.slice(i, i + step));
      controller.close();
    },
  });
  return { ok: true, status: 200, headers: new Headers({ 'Content-Type': 'text/event-stream' }), body } as Response;
}

function jsonRes(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return { ok: false, status, headers: new Headers(headers), body: null, text: async () => JSON.stringify(body) } as Response;
}

function handlers() {
  return {
    onMeta: vi.fn(),
    onToken: vi.fn(),
    onDone: vi.fn(),
    onFallback: vi.fn(),
    onError: vi.fn(),
  } satisfies Required<SendMessageHandlers>;
}

const DONE = {
  message: 'Pro costs £20 per month 🎉',
  actions: [{ id: 'open_pricing', label: 'See plans', route: '/pricing' }],
  sources: [{ kb_id: 'plan:pro-monthly', title: 'Pro monthly' }],
  account_facts: [],
  unknown: false,
};

const BODY =
  sse('meta', { conversation_id: 'c1', conversation_token: 'anon-tok' }) +
  sse('token', { text: 'Pro costs ' }) +
  sse('token', { text: '£20 🎉' }) +
  sse('done', JSON.stringify(DONE));

describe('sendMessage', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    setAccessToken('tok');
    Object.defineProperty(document, 'cookie', { configurable: true, get: () => '__Host-ddi_csrf=csrf123' });
  });

  afterEach(() => {
    setAccessToken(null);
    delete (document as unknown as Record<string, unknown>).cookie;
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('posts the message with auth, CSRF and credentials', async () => {
    fetchMock.mockResolvedValueOnce(streamRes(BODY));
    await sendMessage({ text: 'How much is Pro?', conversationId: 'c1', conversationToken: 'anon-tok' }, handlers());

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    const headers = new Headers(init.headers);
    expect(url).toBe(MESSAGES_PATH);
    expect(init.method).toBe('POST');
    expect(init.credentials).toBe('include');
    expect(headers.get('Accept')).toBe('text/event-stream');
    expect(headers.get('Authorization')).toBe('Bearer tok');
    expect(headers.get(CSRF_HEADER)).toBe('csrf123');
    expect(JSON.parse(init.body as string)).toEqual({
      message: 'How much is Pro?',
      conversation_id: 'c1',
      conversation_token: 'anon-tok',
    });
  });

  it.each([1, 2, 3, 7, 50])('parses events split across %i-byte chunks; done carries the final reply', async (size) => {
    fetchMock.mockResolvedValueOnce(streamRes(BODY, size));
    const h = handlers();
    await sendMessage({ text: 'hi' }, h);

    expect(h.onMeta).toHaveBeenCalledWith({ conversation_id: 'c1', conversation_token: 'anon-tok' });
    expect(h.onToken.mock.calls.map((c) => c[0]).join('')).toBe('Pro costs £20 🎉');
    expect(h.onDone).toHaveBeenCalledTimes(1);
    expect(h.onDone).toHaveBeenCalledWith({
      message: DONE.message,
      actions: DONE.actions,
      sources: DONE.sources,
      unknown: false,
    });
    expect(h.onFallback).not.toHaveBeenCalled();
    expect(h.onError).not.toHaveBeenCalled();
  });

  it('reports a fallback event', async () => {
    const fallback = { reason: 'parse_error', message: 'Sorry, I could not answer that.', actions: [{ id: 'contact_support', label: 'Contact support' }] };
    fetchMock.mockResolvedValueOnce(streamRes(sse('meta', { conversation_id: 'c2' }) + sse('fallback', fallback), 5));
    const h = handlers();
    await sendMessage({ text: 'hi' }, h);

    expect(h.onMeta).toHaveBeenCalledWith({ conversation_id: 'c2' });
    expect(h.onFallback).toHaveBeenCalledWith(fallback);
    expect(h.onDone).not.toHaveBeenCalled();
    expect(h.onError).not.toHaveBeenCalled();
  });

  it('parses the JSON error envelope of a refusal', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonRes(429, { error: 'assistant_rate_limited', message: 'Too many messages.', support_handoff: true, retry_after_s: 42 }, { 'Retry-After': '42' }),
    );
    const h = handlers();
    await sendMessage({ text: 'hi' }, h);

    const err = h.onError.mock.calls[0][0];
    expect(err).toMatchObject({ status: 429, code: 'assistant_rate_limited', message: 'Too many messages.', retryAfter: 42 });
    expect(h.onDone).not.toHaveBeenCalled();
  });

  it('times out when no event arrives within 30 s', async () => {
    vi.useFakeTimers();
    let signal: AbortSignal | undefined;
    fetchMock.mockImplementationOnce(
      (_url: string, init: RequestInit) =>
        new Promise((_resolve, reject) => {
          signal = init.signal ?? undefined;
          signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
        }),
    );
    const h = handlers();
    const done = sendMessage({ text: 'hi' }, h);

    await vi.advanceTimersByTimeAsync(FIRST_EVENT_TIMEOUT_MS - 1);
    expect(h.onError).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await done;

    expect(signal?.aborted).toBe(true);
    expect(h.onError).toHaveBeenCalledTimes(1);
    expect(h.onError.mock.calls[0][0]).toMatchObject({ code: 'timeout' });
  });

  it('stays silent when the caller aborts', async () => {
    const controller = new AbortController();
    fetchMock.mockImplementationOnce(
      (_url: string, init: RequestInit) =>
        new Promise((_resolve, reject) => {
          init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
        }),
    );
    const h = handlers();
    const done = sendMessage({ text: 'hi', signal: controller.signal }, h);
    controller.abort();
    await done;
    expect(h.onError).not.toHaveBeenCalled();
  });
});
