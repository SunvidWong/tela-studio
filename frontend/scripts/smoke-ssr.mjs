// 以 Vite SSR 載入 src/smoke.tsx 並執行頁面 SSR 冒煙；不啟動 dev server、不發真實 HTTP。
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

const server = await createServer({
  root,
  configFile: path.join(root, 'vite.config.ts'),
  server: { middlewareMode: true },
  appType: 'custom',
  logLevel: 'error',
});

try {
  const mod = await server.ssrLoadModule('/src/smoke.tsx');
  const result = await mod.runSmoke();
  console.log('SSR smoke OK');
  console.log(`mock pages rendered: ${result.mockPages.length}`);
  for (const line of result.mockPages) console.log(`  - ${line}`);
  console.log(`live pages rendered (loading state, no HTTP): ${result.livePages.length}`);
  for (const line of result.livePages) console.log(`  - ${line}`);
  console.log('checks:');
  for (const line of result.checks) console.log(`  - ${line}`);
} catch (err) {
  console.error('SSR smoke FAILED');
  console.error(err);
  process.exitCode = 1;
} finally {
  await server.close();
}
