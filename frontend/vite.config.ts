import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

// 開發時把 /api 代理到本機 Tela Studio 後端。
// 後端 core Settings.port 預設 8000（TELA_PORT 可覆寫；計劃書舊值 7860）。
// 可用 VITE_BACKEND_TARGET（完整 URL）或 TELA_BACKEND_URL，其次 TELA_PORT 覆寫；
// 走同源 /api proxy 時前端不需要 CORS（後端另有 TELA_CORS_ORIGINS allowlist）。
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', '');
  const backendPort = env.TELA_PORT || '8000';
  const backendTarget = (
    env.VITE_BACKEND_TARGET ||
    env.TELA_BACKEND_URL ||
    `http://127.0.0.1:${backendPort}`
  ).replace(/\/+$/, '');

  return {
    plugins: [react()],
    server: {
      host: '127.0.0.1',
      port: 5173,
      proxy: {
        '/api': {
          target: backendTarget,
          changeOrigin: true,
        },
      },
    },
    build: {
      outDir: 'dist',
      sourcemap: false,
      target: 'es2022',
    },
  };
});
