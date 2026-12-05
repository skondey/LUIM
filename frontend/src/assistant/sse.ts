/**
 * Streaming client for `POST /api/assistant/messages` (luim/api/routers/assistant.py).
 *
 * The reply is a `text/event-stream` of `meta`, `token`*, then `done` or `fallback`
 * (luim/assistant/service.py). Refusals before streaming are JSON envelopes:
 * 422 (empty / too long), 429 (rate limit or cost cap, `Retry-After`) and 503
 * `assistant_unavailable`; they reach `onError` as an {@link ApiError}.
 *
 * If no event arrives within {@link FIRST_EVENT_TIMEOUT_MS} the request is aborted
 * and `onError` gets an ApiError with code `timeout` (Req 24.7).
 */
import { ApiError, CSRF_HEADER, getAccessToken, readCsrfToken } from '../api/client';
import { apiUrl } from '../api/origin';
import type { AdvisorBrief, AdvisorRecommendation } from '../advisor/prefill';

export const MESSAGES_PATH = '/api/assistant/messages';
export const FIRST_EVENT_TIMEOUT_MS = 30_000;

export interface AssistantAction {
  id: string;
  label: string;
  route?: string;
}

export interface AssistantSource {
  kb_id: string;
  title?: string;
  route?: string;
}

export type AdvisorSlot = 'topic' | 'reason' | 'goal' | null;

/** Advisor metadata attached to a completed assistant reply. */
export interface AssistantAdvisorReply {
  next_slot: AdvisorSlot;
  question: string | null;
  recommendations: AdvisorRecommendation[];
}

/** Printed Assistant_Response carried by the `done` event. */
export interface AssistantReply {
  message: string;
  actions: AssistantAction[];
  sources: AssistantSource[];
  unknown: boolean;
  advisor?: AssistantAdvisorReply;
}

export interface MetaEvent {
  conversation_id: string;
  /** Only for a new anonymous conversation; send it back with later messages. */
  conversation_token?: string;
}

export interface FallbackEvent {
  reason: string;
  message: string;
  actions: AssistantAction[];
}

export interface SendMessageInput {
  text: string;
  conversationId?: string;
  conversationToken?: string;
  /** The current Course_Brief is sent in the existing assistant request, never in the URL. */
  advisor?: { brief: AdvisorBrief };
  signal?: AbortSignal;
}

export interface SendMessageHandlers {
  onMeta?: (meta: MetaEvent) => void;
  onToken?: (text: string) => void;
  onDone?: (reply: AssistantReply) => void;
  onFallback?: (fallback: FallbackEvent) => void;
  onError?: (error: ApiError) => void;
}

export interface SseEvent {
  event: string;
  data: string;
}

/** Incremental SSE parser: feed decoded text; complete events are returned, partial ones kept. */
export function createSseParser(): { push: (chunk: string) => SseEvent[]; flush: () => SseEvent[] } {
  let buffer = '';

  const parseBlock = (block: string): SseEvent | null => {
    let event = 'message';
    const data: string[] = [];
    for (const line of block.split('\n')) {
      if (!line || line.startsWith(':')) continue;
      const colon = line.indexOf(':');
      const field = colon < 0 ? line : line.slice(0, colon);
      let value = colon < 0 ? '' : line.slice(colon + 1);
      if (value.startsWith(' ')) value = value.slice(1);
      if (field === 'event') event = value;
      else if (field === 'data') data.push(value);
    }
    return data.length ? { event, data: data.join('\n') } : null;
  };

  const drain = (final: boolean): SseEvent[] => {
    const out: SseEvent[] = [];
    let end: number;
    while ((end = buffer.indexOf('\n\n')) >= 0) {
      const ev = parseBlock(buffer.slice(0, end));
      buffer = buffer.slice(end + 2);
      if (ev) out.push(ev);
    }
    if (final && buffer.trim()) {
      const ev = parseBlock(buffer);
      buffer = '';
      if (ev) out.push(ev);
    }
    return out;
  };

  return {
    push(chunk) {
      buffer += chunk.replace(/\r\n?/g, '\n');
      return drain(false);
    },
    flush: () => drain(true),
  };
}

