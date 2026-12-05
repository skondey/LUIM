import { useEffect, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { Wordmark } from '../../branding/Wordmark';
import Icon, { type IconName } from '../../components/layout/Icon';
import LegalFooter from '../../components/LegalFooter';
import { usePublicProductName } from '../../components/PublicHeader';
import Modal from '../../shell/Modal';
import { CatalogueCard, PRIMARY_BUTTON_CLASS } from '../billing/CataloguePage';
import { getCatalogue, type CatalogueCourse } from '../billing/billingApi';

/** Where each landing-page control leads. Creating a program and the profile need an account. */
export const LANDING_LINKS = {
  signUp: '/sign-up',
  signIn: '/sign-in',
  /** Sign-in then straight to the Create view. */
  signInToCreate: `/sign-in?next=${encodeURIComponent('/courses/new')}`,
  /** Sign-in then the profile page. */
  profile: `/sign-in?next=${encodeURIComponent('/profile')}`,
  browse: '/catalogue',
  pricing: '/pricing',
} as const;

/** Number of catalogue programs shown on the landing page. */
const FEATURED_COUNT = 3;

const FEATURES: { icon: IconName; title: string; body: string }[] = [
  {
    icon: 'layers',
    title: 'Build complete programs',
    body: 'Lay out modules and lessons, then add quizzes, labs and a capstone so learners can practise what they learn.',
  },
  {
    icon: 'mic',
    title: 'Narrate with your own voice',
    body: 'Enrol your voice once with your consent, and your lessons are narrated in it.',
  },
  {
    icon: 'sparkle',
    title: 'An assistant at every step',
    body: 'Ask the built-in assistant to draft outlines, explain a concept or suggest the next lesson.',
  },
  {
    icon: 'check',
    title: 'Certificates that count',
    body: 'Learners earn a certificate when they finish a program, and keep it in their account.',
  },
];

const STEPS: { title: string; body: string }[] = [
  { title: 'Create your free account', body: 'Sign up with your email and verify it. It takes about a minute.' },
  { title: 'Create or buy a program', body: 'Build your own program from scratch, or buy a ready-made one from the catalogue.' },
  { title: 'Learn and share', body: 'Work through the lessons, track your progress and earn your certificate.' },
];

/** Header navigation: the same links in the desktop bar and the mobile menu. */
function NavLinks({ onNavigate, stacked }: { onNavigate?: () => void; stacked: boolean }) {
  const linkClass = stacked
    ? 'block rounded-xl px-3 py-2 font-medium text-fg hover:bg-hover'
    : 'rounded-xl px-3 py-2 text-sm font-medium text-fg hover:bg-hover';
  return (
    <>
      <a href="#features" onClick={onNavigate} className={linkClass}>
        Features
      </a>
      <a href="#how-it-works" onClick={onNavigate} className={linkClass}>
        How it works
      </a>
      <Link to={LANDING_LINKS.browse} onClick={onNavigate} className={linkClass}>
        Programs
      </Link>
      <Link to={LANDING_LINKS.pricing} onClick={onNavigate} className={linkClass}>
        Pricing
      </Link>
    </>
  );
}

function AccountButtons({ onNavigate, stacked }: { onNavigate?: () => void; stacked: boolean }) {
  const width = stacked ? ' w-full' : '';
  return (
    <>
      <Link to={LANDING_LINKS.profile} onClick={onNavigate} className={`btn-secondary${width}`}>
        <Icon name="user" className="h-4 w-4" />
        Profile
      </Link>
      <Link to={LANDING_LINKS.signIn} onClick={onNavigate} className={`btn-secondary${width}`}>
        Sign in
      </Link>
      <Link to={LANDING_LINKS.signUp} onClick={onNavigate} className={`btn-accent${width}`}>
        Sign up
      </Link>
    </>
  );
}

function SiteHeader() {
  const [menuOpen, setMenuOpen] = useState(false);
  const menuId = useId();
  const close = () => setMenuOpen(false);
  return (
    <header className="sticky top-0 z-40 border-b border-line bg-panel/90 backdrop-blur">
      <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-4 py-3">
        <Link to="/" className="text-2xl font-semibold text-fg" aria-label="Home">
          <Wordmark />
        </Link>
        <nav aria-label="Main" className="hidden items-center gap-1 laptop:flex">
          <NavLinks stacked={false} />
        </nav>
        <div className="hidden items-center gap-2 laptop:flex">
          <AccountButtons stacked={false} />
        </div>
        <button
          type="button"
          className="btn-secondary px-3 laptop:hidden"
          aria-expanded={menuOpen}
          aria-controls={menuId}
          aria-label={menuOpen ? 'Close menu' : 'Open menu'}
          onClick={() => setMenuOpen((open) => !open)}
        >
          <Icon name={menuOpen ? 'close' : 'menu'} className="h-5 w-5" />
        </button>
      </div>
      {menuOpen && (
        <div id={menuId} className="border-t border-line bg-panel px-4 pb-4 pt-2 laptop:hidden">
          <nav aria-label="Main" className="flex flex-col">
            <NavLinks stacked onNavigate={close} />
          </nav>
          <div className="mt-3 flex flex-col gap-2">
            <AccountButtons stacked onNavigate={close} />
          </div>
        </div>
      )}
    </header>
  );
}

/** Explains that creating a program needs an account, and offers buying one instead. */
function CreateProgramDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <Modal open={open} title="Create a program" onClose={onClose}>
      <p className="text-fg">
        You need an account to create a program. Sign up for free and start building, or buy a ready-made program
        from the catalogue.
      </p>
      <div className="mt-6 flex flex-col gap-3 sm:flex-row">
        <Link to={LANDING_LINKS.signUp} className="btn-accent flex-1">
          <Icon name="plus" className="h-4 w-4" />
          Sign up to create
        </Link>
        <Link to={LANDING_LINKS.browse} className="btn-secondary flex-1">
          <Icon name="wallet" className="h-4 w-4" />
          Buy a program
        </Link>
      </div>
      <p className="mt-4 text-center text-sm text-fg">
        Already have an account?{' '}
        <Link to={LANDING_LINKS.signInToCreate} className="font-medium underline hover:text-fg/80">
          Sign in to create
        </Link>
      </p>
    </Modal>
  );
}

