import { useId } from 'react';
import { useNavigate } from 'react-router-dom';
import SafeText from '../components/SafeText';
import { buildAdvisorPrefill, type AdvisorBrief, type AdvisorRecommendation } from './prefill';

const focusRing = 'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-1';

interface RecommendationCardsProps {
  recommendations: readonly AdvisorRecommendation[];
  brief: AdvisorBrief;
}

/**
 * Course recommendations returned by the Luim_Advisor.
 *
 * The handoff deliberately uses router state. The URL contains only the fixed builder route, so
 * learner answers and recommendation text do not leak into browser history, logs, or referrers.
 */
export default function RecommendationCards({ recommendations, brief }: RecommendationCardsProps) {
  const navigate = useNavigate();
  const headingId = useId();

  if (recommendations.length === 0) return null;

  return (
    <section aria-labelledby={headingId} className="mt-3 space-y-2">
      <h3 id={headingId} className="font-heading text-sm font-semibold text-fg">
        Recommended courses
      </h3>
      <ul className="space-y-2" aria-label="Course recommendations">
        {recommendations.map((recommendation) => {
          const choose = () => {
            const prefill = buildAdvisorPrefill(brief, recommendation);
            navigate('/courses/new?builder=1', { state: { prefill } });
          };
          return (
            <li key={recommendation.slug} className="rounded-lg border border-line bg-chrome p-3 text-fg">
              <div role="heading" aria-level={4} className="font-semibold">
                <SafeText text={recommendation.title} />
              </div>
              <SafeText as="p" text={recommendation.reason} className="mt-1 text-sm text-muted" />
              <button
                type="button"
                onClick={choose}
                aria-label={`Choose course: ${recommendation.title}`}
                className={`mt-3 rounded-lg border border-field-border bg-panel px-3 py-2 text-sm font-semibold text-fg hover:bg-hover ${focusRing}`}
              >
                Choose course
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
