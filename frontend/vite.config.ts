import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

// Replace the service-worker cache version placeholder after the build so each
// deploy gets a fresh shell/static cache name (old asset hashes get pruned).
function telaSwBuildIdPlugin() {
  const root = fileURLToPath(new URL('.', import.meta.url));
  let outDir = path.join(root, 'dist');
  return {
    name: 'tela-sw-build-id',
    apply: 'build' as const,
    configResolved(config: { build: { outDir: string } }) {
      outDir = path.resolve(root, config.build.outDir);
    },
    closeBundle() {
      const swPath = path.join(outDir, 'sw.js');
      if (!existsSync(swPath)) return;
      const indexPath = path.join(outDir, 'index.html');
      const indexHtml = existsSync(indexPath) ? readFileSync(indexPath, 'utf8') : '';
      const buildId = createHash('sha256').update(indexHtml).digest('hex').slice(0, 10);
      const source = readFileSync(swPath, 'utf8');
      writeFileSync(swPath, source.replaceAll('__TELA_BUILD_ID__', buildId), 'utf8');
    },
  };
}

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
    plugins: [react(), telaSwBuildIdPlugin()],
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
