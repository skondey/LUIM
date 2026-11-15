import { BrandImage } from '../../branding/BrandImage';
import { useBranding } from '../../branding/brandingContext';
import { textValue } from '../../shell/identity';
import { stringListOf } from '../shared/topics';

/** Decorative glyphs for the feature chips, taken by position (Req 9.2). */
const FEATURE_GLYPHS = ['✧', '◈', '↗'] as const;
const MAX_FEATURES = 4;

/** The hero panel: eyebrow, headline, highlight, lead, feature chips and Hero_Art. Empty fields are hidden (Req 9.8). */
export default function HeroPanel() {
  const { values } = useBranding();
  const eyebrow = textValue(values, 'hero_eyebrow');
  const headline = textValue(values, 'hero_headline');
  const highlight = textValue(values, 'hero_highlight');
  const lead = textValue(values, 'hero_lead');
  const features = stringListOf(values, 'hero_features').slice(0, MAX_FEATURES);

  return (
    <section aria-label="Overview" className="hero-band">
      <div className="grid items-center gap-6 tablet:grid-cols-[minmax(0,1fr)_auto]">
        <div className="min-w-0 space-y-4">
          {eyebrow && <p className="eyebrow">{eyebrow}</p>}
          {(headline || highlight) && (
            <h2 className="hero-title">
              {headline && <span className="block">{headline}</span>}
              {highlight && <span className="block text-highlight">{highlight}</span>}
            </h2>
          )}
          {lead && <p className="hero-lead">{lead}</p>}
          {features.length > 0 && (
            <ul className="flex flex-wrap gap-2" aria-label="Highlights">
              {features.map((feature, index) => (
                <li key={`${index}-${feature}`} className="badge-on-dark">
                  <span aria-hidden="true">{FEATURE_GLYPHS[index % FEATURE_GLYPHS.length]}</span>
                  {feature}
                </li>
              ))}
            </ul>
          )}
        </div>
        <BrandImage field="hero_art" className="hidden h-40 w-auto max-w-full object-contain tablet:block" />
      </div>
    </section>
  );
}
