/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      // Desert Diamond brand kit only (discovery/brand_kit.json). Tints come from opacity
      // modifiers (e.g. brand-navy/80), never from new hues.
      colors: {
        brand: {
          navy: '#081a45', // colors.primary
          gold: '#e8c547', // colors.accent
          surface: '#f4f7fc', // colors.background
          ink: '#0f172a', // colors.text
          bronze: '#cc9f5e', // logo_colors.gold (subject_themes.default.accent_2 ~ #cc9f5f)
          blue: '#0423ba', // logo_colors.blue
          night: '#0b1630', // subject_themes.technology.background_dark
          deep: '#0a2540', // subject_themes.business.background_dark
        },
      },
      fontFamily: {
        heading: ['Fraunces', 'Georgia', 'serif'],
        sans: ['Inter', 'system-ui', '-apple-system', 'Segoe UI', 'Roboto', 'sans-serif'],
      },
      boxShadow: {
        card: '0 1px 2px rgb(8 26 69 / 0.06), 0 12px 32px -12px rgb(8 26 69 / 0.25)',
        'card-hover': '0 2px 4px rgb(8 26 69 / 0.08), 0 20px 44px -14px rgb(8 26 69 / 0.35)',
        glow: '0 0 0 1px rgb(232 197 71 / 0.35), 0 10px 30px -8px rgb(232 197 71 / 0.45)',
        'glow-blue': '0 0 0 1px rgb(4 35 186 / 0.35), 0 14px 40px -12px rgb(4 35 186 / 0.55)',
      },
      backgroundImage: {
        'brand-shell':
          'radial-gradient(60rem 40rem at 85% -10%, rgb(4 35 186 / 0.45), transparent 60%), radial-gradient(40rem 30rem at -10% 110%, rgb(204 159 94 / 0.18), transparent 60%), linear-gradient(160deg, #0b1630 0%, #081a45 45%, #0a2540 100%)',
        'brand-hero':
          'radial-gradient(30rem 16rem at 100% 0%, rgb(232 197 71 / 0.22), transparent 70%), radial-gradient(36rem 20rem at 0% 100%, rgb(4 35 186 / 0.55), transparent 70%), linear-gradient(120deg, #081a45 0%, #0a2540 55%, #0b1630 100%)',
        'brand-accent': 'linear-gradient(135deg, #e8c547 0%, #cc9f5e 100%)',
        // Subtle dot grid laid over dark bands.
        'brand-dots': 'radial-gradient(rgb(255 255 255 / 0.07) 1px, transparent 1px)',
      },
      backgroundSize: {
        dots: '22px 22px',
      },
    },
  },
  plugins: [],
};
