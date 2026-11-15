import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import Modal from './Modal';

const OPENER = 'Edit learning goal';
const DIALOG = 'Edit learning goal';

/** A page with one button that opens a Modal. `onClose` records every close request. */
function Page({ onClose }: { onClose: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        {OPENER}
      </button>
      <Modal
        open={open}
        title={DIALOG}
        onClose={() => {
          onClose();
          setOpen(false);
        }}
      >
        <label>
          Weekly goal
          <input />
        </label>
        <button type="button">Save goal</button>
      </Modal>
    </>
  );
}

function openDialog() {
  const opener = screen.getByRole('button', { name: OPENER });
  opener.focus();
  fireEvent.click(opener);
  return screen.getByRole('dialog', { name: DIALOG });
}

describe('Modal', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('moves focus to the first control of the dialog when it opens', () => {
    render(<Page onClose={vi.fn()} />);
    const dialog = openDialog();
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
    expect(within(dialog).getByRole('button', { name: `Close ${DIALOG}` })).toHaveFocus();
  });

  it('keeps Tab and Shift+Tab inside the dialog', () => {
    render(<Page onClose={vi.fn()} />);
    openDialog();
    const close = screen.getByRole('button', { name: `Close ${DIALOG}` });
    const save = screen.getByRole('button', { name: 'Save goal' });

    save.focus();
    fireEvent.keyDown(save, { key: 'Tab' });
    expect(close).toHaveFocus();

    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true });
    expect(save).toHaveFocus();
  });

  it('calls onClose on Escape and removes the dialog', () => {
    const onClose = vi.fn();
    render(<Page onClose={onClose} />);
    openDialog();

    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' });

    expect(onClose).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog', { name: DIALOG })).not.toBeInTheDocument();
  });

  it('calls onClose from the close control', () => {
    const onClose = vi.fn();
    render(<Page onClose={onClose} />);
    const dialog = openDialog();

    fireEvent.click(within(dialog).getByRole('button', { name: `Close ${DIALOG}` }));

    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('makes the page behind it inert while open and restores it on close', () => {
    const { container } = render(<Page onClose={vi.fn()} />);
    expect(container).not.toHaveAttribute('inert');

    openDialog();
    expect(container).toHaveAttribute('inert');

    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' });
    expect(container).not.toHaveAttribute('inert');
  });

  it('returns focus to the element that opened it when it closes', () => {
    // Browsers do not focus an element inside an inert subtree. jsdom does not enforce that rule,
    // so this test applies it to focus() calls. The opener sits in the page, which is inert while
    // the dialog is open.
    const realFocus = HTMLElement.prototype.focus;
    vi.spyOn(HTMLElement.prototype, 'focus').mockImplementation(function (this: HTMLElement, options) {
      if (this.closest('[inert]')) return;
      realFocus.call(this, options);
    });

    render(<Page onClose={vi.fn()} />);
    const opener = screen.getByRole('button', { name: OPENER });
    openDialog();

    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' });

    expect(opener).toHaveFocus();
  });
});
