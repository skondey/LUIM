import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import type { ApiError } from '../api/client';
import { onSignOut } from '../auth/AuthContext';
import { sendMessage, type AssistantAction, type AssistantSource } from './sse';

/**
 * Assistant widget state (Req 24.6, 24.7, 27.9, 28.11).
 *
 * Mount above the router outlet so the panel and conversation survive route changes.
 * The conversation id and anonymous conversation token live in memory only: the
 * backend needs the token only to continue the conversation in this page session,
 * so a reload starts a new conversation. Everything is cleared on sign-out.
 */

export type AssistantMessageStatus = 'sent' | 'streaming' | 'done' | 'fallback';

export interface AssistantMessage {
  id: string;
  role: 'user' | 'assistant';
  text: string;
  actions?: AssistantAction[];
  sources?: AssistantSource[];
  status: AssistantMessageStatus;
}

export interface AssistantConversation {
  id: string | null;
  /** Anonymous conversation token (null for signed-in users); also needed by the Support_Handoff form. */
  token: string | null;
}

export interface AssistantContextValue {
  open: boolean;
  minimised: boolean;
  openPanel: () => void;
  closePanel: () => void;
  setMinimised: (minimised: boolean) => void;
  messages: AssistantMessage[];
  conversation: AssistantConversation;
  /** Text in the input; restored here when a send fails or times out. */
  draft: string;
  setDraft: (text: string) => void;
  /** True while a reply is streaming. */
  pending: boolean;
  /** Last send error (422/429/503/timeout/network); cleared on the next send. */
  error: ApiError | null;
  send: (text: string) => Promise<void>;
  /** Abort any reply and forget the conversation. */
  reset: () => void;
}

const AssistantContext = createContext<AssistantContextValue | null>(null);

const EMPTY_CONVERSATION: AssistantConversation = { id: null, token: null };

let nextId = 0;
const newId = () => `m${++nextId}`;

export function AssistantProvider({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const [minimised, setMinimised] = useState(false);
  const [messages, setMessages] = useState<AssistantMessage[]>([]);
  const [conversation, setConversation] = useState<AssistantConversation>(EMPTY_CONVERSATION);
  const [draft, setDraft] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  const conversationRef = useRef<AssistantConversation>(EMPTY_CONVERSATION);
  const abortRef = useRef<AbortController | null>(null);
  // Bumped by reset(); callbacks from an older generation are ignored.
  const generationRef = useRef(0);
  const pendingRef = useRef(false);

  const reset = useCallback(() => {
    generationRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    pendingRef.current = false;
    conversationRef.current = EMPTY_CONVERSATION;
    setConversation(EMPTY_CONVERSATION);
    setMessages([]);
    setDraft('');
    setPending(false);
    setError(null);
    setOpen(false);
    setMinimised(false);
  }, []);

  useEffect(() => onSignOut(reset), [reset]);
  useEffect(() => () => abortRef.current?.abort(), []);

  const send = useCallback(async (raw: string) => {
    const text = raw.trim();
    if (!text || pendingRef.current) return;
    const generation = generationRef.current;
    const live = () => generation === generationRef.current;
    const userId = newId();
    const replyId = newId();
    const patchReply = (patch: (m: AssistantMessage) => AssistantMessage) =>
      setMessages((list) => list.map((m) => (m.id === replyId ? patch(m) : m)));

    const controller = new AbortController();
    abortRef.current = controller;
    pendingRef.current = true;
    setPending(true);
    setError(null);
    setDraft('');
    setMessages((list) => [
      ...list,
      { id: userId, role: 'user', text, status: 'sent' },
      { id: replyId, role: 'assistant', text: '', status: 'streaming' },
    ]);

    const { id, token } = conversationRef.current;
    await sendMessage(
      { text, conversationId: id ?? undefined, conversationToken: token ?? undefined, signal: controller.signal },
      {
        onMeta: (meta) => {
          if (!live()) return;
          const next = { id: meta.conversation_id, token: meta.conversation_token ?? conversationRef.current.token };
          conversationRef.current = next;
          setConversation(next);
        },
        onToken: (piece) => {
          if (live()) patchReply((m) => ({ ...m, text: m.text + piece }));
        },
        onDone: (reply) => {
          if (!live()) return;
          patchReply((m) => ({
            ...m,
            text: reply.message,
            actions: reply.actions,
            sources: reply.sources,
            status: 'done',
          }));
        },
        onFallback: (fallback) => {
          if (!live()) return;
          patchReply((m) => ({ ...m, text: fallback.message, actions: fallback.actions, sources: [], status: 'fallback' }));
        },
        onError: (err) => {
          if (!live()) return;
          // Drop the unanswered turn and give the typed text back (Req 24.7).
          setMessages((list) => list.filter((m) => m.id !== userId && m.id !== replyId));
          setDraft((current) => current || text);
          setError(err);
        },
      },
    );

    if (live()) {
      if (abortRef.current === controller) abortRef.current = null;
      pendingRef.current = false;
      setPending(false);
    }
  }, []);

  const openPanel = useCallback(() => {
    setOpen(true);
    setMinimised(false);
  }, []);
  const closePanel = useCallback(() => setOpen(false), []);

  const value = useMemo<AssistantContextValue>(
    () => ({
      open,
      minimised,
      openPanel,
      closePanel,
      setMinimised,
      messages,
      conversation,
      draft,
      setDraft,
      pending,
      error,
      send,
      reset,
    }),
    [open, minimised, openPanel, closePanel, messages, conversation, draft, pending, error, send, reset],
  );

  return <AssistantContext.Provider value={value}>{children}</AssistantContext.Provider>;
}

export function useAssistant(): AssistantContextValue {
  const ctx = useContext(AssistantContext);
  if (!ctx) throw new Error('useAssistant must be used inside <AssistantProvider>');
  return ctx;
}
