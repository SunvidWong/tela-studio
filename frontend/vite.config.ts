import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 開發時把 /api 代理到本機 Tela Studio 後端（MVP 綁 127.0.0.1:7860）。
// 目前前端預設走 mock 資料（VITE_API_MODE=mock）；切成 live 時即打 /api/v1。
export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:7860',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    target: 'es2022',
  },
});
