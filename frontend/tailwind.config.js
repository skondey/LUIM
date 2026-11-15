/**
 * Tailwind theme on the LUIM tokens (design Part F, "Tailwind"; Req 21.10, 29.6, 30.1, 31.8).
 *
 * Colours read the `-rgb` triplets and the font stacks that `applyBranding` writes on the document
 * root, so every utility follows the active Org or Default branding. This file holds no colour
 * literal. The brand-* palette of the earlier theme is gone; `scripts/check-tailwind-legacy.mjs`
 * fails the build when a brand-* utility comes back.
 */

// `<alpha-value>` lets opacity modifiers such as `bg-panel/60` work on token colours.
const token = (name) => `rgb(var(--luim-${name}-rgb) / <alpha-value>)`;

// Shadows use the triplets directly, so their alpha is written in the shadow value.
const shade = (name, alpha) => `rgb(var(--luim-${name}-rgb) / ${alpha})`;

export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      // Mobile-first breakpoints of the Dashboard_Shell (Req 29.3). Tailwind's defaults stay in place.
      screens: {
        tablet: '651px',
        laptop: '951px',
        desktop: '1201px',
        wide: '1550px',
      },
      colors: {
        bg: token('bg'),
        panel: token('panel'),
        line: token('line'),
        fg: token('text'),
        muted: token('muted'),
        accent: token('accent'),
        'accent-2': token('accent-2'),
        chrome: token('chrome'),
        'panel-to': token('panel-to'),
        hover: token('hover'),
        'nav-text': token('nav-text'),
        label: token('label'),
        'label-panel': token('label-panel'),
        'field-border': token('field-border'),
        'on-accent': token('on-accent'),
        'active-from': token('active-from'),
        'active-to': token('active-to'),
        'active-text': token('active-text'),
        'active-border': token('active-border'),
        'progress-track': token('progress-track'),
        focus: token('focus'),
        'toast-bg': token('toast-bg'),
        danger: token('danger'),
      },
      fontFamily: {
        heading: ['var(--luim-font-heading, Georgia, serif)'],
        sans: ['var(--luim-font-body, Arial, sans-serif)'],
        wordmark: ['var(--luim-font-wordmark, Georgia, serif)'],
      },
      boxShadow: {
        card: `0 1px 2px ${shade('chrome', 0.06)}, 0 12px 32px -12px ${shade('chrome', 0.25)}`,
        'card-hover': `0 2px 4px ${shade('chrome', 0.08)}, 0 20px 44px -14px ${shade('chrome', 0.35)}`,
        glow: `0 0 0 1px ${shade('accent', 0.35)}, 0 10px 30px -8px ${shade('accent', 0.45)}`,
        'glow-blue': `0 0 0 1px ${shade('accent-2', 0.35)}, 0 14px 40px -12px ${shade('accent-2', 0.55)}`,
      },
      // Gradients are built from tokens, so they follow the branding too.
      backgroundImage: {
        'shell-gradient': `radial-gradient(60rem 40rem at 85% -10%, ${shade('accent-2', 0.45)}, transparent 60%), radial-gradient(40rem 30rem at -10% 110%, ${shade('accent', 0.18)}, transparent 60%), linear-gradient(160deg, var(--luim-chrome) 0%, var(--luim-panel) 45%, var(--luim-panel-to) 100%)`,
        'hero-gradient': `radial-gradient(30rem 16rem at 100% 0%, ${shade('accent', 0.22)}, transparent 70%), radial-gradient(36rem 20rem at 0% 100%, ${shade('accent-2', 0.55)}, transparent 70%), linear-gradient(120deg, var(--luim-chrome) 0%, var(--luim-panel-to) 55%, var(--luim-chrome) 100%)`,
        'accent-gradient': 'linear-gradient(135deg, var(--luim-accent) 0%, var(--luim-accent-2) 100%)',
        // Subtle dot grid laid over dark bands.
        'dot-grid': `radial-gradient(rgb(var(--luim-text-rgb) / 0.07) 1px, transparent 1px)`,
      },
      backgroundSize: {
        dots: '22px 22px',
      },
    },
  },
  plugins: [],
};