function asObject(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function str(value: unknown): string | undefined {
  return typeof value === 'string' && value ? value : undefined;
}

function toActions(value: unknown): AssistantAction[] {
  if (!Array.isArray(value)) return [];
  const out: AssistantAction[] = [];
  for (const item of value) {
    const o = asObject(item);
    const id = str(o.id);
    const label = str(o.label);
    if (!id || !label) continue;
    const route = str(o.route);
    out.push(route ? { id, label, route } : { id, label });
  }
  return out;
}

function toSources(value: unknown): AssistantSource[] {
  if (!Array.isArray(value)) return [];
  const out: AssistantSource[] = [];
  for (const item of value) {
    const o = asObject(item);
    const kbId = str(o.kb_id);
    if (!kbId) continue;
    const src: AssistantSource = { kb_id: kbId };
    const title = str(o.title);
    const route = str(o.route);
    if (title) src.title = title;
    if (route) src.route = route;
    out.push(src);
  }
  return out;
}

function toAdvisor(value: unknown): AssistantAdvisorReply | undefined {
  const o = asObject(value);
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  const rawSlot = o.next_slot;
  const next_slot: AdvisorSlot = rawSlot === 'topic' || rawSlot === 'reason' || rawSlot === 'goal' ? rawSlot : null;
  const recommendations: AdvisorRecommendation[] = [];
  if (Array.isArray(o.recommendations)) {
    for (const item of o.recommendations) {
      const recommendation = asObject(item);
      const slug = str(recommendation.slug);
      const title = str(recommendation.title);
      const reason = str(recommendation.reason);
      if (slug && title && reason) recommendations.push({ slug, title, reason });
    }
  }
  const question = typeof o.question === 'string' ? o.question : null;
  return { next_slot, question, recommendations };
}

function protocolError(message: string): ApiError {
  return new ApiError(0, message, { error: 'stream_error', message });
}

export function timeoutError(): ApiError {
  const message = 'The assistant did not respond in time. Please try again.';
  return new ApiError(0, message, { error: 'timeout', message });
}

async function readJson(response: Response): Promise<unknown> {
  try {
    const text = await response.text();
    return text ? JSON.parse(text) : null;
  } catch {
    return null;
  }
}

/**
 * Send one message and stream the reply into `handlers`.
 * Exactly one of `onDone`, `onFallback` or `onError` is called, unless `signal` aborts first.
 */
export async function sendMessage(input: SendMessageInput, handlers: SendMessageHandlers): Promise<void> {
  const controller = new AbortController();
  const external = input.signal;
  const onExternalAbort = () => controller.abort();
  if (external) {
    if (external.aborted) return;
    external.addEventListener('abort', onExternalAbort, { once: true });
  }

  let finished = false;
  const fail = (error: ApiError) => {
    if (finished) return;
    finished = true;
    handlers.onError?.(error);
  };
  // An abort is either the timeout (reported by the timer) or the caller (stays silent).
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined = setTimeout(() => {
    timer = undefined;
    fail(timeoutError());
    controller.abort();
    void reader?.cancel().catch(() => undefined);
  }, FIRST_EVENT_TIMEOUT_MS);
  const clearTimer = () => {
    if (timer !== undefined) clearTimeout(timer);
    timer = undefined;
  };

  const headers = new Headers({ Accept: 'text/event-stream', 'Content-Type': 'application/json' });
  const token = getAccessToken();
  if (token) headers.set('Authorization', `Bearer ${token}`);
  const csrf = readCsrfToken();
  if (csrf) headers.set(CSRF_HEADER, csrf);

  const body: Record<string, unknown> = { message: input.text };
  if (input.conversationId) body.conversation_id = input.conversationId;
  if (input.conversationToken) body.conversation_token = input.conversationToken;
  if (input.advisor) body.advisor = input.advisor;

  try {
    let response: Response;
    try {
      response = await fetch(apiUrl(MESSAGES_PATH), {
        method: 'POST',
        headers,
        body: JSON.stringify(body),
        credentials: 'include',
        signal: controller.signal,
      });
    } catch {
      if (!controller.signal.aborted) fail(new ApiError(0, 'Could not reach the assistant.'));
      return;
    }

    if (!response.ok) {
      clearTimer();
      const errBody = await readJson(response);
      const retry = response.headers?.get?.('Retry-After') ?? null;
      fail(new ApiError(response.status, `Request failed with status ${response.status}`, errBody, retry));
      return;
    }
    if (!response.body) {
      fail(protocolError('The assistant reply was empty.'));
      return;
    }

    if (finished) return;
    const activeReader = response.body.getReader();
    reader = activeReader;
    const decoder = new TextDecoder();
    const parser = createSseParser();

    const handle = (ev: SseEvent): boolean => {
      if (finished) return true;
      clearTimer();
      let data: unknown;
      try {
        data = JSON.parse(ev.data);
      } catch {
        fail(protocolError('The assistant sent an unreadable reply.'));
        return true;
      }
      const o = asObject(data);
      switch (ev.event) {
        case 'meta': {
          const id = str(o.conversation_id);
          if (id) {
            const meta: MetaEvent = { conversation_id: id };
            const tok = str(o.conversation_token);
            if (tok) meta.conversation_token = tok;
            handlers.onMeta?.(meta);
          }
          return false;
        }
        case 'token': {
          const text = typeof o.text === 'string' ? o.text : '';
          if (text) handlers.onToken?.(text);
          return false;
        }
        case 'done': {
          if (finished) return true;
          finished = true;
          const advisor = toAdvisor(o.advisor);
          handlers.onDone?.({
            message: typeof o.message === 'string' ? o.message : '',
            actions: toActions(o.actions),
            sources: toSources(o.sources),
            unknown: o.unknown === true,
            ...(advisor ? { advisor } : {}),
          });
          return true;
        }
        case 'fallback': {
          if (finished) return true;
          finished = true;
          handlers.onFallback?.({
            reason: str(o.reason) ?? 'unknown',
            message: str(o.message) ?? '',
            actions: toActions(o.actions),
          });
          return true;
        }
        default:
          return false;
      }
    };

    try {
      for (;;) {
        const { value, done } = await activeReader.read();
        const events = done
          ? [...parser.push(decoder.decode()), ...parser.flush()]
          : parser.push(decoder.decode(value, { stream: true }));
        for (const ev of events) {
          if (handle(ev)) {
            void activeReader.cancel().catch(() => undefined);
            return;
          }
        }
        if (done) break;
      }
    } catch {
      if (!controller.signal.aborted) fail(protocolError('The assistant reply was interrupted.'));
      return;
    }
    fail(protocolError('The assistant reply ended early.'));
  } finally {
    clearTimer();
    external?.removeEventListener('abort', onExternalAbort);
  }
}
