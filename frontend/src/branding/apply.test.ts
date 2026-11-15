// Requirements: 31.3, 31.8 (CSSOM-only branding writes; no style element, cssText or style attribute)
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { applyBranding, brandingVariables } from './apply';
import { testDefaultSnapshot } from '../test/defaultFixture';

/** Values of the Default_Branding, as `applyBranding` receives them (test owner set; see defaultFixture). */
function bundledValues(): Record<string, unknown> {
  const snapshot = testDefaultSnapshot();
  if (snapshot === null) throw new Error('the Default_Branding fixture failed its checks');
  return snapshot.values;
}

/** The prototype that holds `setProperty` and `cssText` for every element's `style` object. */
function styleProto(): CSSStyleDeclaration {
  return Object.getPrototypeOf(document.documentElement.style) as CSSStyleDeclaration;
}

describe('applyBranding DOM contract (Req 31.3, 31.8)', () => {
  let setProperty: ReturnType<typeof vi.spyOn>;
  let cssTextSet: ReturnType<typeof vi.spyOn>;
  let createElement: ReturnType<typeof vi.spyOn>;
  let createElementNS: ReturnType<typeof vi.spyOn>;
  let setAttribute: ReturnType<typeof vi.spyOn>;
  let setAttributeNS: ReturnType<typeof vi.spyOn>;
  let appendChild: ReturnType<typeof vi.spyOn>;
  let insertBefore: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    document.documentElement.removeAttribute('style');
    setProperty = vi.spyOn(styleProto(), 'setProperty');
    cssTextSet = vi.spyOn(styleProto(), 'cssText', 'set');
    createElement = vi.spyOn(document, 'createElement');
    createElementNS = vi.spyOn(document, 'createElementNS');
    setAttribute = vi.spyOn(Element.prototype, 'setAttribute');
    setAttributeNS = vi.spyOn(Element.prototype, 'setAttributeNS');
    appendChild = vi.spyOn(Node.prototype, 'appendChild');
    insertBefore = vi.spyOn(Node.prototype, 'insertBefore');
  });

  afterEach(() => {
    vi.restoreAllMocks();
    document.documentElement.removeAttribute('style');
  });

  it('writes every custom property with style.setProperty on document.documentElement only', () => {
    const values = bundledValues();
    const variables = brandingVariables(values);

    expect(applyBranding(values)).toBe(true);

    expect(setProperty).toHaveBeenCalledTimes(Object.keys(variables).length);
    for (const context of setProperty.mock.contexts) {
      expect(context).toBe(document.documentElement.style);
    }
    for (const [name, value] of Object.entries(variables)) {
      expect(document.documentElement.style.getPropertyValue(name)).not.toBe('');
      expect(setProperty).toHaveBeenCalledWith(name, value);
    }
  });

  it('never creates an element, so no <style> element can be added', () => {
    expect(applyBranding(bundledValues())).toBe(true);

    expect(createElement).not.toHaveBeenCalled();
    expect(createElementNS).not.toHaveBeenCalled();
    expect(appendChild).not.toHaveBeenCalled();
    expect(insertBefore).not.toHaveBeenCalled();
    expect(document.querySelectorAll('style')).toHaveLength(0);
  });

  it('never assigns cssText', () => {
    expect(applyBranding(bundledValues())).toBe(true);

    expect(cssTextSet).not.toHaveBeenCalled();
  });

  it('never writes a style attribute through setAttribute, and no element other than the root carries one', () => {
    expect(applyBranding(bundledValues())).toBe(true);

    for (const spy of [setAttribute, setAttributeNS]) {
      for (const args of spy.mock.calls) {
        expect(String(args[args.length - 2]).toLowerCase()).not.toBe('style');
      }
    }
    // The browser reflects CSSOM writes into the root's style attribute. No other element is touched.
    const withStyle = Array.from(document.querySelectorAll('[style]'));
    expect(withStyle.every((element) => element === document.documentElement)).toBe(true);
  });

  it('writes nothing when the value set cannot be derived', () => {
    const broken = { ...bundledValues(), background: 'not-a-colour' };

    expect(applyBranding(broken)).toBe(false);

    expect(setProperty).not.toHaveBeenCalled();
    expect(cssTextSet).not.toHaveBeenCalled();
    expect(createElement).not.toHaveBeenCalled();
    expect(setAttribute).not.toHaveBeenCalled();
    expect(document.documentElement.getAttribute('style')).toBeNull();
  });
});
