/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      // Desert Diamond brand palette (confirmed by the user, see discovery/brand.json).
      colors: {
        brand: {
          navy: '#081a45',
          gold: '#e8c547',
          surface: '#f4f7fc',
          ink: '#0f172a',
        },
      },
      fontFamily: {
        heading: ['Fraunces', 'Georgia', 'serif'],
        sans: ['Inter', 'system-ui', '-apple-system', 'Segoe UI', 'Roboto', 'sans-serif'],
      },
    },
  },
  plugins: [],
};
