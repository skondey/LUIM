/**
 * Product_Name templates (Req 1.2, 1.3). Component code takes its product name from the branding
 * context and passes it here, so no product name is written in a component.
 */

/** The Product_Name in a value set, or an empty string when the set holds none. */
export function productNameOf(values: Readonly<Record<string, unknown>>): string {
  const name = values.product_name;
  return typeof name === 'string' ? name : '';
}

/** Document title: "<Product_Name> · <view>", or the Product_Name alone when there is no view. */
export function documentTitle(productName: string, view?: string | null): string {
  if (!view) return productName;
  if (!productName) return view;
  return `${productName} · ${view}`;
}

/** Sign-in heading on the Public_Pages. */
export function signInHeading(productName: string): string {
  return `Sign in to ${productName}`;
}

/** Sign-up heading on the Public_Pages. */
export function createAccountHeading(productName: string): string {
  return `Create your ${productName} account`;
}
