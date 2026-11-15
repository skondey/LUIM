import type { ReactNode } from 'react';
import { Outlet } from 'react-router-dom';
import { PublicBrandingProvider } from '../branding/PublicBrandingProvider';
import { useDocumentTitle } from '../branding/useDocumentTitle';

/** Sets the document title to the Product_Name of the Public_Pages branding (Req 1.2). */
function PublicTitle() {
  useDocumentTitle(null);
  return null;
}

/**
 * Layout route for the Public_Pages (sign-in, legal, pricing, the Catalogue and not-found). The
 * pages take their branding from `GET /api/branding/public`, with the bundled Default first (Req 26.1).
 * A route that is not a layout child passes its page as `children`.
 */
export default function PublicLayout({ children }: { children?: ReactNode }) {
  return (
    <PublicBrandingProvider>
      <PublicTitle />
      {children ?? <Outlet />}
    </PublicBrandingProvider>
  );
}
