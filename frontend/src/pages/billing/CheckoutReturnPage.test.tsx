import { act, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Purchase } from './billingApi';
import CheckoutReturnPage, {
  CONFIRMED_MESSAGE,
  NO_PAYMENT_MESSAGE,
  PENDING_MESSAGE,
  POLL_INTERVAL_MS,
  POLL_TIMEOUT_MS,
  PROCESSING_MESSAGE,
  SUPPORT_PATH,
} from './CheckoutReturnPage';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const PURCHASE_ID = '3f1c2b9e-0000-4000-8000-000000000001';
const PURCHASE_URL = `/api/billing/purchases/${PURCHASE_ID}`;

function purchase(confirmed: boolean): Purchase {
  return {
    id: PURCHASE_ID,
    plan_id: 'pro-monthly',
    plan_type: 'subscription',
    status: confirmed ? 'paid' : 'pending',
    confirmed,
  };
}

const fetchMock = vi.fn();

function purchaseCalls(): number {
  return fetchMock.mock.calls.filter(([url]) => url === PURCHASE_URL).length;
}

/** Advance fake time inside `act`, letting pending fetch promises and renders settle. */
async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function mount(search: string) {
  render(
    <MemoryRouter initialEntries={[`/billing/return${search}`]}>
      <Routes>
        <Route path="/billing/return" element={<CheckoutReturnPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('CheckoutReturnPage', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('polls every 2 s while pending and shows the confirmed state once confirmed', async () => {
    let calls = 0;
    fetchMock.mockImplementation(async (url: string) => {
      if (url !== PURCHASE_URL) return res(404);
      calls += 1;
      return res(200, purchase(calls >= 3));
    });
    mount(`?purchase=${PURCHASE_ID}`);

    await advance(0);
    expect(purchaseCalls()).toBe(1);
    expect(screen.getByText(PENDING_MESSAGE)).toBeTruthy();

    await advance(POLL_INTERVAL_MS - 1);
    expect(purchaseCalls()).toBe(1);
    await advance(1);
    expect(purchaseCalls()).toBe(2);
    expect(screen.queryByText(CONFIRMED_MESSAGE)).toBeNull();

    await advance(POLL_INTERVAL_MS);
    expect(purchaseCalls()).toBe(3);
    expect(screen.getByText(CONFIRMED_MESSAGE)).toBeTruthy();

    // Confirmed is final: polling stops.
    await advance(POLL_INTERVAL_MS * 5);
    expect(purchaseCalls()).toBe(3);
  });

  it('shows "no payment was taken" with a link back to pricing when cancelled', async () => {
    mount(`?purchase=${PURCHASE_ID}&cancelled=1`);
    await advance(POLL_INTERVAL_MS * 2);

    expect(screen.getByText(NO_PAYMENT_MESSAGE)).toBeTruthy();
    expect(screen.getByRole('link', { name: /back to pricing/i }).getAttribute('href')).toBe('/pricing');
    expect(purchaseCalls()).toBe(0);
  });

  it('stops polling after 10 minutes and shows still-processing with a support link', async () => {
    fetchMock.mockImplementation(async (url: string) =>
      url === PURCHASE_URL ? res(200, purchase(false)) : res(404),
    );
    mount(`?purchase=${PURCHASE_ID}`);

    await advance(POLL_TIMEOUT_MS - POLL_INTERVAL_MS);
    expect(screen.queryByText(PROCESSING_MESSAGE)).toBeNull();
    expect(screen.getByText(PENDING_MESSAGE)).toBeTruthy();

    await advance(POLL_INTERVAL_MS * 2);
    expect(screen.getByText(PROCESSING_MESSAGE)).toBeTruthy();
    expect(screen.getByRole('link', { name: /contact support/i }).getAttribute('href')).toBe(SUPPORT_PATH);

    const stoppedAt = purchaseCalls();
    await advance(POLL_INTERVAL_MS * 10);
    expect(purchaseCalls()).toBe(stoppedAt);
  });
});
