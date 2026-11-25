import {NovaPresentationProvider} from './components/NovaTaskPresentation';
import React from 'react';
import ReactDOM from 'react-dom/client';
import DesktopGate from './components/DesktopGate';
import App from './App';
import UpdateBanner from './components/UpdateBanner';
import NovaMascot from './components/NovaMascot';
import './styles.css';
import './materials.css';

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <DesktopGate>
      <NovaPresentationProvider><App /><NovaMascot /></NovaPresentationProvider>
      <UpdateBanner />
    </DesktopGate>
  </React.StrictMode>,
);
