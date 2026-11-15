import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BrandingContext, contextFrom } from '../../branding/brandingContext';
import CertificatesView from './CertificatesView';

const branding = { product_name: 'Acme Academy', wordmark_dot: false, tagline: 'Learn with us.' };

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

function renderView() {
  return render(
    <BrandingContext.Provider value={contextFrom(null, 'default', { refresh: async () => undefined, applyEffective: () => false })}>
      <MemoryRouter>
        <CertificatesView />
      </MemoryRouter>
    </BrandingContext.Provider>,
  );
}

describe('CertificatesView', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows the empty state with a way back to My learning when no course is complete', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ branding, certificates: [], display_name: 'Ada' }));
    renderView();
    expect(await screen.findByRole('heading', { name: 'Your first milestone is ahead.' })).toBeInTheDocument();
    expect(screen.getByText('Finish a course to see your completion here.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Continue learning' })).toBeInTheDocument();
  });

  it('shows each certificate with the Org wordmark, the name, the date and the accreditation notice', async () => {
    vi.mocked(fetch).mockResolvedValue(
      json({
        branding,
        display_name: 'Ada Lovelace',
        certificates: [{ course_slug: 'docker', title: 'Docker basics', completed_on: '2025-03-05' }],
      }),
    );
    renderView();
    const card = await screen.findByRole('article', { name: 'Docker basics' });
    expect(within(card).getByText('Course completion')).toBeInTheDocument();
    expect(within(card).getByText('Ada Lovelace')).toBeInTheDocument();
    expect(within(card).getByText('5 March 2025')).toBeInTheDocument();
    expect(within(card).getByText('Learn with us.')).toBeInTheDocument();
    expect(within(card).getByText('Not an accredited qualification')).toBeInTheDocument();
  });

  it('renders the course title and Display_Name as literal text and omits an empty tagline', async () => {
    const markup = '<img src=x onerror="alert(1)"> <b>Ada</b>';
    vi.mocked(fetch).mockResolvedValue(
      json({
        branding: { ...branding, tagline: '' },
        display_name: markup,
        certificates: [{ course_slug: 'x', title: markup, completed_on: '2025-01-02' }],
      }),
    );
    const { container } = renderView();
    const card = await screen.findByRole('article', { name: markup });
    expect(within(card).getByText(markup, { selector: 'p' })).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('b')).toBeNull();
    expect(within(card).queryByText('Learn with us.')).not.toBeInTheDocument();
  });
});
