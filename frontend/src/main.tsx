import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import { ClerkProvider } from '@clerk/react'
import { clerkAppearance, clerkLocalization } from './lib/clerk-ui.ts'
import { clerkPublishableKey } from './lib/clerk-config.ts'
import App from './App.tsx'
import { ClerkBoundApp } from './components/clerk-bound-app.tsx'
import './index.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {clerkPublishableKey ? (
      <ClerkProvider
        publishableKey={clerkPublishableKey}
        appearance={clerkAppearance}
        localization={clerkLocalization}
      >
        <ClerkBoundApp />
      </ClerkProvider>
    ) : (
      <App />
    )}
  </StrictMode>,
)
