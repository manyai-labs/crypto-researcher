import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './cockpit.css';
import { CockpitApp } from './CockpitApp';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <CockpitApp />
  </StrictMode>
);
