import type { ReactNode } from 'react';
import { BrandImage } from '../branding/BrandImage';
import { useBranding } from '../branding/brandingContext';
import { BUNDLED_DEFAULT_DOCUMENT } from '../branding/defaults';
import { productNameOf } from '../branding/strings';
import { isRecord } from '../branding/util';

/** The Product_Name in the committed Default_Branding file. Read directly, so it is available when the bundled Default fails its checks. */
function defaultProductName(): string {
  const doc: unknown = BUNDLED_DEFAULT_DOCUMENT;
  if (!isRecord(doc) || !isRecord(doc.fields)) return '';
  return typeof doc.fields.product_name === 'string' ? doc.fields.product_name : '';
}

/**
 * The Product_Name for Public_Page headings: the Org value from the public branding provider, or
 * the Default_Branding value while that value is not loaded or the request fails (Req 1.3, 26.1, 26.3).
 */
export function usePublicProductName(): string {
  const { values } = useBranding();
  return productNameOf(values) || defaultProductName();
}

interface PublicHeaderProps {
  /** The page heading (an `h1`) and any content that follows the Logo. */
  children: ReactNode;
  /** Classes for the Logo image. */
  logoClassName?: string;
}

/**
 * The Logo above the page heading on a Public_Page (Req 2.11, 26.7). It renders nothing when no
 * Logo is available, so the heading still shows.
 */
export function PublicHeader({ children, logoClassName = 'mx-auto mb-6 block h-12 w-auto' }: PublicHeaderProps) {
  return (
    <>
      <BrandImage field="logo" surface="background" className={logoClassName} />
      {children}
    </>
  );
}
