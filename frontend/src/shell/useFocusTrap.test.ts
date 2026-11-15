import { afterEach, describe, expect, it } from 'vitest';
import { focusableWithin } from './useFocusTrap';

function mount(html: string): HTMLElement {
  const root = document.createElement('div');
  root.innerHTML = html;
  document.body.appendChild(root);
  return root;
}

describe('focusableWithin', () => {
  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('returns the controls that are drawn, in document order', () => {
    const root = mount('<a href="#home">Home</a><button type="button">Open</button>');
    expect(focusableWithin(root).map((el) => el.textContent)).toEqual(['Home', 'Open']);
  });

  it('skips controls inside a display:none wrapper, such as the desktop-only collapse toggle at 650 px', () => {
    const root = mount(
      '<div><div style="display: none"><button type="button">Collapse sidebar</button></div><a href="#home">Home</a></div>',
    );
    expect(focusableWithin(root).map((el) => el.textContent)).toEqual(['Home']);
  });

  it('skips a control that is visibility:hidden', () => {
    const root = mount(
      '<button type="button" style="visibility: hidden">Hidden</button><button type="button">Shown</button>',
    );
    expect(focusableWithin(root).map((el) => el.textContent)).toEqual(['Shown']);
  });
});
