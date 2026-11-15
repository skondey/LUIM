import { useState, type CSSProperties } from 'react';
import { bundledImageUrl, bundledText } from './bundled';
import { useBranding } from './brandingContext';
import { isColour } from './fields';
import { logoPlateFor } from './plate';
import { BRANDING_ASSET_PATH } from './snapshot';
import { isRecord } from './util';

export type BrandImageField = 'logo' | 'brand_mark' | 'hero_art';
export type BrandSurface = 'panel' | 'background';

export interface BrandImageProps {
  field: BrandImageField;
  /** The palette colour behind the image. Used to decide whether a Logo needs a plate. */
  surface?: BrandSurface;
  className?: string;
}

interface ImageSource {
  url: string;
  /** True when the URL is the bundled Default image. */
  isDefault: boolean;
  repColor: string | null;
}

/** The alt-text field of each image. `hero_art` has none: it is decorative and gets an empty alt. */
const ALT_FIELD: Record<BrandImageField, string | null> = {
  logo: 'logo_alt',
  brand_mark: 'brand_mark_alt',
  hero_art: null,
};

/** The URL and representative colour of a presented asset value, or `null` when there is none. */
function sourceOf(value: unknown, field: BrandImageField): ImageSource | null {
  if (!isRecord(value)) return null;
  const repColor = isColour(value.rep_color) ? value.rep_color : null;
  if (value.kind === 'asset' && typeof value.url === 'string' && value.url.startsWith(BRANDING_ASSET_PATH)) {
    return { url: value.url, isDefault: false, repColor };
  }
  if (value.kind === 'default') {
    const url = bundledImageUrl(field);
    return url === null ? null : { url, isDefault: true, repColor };
  }
  return null;
}

/**
 * The branding image of `field`: the Org or user Logo or Brand_Mark. A Logo gets a plate when its
 * representative colour fails the non-text contrast against `surface` (Req 26.8). One load error
 * switches an uploaded image to the Default image. A failing Default is hidden.
 */
export function BrandImage({ field, surface = 'panel', className }: BrandImageProps) {
  const { values, palette } = useBranding();
  const source = sourceOf(values[field], field);
  if (source === null) return null;
  const altField = ALT_FIELD[field];
  const alt = altField !== null && typeof values[altField] === 'string' ? (values[altField] as string) : '';
  // After a load error the Default image replaces this one, so its alt text is the Default's (Req 23.9).
  const defaultAlt = altField !== null ? (bundledText(altField) ?? '') : '';

  let plate: string | null = null;
  if (field === 'logo' && source.repColor !== null && palette !== null) {
    try {
      plate = logoPlateFor(source.repColor, palette[surface], values);
    } catch {
      plate = null;
    }
  }

  return (
    <BrandImageLoader
      key={source.url}
      source={source}
      alt={alt}
      defaultAlt={defaultAlt}
      className={className}
      plate={plate}
      field={field}
    />
  );
}

interface LoaderProps {
  source: ImageSource;
  alt: string;
  /** The alt text of the bundled Default image for the same field. */
  defaultAlt: string;
  className?: string;
  plate: string | null;
  field: BrandImageField;
}

function BrandImageLoader({ source, alt, defaultAlt, className, plate, field }: LoaderProps) {
  const [stage, setStage] = useState<'primary' | 'default' | 'hidden'>('primary');
  let src: string | null = source.url;
  let shownAlt = alt;
  if (stage === 'default') {
    src = bundledImageUrl(field);
    shownAlt = defaultAlt;
  }
  if (stage === 'hidden' || src === null) return null;

  const onError = () => {
    if (stage === 'primary' && !source.isDefault) {
      setStage('default');
      return;
    }
    setStage('hidden');
  };

  const image = <img src={src} alt={shownAlt} className={className} onError={onError} />;
  if (plate === null) return image;

  // The plate colour is a custom property set through the CSSOM by React's style handling.
  const style = { '--luim-plate': plate } as CSSProperties;
  return (
    <span className="luim-logo-plate" style={style}>
      {image}
    </span>
  );
}
