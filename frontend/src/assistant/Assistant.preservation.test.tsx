// Preservation tests, spec author-voice-and-video-quality-fix, Property 2 (bugfix.md 3.22).
//
// While the Assistant panel is OPEN, the C7 fix must keep today's behaviour:
// - non-modal: role "region" (not a dialog), no aria-modal, the page stays reachable and focusable;
// - the launcher stays the same fixed bottom-right button (fixed bottom-4 right-4);
// - the conversation survives route changes, minimise/restore and close/reopen;
// - each finished reply is announced once in the polite live region;
// - sign-out clears the conversation and the draft.
//
// jsdom loads no CSS, so these tests assert behaviour and attributes, never computed display.
// Observed on the unfixed code (read, not run): Assistant.tsx, Panel.tsx, Launcher.tsx and
// AssistantContext.tsx; the panel stays mounted when closed (hidden attribute), the
// conversation lives in AssistantProvider above the routes, and reset() runs on sign-out.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import fc from 'fast-check';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import Assistant from './Assistant';
import { AssistantProvider } from './AssistantContext';
import type { SendMessageHandlers, SendMessageInput } from './sse';

const { sendMessageMock, signOutListeners } = vi.hoisted(() => ({
  sendMessageMock: vi.fn(),
  signOutListeners: new Set<() => void>(),
}));

vi.mock('./sse', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./sse')>()),
  sendMessage: sendMessageMock,
}));

// Stand-in for the AuthContext sign-out emitter so a test can fire "signed out".
vi.mock('../auth/AuthContext', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../auth/AuthContext')>()),
  onSignOut: (cb: () => void) => {
    signOutListeners.add(cb);
    return () => {
      signOutListeners.delete(cb);
    };
  },
}));

interface PendingCall {
  input: SendMessageInput;
  handlers: SendMessageHandlers;
  resolve: () => void;
}

let calls: PendingCall[] = [];

const PAGES = [
  { path: '/', link: 'Home', heading: 'Home page' },
  { path: '/catalogue', link: 'Catalogue', heading: 'Catalogue page' },
  { path: '/pricing', link: 'Pricing', heading: 'Pricing page' },
] as const;

function renderWidget() {
  return render(
    <MemoryRouter initialEntries={['/']}>
      <AssistantProvider>
        <nav aria-label="Site">
          {PAGES.map((p) => (
            <Link key={p.path} to={p.path}>
              {p.link}
            </Link>
          ))}
        </nav>
        <Routes>
          {PAGES.map((p) => (
            <Route key={p.path} path={p.path} element={<h1>{p.heading}</h1>} />
          ))}
        </Routes>
        <Assistant />
      </AssistantProvider>
    </MemoryRouter>,
  );
}

function launcher(): HTMLButtonElement {
  const el = document.querySelector('button[aria-controls]');
  expect(el).not.toBeNull();
  return el as HTMLButtonElement;
}

function panel(): HTMLElement {
  return screen.getByRole('region', { name: 'Help assistant' });
}

function conversation(): HTMLElement {
  return within(panel()).getByRole('list', { name: 'Conversation' });
}

function open() {
  fireEvent.click(screen.getByRole('button', { name: 'Open help assistant' }));
}

/** Type and send `question`; the reply stays pending until `finish`. */
async function ask(question: string) {
  const input = within(panel()).getByRole('textbox', { name: 'Message' });
  fireEvent.change(input, { target: { value: question } });
  fireEvent.keyDown(input, { key: 'Enter' });
  await act(async () => {});
}

async function finish(reply: string) {
  const call = calls.shift();
  expect(call).toBeDefined();
  await act(async () => {
    call?.handlers.onMeta?.({ conversation_id: 'c1' });
    call?.handlers.onToken?.(reply);
    call?.handlers.onDone?.({ message: reply, actions: [], sources: [], unknown: false });
    call?.resolve();
  });
}

/** Texts appear in this order in the conversation list. */
function expectInOrder(texts: string[]) {
  const all = conversation().textContent ?? '';
  let from = 0;
  for (const t of texts) {
    const at = all.indexOf(t, from);
    expect(at, `"${t}" missing from the conversation`).toBeGreaterThanOrEqual(0);
    from = at + t.length;
  }
}

function expectOpenAndNonModal(button: HTMLButtonElement) {
  const region = panel();
  expect(region).toHaveAttribute('role', 'region');
  expect(region).not.toHaveAttribute('aria-modal');
  expect(document.querySelector('[aria-modal="true"]')).toBeNull();
  expect(screen.queryByRole('dialog')).toBeNull();
  // The page behind the panel is still in the accessibility tree and takes focus.
  const nav = screen.getByRole('navigation', { name: 'Site' });
  expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument();
  const pageLink = within(nav).getByRole('link', { name: 'Pricing' });
  pageLink.focus();
  expect(document.activeElement).toBe(pageLink);
  // Same launcher element, same fixed bottom-right position classes.
  expect(launcher()).toBe(button);
  for (const cls of ['fixed', 'bottom-4', 'right-4']) expect(button.classList.contains(cls)).toBe(true);
  expect(button).toHaveAttribute('aria-expanded', 'true');
  expect(button).toHaveAttribute('aria-controls', region.id);
}

