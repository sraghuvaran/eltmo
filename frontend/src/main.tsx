import './oldKeys'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/inter/opsz.css'
import '@fontsource-variable/gabarito/index.css'
import '@fontsource-variable/jetbrains-mono/index.css'
import '@xyflow/react/dist/style.css'
import './index.css'
import App from './App.tsx'
import { keepZoom } from './components/keepZoom'
import { PageBoundary } from './components/PageBoundary'

keepZoom()
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <PageBoundary whole><App /></PageBoundary>
  </StrictMode>,
)
