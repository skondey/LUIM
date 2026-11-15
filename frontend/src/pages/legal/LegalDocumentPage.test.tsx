import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import LegalDocumentPage from './LegalDocumentPage';
import { parseLegalMarkdown } from './legal';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const CONTENT = [
  '# Terms <b>bold</b>',
  '',
  'Hello <script>alert(1)</script> world.',
  '',
  '## Section <img src=x onerror=alert(1)>',
  'Line one',
  'Line two',
].join('\n');

const DOC = {
  type: 'terms',
  version: '2025-01',
  effective_date: '2025-01-01',
  url: '/legal/terms',
  requires_reacceptance: false,
  content: CONTENT,
};

const fetchMock = vi.fn();

function mount(path = '/legal/terms') {
  fetchMock.mockImplementation(async (url: string) => {
    if (url === '/api/legal/terms') return res(200, DOC);
    if (url === '/api/legal') return res(200, { documents: [DOC] });
    return res(404, { error: 'legal_document_not_found', message: 'No such legal document is in effect.' });
  });
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/legal/:type" element={<LegalDocumentPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('LegalDocumentPage', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows the title, version and effective date', async () => {
    mount();
    expect(screen.getByRole('heading', { level: 1, name: 'Terms of Service' })).toBeInTheDocument();
    expect(await screen.findByText('2025-01')).toBeInTheDocument();
    const date = screen.getByText('2025-01-01');
    expect(date.tagName).toBe('TIME');
    expect(date.getAttribute('dateTime')).toBe('2025-01-01');
  });

  it('shows markup in the content literally and never creates elements from it', async () => {
    mount();
    expect(await screen.findByRole('heading', { level: 2, name: 'Terms <b>bold</b>' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 3, name: 'Section <img src=x onerror=alert(1)>' })).toBeInTheDocument();
    expect(screen.getByText('Hello <script>alert(1)</script> world.')).toBeInTheDocument();
    expect(screen.getByTestId('legal-document-content').querySelector('script, img, b')).toBeNull();
  });

  it('reports an unknown document without asking the API for it', async () => {
    mount('/legal/unknown');
    expect(await screen.findByText(/no such legal document/i)).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url]) => String(url).startsWith('/api/legal/'))).toBe(false);
  });
});

describe('parseLegalMarkdown', () => {
  it('splits on blank lines and turns # lines into headings', () => {
    expect(parseLegalMarkdown('# A\n\npara 1\nstill 1\n\n### C\ntext')).toEqual([
      { kind: 'heading', level: 2, text: 'A' },
      { kind: 'paragraph', text: 'para 1\nstill 1' },
      { kind: 'heading', level: 4, text: 'C' },
      { kind: 'paragraph', text: 'text' },
    ]);
  });
});
