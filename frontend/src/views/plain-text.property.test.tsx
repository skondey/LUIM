// Feature: luim-rebrand-and-custom-branding, Property 30: Plain-text rendering
import { fireEvent, render, waitFor } from '@testing-library/react';
import fc from 'fast-check';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AssistantProvider } from '../assistant/AssistantContext';
import type { SendMessageHandlers, SendMessageInput } from '../assistant/sse';
import { BrandingContext, contextFrom } from '../branding/brandingContext';
import { type BrandingSnapshot } from '../branding/snapshot';
import { searchQueryFrom } from '../shell/SearchBox';
import { ShellContext, type ShellValue } from '../shell/shellContext';
import { ToastProvider } from '../shell/ToastProvider';
import AssistantView from './assistant/AssistantView';
import CertificatesView from './certificates/CertificatesView';
import SearchView from './search/SearchView';
import CourseCard from './shared/CourseCard';
import { SavedCoursesProvider } from './shared/SavedCourses';

const { sendMessageMock } = vi.hoisted(() => ({ sendMessageMock: vi.fn() }));

vi.mock('../assistant/sse', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../assistant/sse')>()),
  sendMessage: sendMessageMock,
}));

/**
 * Text that looks like markup, entities or Markdown. Each fragment would create an element, a link,
 * an image or formatting if it were parsed as HTML or Markdown.
 */
const markupFragment = fc.constantFrom(
  '<script>alert(1)</script>',
  '<img src=x onerror="alert(1)">',
  '<svg onload=alert(1)>',
  '<a href="javascript:alert(1)">link</a>',
  '<b>bold</b>',
  '<em>em</em>',
  '<iframe src="https://example.test"></iframe>',
  '</span><div>',
  '<br>',
  '<!-- comment -->',
  '**bold** _emphasis_',
  '[click](javascript:alert(1))',
  '# Heading',
  '- item',
  '`code`',
  '&amp;',
  '&lt;b&gt;',
  '&#60;img&#62;',
  '&',
  '"',
  "'",
  '\n',
  '\t',
);

const markupText = fc
  .array(fc.oneof(markupFragment, fc.string({ maxLength: 8 }), fc.fullUnicodeString({ maxLength: 4 })), { maxLength: 8 })
  .map((parts) => parts.join(''));

/** A value that is never empty, so the element it sits in is always rendered. */
const nonEmptyMarkup = markupText.map((text) => `#${text}`);

const RUNS = { numRuns: 100 };
const LONG = 120_000;

/** Tag and attribute names of every element under `root`, in document order. Attribute values are left out. */
function structure(root: Element): string[] {
  return Array.from(root.querySelectorAll('*')).map((el) => `${el.tagName.toLowerCase()}[${el.getAttributeNames().sort().join(',')}]`);
}

/** True when some paragraph under `root` holds exactly `text` and nothing else. */
function hasParagraphText(root: Element, text: string): boolean {
  return Array.from(root.querySelectorAll('p')).some((p) => p.textContent === text);
}

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

const actions = { refresh: async () => undefined, applyEffective: () => false };

// ----------------------------------------------------------------- CourseCard

function renderCard(title: string, level: string) {
  return render(
    <MemoryRouter>
      <ToastProvider>
        <SavedCoursesProvider>
          <CourseCard
            course={{ slug: 'docker', title, level, hours: 4, seasons: 2, icon: '*', progress: 40, saved: false }}
          />
        </SavedCoursesProvider>
      </ToastProvider>
    </MemoryRouter>,
  );
}

// ------------------------------------------------------------ Certificates

const certificateBranding = (product: string, tagline: string) => ({ product_name: product, wordmark_dot: false, tagline });

function renderCertificates() {
  return render(
    <BrandingContext.Provider value={contextFrom(null, 'default', actions)}>
      <MemoryRouter>
        <CertificatesView />
      </MemoryRouter>
    </BrandingContext.Provider>,
  );
}

// ----------------------------------------------------------------- Search

function renderSearch(query: string) {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={[`/search?${new URLSearchParams({ q: query }).toString()}`]}>
        <SearchView />
      </MemoryRouter>
    </ToastProvider>,
  );
}

// -------------------------------------------------------------- Assistant

