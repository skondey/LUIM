import { useBranding } from '../../branding/brandingContext';
import { textValue } from '../../shell/identity';

/** The quote from the branding. Hidden when there is no quote text; the attribution alone is hidden when empty (Req 9.8). */
export default function QuoteCard() {
  const { values } = useBranding();
  const quote = textValue(values, 'quote_text');
  const attribution = textValue(values, 'quote_attribution');
  if (quote === '') return null;

  return (
    <figure className="card space-y-3">
      <blockquote className="font-heading text-lg leading-snug text-fg">“{quote}”</blockquote>
      {attribution !== '' && (
        <figcaption className="text-xs font-semibold uppercase tracking-[0.12em] text-accent">{attribution}</figcaption>
      )}
    </figure>
  );
}
