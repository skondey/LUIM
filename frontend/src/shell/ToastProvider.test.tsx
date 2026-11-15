import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TOAST_DURATION_MS, ToastProvider, useToast } from './ToastProvider';

function ShowButton({ message }: { message: string }) {
  const { show } = useToast();
  return (
    <button type="button" onClick={() => show(message)}>
      Show {message}
    </button>
  );
}

function renderToasts() {
  return render(
    <ToastProvider>
      <ShowButton message="Saved" />
      <ShowButton message="Second" />
    </ToastProvider>,
  );
}

function advance(ms: number) {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

describe('ToastProvider', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('keeps a message on screen for 3,200 ms from when it appears', () => {
    expect(TOAST_DURATION_MS).toBe(3200);
    renderToasts();

    fireEvent.click(screen.getByRole('button', { name: 'Show Saved' }));
    expect(screen.getByRole('status')).toHaveTextContent('Saved');

    advance(3199);
    expect(screen.getByRole('status')).toHaveTextContent('Saved');

    advance(1);
    expect(screen.getByRole('status')).not.toHaveTextContent('Saved');
  });

  it('replaces a message that is still up and restarts the 3,200 ms timer', () => {
    renderToasts();

    fireEvent.click(screen.getByRole('button', { name: 'Show Saved' }));
    advance(2000);
    fireEvent.click(screen.getByRole('button', { name: 'Show Second' }));

    expect(screen.getByRole('status')).toHaveTextContent('Second');
    expect(screen.getByRole('status')).not.toHaveTextContent('Saved');

    // The first timer would have ended at 3,200 ms. The replacement must still be visible then.
    advance(1200);
    expect(screen.getByRole('status')).toHaveTextContent('Second');

    // The replacement ends 3,200 ms after it appeared, which is 5,200 ms after the first message.
    advance(1999);
    expect(screen.getByRole('status')).toHaveTextContent('Second');
    advance(1);
    expect(screen.getByRole('status')).not.toHaveTextContent('Second');
  });

  it('keeps a live region for the messages in the document from the start', () => {
    renderToasts();
    const region = screen.getByRole('status');
    expect(region).toHaveAttribute('aria-live', 'polite');
    expect(region).toBeEmptyDOMElement();
  });
});
