import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { ApiError } from '../../api/client';
import { PublicHeader } from '../../components/PublicHeader';
import { SafeText } from '../../components/SafeText';
import {
  CHECKOUT_ERRORS,
  getCatalogue,
  getPlans,
  startCheckout,
  type CatalogueCourse,
  type Plan,
} from './billingApi';
import {
  CARD_CLASS,
  CatalogueCard,
  HEADING_CLASS,
  PAGE_CLASS,
  PRIMARY_BUTTON_CLASS,
  SECONDARY_LINK_CLASS,
  plural,
} from './CataloguePage';

export const NO_PLANS_MESSAGE = 'No plans are available right now.';
export const ALREADY_OWNED_MESSAGE = 'You already have access to this. Open it from your courses.';
export const CHECKOUT_ERROR_MESSAGE = 'Checkout could not be started. Please try again.';
export const PLAN_GONE_MESSAGE = 'That plan is no longer available.';
export const CANCELLED_MESSAGE = 'Checkout was cancelled. No payment was taken.';

type LoadState =
  | { kind: 'loading' }
  | { kind: 'ready'; plans: Plan[]; courses: CatalogueCourse[]; catalogueFailed: boolean }
  | { kind: 'error' };

type Feedback =
  | { kind: 'owned' }
  | { kind: 'error'; planId: string; message: string }
  | { kind: 'gone' };

/** Period and Credit lines for a non-course Plan (Req 8.2). */
function planDetails(plan: Plan): string[] {
  const out: string[] = [];
  if (plan.type === 'subscription' && plan.period_months) {
    out.push(plan.period_months === 1 ? 'Billed every month' : `Billed every ${plan.period_months} months`);
  }
  if (typeof plan.credits === 'number') {
    out.push(plan.type === 'credit_pack' ? plural(plan.credits, 'credit', 'credits') : `Includes ${plural(plan.credits, 'credit', 'credits')}`);
  }
  return out;
}

