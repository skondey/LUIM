import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import App from './App';
import { applyBranding } from './branding/apply';
import { BrandingProvider } from './branding/BrandingProvider';
import { firstPaintSnapshot } from './branding/firstPaint';
import { AuthProvider } from './auth/AuthContext';
import { ConsentProvider } from './consent/ConsentContext';
import './index.css';
import './styles/fonts.css';
import './styles/luim.css';
import { browserStorage, migrateStorageKeys } from './storage/migrateKeys';

const rootElement = document.getElementById('root');
if (!rootElement) {
  throw new Error('Root element #root not found');
}

// Req 6.1: migrate legacy storage keys before any component reads a preference.
try {
  migrateStorageKeys(browserStorage('localStorage'), browserStorage('sessionStorage'));
} catch {
  // The migrator does not throw. This guard keeps the dashboard loading regardless.
}

// Req 26.2, 26.3: the first frame uses the cached branding of the stored owner, or the bundled Default.
try {
  const first = firstPaintSnapshot();
  if (first) applyBranding(first.values);
} catch {
  // The stylesheet's own values stay in place.
}

createRoot(rootElement).render(
  <StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <BrandingProvider>
          <ConsentProvider>
            <App />
          </ConsentProvider>
        </BrandingProvider>
      </AuthProvider>
    </BrowserRouter>
  </StrictMode>,
);
