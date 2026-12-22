/** Register the PWA service worker in production builds (or explicit opt-in). */
export function registerServiceWorker(): void {
  if (typeof window === 'undefined' || !('serviceWorker' in navigator)) return;
  const enabled = import.meta.env.PROD || import.meta.env.VITE_PWA_ENABLED === '1';
  if (!enabled) return;
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch((err) => {
      // Registration is best effort; never break the app because PWA is unavailable.
      console.warn('Tela Studio service worker registration failed:', err);
    });
  });
}