function PlanCard({ plan, action, highlighted }: { plan: Plan; action: ReactNode; highlighted: boolean }) {
  const ring = highlighted ? ' ring-2 ring-focus' : '';
  return (
    <article className={`${CARD_CLASS}${ring}`} aria-labelledby={`plan-${plan.id}-name`}>
      <h3 id={`plan-${plan.id}-name`} className="font-heading text-lg font-semibold text-fg">
        <SafeText text={plan.name} />
      </h3>
      <p className="mt-2 text-2xl font-semibold text-fg">
        <SafeText text={`${plan.price} ${plan.currency}`} />
      </p>
      <ul className="mt-2 space-y-1 text-sm text-fg">
        {planDetails(plan).map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      <div className="mt-auto pt-4">{action}</div>
    </article>
  );
}

/**
 * Public pricing page (Req 8.2, 8.8-8.10, 10.1, 10.2). Shows only what the API returns:
 * valid subscription and Credit-pack Plans, and the listed Catalogue courses with their
 * per-course Plan. Per-course Plans whose course is not in the Catalogue are not shown.
 * Buy starts hosted checkout and sends the browser to the Payment_Provider page.
 */
export default function PricingPage() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const highlight = params.get('plan');
  const cancelled = params.get('cancelled') === '1';

  const [state, setState] = useState<LoadState>({ kind: 'loading' });
  const [busyPlan, setBusyPlan] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const load = useCallback(() => {
    setState({ kind: 'loading' });
    const catalogue = getCatalogue().then(
      (courses) => ({ courses, failed: false }),
      () => ({ courses: [] as CatalogueCourse[], failed: true }),
    );
    Promise.all([getPlans(), catalogue])
      .then(([{ plans }, cat]) =>
        setState({ kind: 'ready', plans, courses: cat.courses, catalogueFailed: cat.failed }),
      )
      .catch(() => setState({ kind: 'error' }));
  }, []);

  useEffect(load, [load]);

  const buy = useCallback(
    async (planId: string) => {
      setBusyPlan(planId);
      setFeedback(null);
      try {
        const { url } = await startCheckout(planId);
        window.location.assign(url);
        return; // keep the button busy while the browser leaves the page
      } catch (err) {
        const code = err instanceof ApiError ? err.code : '';
        const status = err instanceof ApiError ? err.status : 0;
        if (status === 401 || code === CHECKOUT_ERRORS.signInRequired) {
          const next = `/pricing?plan=${encodeURIComponent(planId)}`;
          navigate(`/sign-in?next=${encodeURIComponent(next)}`);
        } else if (code === CHECKOUT_ERRORS.emailUnverified) {
          navigate('/verify-pending');
        } else if (code === CHECKOUT_ERRORS.alreadyOwned) {
          setFeedback({ kind: 'owned' });
        } else if (code === CHECKOUT_ERRORS.planNotFound) {
          setFeedback({ kind: 'gone' });
          load();
        } else {
          setFeedback({ kind: 'error', planId, message: CHECKOUT_ERROR_MESSAGE });
        }
      }
      setBusyPlan(null);
    },
    [load, navigate],
  );

  const buyButton = (planId: string, label: string) => (
    <button
      type="button"
      onClick={() => void buy(planId)}
      disabled={busyPlan !== null}
      aria-busy={busyPlan === planId || undefined}
      className={PRIMARY_BUTTON_CLASS}
    >
      {busyPlan === planId ? 'Opening checkout…' : label}
    </button>
  );

  const ready = state.kind === 'ready' ? state : null;
  const otherPlans = ready ? ready.plans.filter((p) => p.type !== 'course') : [];
  const coursePlanIds = new Set(ready ? ready.plans.filter((p) => p.type === 'course').map((p) => p.id) : []);
  // A course is offered only when it is listed and its per-course Plan is valid (Req 10.1).
  const courses = ready ? ready.courses.filter((c) => coursePlanIds.has(c.plan_id)) : [];
  const nothingToBuy = ready !== null && otherPlans.length === 0 && courses.length === 0 && !ready.catalogueFailed;

  return (
    <main className={PAGE_CLASS}>
      <PublicHeader logoClassName="mb-6 block h-12 w-auto">
        <h1 className={HEADING_CLASS}>Pricing</h1>
      </PublicHeader>

      {cancelled && (
        <p role="status" className="mt-4 rounded border border-line bg-panel p-3 text-fg">
          {CANCELLED_MESSAGE}
        </p>
      )}

      {feedback?.kind === 'owned' && (
        <p role="status" className="mt-4 rounded border border-line bg-panel p-3 text-fg">
          <span>{ALREADY_OWNED_MESSAGE}</span>{' '}
          <Link to="/courses" className={SECONDARY_LINK_CLASS}>
            Go to your courses
          </Link>
        </p>
      )}
      {feedback?.kind === 'gone' && (
        <p role="alert" className="mt-4 text-danger">
          {PLAN_GONE_MESSAGE}
        </p>
      )}
      {feedback?.kind === 'error' && (
        <div role="alert" className="mt-4 flex flex-wrap items-center gap-4 text-danger">
          <span>{feedback.message}</span>
          <button
            type="button"
            onClick={() => void buy(feedback.planId)}
            disabled={busyPlan !== null}
            className={PRIMARY_BUTTON_CLASS}
          >
            Retry checkout
          </button>
        </div>
      )}

      <div className="mt-6">
        {state.kind === 'loading' && (
          <p role="status" className="text-fg">
            Loading plans…
          </p>
        )}
        {state.kind === 'error' && (
          <div role="alert" className="flex items-center gap-4 text-danger">
            <span>Plans could not be loaded.</span>
            <button type="button" onClick={load} className={PRIMARY_BUTTON_CLASS}>
              Try again
            </button>
          </div>
        )}

        {nothingToBuy && <p className="text-fg">{NO_PLANS_MESSAGE}</p>}

        {otherPlans.length > 0 && (
          <section aria-labelledby="plans-heading">
            <h2 id="plans-heading" className="mb-4 font-heading text-xl font-semibold text-fg">
              Plans
            </h2>
            <div className="grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3">
              {otherPlans.map((plan) => (
                <PlanCard key={plan.id} plan={plan} highlighted={plan.id === highlight} action={buyButton(plan.id, 'Buy')} />
              ))}
            </div>
          </section>
        )}

        {ready?.catalogueFailed && (
          <div role="alert" className="mt-8 flex items-center gap-4 text-danger">
            <span>Courses could not be loaded.</span>
            <button type="button" onClick={load} className={PRIMARY_BUTTON_CLASS}>
              Try again
            </button>
          </div>
        )}

        {courses.length > 0 && (
          <section aria-labelledby="courses-heading" className="mt-8">
            <h2 id="courses-heading" className="mb-4 font-heading text-xl font-semibold text-fg">
              Courses
            </h2>
            <div className="grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3">
              {courses.map((course) => (
                <CatalogueCard
                  key={course.slug}
                  course={course}
                  highlighted={course.plan_id === highlight}
                  action={buyButton(course.plan_id, 'Buy course')}
                />
              ))}
            </div>
          </section>
        )}
      </div>
    </main>
  );
}
