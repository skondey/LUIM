import { fireEvent, render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { BrandImage } from './BrandImage';
import { bundledImageUrl, bundledText } from './bundled';
import { BrandingContext, contextFrom } from './brandingContext';
import { BRANDING_ASSET_PATH, type BrandingSnapshot } from './snapshot';

const actions = { refresh: async () => undefined, applyEffective: () => false };

/** A branding context whose `brand_mark` holds `value`. Only that value is set. */
function renderMark(value: unknown, alt?: string) {
  const values: Record<string, unknown> = { brand_mark: value };
  if (alt !== undefined) values.brand_mark_alt = alt;
  const snapshot: BrandingSnapshot = {
    values,
    sources: {},
    locked_fields: [],
    replaced_colour_fields: [],
    version: 1,
    default_version: '',
  };
  return render(
    <BrandingContext.Provider value={contextFrom(snapshot, 'ready', actions)}>
      <BrandImage field="brand_mark" />
    </BrandingContext.Provider>,
  );
}

describe('BrandImage', () => {
  it('shows the uploaded image, and the bundled Default image after one load error', () => {
    const bundled = bundledImageUrl('brand_mark');
    expect(bundled).toBeTruthy();
    const { container, unmount } = renderMark({ kind: 'asset', url: `${BRANDING_ASSET_PATH}mark.png` }, 'Acme mark');
    try {
      const img = container.querySelector('img');
      expect(img).not.toBeNull();
      expect(img?.getAttribute('src')).toBe(`${BRANDING_ASSET_PATH}mark.png`);
      expect(img?.getAttribute('alt')).toBe('Acme mark');

      fireEvent.error(img as HTMLImageElement);

      const fallback = container.querySelector('img');
      expect(fallback?.getAttribute('src')).toBe(bundled);
      // The Default image carries the Default alt text, not the uploaded one.
      expect(bundledText('brand_mark_alt')).toBeTruthy();
      expect(fallback?.getAttribute('alt')).toBe(bundledText('brand_mark_alt'));
    } finally {
      unmount();
    }
  });

  it.runIf(bundledImageUrl('logo') !== null)(
    'swaps an uploaded Logo to the bundled Default Logo and its alt text after one load error',
    () => {
      const bundledLogo = bundledImageUrl('logo');
      const snapshot: BrandingSnapshot = {
        values: { logo: { kind: 'asset', url: `${BRANDING_ASSET_PATH}org-logo.png` }, logo_alt: 'Acme logo' },
        sources: {},
        locked_fields: [],
        replaced_colour_fields: [],
        version: 1,
        default_version: '',
      };
      const { container, unmount } = render(
        <BrandingContext.Provider value={contextFrom(snapshot, 'ready', actions)}>
          <BrandImage field="logo" />
        </BrandingContext.Provider>,
      );
      try {
        expect(container.querySelector('img')?.getAttribute('alt')).toBe('Acme logo');
        fireEvent.error(container.querySelector('img') as HTMLImageElement);
        const fallback = container.querySelector('img');
        expect(fallback?.getAttribute('src')).toBe(bundledLogo);
        expect(fallback?.getAttribute('alt')).toBe(bundledText('logo_alt'));
      } finally {
        unmount();
      }
    },
  );

  it('hides the image when the bundled Default image also fails to load', () => {
    const { container, unmount } = renderMark({ kind: 'asset', url: `${BRANDING_ASSET_PATH}mark.png` });
    try {
      fireEvent.error(container.querySelector('img') as HTMLImageElement);
      fireEvent.error(container.querySelector('img') as HTMLImageElement);
      expect(container.querySelector('img')).toBeNull();
    } finally {
      unmount();
    }
  });

  it('hides a bundled Default image that fails to load, without a second fallback', () => {
    const { container, unmount } = renderMark({ kind: 'default', field: 'brand_mark' });
    try {
      expect(container.querySelector('img')?.getAttribute('src')).toBe(bundledImageUrl('brand_mark'));
      fireEvent.error(container.querySelector('img') as HTMLImageElement);
      expect(container.querySelector('img')).toBeNull();
    } finally {
      unmount();
    }
  });

  it('renders nothing for an image reference outside the branding asset path', () => {
    const { container, unmount } = renderMark({ kind: 'asset', url: 'https://example.test/mark.png' });
    try {
      expect(container.querySelector('img')).toBeNull();
    } finally {
      unmount();
    }
  });
});
