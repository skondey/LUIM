import { render, screen } from '@testing-library/react';
import type { ReactElement } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import { BrandingContext, contextFrom } from '../branding/brandingContext';
import { BRANDING_ASSET_PATH, type BrandingSnapshot } from '../branding/snapshot';
import { testDefaultSnapshot } from '../test/defaultFixture';
import PricingPage from '../pages/billing/PricingPage';
import CataloguePage from '../pages/billing/CataloguePage';
import LegalAcceptPage from '../pages/legal/LegalAcceptPage';
import LegalDocumentPage from '../pages/legal/LegalDocumentPage';
import ResetPage from '../pages/public/ResetPage';
import ResetRequestPage from '../pages/public/ResetRequestPage';
import SignInPage from '../pages/public/SignInPage';
import SignUpPage from '../pages/public/SignUpPage';
import VerifyPage from '../pages/public/VerifyPage';
import VerifyPendingPage from '../pages/public/VerifyPendingPage';

const actions = { refresh: async () => undefined, applyEffective: () => false };

/** The checked Default_Branding with an Org Product_Name and Logo laid over it. */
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

/** Every Public_Page, with the route it is served from. */
const PUBLIC_PAGES: [string, string, string, ReactElement][] = [
  ['sign-in', '/sign-in', '/sign-in', <SignInPage key="sign-in" />],
  ['sign-up', '/sign-up', '/sign-up', <SignUpPage key="sign-up" />],
  ['verify-pending', '/verify-pending', '/verify-pending', <VerifyPendingPage key="verify-pending" />],
  ['verify', '/verify', '/verify', <VerifyPage key="verify" />],
  ['reset request', '/reset', '/reset', <ResetRequestPage key="reset" />],
  ['reset complete', '/reset/complete', '/reset/complete', <ResetPage key="reset-complete" />],
  ['pricing', '/pricing', '/pricing', <PricingPage key="pricing" />],
  ['catalogue', '/catalogue', '/catalogue', <CataloguePage key="catalogue" />],
  ['terms of service', '/legal/terms', '/legal/:type', <LegalDocumentPage key="legal-terms" />],
  ['privacy policy', '/legal/privacy', '/legal/:type', <LegalDocumentPage key="legal-privacy" />],
  ['cookie policy', '/legal/cookies', '/legal/:type', <LegalDocumentPage key="legal-cookies" />],
  ['legal accept', '/legal/accept', '/legal/accept', <LegalAcceptPage key="legal-accept" />],
];

function renderPage(path: string, routePath: string, page: ReactElement) {
  return render(
    <BrandingContext.Provider value={contextFrom(orgSnapshot(), 'ready', actions)}>
      <AuthProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path={routePath} element={page} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </BrandingContext.Provider>,
  );
}

describe('PublicHeader on every Public_Page', () => {
  beforeEach(() => {
    // The pages request their data on mount. A pending request keeps each page in its first state.
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => undefined)));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each(PUBLIC_PAGES)('shows the Logo above the page heading on %s', (_name, path, routePath, page) => {
    renderPage(path, routePath, page);
    const logo = screen.getByRole('img', { name: 'Acme logo' });
    expect(logo).toHaveAttribute('src', `${BRANDING_ASSET_PATH}org-logo.png`);
    for (const heading of screen.queryAllByRole('heading', { level: 1 })) {
      expect(logo.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
  });

  it('names the Product_Name in the sign-in and sign-up headings', () => {
    const { unmount } = renderPage('/sign-in', '/sign-in', <SignInPage />);
    expect(screen.getByRole('heading', { level: 1, name: 'Sign in to Acme Learning' })).toBeInTheDocument();
    unmount();

    renderPage('/sign-up', '/sign-up', <SignUpPage />);
    expect(screen.getByRole('heading', { level: 1, name: 'Create your Acme Learning account' })).toBeInTheDocument();
  });
});
