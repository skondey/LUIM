import { useEffect, useState } from 'react';
import { READ_TIMEOUT_MS, withTimeout } from '../api/timeout';
import { apiUrl } from '../api/origin';
import { bundledDefault } from './bundled';
import { PUBLIC_BRANDING_PATH } from './PublicBrandingProvider';
import { parsePublicFields } from './snapshot';
import { productNameOf } from './strings';

/**
 * The Org-resolved Product_Name (Org_Branding, else Default_Branding) from `GET /api/branding/public`.
 *
 * The signed-in branding can carry a User_Branding_Override of the name, so it is not used here.
 * Until the public values arrive, or when the request fails, the bundled Default_Branding name is
 * returned.
 */
export function useOrgProductName(): string {
  const [name, setName] = useState<string>(() => productNameOf(bundledDefault()?.values ?? {}));

  useEffect(() => {
    let live = true;
    withTimeout(READ_TIMEOUT_MS, (signal) =>
      fetch(apiUrl(PUBLIC_BRANDING_PATH), { headers: { Accept: 'application/json' }, signal }),
    )
      .then(async (response) => {
        if (!response.ok) return null;
        return parsePublicFields(await response.json());
      })
      .then((fields) => {
        const orgName = fields ? productNameOf(fields) : '';
        if (live && orgName) setName(orgName);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);

  return name;
}
