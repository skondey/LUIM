type SafeTextTag = 'span' | 'p' | 'div';

interface SafeTextProps {
  /** User-supplied, Assistant-generated or support text. Never interpreted as HTML. */
  text: string | null | undefined;
  as?: SafeTextTag;
  className?: string;
}

/**
 * Renders untrusted text as a single text node. React escapes string children, so markup
 * such as `<script>` or `<img onerror>` shows up literally and never becomes an element.
 * Line breaks are kept with CSS `white-space: pre-wrap` instead of inserting HTML.
 * Use this instead of `dangerouslySetInnerHTML` for names, titles, program inputs,
 * Assistant and support messages (Requirements 19.9, 26.8).
 */
export function SafeText({ text, as: Tag = 'span', className }: SafeTextProps) {
  const classes = className ? `whitespace-pre-wrap break-words ${className}` : 'whitespace-pre-wrap break-words';
  return <Tag className={classes}>{text ?? ''}</Tag>;
}

export default SafeText;