type Op =
  | { kind: 'nav'; page: number }
  | { kind: 'send'; question: string; reply: string }
  | { kind: 'minimiseRestore' }
  | { kind: 'closeReopen' };

const word = fc.constantFrom('docker', 'plans', 'credits', 'voice', 'account', 'privacy', 'courses');
const question = fc.array(word, { minLength: 1, maxLength: 4 }).map((w) => `Question about ${w.join(' ')}?`);
const reply = fc.array(word, { minLength: 1, maxLength: 4 }).map((w) => `Answer: ${w.join(' ')}.`);
const op: fc.Arbitrary<Op> = fc.oneof(
  fc.record({ kind: fc.constant('nav' as const), page: fc.integer({ min: 0, max: PAGES.length - 1 }) }),
  fc.record({ kind: fc.constant('send' as const), question, reply }),
  fc.constant({ kind: 'minimiseRestore' as const }),
  fc.constant({ kind: 'closeReopen' as const }),
);

describe('Assistant open-state preservation', () => {
  beforeEach(() => {
    calls = [];
    sendMessageMock.mockReset();
    sendMessageMock.mockImplementation(
      (input: SendMessageInput, handlers: SendMessageHandlers) =>
        new Promise<void>((resolve) => {
          calls.push({ input, handlers, resolve });
        }),
    );
  });

  afterEach(() => {
    cleanup();
  });

  /** **Validates: Requirements 3.22** */
  it(
    'stays non-modal, keeps the launcher and the conversation, and announces each reply once',
    async () => {
      await fc.assert(
        fc.asyncProperty(fc.array(op, { minLength: 1, maxLength: 6 }), async (ops) => {
          calls = [];
          renderWidget();
          try {
            const button = launcher();
            expect(button).toHaveAttribute('aria-expanded', 'false');
            open();
            const status = within(panel()).getByRole('status');
            const seen: string[] = [];
            const observer = new MutationObserver(() => seen.push(status.textContent ?? ''));
            observer.observe(status, { childList: true, characterData: true, subtree: true });
            const said: string[] = [];
            const replies: string[] = [];

            for (const o of ops) {
              if (o.kind === 'nav') {
                fireEvent.click(within(screen.getByRole('navigation', { name: 'Site' })).getByRole('link', { name: PAGES[o.page].link }));
                expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(PAGES[o.page].heading);
              } else if (o.kind === 'send') {
                await ask(o.question);
                await finish(o.reply);
                await waitFor(() => expect(status.textContent).toBe(o.reply));
                said.push(o.question, o.reply);
                replies.push(o.reply);
              } else if (o.kind === 'minimiseRestore') {
                fireEvent.click(within(panel()).getByRole('button', { name: 'Minimise help assistant' }));
                open();
              } else {
                fireEvent.click(within(panel()).getByRole('button', { name: 'Close panel' }));
                open();
              }
              expectOpenAndNonModal(button);
              expectInOrder(said);
            }

            await act(async () => {});
            observer.disconnect();
            expect(seen.filter(Boolean)).toEqual(replies);
          } finally {
            cleanup();
          }
        }),
        { numRuns: 12 },
      );
    },
    60_000,
  );

  /** **Validates: Requirements 3.22** */
  it(
    'clears the conversation and the draft on sign-out',
    async () => {
      await fc.assert(
        fc.asyncProperty(
          fc.array(fc.tuple(question, reply), { minLength: 1, maxLength: 3 }),
          fc.string({ maxLength: 20 }),
          async (turns, draft) => {
            calls = [];
            renderWidget();
            try {
              open();
              for (const [q, r] of turns) {
                await ask(q);
                await finish(r);
              }
              expectInOrder(turns.flat());
              fireEvent.change(within(panel()).getByRole('textbox', { name: 'Message' }), { target: { value: draft } });

              act(() => {
                for (const cb of [...signOutListeners]) cb();
              });
              expect(launcher()).toHaveAttribute('aria-expanded', 'false');

              open();
              const list = conversation();
              for (const [q, r] of turns) {
                expect(within(list).queryAllByText(q)).toHaveLength(0);
                expect(within(list).queryAllByText(r)).toHaveLength(0);
              }
              expect(within(panel()).getByRole('textbox', { name: 'Message' })).toHaveValue('');
            } finally {
              cleanup();
            }
          },
        ),
        { numRuns: 10 },
      );
    },
    60_000,
  );
});
