/**
 * The branding context that components read (`useBranding`). `BrandingProvider` (signed-in) and
 * `PublicBrandingProvider` (Public_Pages) both provide it. Without a provider it holds the bundled
 * Default_Branding, so a component renders correctly in isolation.
 */
import { createContext, useContext } from 'react';
import { bundledDefault } from './bundled';
import { type DerivedPalette } from './derive';
import { paletteFromValues } from './apply';
import { type BrandingSnapshot, type BrandingSource } from './snapshot';

/** `default`: the bundled values only. `loading`: a fetch is in flight. `ready`: a fetched set is applied. `error`: the last fetch failed; the previous values stay. */
export type BrandingStatus = 'default' | 'loading' | 'ready' | 'error';

export interface BrandingContextValue {
  /** Presented values of the branding fields. Asset fields hold the presented asset shape. */
  values: Readonly<Record<string, unknown>>;
  sources: Readonly<Record<string, BrandingSource>>;
  lockedFields: readonly string[];
  replacedColourFields: readonly string[];
  version: number;
  /** Palette of `values`, or `null` when the values do not derive one. */
  palette: DerivedPalette | null;
  status: BrandingStatus;
  /** Fetches the branding again. Resolves when the attempt has finished. */
  refresh: () => Promise<void>;
  /** Applies an Effective_Branding body the caller already has. Returns false when it is not valid. */
  applyEffective: (body: unknown) => boolean;
}

/** The context value that describes `snapshot`. A `null` snapshot leaves the values empty. */
export function contextFrom(
  snapshot: BrandingSnapshot | null,
  status: BrandingStatus,
  actions: Pick<BrandingContextValue, 'refresh' | 'applyEffective'>,
): BrandingContextValue {
  const values = snapshot?.values ?? {};
  let palette: DerivedPalette | null = null;
  try {
    palette = snapshot ? paletteFromValues(values) : null;
  } catch {
    palette = null;
  }
  return {
    values,
    sources: snapshot?.sources ?? {},
    lockedFields: snapshot?.locked_fields ?? [],
    replacedColourFields: snapshot?.replaced_colour_fields ?? [],
    version: snapshot?.version ?? 0,
    palette,
    status,
    ...actions,
  };
}

const noop = async (): Promise<void> => undefined;

export const BrandingContext = createContext<BrandingContextValue>(
  contextFrom(bundledDefault(), 'default', { refresh: noop, applyEffective: () => false }),
);

/** The branding in effect for the nearest provider. */
export function useBranding(): BrandingContextValue {
  return useContext(BrandingContext);
}
