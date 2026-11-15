import { useBranding } from './brandingContext';
import { productNameOf } from './strings';

export interface WordmarkProps {
  className?: string;
}

export interface WordmarkTextProps {
  /** The Product_Name to set. */
  name: string;
  /** Whether a dot in the accent colour follows the name. */
  dot: boolean;
  className?: string;
}

/**
 * A Product_Name set in the wordmark font, from values the caller already has. When `dot` is true, a
 * small dot in the accent colour follows the name. The dot is decorative, so screen readers hear only
 * the name.
 */
export function WordmarkText({ name, dot, className }: WordmarkTextProps) {
  return (
    <span className={className} style={{ fontFamily: 'var(--luim-font-wordmark)' }}>
      {name}
      {dot ? (
        <span
          aria-hidden="true"
          style={{
            display: 'inline-block',
            width: '0.35em',
            height: '0.35em',
            marginLeft: '0.15em',
            borderRadius: '50%',
            background: 'var(--luim-accent)',
            verticalAlign: 'baseline',
          }}
        />
      ) : null}
    </span>
  );
}

/** The Product_Name of the branding in effect, set in the wordmark font. */
export function Wordmark({ className }: WordmarkProps) {
  const { values } = useBranding();
  return <WordmarkText name={productNameOf(values)} dot={values.wordmark_dot === true} className={className} />;
}
