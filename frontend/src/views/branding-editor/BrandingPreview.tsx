import { useEffect, useId, useRef, useState, type CSSProperties } from 'react';
import { brandingVariables, applyVariables } from '../../branding/apply';
import { WordmarkText } from '../../branding/Wordmark';
import { logoPlateFor } from '../../branding/plate';
import { presentedAsset } from '../../branding/snapshot';
import { type Dict } from '../../branding/util';
import { topicsOf } from '../shared/topics';
import { assetUrl } from './EditorFields';

/** Delay between an edit and the preview update (Req 25.2 asks for 300 ms; the editor uses 16 ms). */
export const PREVIEW_DEBOUNCE_MS = 16;

function textOf(values: Readonly<Dict>, name: string): string {
  const value = values[name];
  return typeof value === 'string' ? value : '';
}

/** A Logo or Brand_Mark image. A Logo with a representative colour gets the plate rule (Req 26.8). */
function PreviewImage({ name, values, alt, className }: { name: string; values: Readonly<Dict>; alt: string; className: string }) {
  const url = assetUrl(name, values[name]);
  if (url === null) return null;
  let plate: string | null = null;
  const asset = presentedAsset(name, values[name]);
  if (name === 'logo' && asset !== null && typeof asset.rep_color === 'string') {
    try {
      plate = logoPlateFor(asset.rep_color, textOf(values, 'panel'), values);
    } catch {
      plate = null;
    }
  }
  const image = <img src={url} alt={alt} className={className} />;
  if (plate === null) return image;
  const style = { '--luim-plate': plate } as CSSProperties;
  return (
    <span className="luim-logo-plate" style={style}>
      {image}
    </span>
  );
}

/**
 * A small mock of the Dashboard_Shell and a panel, drawn from the values that saving would produce.
 * The colours are CSS variables that `applyVariables` writes on this container only, so the rest of
 * the page keeps the saved branding (Req 25.2). The container gets no `style` attribute from React.
 */
export default function BrandingPreview({ values }: { values: Readonly<Dict> }) {
  const titleId = useId();
  const surfaceRef = useRef<HTMLDivElement>(null);
  const [shown, setShown] = useState<Readonly<Dict>>(values);

  useEffect(() => {
    const timer = setTimeout(() => setShown(values), PREVIEW_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [values]);

  useEffect(() => {
    const surface = surfaceRef.current;
    if (!surface) return;
    try {
      applyVariables(surface, brandingVariables(shown));
    } catch {
      // The values do not derive a palette. The preview keeps its previous colours.
    }
  }, [shown]);

  const topic = topicsOf(shown)[0];
  return (
    <section aria-labelledby={titleId} className="min-w-0 space-y-3">
      <h2 id={titleId} className="section-title">
        Preview
      </h2>
      <p className="field-hint">Shows the colours, logo and wording as saving would apply them. Nothing changes until you save.</p>
      <div ref={surfaceRef} className="grid gap-3 rounded-3xl bg-bg p-4 text-fg">
        <aside className="space-y-3 rounded-2xl bg-panel p-3">
          <div className="flex items-center gap-3">
            <PreviewImage name="brand_mark" values={shown} alt={textOf(shown, 'brand_mark_alt')} className="h-9 w-9 rounded-xl object-contain" />
            <span className="min-w-0 break-words text-lg text-fg">
              <WordmarkText
                name={textOf(shown, 'product_name')}
                dot={shown.wordmark_dot === true}
              />
            </span>
          </div>
          <span className="block rounded-xl bg-accent px-3 py-2 text-sm font-semibold text-on-accent">
            {textOf(shown, 'workspace_label') || textOf(shown, 'product_name')}
          </span>
          <span className="block rounded-xl px-3 py-2 text-sm text-nav-text">{textOf(shown, 'workspace_subtitle')}</span>
        </aside>
        <header className="flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-panel px-3 py-2 text-sm">
          <span className="text-muted">{textOf(shown, 'tagline')}</span>
          <PreviewImage name="logo" values={shown} alt={textOf(shown, 'logo_alt')} className="h-8 w-auto max-w-[8rem] object-contain" />
        </header>
        <div className="space-y-2 rounded-2xl bg-panel p-4">
          <p className="eyebrow">{textOf(shown, 'hero_eyebrow')}</p>
          <p className="font-heading text-2xl font-semibold text-fg">
            {textOf(shown, 'hero_headline')} <span className="text-accent">{textOf(shown, 'hero_highlight')}</span>
          </p>
          <p className="text-sm text-muted">{textOf(shown, 'hero_lead')}</p>
          <span className="btn-accent inline-flex">{textOf(shown, 'promo_cta')}</span>
        </div>
        {topic && (
          <div className="card flex items-center gap-3">
            <span
              aria-hidden="true"
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-chrome text-lg text-accent"
              style={topic.tint ? { backgroundColor: topic.tint } : undefined}
            >
              {topic.glyph}
            </span>
            <span className="font-semibold text-fg">{topic.label}</span>
          </div>
        )}
      </div>
    </section>
  );
}
