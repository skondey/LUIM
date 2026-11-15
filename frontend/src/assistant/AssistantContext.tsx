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
import type { AdvisorBrief } from '../advisor/prefill';
import {
  sendMessage,
  type AdvisorSlot,
  type AssistantAction,
  type AssistantAdvisorReply,
  type AssistantSource,
} from './sse';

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
  advisor?: AssistantAdvisorReply;
  /** Brief snapshot used to build a recommendation's form handoff. */
  advisorBrief?: AdvisorBrief;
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
  /** The Course_Brief sent with the next advisor turn. */
  advisorBrief: AdvisorBrief;
  send: (text: string) => Promise<void>;
  /** Abort any reply and forget the conversation. */
  reset: () => void;
}

const AssistantContext = createContext<AssistantContextValue | null>(null);

const EMPTY_CONVERSATION: AssistantConversation = { id: null, token: null };

const EMPTY_ADVISOR_BRIEF: AdvisorBrief = {
  learning_topic: '',
  learning_reason: null,
  professional_goal: null,
  audience: null,
  goals: [],
  stated_options: {},
  offered_slugs: [],
};

const FIRST_ADVISOR_SLOT: AdvisorSlot = 'topic';

function copyBrief(brief: AdvisorBrief): AdvisorBrief {
  return {
    ...brief,
    stated_options: { ...brief.stated_options },
    goals: [...brief.goals],
    offered_slugs: [...brief.offered_slugs],
  };
}

function briefWithAnswer(brief: AdvisorBrief, slot: AdvisorSlot, answer: string): AdvisorBrief {
  const next = copyBrief(brief);
  if (slot === 'topic') next.learning_topic = answer;
  if (slot === 'reason') next.learning_reason = answer;
  if (slot === 'goal') {
    next.professional_goal = answer;
    if (next.goals.length === 0) next.goals = [answer];
  }
  return next;
}

function briefWithRecommendations(brief: AdvisorBrief, advisor: AssistantAdvisorReply): AdvisorBrief {
  const offered = new Set(brief.offered_slugs);
  for (const recommendation of advisor.recommendations) offered.add(recommendation.slug);
  return { ...copyBrief(brief), offered_slugs: [...offered] };
}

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
  const [advisorBrief, setAdvisorBrief] = useState<AdvisorBrief>(() => copyBrief(EMPTY_ADVISOR_BRIEF));

  const conversationRef = useRef<AssistantConversation>(EMPTY_CONVERSATION);
  const advisorBriefRef = useRef<AdvisorBrief>(copyBrief(EMPTY_ADVISOR_BRIEF));
  const advisorSlotRef = useRef<AdvisorSlot>(FIRST_ADVISOR_SLOT);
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
    advisorBriefRef.current = copyBrief(EMPTY_ADVISOR_BRIEF);
    advisorSlotRef.current = FIRST_ADVISOR_SLOT;
    setAdvisorBrief(copyBrief(EMPTY_ADVISOR_BRIEF));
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
    const previousBrief = advisorBriefRef.current;
    const previousSlot = advisorSlotRef.current;
    const requestBrief = briefWithAnswer(previousBrief, previousSlot, text);
    advisorBriefRef.current = requestBrief;
    setAdvisorBrief(requestBrief);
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
      {
        text,
        conversationId: id ?? undefined,
        conversationToken: token ?? undefined,
        advisor: { brief: requestBrief },
        signal: controller.signal,
      },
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
          const replyBrief = reply.advisor ? briefWithRecommendations(requestBrief, reply.advisor) : requestBrief;
          if (reply.advisor) advisorSlotRef.current = reply.advisor.next_slot;
          advisorBriefRef.current = replyBrief;
          setAdvisorBrief(replyBrief);
          patchReply((m) => ({
            ...m,
            text: reply.message,
            actions: reply.actions,
            sources: reply.sources,
            advisor: reply.advisor,
            advisorBrief: replyBrief,
            status: 'done',
          }));
        },
        onFallback: (fallback) => {
          if (!live()) return;
          advisorBriefRef.current = previousBrief;
          advisorSlotRef.current = previousSlot;
          setAdvisorBrief(previousBrief);
          patchReply((m) => ({
            ...m,
            text: fallback.message,
            actions: fallback.actions,
            sources: [],
            advisorBrief: previousBrief,
            status: 'fallback',
          }));
        },
        onError: (err) => {
          if (!live()) return;
          // Drop the unanswered turn and give the typed text back (Req 24.7).
          setMessages((list) => list.filter((m) => m.id !== userId && m.id !== replyId));
          advisorBriefRef.current = previousBrief;
          advisorSlotRef.current = previousSlot;
          setAdvisorBrief(previousBrief);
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
      advisorBrief,
      send,
      reset,
    }),
    [open, minimised, openPanel, closePanel, messages, conversation, draft, pending, error, advisorBrief, send, reset],
  );

  return <AssistantContext.Provider value={value}>{children}</AssistantContext.Provider>;
}

export function useAssistant(): AssistantContextValue {
  const ctx = useContext(AssistantContext);
  if (!ctx) throw new Error('useAssistant must be used inside <AssistantProvider>');
  return ctx;
}
