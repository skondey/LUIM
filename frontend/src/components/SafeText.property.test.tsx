// Feature: paid-access-security-and-assistant, Property 65: Escaped rendering
import { render } from '@testing-library/react';
import fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { SafeText } from './SafeText';

// Fragments that would create elements, attributes or scripts if the text were parsed as HTML.
const markupFragment = fc.constantFrom(
  '<script>alert(1)</script>',
  '<img src=x onerror="alert(1)">',
  '<svg onload=alert(1)>',
  '<a href="javascript:alert(1)">x</a>',
  '<b>bold</b>',
  '</span><div>',
  '<br>',
  '<!-- c -->',
  '&amp;',
  '&lt;script&gt;',
  '"',
  "'",
  '\n',
  '\r\n',
  '\t',
);

const untrustedText = fc
  .array(fc.oneof(markupFragment, fc.string(), fc.fullUnicodeString()), { maxLength: 12 })
  .map((parts) => parts.join(''));

describe('SafeText', () => {
  /** **Validates: Requirements 19.9, 26.8** */
  it('renders any string literally as text, creating no element, attribute or script', () => {
    fc.assert(
      fc.property(untrustedText, fc.constantFrom('span', 'p', 'div') as fc.Arbitrary<'span' | 'p' | 'div'>, (text, tag) => {
        const { container, unmount } = render(<SafeText text={text} as={tag} />);
        try {
          expect(container.childNodes).toHaveLength(1);
          const root = container.firstElementChild as HTMLElement;
          expect(root.tagName.toLowerCase()).toBe(tag);
          // Only the styling attribute we set ourselves.
          expect(root.getAttributeNames()).toEqual(['class']);
          // Text content is exactly the input.
          expect(root.textContent).toBe(text);
          // Children are text nodes only (a <br> would be the only allowed element).
          for (const node of Array.from(root.childNodes)) {
            const isText = node.nodeType === Node.TEXT_NODE;
            const isBr = node.nodeType === Node.ELEMENT_NODE && (node as Element).tagName === 'BR';
            expect(isText || isBr).toBe(true);
          }
          expect(container.querySelector('script, img, svg, a, iframe, b')).toBeNull();
          expect(root.querySelectorAll('*:not(br)')).toHaveLength(0);
        } finally {
          unmount();
        }
      }),
      { numRuns: 100 },
    );
  });

  it('renders null and undefined as empty text', () => {
    const { container, rerender } = render(<SafeText text={null} />);
    expect(container.textContent).toBe('');
    rerender(<SafeText text={undefined} />);
    expect(container.textContent).toBe('');
  });
});
