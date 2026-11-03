import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/client';
import Assistant from './Assistant';
import { AssistantProvider } from './AssistantContext';
import { timeoutError, type AssistantReply, type SendMessageHandlers, type SendMessageInput } from './sse';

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

type Handler = (input: SendMessageInput, h: SendMessageHandlers) => Promise<void>;

function renderWidget() {
  return render(
    <MemoryRouter initialEntries={['/']}>
      <AssistantProvider>
        <Routes>
          <Route
            path="/"
            element={
              <>
                <h1>Home page</h1>
                <Link to="/catalogue">Go to catalogue</Link>
              </>
            }
          />
          <Route path="/catalogue" element={<h1>Catalogue page</h1>} />
          <Route path="/pricing" element={<h1>Pricing page</h1>} />
        </Routes>
        <Assistant />
      </AssistantProvider>
    </MemoryRouter>,
  );
}

function openAssistant() {
  const launcher = screen.getByRole('button', { name: 'Open help assistant' });
  launcher.focus();
  fireEvent.click(launcher);
  return { launcher, input: screen.getByRole('textbox', { name: 'Message' }) as HTMLTextAreaElement };
}

function typeAndSend(input: HTMLTextAreaElement, text: string) {
  fireEvent.change(input, { target: { value: text } });
  fireEvent.keyDown(input, { key: 'Enter' });
}

/** The next sendMessage call streams `tokens` and then finishes with `reply`. */
function replyWith(reply: Partial<AssistantReply> & { message: string }, tokens: string[] = [reply.message]) {
  sendMessageMock.mockImplementationOnce((async (_input, h) => {
    h.onMeta?.({ conversation_id: 'c1', conversation_token: 'anon-tok' });
    for (const t of tokens) h.onToken?.(t);
    h.onDone?.({ actions: [], sources: [], unknown: false, ...reply });
  }) as Handler);
}

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const fetchMock = vi.fn();