const assistantSnapshot: BrandingSnapshot = {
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

/** Sends `userText`, receives `reply` with a support action and a source, and waits for the reply to be announced. */
async function askAssistant(userText: string, reply: string, actionLabel: string, sourceTitle: string) {
  sendMessageMock.mockImplementationOnce(async (_input: SendMessageInput, h: SendMessageHandlers) => {
    // A real reply arrives after the sending state has rendered.
    await new Promise((resolve) => setTimeout(resolve, 0));
    h.onMeta?.({ conversation_id: 'c1', conversation_token: 'tok' });
    h.onDone?.({
      message: reply,
      actions: [{ id: 'contact_support', label: actionLabel }],
      sources: [{ kb_id: 'kb-1', title: sourceTitle }],
      unknown: false,
    });
  });
  const rendered = render(
    <BrandingContext.Provider value={contextFrom(assistantSnapshot, 'ready', actions)}>
      <ShellContext.Provider value={shell}>
        <MemoryRouter>
          <AssistantProvider>
            <AssistantView />
          </AssistantProvider>
        </MemoryRouter>
      </ShellContext.Provider>
    </BrandingContext.Provider>,
  );
  const input = rendered.getByRole('textbox', { name: 'Message Luim' });
  fireEvent.change(input, { target: { value: userText } });
  fireEvent.keyDown(input, { key: 'Enter' });
  await waitFor(() => expect(rendered.container.querySelector('[role="status"]')?.textContent).toBe(reply));
  return rendered;
}

describe('Property 30: plain-text rendering', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    sendMessageMock.mockReset();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  /** **Validates: Requirements 12.10, 13.10, 14.1, 17.5, 19.5, 31.5** */
  it('renders a course title and level as literal text with the same elements as plain text', () => {
    const plain = renderCard('Plain title', 'Plain level');
    const baseline = structure(plain.container);
    plain.unmount();

    fc.assert(
      fc.property(markupText, nonEmptyMarkup, (title, level) => {
        const { container, unmount } = renderCard(title, level);
        try {
          const heading = container.querySelector('h3');
          expect(heading?.textContent).toBe(title);
          expect(heading?.childElementCount).toBe(0);
          expect(container.querySelector('p')?.textContent?.startsWith(level)).toBe(true);
          expect(structure(container)).toEqual(baseline);
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);

  /** **Validates: Requirements 12.10, 13.10, 14.1, 17.5, 19.5, 31.5** */
  it('renders certificate names, titles and the wordmark as literal text with the same elements as plain text', async () => {
    const plainBody = {
      branding: certificateBranding('Plain product', 'Plain tagline'),
      display_name: 'Plain name',
      certificates: [{ course_slug: 'docker', title: 'Plain title', completed_on: '2025-03-05' }],
    };
    fetchMock.mockResolvedValue(json(plainBody));
    const plain = renderCertificates();
    await waitFor(() => expect(plain.container.querySelector('article')).not.toBeNull());
    const baseline = structure(plain.container);
    plain.unmount();

    await fc.assert(
      fc.asyncProperty(markupText, markupText, nonEmptyMarkup, nonEmptyMarkup, async (title, name, product, tagline) => {
        fetchMock.mockResolvedValue(
          json({
            branding: certificateBranding(product, tagline),
            display_name: name,
            certificates: [{ course_slug: 'x', title, completed_on: '2025-01-02' }],
          }),
        );
        const { container, unmount } = renderCertificates();
        try {
          await waitFor(() => expect(container.querySelector('article')).not.toBeNull());
          expect(container.querySelector('h2')?.textContent).toBe(title);
          expect(hasParagraphText(container, name)).toBe(true);
          expect(hasParagraphText(container, product)).toBe(true);
          expect(hasParagraphText(container, tagline)).toBe(true);
          expect(structure(container)).toEqual(baseline);
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);

  /** **Validates: Requirements 12.10, 13.10, 14.1, 17.5, 19.5, 31.5** */
  it('renders a query and result titles as literal text with the same elements as plain text', async () => {
    const result = (title: string, level: string) => ({
      query: 'x',
      mine: [{ slug: 'docker', title, level, hours: 4, seasons: 1, icon: '*', progress: 25, saved: false }],
      catalogue: [],
    });
    fetchMock.mockResolvedValue(json(result('Plain title', 'Plain level')));
    const plain = renderSearch('xplain');
    await waitFor(() => expect(plain.container.querySelector('article')).not.toBeNull());
    const baseline = structure(plain.container);
    plain.unmount();

    await fc.assert(
      fc.asyncProperty(nonEmptyMarkup, markupText, nonEmptyMarkup, async (query, title, level) => {
        fetchMock.mockResolvedValue(json(result(title, level)));
        const { container, unmount } = renderSearch(query);
        try {
          await waitFor(() => expect(container.querySelector('article')).not.toBeNull());
          const heading = container.querySelector('h1');
          expect(heading?.textContent).toBe(`Results for \u201C${searchQueryFrom(query)}\u201D`);
          expect(container.querySelector('article h3')?.textContent).toBe(title);
          expect(structure(container)).toEqual(baseline);
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);

  /** **Validates: Requirements 12.10, 13.10, 14.1, 17.5, 19.5, 31.5** */
  it('renders the user message, the reply, action labels and source titles as literal text', async () => {
    const plain = await askAssistant('Qplain', 'Rplain', 'Plain action', 'Plain source');
    const baseline = structure(plain.container);
    plain.unmount();

    await fc.assert(
      fc.asyncProperty(nonEmptyMarkup, nonEmptyMarkup, markupText, markupText, async (userText, reply, action, source) => {
        const rendered = await askAssistant(userText, reply, `A${action}`, `S${source}`);
        try {
          const list = rendered.container.querySelector('[aria-label="Conversation"]');
          expect(list).not.toBeNull();
          // The conversation stores the sent text trimmed (AssistantContext.send).
          expect(hasParagraphText(list as Element, userText.trim())).toBe(true);
          expect(hasParagraphText(list as Element, reply)).toBe(true);
          expect(structure(rendered.container)).toEqual(baseline);
        } finally {
          rendered.unmount();
        }
      }),
      RUNS,
    );
  }, LONG);
});