function Hero({ productName, onCreate }: { productName: string; onCreate: () => void }) {
  return (
    <section aria-labelledby="landing-title" className="mx-auto max-w-6xl px-4 pt-8 sm:pt-12">
      <div className="hero-band px-6 py-12 sm:px-12 sm:py-20">
        <p className="eyebrow">{productName ? `Welcome to ${productName}` : 'Welcome'}</p>
        <h1 id="landing-title" className="hero-title mt-3 max-w-3xl sm:text-5xl">
          Create, sell and learn <span className="text-highlight">programs</span> that people finish.
        </h1>
        <p className="hero-lead">
          Build a complete learning program with lessons, quizzes and your own narrated voice, or buy a ready-made
          program and start learning today.
        </p>
        <div className="mt-8 flex flex-col gap-3 sm:flex-row">
          <button type="button" onClick={onCreate} className="btn-accent px-6 py-3 text-base">
            <Icon name="plus" className="h-5 w-5" />
            Create a program
          </button>
          <Link to={LANDING_LINKS.browse} className="btn-ghost px-6 py-3 text-base">
            <Icon name="wallet" className="h-5 w-5" />
            Buy a program
          </Link>
        </div>
        <p className="mt-6 text-sm text-white/80">
          New here?{' '}
          <Link to={LANDING_LINKS.signUp} className="font-semibold text-white underline hover:text-white/80">
            Sign up free
          </Link>{' '}
          · Have an account?{' '}
          <Link to={LANDING_LINKS.signIn} className="font-semibold text-white underline hover:text-white/80">
            Sign in
          </Link>
        </p>
      </div>
    </section>
  );
}