describe('Assistant widget', () => {
  beforeEach(() => {
    sendMessageMock.mockReset();
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('opens with focus on the input; Escape, close and minimise return focus to the launcher', () => {
    renderWidget();
    const launcher = screen.getByRole('button', { name: 'Open help assistant' });
    expect(launcher).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('region', { name: 'Help assistant' })).not.toBeInTheDocument();

    const { input } = openAssistant();
    const panel = screen.getByRole('region', { name: 'Help assistant' });
    expect(launcher).toHaveAttribute('aria-controls', panel.id);
    expect(launcher).toHaveAttribute('aria-expanded', 'true');
    expect(launcher).toHaveAccessibleName('Close help assistant');
    expect(input).toHaveFocus();
    expect(screen.getByRole('link', { name: 'privacy policy' })).toHaveAttribute('href', '/legal/privacy');
    expect(panel).toHaveTextContent('Replies are AI-generated');

    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByRole('region', { name: 'Help assistant' })).not.toBeInTheDocument();
    expect(launcher).toHaveFocus();
    expect(launcher).toHaveAttribute('aria-expanded', 'false');

    openAssistant();
    fireEvent.click(screen.getByRole('button', { name: 'Close panel' }));
    expect(screen.queryByRole('region', { name: 'Help assistant' })).not.toBeInTheDocument();
    expect(launcher).toHaveFocus();

    openAssistant();
    fireEvent.change(screen.getByRole('textbox', { name: 'Message' }), { target: { value: 'half typed' } });
    fireEvent.click(screen.getByRole('button', { name: 'Minimise help assistant' }));
    expect(screen.queryByRole('region', { name: 'Help assistant' })).not.toBeInTheDocument();
    expect(launcher).toHaveFocus();

    const reopened = openAssistant();
    expect(reopened.input).toHaveValue('half typed');
    expect(reopened.input).toHaveFocus();
  });

  it('sends on Enter but not on Shift+Enter, and announces the full reply once', async () => {
    renderWidget();
    const { input } = openAssistant();
    const status = screen.getByRole('status');
    const seen: string[] = [];
    const observer = new MutationObserver(() => seen.push(status.textContent ?? ''));
    observer.observe(status, { childList: true, characterData: true, subtree: true });

    let handlers: SendMessageHandlers = {};
    let finish: () => void = () => undefined;
    sendMessageMock.mockImplementationOnce(((_input, h) =>
      new Promise<void>((resolve) => {
        handlers = h;
        finish = resolve;
      })) as Handler);

    fireEvent.change(input, { target: { value: 'How much is Pro?' } });
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    expect(sendMessageMock).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(sendMessageMock).toHaveBeenCalledTimes(1);
    expect(sendMessageMock.mock.calls[0][0]).toMatchObject({ text: 'How much is Pro?' });

    await act(async () => {
      handlers.onMeta?.({ conversation_id: 'c1' });
      handlers.onToken?.('Pro costs ');
    });
    await act(async () => {
      handlers.onToken?.('£20 per month.');
    });
    expect(screen.getByText('Pro costs £20 per month.')).toBeInTheDocument();
    expect(status.textContent).toBe('');

    await act(async () => {
      handlers.onDone?.({ message: 'Pro costs £20 per month.', actions: [], sources: [], unknown: false });
      finish();
    });
    await waitFor(() => expect(status.textContent).toBe('Pro costs £20 per month.'));
    expect(input).toHaveFocus();

    // Later re-renders (typing, closing and reopening) do not announce it again.
    fireEvent.change(input, { target: { value: 'thanks' } });
    fireEvent.keyDown(input, { key: 'Escape' });
    openAssistant();
    await act(async () => {});
    observer.disconnect();
    expect(seen.filter(Boolean)).toEqual(['Pro costs £20 per month.']);
  });

  it('keeps the panel and conversation across route changes; actions navigate, sources are links', async () => {
    replyWith({
      message: 'See our plans.',
      actions: [
        { id: 'open_pricing', label: 'See plans', route: '/pricing' },
        { id: 'evil', label: 'Evil', route: 'https://evil.example/' },
      ],
      sources: [{ kb_id: 'plan:pro-monthly', title: 'Pro monthly', route: '/pricing' }],
    });
    renderWidget();
    const { input } = openAssistant();
    typeAndSend(input, 'What plans are there?');

    const action = await screen.findByRole('button', { name: 'See plans' });
    expect(screen.queryByRole('button', { name: 'Evil' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Pro monthly' })).toHaveAttribute('href', '/pricing');

    fireEvent.click(screen.getByRole('link', { name: 'Go to catalogue' }));
    expect(screen.getByRole('heading', { name: 'Catalogue page' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Help assistant' })).toBeInTheDocument();
    expect(screen.getByText('See our plans.')).toBeInTheDocument();

    fireEvent.click(action);
    expect(screen.getByRole('heading', { name: 'Pricing page' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Help assistant' })).toBeInTheDocument();
    expect(screen.getByText('What plans are there?')).toBeInTheDocument();
    expect(screen.getByText('See our plans.')).toBeInTheDocument();
  });

  it('clears the conversation on sign-out', async () => {
    replyWith({ message: 'Your balance is 40 credits.' });
    renderWidget();
    const { input } = openAssistant();
    typeAndSend(input, 'How many credits do I have?');
    await screen.findByText('Your balance is 40 credits.');
    fireEvent.change(input, { target: { value: 'unsent' } });

    act(() => {
      for (const cb of [...signOutListeners]) cb();
    });
    expect(screen.queryByRole('region', { name: 'Help assistant' })).not.toBeInTheDocument();

    const reopened = openAssistant();
    expect(screen.queryByText('Your balance is 40 credits.')).not.toBeInTheDocument();
    expect(screen.queryByText('How many credits do I have?')).not.toBeInTheDocument();
    expect(reopened.input).toHaveValue('');
  });

  it('restores the typed text after a timeout and offers support with consent unticked', async () => {
    sendMessageMock.mockImplementationOnce((async (_input, h) => {
      h.onError?.(timeoutError());
    }) as Handler);
    renderWidget();
    const { input, launcher } = openAssistant();
    typeAndSend(input, 'How do credits work?');

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('temporarily unavailable');
    expect(input).toHaveValue('How do credits work?');
    expect(launcher).toBeEnabled();

    fireEvent.click(screen.getByRole('button', { name: 'Contact support' }));
    expect(screen.getByRole('checkbox', { name: "Attach this conversation's transcript" })).not.toBeChecked();
  });

  it('shows the maximum length for a too-long message and keeps the text', async () => {
    sendMessageMock.mockImplementationOnce((async (_input, h) => {
      h.onError?.(
        new ApiError(422, 'Request failed', {
          error: 'message_too_long',
          message: 'Your message is too long. The maximum is 2000 characters.',
          max_chars: 2000,
        }),
      );
    }) as Handler);
    renderWidget();
    const { input } = openAssistant();
    typeAndSend(input, 'x'.repeat(2001));

    expect(await screen.findByRole('alert')).toHaveTextContent('The maximum is 2,000 characters.');
    expect(input).toHaveValue('x'.repeat(2001));
    expect(screen.queryByRole('button', { name: 'Contact support' })).not.toBeInTheDocument();
  });

  it('renders markup in user and assistant text literally', async () => {
    const userText = '<img src=x onerror="window.__xss=1">';
    const replyText = '<b>bold</b><img src=y onerror=alert(1)><script>alert(2)</script>';
    replyWith({ message: replyText });
    const { container } = renderWidget();
    const { input } = openAssistant();
    typeAndSend(input, userText);

    await waitFor(() => expect(screen.getAllByText(replyText).length).toBeGreaterThan(0));
    expect(screen.getByText(userText)).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('b')).toBeNull();
    expect(container.querySelector('script')).toBeNull();
    expect((window as unknown as Record<string, unknown>).__xss).toBeUndefined();
  });

  it('support form keeps its values on failure, then confirms the request', async () => {
    replyWith({ message: 'I do not know.', actions: [{ id: 'contact_support', label: 'Contact support' }] });
    renderWidget();
    const { input } = openAssistant();
    typeAndSend(input, 'Something odd');
    fireEvent.click(await screen.findByRole('button', { name: 'Contact support' }));

    const email = screen.getByLabelText('Your email');
    expect(email).toHaveFocus();
    const consent = screen.getByRole('checkbox', { name: "Attach this conversation's transcript" });
    expect(consent).not.toBeChecked();
    fireEvent.change(email, { target: { value: 'ana@example.com' } });
    fireEvent.change(screen.getByLabelText('How can we help?'), { target: { value: 'Please help' } });
    fireEvent.click(consent);

    fetchMock.mockResolvedValueOnce(res(503, { error: 'support_unavailable', message: 'Your request was not sent. Please try again.' }));
    fireEvent.click(screen.getByRole('button', { name: 'Send request' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Your request was not sent');
    expect(screen.getByLabelText('Your email')).toHaveValue('ana@example.com');
    expect(screen.getByLabelText('How can we help?')).toHaveValue('Please help');
    expect(screen.getByRole('checkbox', { name: "Attach this conversation's transcript" })).toBeChecked();

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/support');
    expect(JSON.parse(String(init.body))).toEqual({
      contact_email: 'ana@example.com',
      message: 'Please help',
      attach_transcript: true,
      conversation_id: 'c1',
      conversation_token: 'anon-tok',
    });

    fetchMock.mockResolvedValueOnce(
      res(201, { status: 'sent', message: 'Your request was sent. Our support team will reply by email.' }),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Send request' }));
    const sent = await screen.findByText('Your request was sent. Our support team will reply by email.');
    await waitFor(() => expect(sent).toHaveFocus());
  });
});
