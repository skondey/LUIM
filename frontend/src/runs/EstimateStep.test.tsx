import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import EstimateStep from './EstimateStep';
import type { ProgramRequest } from './programsApi';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const REQUEST: ProgramRequest = { program: 'Docker for DevOps engineers', level: 'beginner', language: 'en', mode: 'auto' };

const PACKS = [
  { id: 'pack-small', name: 'Starter pack', credits: 100, price: '$10', currency: 'USD' },
  { id: 'pack-large', name: 'Pro pack', credits: 500, price: '$40', currency: 'USD' },
];

function estimate(overrides: Record<string, unknown> = {}) {
  return {
    estimate_id: 'est-1',
    usd: '4.20',
    credits: 42,
    balance: 120,
    sufficient: true,
    shortfall: 0,
    credit_packs: [],
    expires_at: '2030-01-01T12:00:00+00:00',
    ...overrides,
  };
}

const fetchMock = vi.fn();

function mount(answers: { estimate: Response; start?: Response }) {
  fetchMock.mockImplementation(async (url: string) => {
    if (url === '/api/programs/estimate') return answers.estimate;
    if (url === '/api/programs') return answers.start ?? res(404);
    return res(404);
  });
  const onStarted = vi.fn();
  render(
    <MemoryRouter>
      <EstimateStep request={REQUEST} onStarted={onStarted} />
    </MemoryRouter>,
  );
  return onStarted;
}

const sentBody = (url: string) => {
  const call = fetchMock.mock.calls.find(([u]) => u === url);
  return JSON.parse(String((call?.[1] as RequestInit).body));
};

describe('EstimateStep', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows Credits and balance, and starts only on confirm with the estimate id', async () => {
    const started = { run_id: 'run-1', status: 'queued', mode: 'auto', estimate: { usd: '4.20', credits: 42 } };
    const onStarted = mount({ estimate: res(200, estimate()), start: res(202, started) });

    expect(await screen.findByTestId('credits-needed')).toHaveTextContent('42');
    expect(screen.getByTestId('credit-balance')).toHaveTextContent('120');
    expect(sentBody('/api/programs/estimate')).toEqual(REQUEST);
    expect(fetchMock.mock.calls.some(([u]) => u === '/api/programs')).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: /confirm and start/i }));

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(expect.objectContaining({ run_id: 'run-1' })));
    expect(sentBody('/api/programs')).toEqual({ ...REQUEST, confirm_estimate_id: 'est-1' });
  });

  it('shows the shortfall and the Credit packs linking to pricing, with no confirm button', async () => {
    mount({
      estimate: res(200, estimate({ balance: 10, sufficient: false, shortfall: 32, credit_packs: PACKS })),
    });

    expect(await screen.findByText(/you need 32 credits more/i)).toBeInTheDocument();
    const links = screen.getAllByRole('link');
    expect(links).toHaveLength(2);
    for (const link of links) expect(link.getAttribute('href')).toBe('/pricing');
    expect(screen.getByText('Starter pack')).toBeInTheDocument();
    expect(screen.getByText('Pro pack')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /confirm and start/i })).not.toBeInTheDocument();
  });

  it('shows the cap message with its reset date when the start is refused', async () => {
    const resetsAt = '2030-02-01T00:00:00+00:00';
    mount({
      estimate: res(200, estimate()),
      start: res(409, {
        error: 'cap_reached',
        message: 'Program generation is paused by the monthly limit until 2030-02-01 (UTC).',
        cap: 'monthly',
        cap_state: 'reached',
        resets_at: resetsAt,
      }),
    });

    fireEvent.click(await screen.findByRole('button', { name: /confirm and start/i }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/monthly limit/i);
    expect(alert).toHaveTextContent(/2030/);
    expect(alert.querySelector('time')?.getAttribute('dateTime')).toBe(resetsAt);
  });
});
