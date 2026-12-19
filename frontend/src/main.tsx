import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import './styles.css';

const rootEl = document.getElementById('root');
if (!rootEl) {
  throw new Error('找不到 #root 掛載節點');
}

createRoot(rootEl).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
