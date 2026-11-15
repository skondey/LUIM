import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AssistantProvider } from '../../assistant/AssistantContext';
import type { SendMessageHandlers, SendMessageInput } from '../../assistant/sse';
import { BrandingContext, contextFrom } from '../../branding/brandingContext';
import { type BrandingSnapshot } from '../../branding/snapshot';
import { ShellContext, type ShellValue } from '../../shell/shellContext';
import AssistantView from './AssistantView';

const { sendMessageMock } = vi.hoisted(() => ({ sendMessageMock: vi.fn() }));

vi.mock('../../assistant/sse', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../assistant/sse')>()),
  sendMessage: sendMessageMock,
}));

const snapshot: BrandingSnapshot = {
  values: { assistant_name: 'Luim' },
  sources: {},
  locked_fields: [],
  replaced_colour_fields: [],
  version: 1,
  default_version: '',
};

const shell: ShellValue = {
  status: 'ready',
  email: 'ada@example.com',
  displayName: 'Ada Lovelace',
  displayNameStored: true,
  environment: null,
  allowed: [],
  latestRunId: null,
};

function renderAssistant() {
  return render(
    <BrandingContext.Provider value={contextFrom(snapshot, 'ready', { refresh: async () => undefined, applyEffective: () => false })}>
      <ShellContext.Provider value={shell}>
        <MemoryRouter>
          <AssistantProvider>
            <AssistantView />
          </AssistantProvider>
        </MemoryRouter>
      </ShellContext.Provider>
    </BrandingContext.Provider>,
  );
}

describe('AssistantView', () => {
  beforeEach(() => {
    sendMessageMock.mockReset();
  });

  it('shows the heading, the greeting, the input named after the Assistant and the placeholder', () => {
    renderAssistant();
    expect(screen.getByRole('heading', { level: 1, name: 'A question is a good beginning.' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Conversation with Luim' })).toBeInTheDocument();
    expect(screen.getByText(/^Hi Ada\. Ask about a topic/)).toBeInTheDocument();
    const input = screen.getByRole('textbox', { name: 'Message Luim' });
    expect(input).toHaveAttribute('placeholder', 'How do the labs work?');
    expect(input).not.toHaveFocus();
  });

  it('announces a finished reply once through the live region, after the streamed text', async () => {
    sendMessageMock.mockImplementationOnce(async (_input: SendMessageInput, h: SendMessageHandlers) => {
      // A real reply arrives after the sending state has rendered, so the stream is not finished synchronously.
      await new Promise((resolve) => setTimeout(resolve, 0));
      h.onMeta?.({ conversation_id: 'c1', conversation_token: 'tok' });
      h.onToken?.('Try the ');
      h.onToken?.('labs.');
      h.onDone?.({ message: 'Try the labs.', actions: [], sources: [], unknown: false });
    });
    renderAssistant();
    const input = screen.getByRole('textbox', { name: 'Message Luim' });
    fireEvent.change(input, { target: { value: 'How do the labs work?' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Try the labs.'));
    expect(screen.getByRole('status').textContent).toBe('Try the labs.');
    expect(sendMessageMock).toHaveBeenCalledTimes(1);
  });

  it('keeps each reply in the live region as one announcement, and does not repeat an earlier reply', async () => {
    const replyWith = (message: string) => async (_input: SendMessageInput, h: SendMessageHandlers) => {
      await new Promise((resolve) => setTimeout(resolve, 0));
      h.onMeta?.({ conversation_id: 'c1', conversation_token: 'tok' });
      h.onToken?.(message.slice(0, 4));
      h.onDone?.({ message, actions: [], sources: [], unknown: false });
    };
    sendMessageMock.mockImplementationOnce(replyWith('First reply.')).mockImplementationOnce(replyWith('Second reply.'));
    renderAssistant();
    const status = screen.getByRole('status');
    // Each change of the live region's text, in order. A repeated announcement shows as the same text twice in a row or as a second entry.
    const announced: string[] = [];
    const observer = new MutationObserver(() => {
      const text = status.textContent ?? '';
      if (announced[announced.length - 1] !== text) announced.push(text);
    });
    observer.observe(status, { childList: true, characterData: true, subtree: true });

    const input = screen.getByRole('textbox', { name: 'Message Luim' });
    fireEvent.change(input, { target: { value: 'first question' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(status).toHaveTextContent('First reply.'));

    fireEvent.change(input, { target: { value: 'second question' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(status).toHaveTextContent('Second reply.'));
    await waitFor(() => expect(sendMessageMock).toHaveBeenCalledTimes(2));
    observer.disconnect();

    expect(announced.filter((text) => text === 'First reply.')).toHaveLength(1);
    expect(announced.filter((text) => text === 'Second reply.')).toHaveLength(1);
    expect(status.textContent).toBe('Second reply.');
  });
});
