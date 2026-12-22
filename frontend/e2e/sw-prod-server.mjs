// Production-build fixture server for PWA service-worker E2E tests.
// Builds the frontend in live mode into dist-sw-e2e and serves it plus a
// minimal same-origin /api/v1 fixture surface (no real backend required).
import http from 'node:http';
import { existsSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const outDir = path.join(root, 'dist-sw-e2e');
const port = Number(process.env.TELA_SW_PORT || 4329);

if (process.env.TELA_SW_SKIP_BUILD !== '1') {
  const viteBin = path.join(root, 'node_modules', 'vite', 'bin', 'vite.js');
  const result = spawnSync(process.execPath, [viteBin, 'build', '--outDir', 'dist-sw-e2e', '--emptyOutDir'], {
    cwd: root,
    env: { ...process.env, VITE_API_MODE: 'live' },
    stdio: 'inherit',
  });
  if (result.status !== 0) process.exit(result.status ?? 1);
}

const PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
  'base64',
);
const VIDEO = Buffer.alloc(3 * 1024 * 1024, 7);

let reviewVersion = 1;
let assetMetaVersion = 1;

function reviewRecord() {
  return {
    id: 'rv_sw_1',
    subject_type: 'render',
    subject_id: 'EP07-01',
    expected_version: reviewVersion,
    gate: 'Q2',
    status: 'pending',
    mode: 'manual',
    authoritative: true,
    verdict: null,
    reason_code: null,
    tags: ['q2', 'pending'],
    notes: null,
    confidence: null,
    evidence: {},
    reviewer: null,
    agent_name: 'fixture-agent',
    model_name: 'fixture-model',
    series_id: 'ollie',
    contact_sheet_url: null,
    supersedes_id: null,
    created_at: '2026-12-19T10:00:00Z',
    updated_at: '2026-12-19T10:00:00Z',
  };
}

function sendJson(res, status, body, extraHeaders = {}) {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(payload),
    'Cache-Control': 'no-store',
    ...extraHeaders,
  });
  res.end(payload);
}

function sendBytes(res, status, buffer, contentType, extraHeaders = {}) {
  res.writeHead(status, {
    'Content-Type': contentType,
    'Content-Length': buffer.length,
    'Cache-Control': 'no-store',
    ...extraHeaders,
  });
  res.end(buffer);
}

function readBody(req) {
  return new Promise((resolve) => {
    const chunks = [];
    req.on('data', (chunk) => chunks.push(chunk));
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
  });
}

function serveStatic(req, res, pathname) {
  let relative = pathname === '/' ? '/index.html' : pathname;
  try {
    relative = decodeURIComponent(relative);
  } catch {
    /* keep raw */
  }
  const target = path.resolve(outDir, `.${relative}`);
  if (!target.startsWith(outDir) || !existsSync(target) || !statSync(target).isFile()) {
    // SPA fallback for app paths (never for /api).
    if (!pathname.startsWith('/api/') && !path.extname(pathname)) {
      const index = path.join(outDir, 'index.html');
      if (existsSync(index)) {
        return sendBytes(res, 200, readFileSync(index), 'text/html; charset=utf-8');
      }
    }
    return sendBytes(res, 404, Buffer.from('not found'), 'text/plain; charset=utf-8');
  }
  const ext = path.extname(target).toLowerCase();
  const types = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.mjs': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.webmanifest': 'application/manifest+json; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.png': 'image/png',
    '.svg': 'image/svg+xml',
  };
  return sendBytes(res, 200, readFileSync(target), types[ext] || 'application/octet-stream');
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', `http://127.0.0.1:${port}`);
  const pathname = url.pathname;
  const method = (req.method || 'GET').toUpperCase();
  const auth = req.headers.authorization || '';

  if (pathname === '/healthz') return sendBytes(res, 200, Buffer.from('ok'), 'text/plain; charset=utf-8');
  if (pathname === '/__test__/reset' && method === 'POST') {
    reviewVersion = 1;
    assetMetaVersion = 1;
    return sendJson(res, 200, { reviewVersion, assetMetaVersion });
  }
  if (pathname === '/__test__/bump' && method === 'POST') {
    reviewVersion += 1;
    assetMetaVersion += 1;
    return sendJson(res, 200, { reviewVersion, assetMetaVersion });
  }
  if (pathname === '/docs' || pathname.startsWith('/docs/')) {
    return sendBytes(res, 200, Buffer.from('<!doctype html><html><body>API docs</body></html>'), 'text/html; charset=utf-8');
  }
  if (pathname === '/api/v1/openapi.json') {
    return sendJson(res, 200, { openapi: '3.1.0', paths: { '/health': {} }, reviewVersion });
  }

  if (pathname.startsWith('/api/v1/')) {
    if (!auth.startsWith('Bearer ')) {
      return sendJson(res, 401, { code: 'unauthorized', message: 'missing bearer token', request_id: 'req_sw_401' });
    }
    if (pathname === '/api/v1/reviews/queue' && method === 'GET') {
      const status = url.searchParams.get('status');
      if (status && status !== 'pending') return sendJson(res, 200, []);
      return sendJson(res, 200, [reviewRecord()]);
    }
    if (pathname === '/api/v1/reviews/rv_sw_1' && method === 'GET') {
      return sendJson(res, 200, reviewRecord());
    }
    if (pathname === '/api/v1/reviews/rv_sw_1/verdict' && method === 'POST') {
      const raw = await readBody(req);
      let body = {};
      try {
        body = JSON.parse(raw || '{}');
      } catch {
        body = {};
      }
      if (body.expected_version !== reviewVersion) {
        return sendJson(res, 409, { code: 'stale_version', message: 'stale version', details: { current_version: reviewVersion } });
      }
      reviewVersion += 1;
      return sendJson(res, 200, { ...reviewRecord(), status: 'decided', verdict: body.verdict ?? 'pass' });
    }
    if (pathname === '/api/v1/assets/a_meta' && method === 'GET') {
      return sendJson(res, 200, { id: 'a_meta', kind: 'render', rev: assetMetaVersion });
    }
    if (pathname === '/api/v1/assets/a_img/thumb' && method === 'GET') {
      const range = String(req.headers.range || '');
      const match = /^bytes=(\d+)-(\d+)$/.exec(range);
      if (match) {
        const start = Number(match[1]);
        const end = Math.min(PNG.length - 1, Number(match[2]));
        return sendBytes(res, 206, PNG.subarray(start, end + 1), 'image/png', {
          'Content-Range': `bytes ${start}-${end}/${PNG.length}`,
        });
      }
      return sendBytes(res, 200, PNG, 'image/png');
    }
    if (pathname === '/api/v1/assets/a_img/content' && method === 'GET') {
      return sendBytes(res, 200, PNG, 'image/png');
    }
    if (pathname === '/api/v1/assets/a_vid/content' && method === 'GET') {
      return sendBytes(res, 200, VIDEO, 'video/mp4');
    }
    return sendJson(res, 404, { code: 'not_found', message: `no fixture for ${pathname}` });
  }

  if (method !== 'GET' && method !== 'HEAD') {
    return sendBytes(res, 405, Buffer.from('method not allowed'), 'text/plain; charset=utf-8');
  }
  return serveStatic(req, res, pathname);
});

server.listen(port, '127.0.0.1', () => {
  console.log(`Tela SW prod fixture server on http://127.0.0.1:${port}`);
});
