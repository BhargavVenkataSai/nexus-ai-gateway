import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter, Routes, Route } from 'react-router'
import { queries, restore } from './services/account'
import { Account } from './Account'
import { HealthPage } from './HealthPage'
import './style.css'
import './account.css'

let unavailable = false
if (location.pathname !== '/status') {
  try { await restore() } catch { unavailable = true }
}
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queries}>
      <BrowserRouter>
        <Routes>
          <Route path="/status" element={<HealthPage />} />
          <Route path="*" element={<Account unavailable={unavailable} />} />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
)
