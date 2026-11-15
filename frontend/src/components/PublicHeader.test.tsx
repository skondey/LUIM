import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { BrandingContext, contextFrom } from '../branding/brandingContext';
import { BUNDLED_DEFAULT_DOCUMENT } from '../branding/defaults';
import { BRANDING_ASSET_PATH, type BrandingSnapshot } from '../branding/snapshot';
import { testDefaultSnapshot } from '../test/defaultFixture';
import { PublicHeader, usePublicProductName } from './PublicHeader';

const actions = { refresh: async () => undefined, applyEffective: () => false };

/** A valid Default snapshot with an Org Product_Name and Logo laid over it. */
function orgSnapshot(): BrandingSnapshot {
  const base = testDefaultSnapshot();
  if (base === null) throw new Error('The test Default_Branding fixture is not valid.');
  return {
    ...base,
    values: {
      ...base.values,
      product_name: 'Acme Learning',
      logo: { kind: 'asset', url: `${BRANDING_ASSET_PATH}org-logo.png` },
      logo_alt: 'Acme logo',
    },
  };
}

function ProductName() {
  return <p>{usePublicProductName()}</p>;
}

describe('PublicHeader', () => {
  it('renders the Logo with its logo_alt above the heading', () => {
    render(
      <BrandingContext.Provider value={contextFrom(orgSnapshot(), 'ready', actions)}>
        <PublicHeader>
          <h1>Sign in to Acme Learning</h1>
        </PublicHeader>
      </BrandingContext.Provider>,
    );
    const logo = screen.getByRole('img', { name: 'Acme logo' });
    const heading = screen.getByRole('heading', { level: 1, name: 'Sign in to Acme Learning' });
    expect(logo.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('renders only the heading when no Logo is available', () => {
    render(
      <BrandingContext.Provider value={contextFrom(null, 'default', actions)}>
        <PublicHeader>
          <h1>Pricing</h1>
        </PublicHeader>
      </BrandingContext.Provider>,
    );
    expect(screen.queryByRole('img')).toBeNull();
    expect(screen.getByRole('heading', { level: 1, name: 'Pricing' })).toBeTruthy();
  });
});

describe('usePublicProductName', () => {
  it('returns the Org Product_Name when the public branding has one', () => {
    render(
      <BrandingContext.Provider value={contextFrom(orgSnapshot(), 'ready', actions)}>
        <ProductName />
      </BrandingContext.Provider>,
    );
    expect(screen.getByText('Acme Learning')).toBeTruthy();
  });

  it('falls back to the Default_Branding Product_Name when no branding is loaded', () => {
    const defaultName = (BUNDLED_DEFAULT_DOCUMENT as { fields: { product_name: string } }).fields.product_name;
    render(
      <BrandingContext.Provider value={contextFrom(null, 'error', actions)}>
        <ProductName />
      </BrandingContext.Provider>,
    );
    expect(defaultName).not.toBe('');
    expect(screen.getByText(defaultName)).toBeTruthy();
  });
});
