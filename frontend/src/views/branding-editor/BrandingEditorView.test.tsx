import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { PUBLIC_FIELDS } from '../../branding/resolve';
import { VALUE_FIELDS } from '../../branding/fields';
import { type BrandingSnapshot, snapshotToBody } from '../../branding/snapshot';
import { testDefaultSnapshot } from '../../test/defaultFixture';
import * as api from './brandingApi';
import BrandingEditorView from './BrandingEditorView';

// The shipped Default_Branding keeps icon_owner empty until the operator sets it, so the bundled
// Default is not usable in tests. The fixture is the real file with only icon_owner filled in.
vi.mock('../../branding/bundled', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../branding/bundled')>();
  const { testDefaultSnapshot: fixture } = await import('../../test/defaultFixture');
  return { ...actual, bundledDefault: () => fixture() };
});

vi.mock('../../auth/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../auth/AuthContext')>();
  return {
    ...actual,
    useAuth: () => ({ user: { id: 'user-1', email: 'learner@example.test', role: 'student' } }),
  };
});

vi.mock('./brandingApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./brandingApi')>();
  return {
    ...actual,
    readEffective: vi.fn(),
    readPublic: vi.fn(),
    readAdmin: vi.fn(),
    saveMine: vi.fn(),
    resetMine: vi.fn(),
    saveAdmin: vi.fn(),
    resetAdmin: vi.fn(),
    uploadMine: vi.fn(),
    uploadAdmin: vi.fn(),
  };
});

function requiredDefaults(): BrandingSnapshot {
  const snapshot = testDefaultSnapshot();
  if (snapshot === null) throw new Error('the Default_Branding fixture must pass its checks');
  return snapshot;
}

const defaults = requiredDefaults();

/** A server-shaped `GET /api/branding/effective` body with the defaults in effect. */
function effectiveBody(version = 3, locked: string[] = []) {
  return { ...snapshotToBody({ ...defaults, version, locked_fields: locked }), override: {} };
}

/** A server-shaped `GET /api/branding/public` body. */
function publicBody() {
  return { fields: Object.fromEntries(PUBLIC_FIELDS.map((name) => [name, defaults.values[name]])) };
}

/** A server-shaped `GET /api/admin/branding` body with no Org value set. */
function adminBody(version = 1) {
  return {
    fields: Object.fromEntries(VALUE_FIELDS.map((name) => [name, { unset: true }])),
    locked_fields: [],
    version,
    replaced_colour_fields: [],
  };
}

async function renderUser() {
  render(<BrandingEditorView mode="user" />);
  return screen.findByRole('heading', { level: 1, name: 'Branding' });
}

