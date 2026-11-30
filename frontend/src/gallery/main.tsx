// Every shared component with invented content, for checking by eye, keyboard and axe.

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '../index.css'
import { Gallery } from './Gallery.tsx'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Gallery />
  </StrictMode>,
)
