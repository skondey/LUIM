import LegalFooter from '../components/LegalFooter';
import { Wordmark } from '../branding/Wordmark';
import { useBranding } from '../branding/brandingContext';
import { textValue } from './identity';

/**
 * The Footer content-info landmark: Wordmark, Tagline and Footer_Text from Effective_Branding, then
 * the legal links. An empty Tagline or Footer_Text is left out (Req 7.3).
 */
export default function Footer() {
  const { values } = useBranding();
  const tagline = textValue(values, 'tagline');
  const footerText = textValue(values, 'footer_text');
  return (
    <footer className="border-t border-line bg-panel px-4 py-4 text-sm text-muted tablet:px-6">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <Wordmark className="font-semibold text-fg" />
        {tagline && <span>{tagline}</span>}
        {footerText && <span>{footerText}</span>}
      </div>
      <div className="mt-2">
        <LegalFooter tone="light" />
      </div>
    </footer>
  );
}