function ChoosePath({ onCreate }: { onCreate: () => void }) {
  return (
    <section aria-labelledby="paths-title" className="mx-auto max-w-6xl px-4 py-16">
      <h2 id="paths-title" className="text-center font-heading text-3xl font-semibold text-fg">
        Two ways to get started
      </h2>
      <div className="mt-10 grid gap-6 laptop:grid-cols-2">
        <article className="card-interactive flex flex-col">
          <span className="icon-tile">
            <Icon name="edit" className="h-5 w-5" />
          </span>
          <h3 className="mt-4 font-heading text-xl font-semibold text-fg">Create your own program</h3>
          <p className="mt-2 text-fg">
            Turn what you know into a program. Sign up to get the builder, voice narration and the assistant.
          </p>
          <div className="mt-auto flex flex-wrap gap-3 pt-6">
            <button type="button" onClick={onCreate} className="btn-accent">
              Create a program
            </button>
            <Link to={LANDING_LINKS.signUp} className="btn-secondary">
              Sign up
            </Link>
          </div>
        </article>
        <article className="card-interactive flex flex-col">
          <span className="icon-tile">
            <Icon name="book" className="h-5 w-5" />
          </span>
          <h3 className="mt-4 font-heading text-xl font-semibold text-fg">Buy a ready-made program</h3>
          <p className="mt-2 text-fg">
            Browse the catalogue, preview the lessons and buy the program that fits. You start as soon as checkout
            is done.
          </p>
          <div className="mt-auto flex flex-wrap gap-3 pt-6">
            <Link to={LANDING_LINKS.browse} className="btn-accent">
              Buy a program
            </Link>
            <Link to={LANDING_LINKS.pricing} className="btn-secondary">
              See pricing
            </Link>
          </div>
        </article>
      </div>
    </section>
  );
}

