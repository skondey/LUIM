import { useEffect } from 'react';
import { useBranding } from './brandingContext';
import { documentTitle, productNameOf } from './strings';

/**
 * Sets `document.title` to "<Product_Name> · <view>", or to the Product_Name alone when no view is
 * given. The Product_Name is the one in effect for the current page (Req 1.2).
 */
export function useDocumentTitle(view?: string | null): void {
  const { values } = useBranding();
  const name = productNameOf(values);
  useEffect(() => {
    document.title = documentTitle(name, view);
  }, [name, view]);
}
