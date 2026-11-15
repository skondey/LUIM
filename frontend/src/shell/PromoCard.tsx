import { useNavigate } from 'react-router-dom';
import { useBranding } from '../branding/brandingContext';
import { textValue } from './identity';

/** The Sidebar promo. Its button opens the Create view at `/courses/new` (Req 7.6). */
export default function PromoCard({ collapsed }: { collapsed: boolean }) {
  const { values } = useBranding();
  const navigate = useNavigate();
  if (collapsed) return null;

  const kicker = textValue(values, 'promo_kicker');
  const title = textValue(values, 'promo_title');
  const body = textValue(values, 'promo_body');
  const cta = textValue(values, 'promo_cta');

  return (
    <div className="mx-3 mb-3 shrink-0 space-y-2 rounded-2xl border border-line bg-panel p-4 shadow-card">
      {kicker && <p className="eyebrow">{kicker}</p>}
      {title && <p className="font-heading text-base font-semibold text-fg">{title}</p>}
      {body && <p className="text-xs text-muted">{body}</p>}
      <button type="button" onClick={() => navigate('/courses/new')} className="btn-accent w-full">
        {cta}
      </button>
    </div>
  );
}
