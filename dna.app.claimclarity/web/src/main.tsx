import React from 'react';
import ReactDOM from 'react-dom/client';
import './index.css';
import App from './App';
import { ErrorBoundary } from './components/ErrorBoundary';
import { installGlobalErrorHandlers } from './lib/errorReporting';
import { loadMath, preloadMarkdown } from './components/parts/Markdown';
import { preloadCharts } from './components/parts/ChartView';
import { scheduleIdlePrefetch } from './lib/idlePrefetch';
import { adoptBootDraft, restoreBootFocus } from './lib/bootShell';
import { installTrustedTypes } from './security/trustedTypes';

installGlobalErrorHandlers();
installTrustedTypes();
adoptBootDraft();

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </React.StrictMode>,
);
requestAnimationFrame(() => requestAnimationFrame(() => restoreBootFocus()));

scheduleIdlePrefetch([preloadMarkdown, loadMath, preloadCharts], { conn: (navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string } }).connection });