describe('BrandingEditorView', () => {
  beforeEach(() => {
    vi.mocked(api.readEffective).mockResolvedValue(effectiveBody());
    vi.mocked(api.readPublic).mockResolvedValue(publicBody());
    vi.mocked(api.readAdmin).mockResolvedValue(adminBody());
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
  });

  it('shows the user sections and source labels, and no Admin-only fields', async () => {
    await renderUser();
    for (const title of ['Identity', 'Colours', 'Fonts', 'Home content', 'Inspiration topics', 'Quote']) {
      expect(screen.getByRole('heading', { level: 2, name: title })).toBeInTheDocument();
    }
    expect(screen.queryByRole('heading', { level: 2, name: 'Locks' })).toBeNull();
    expect(screen.queryByLabelText('Assistant name')).toBeNull();
    expect(screen.getAllByText('Default branding').length).toBeGreaterThan(0);
  });

  it('labels a field the organisation set with the Organisation source', async () => {
    const body = effectiveBody() as unknown as { fields: Record<string, { value: unknown; source: string }> };
    vi.mocked(api.readEffective).mockResolvedValue({
      ...body,
      fields: { ...body.fields, product_name: { ...body.fields.product_name, source: 'org' } },
    });
    await renderUser();
    expect(await screen.findByText('Organisation')).toBeInTheDocument();
    expect(screen.getAllByText('Default branding').length).toBeGreaterThan(0);
  });

  it('keeps Save disabled until the edits are valid, and names a failing Contrast_Pair', async () => {
    await renderUser();
    const save = await screen.findByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();

    const productName = screen.getByLabelText('Product name');
    fireEvent.change(productName, { target: { value: '' } });
    expect(screen.getByText('Must be at least 1 characters.')).toBeInTheDocument();
    expect(save).toBeDisabled();

    fireEvent.change(productName, { target: { value: 'Acme' } });
    expect(save).toBeEnabled();

    // Text the same colour as the background has a ratio of 1:1, far below 4.5:1.
    fireEvent.change(screen.getByLabelText('Text'), { target: { value: String(defaults.values.background) } });
    expect(save).toBeDisabled();
    expect(
      screen.getAllByText(/^Text on Background is \d+\.\d{2}:1\. It needs at least 4\.5:1\.$/).length,
    ).toBeGreaterThan(0);
  });

  it('confirms a reset in a dialog, and cancelling leaves the stored branding unchanged', async () => {
    await renderUser();
    fireEvent.click(screen.getByRole('button', { name: 'Reset to organisation branding' }));
    const dialog = await screen.findByRole('dialog', { name: 'Reset to organisation branding' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(api.resetMine).not.toHaveBeenCalled();
  });

  it('sends the reset only after the dialog is confirmed, with the stored version', async () => {
    vi.mocked(api.resetMine).mockResolvedValue(effectiveBody(4));
    await renderUser();
    fireEvent.click(screen.getByRole('button', { name: 'Reset to organisation branding' }));
    const dialog = await screen.findByRole('dialog', { name: 'Reset to organisation branding' });
    expect(api.resetMine).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Reset' }));
    await waitFor(() => expect(api.resetMine).toHaveBeenCalledWith(3));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('shows the conflict on a 409, reloads the stored version and keeps the edits', async () => {
    vi.mocked(api.saveMine).mockRejectedValue(
      new ApiError(409, 'conflict', { error: 'version_conflict', message: 'changed', current_version: 4 }),
    );
    await renderUser();
    fireEvent.change(screen.getByLabelText('Product name'), { target: { value: 'Acme' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByText(/changed somewhere else/)).toBeInTheDocument();
    await waitFor(() => expect(api.readEffective).toHaveBeenCalledTimes(2));
    expect(api.saveMine).toHaveBeenCalledWith(3, { product_name: 'Acme' });
    expect(screen.getByLabelText('Product name')).toHaveValue('Acme');
  });

  it('names each failing field and pair when the server rejects a save with a 422', async () => {
    vi.mocked(api.saveMine).mockRejectedValue(
      new ApiError(422, 'invalid', {
        error: 'invalid_input',
        message: 'invalid',
        fields: [{ name: 'product_name', rule: 'too_short', message: 'Must be at least 1 characters.' }],
        pairs: [{ foreground: 'text', background: 'background', ratio: 1.07, required: 4.5 }],
      }),
    );
    await renderUser();
    fireEvent.change(screen.getByLabelText('Product name'), { target: { value: 'Acme' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByText('Nothing was saved. Fix the fields listed below, then save again.')).toBeInTheDocument();
    expect(screen.getByText('Product name: Must be at least 1 characters.')).toBeInTheDocument();
    expect(screen.getByText('Text on Background is 1.07:1. It needs at least 4.5:1.')).toBeInTheDocument();
    expect(screen.getByLabelText('Product name')).toHaveValue('Acme');
  });

  it('rejects a non-image file in the browser without sending it', async () => {
    await renderUser();
    const group = screen.getByRole('group', { name: 'Logo' });
    const input = within(group).getByLabelText('Logo');
    fireEvent.change(input, { target: { files: [new File(['gif'], 'logo.gif', { type: 'image/gif' })] } });
    expect(await screen.findByText('Choose a PNG, JPEG or WebP image.')).toBeInTheDocument();
    expect(api.uploadMine).not.toHaveBeenCalled();
  });

  it('shows a locked field read-only with the note that the organisation set it', async () => {
    vi.mocked(api.readEffective).mockResolvedValue(effectiveBody(3, ['accent']));
    await renderUser();
    expect(await screen.findByText('Set by your organisation.')).toBeInTheDocument();
    expect(screen.queryByLabelText('Accent')).toBeNull();
  });

  it('gives the Admin editor every field, the lock controls and organisation labels', async () => {
    render(<BrandingEditorView mode="org" />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Organisation branding' })).toBeInTheDocument();
    expect(screen.getByLabelText('Assistant name')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Locks' })).toBeInTheDocument();
    expect(screen.getAllByText('Default branding').length).toBeGreaterThan(0);

    const lock = screen.getByRole('checkbox', { name: 'Lock Accent' });
    fireEvent.click(lock);
    expect(lock).toBeChecked();
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
  });
});
