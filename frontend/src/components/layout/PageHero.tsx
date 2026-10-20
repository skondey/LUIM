import type { ReactNode } from 'react';
import logoWhite from '@brand/logo_white.png';

/**
 * Gradient hero band for page headers: navy -> brand-blue glow, white logo mark,
 * gold eyebrow, bold heading. `headingId` lets a <section> reference the title.
 */
export default function PageHero({
  eyebrow,
  title,
  lead,
  headingId,
  actions,
  children,
}: {
  eyebrow?: string;
  title: ReactNode;
  lead?: ReactNode;
  headingId?: string;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="hero-band mb-6">
      <div className="flex flex-wrap items-start justify-between gap-6">
        <div className="min-w-0 flex-1">
          {eyebrow && <p className="eyebrow mb-2">{eyebrow}</p>}
          <h1 id={headingId} className="hero-title">
            {title}
          </h1>
          {lead && <p className="hero-lead">{lead}</p>}
          {actions && <div className="mt-5 flex flex-wrap gap-3">{actions}</div>}
        </div>
        {/* Decorative: the brand name is already announced by the sidebar logo. */}
        <img src={logoWhite} alt="" aria-hidden="true" className="hidden h-14 w-auto opacity-90 sm:block" />
      </div>
      {children}
    </header>
  );
}