function Features() {
  return (
    <section id="features" aria-labelledby="features-title" className="scroll-mt-20 bg-bg/40 py-16">
      <div className="mx-auto max-w-6xl px-4">
        <p className="eyebrow text-center">Features</p>
        <h2 id="features-title" className="mt-2 text-center font-heading text-3xl font-semibold text-fg">
          Everything you need to teach and learn
        </h2>
        <ul className="mt-10 grid gap-6 tablet:grid-cols-2 desktop:grid-cols-4">
          {FEATURES.map((feature) => (
            <li key={feature.title} className="card">
              <span className="icon-tile">
                <Icon name={feature.icon} className="h-5 w-5" />
              </span>
              <h3 className="mt-4 font-heading text-lg font-semibold text-fg">{feature.title}</h3>
              <p className="mt-2 text-sm text-fg">{feature.body}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

/** Up to three catalogue programs. Hidden when the catalogue is empty or cannot be loaded. */
function FeaturedPrograms() {
  const [courses, setCourses] = useState<CatalogueCourse[]>([]);

  useEffect(() => {
    let cancelled = false;
    getCatalogue()
      .then((list) => {
        if (!cancelled) setCourses(list.slice(0, FEATURED_COUNT));
      })
      .catch(() => {
        // The section stays hidden; the "Buy a program" buttons still lead to the catalogue.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (courses.length === 0) return null;

  return (
    <section aria-labelledby="featured-title" className="mx-auto max-w-6xl px-4 py-16">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <h2 id="featured-title" className="font-heading text-3xl font-semibold text-fg">
          Featured programs
        </h2>
        <Link to={LANDING_LINKS.browse} className="btn-secondary">
          See all programs
          <Icon name="chevron-right" className="h-4 w-4" />
        </Link>
      </div>
      <div className="mt-8 grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3">
        {courses.map((course) => (
          <CatalogueCard
            key={course.slug}
            course={course}
            action={
              <Link to={`/pricing?plan=${encodeURIComponent(course.plan_id)}`} className={PRIMARY_BUTTON_CLASS}>
                Buy this program
              </Link>
            }
          />
        ))}
      </div>
    </section>
  );
}

function HowItWorks() {
  return (
    <section id="how-it-works" aria-labelledby="how-title" className="mx-auto max-w-6xl scroll-mt-20 px-4 py-16">
      <p className="eyebrow text-center">How it works</p>
      <h2 id="how-title" className="mt-2 text-center font-heading text-3xl font-semibold text-fg">
        Up and running in three steps
      </h2>
      <ol className="mt-10 grid gap-6 laptop:grid-cols-3">
        {STEPS.map((step, index) => (
          <li key={step.title} className="card">
            <span
              aria-hidden="true"
              className="inline-flex h-10 w-10 items-center justify-center rounded-full bg-accent font-semibold text-on-accent"
            >
              {index + 1}
            </span>
            <h3 className="mt-4 font-heading text-lg font-semibold text-fg">{step.title}</h3>
            <p className="mt-2 text-sm text-fg">{step.body}</p>
          </li>
        ))}
      </ol>
    </section>
  );
}

function FinalCallToAction({ onCreate }: { onCreate: () => void }) {
  return (
    <section aria-labelledby="cta-title" className="mx-auto max-w-6xl px-4 pb-16">
      <div className="hero-band text-center sm:py-14">
        <h2 id="cta-title" className="font-heading text-3xl font-semibold">
          Ready to start?
        </h2>
        <p className="mx-auto mt-3 max-w-xl text-white/80">
          Create your account in a minute. Build your first program or pick one from the catalogue.
        </p>
        <div className="mt-8 flex flex-col justify-center gap-3 sm:flex-row">
          <Link to={LANDING_LINKS.signUp} className="btn-accent px-6 py-3 text-base">
            Sign up free
          </Link>
          <button type="button" onClick={onCreate} className="btn-ghost px-6 py-3 text-base">
            Create a program
          </button>
          <Link to={LANDING_LINKS.browse} className="btn-ghost px-6 py-3 text-base">
            Buy a program
          </Link>
        </div>
      </div>
    </section>
  );
}

function SiteFooter({ productName }: { productName: string }) {
  const linkClass = 'text-fg hover:underline';
  return (
    <footer className="border-t border-line bg-panel">
      <div className="mx-auto grid max-w-6xl gap-8 px-4 py-10 tablet:grid-cols-3">
        <div>
          <Wordmark className="text-xl font-semibold text-fg" />
          <p className="mt-2 text-sm text-muted">Create, sell and learn programs.</p>
        </div>
        <nav aria-label="Programs">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Programs</h2>
          <ul className="mt-3 space-y-2 text-sm">
            <li>
              <Link to={LANDING_LINKS.browse} className={linkClass}>
                Browse and buy
              </Link>
            </li>
            <li>
              <Link to={LANDING_LINKS.signInToCreate} className={linkClass}>
                Create a program
              </Link>
            </li>
            <li>
              <Link to={LANDING_LINKS.pricing} className={linkClass}>
                Pricing
              </Link>
            </li>
          </ul>
        </nav>
        <nav aria-label="Account">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Account</h2>
          <ul className="mt-3 space-y-2 text-sm">
            <li>
              <Link to={LANDING_LINKS.signUp} className={linkClass}>
                Sign up
              </Link>
            </li>
            <li>
              <Link to={LANDING_LINKS.signIn} className={linkClass}>
                Sign in
              </Link>
            </li>
            <li>
              <Link to={LANDING_LINKS.profile} className={linkClass}>
                Profile
              </Link>
            </li>
            <li>
              <Link to="/reset" className={linkClass}>
                Forgot password
              </Link>
            </li>
          </ul>
        </nav>
      </div>
      <div className="border-t border-line px-4 py-6 text-center text-sm text-fg">
        <LegalFooter tone="light" />
        <p className="text-muted">
          © {new Date().getFullYear()} {productName}
        </p>
      </div>
    </footer>
  );
}

/**
 * The public landing page at `/` for a signed-out visitor. It links to sign-up, sign-in, the
 * profile (through sign-in), the catalogue and pricing to buy a program, and "Create a program",
 * which explains that creating needs an account and offers buying one instead.
 */
export default function LandingPage() {
  const productName = usePublicProductName();
  const [createOpen, setCreateOpen] = useState(false);
  const openCreate = () => setCreateOpen(true);

  return (
    <div className="min-h-screen bg-panel text-fg">
      <SiteHeader />
      <main>
        <Hero productName={productName} onCreate={openCreate} />
        <ChoosePath onCreate={openCreate} />
        <Features />
        <FeaturedPrograms />
        <HowItWorks />
        <FinalCallToAction onCreate={openCreate} />
      </main>
      <SiteFooter productName={productName} />
      <CreateProgramDialog open={createOpen} onClose={() => setCreateOpen(false)} />
    </div>
  );
}
