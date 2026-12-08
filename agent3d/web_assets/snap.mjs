// Headless three.js snapshot: node snap.mjs <args.json> <result.json>
// Serves the viewer + three + the model from a throwaway localhost server, drives Chromium (SwiftShader WebGL)
// with Playwright, screenshots each requested view and reports the viewer's glTF/WebGL stats.
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';

const args = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const resultPath = process.argv[3];
const require = createRequire(path.join(args.node_modules, 'noop.js'));
const { chromium } = require('playwright');

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.json': 'application/json',
  '.glb': 'model/gltf-binary', '.gltf': 'model/gltf+json', '.bin': 'application/octet-stream', '.png': 'image/png',
  '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.ktx2': 'image/ktx2', '.wasm': 'application/wasm' };

function resolveUrl(u) {
  const p = decodeURIComponent(new URL(u, 'http://x').pathname);
  if (p.startsWith('/three/')) return path.join(args.three_dir, p.slice(7));
  if (p.startsWith('/model/')) return path.join(path.dirname(args.model), p.slice(7));
  return path.join(args.viewer_dir, p === '/' ? 'index.html' : p.slice(1));
}

const server = http.createServer((req, res) => {
  const f = resolveUrl(req.url);
  fs.readFile(f, (err, data) => {
    if (err) { res.writeHead(404); res.end('not found'); return; }
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(f).toLowerCase()] || 'application/octet-stream' });
    res.end(data);
  });
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;

const result = { ok: false, console: [], views: [] };
let browser;
try {
  browser = await chromium.launch({
    headless: true,
    executablePath: process.env.A3D_CHROMIUM || undefined,
    args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--enable-webgl', '--no-sandbox'],
  });
  const page = await browser.newPage({ viewport: { width: args.width, height: args.height }, deviceScaleFactor: 1 });
  page.on('console', (m) => { if (['error', 'warning'].includes(m.type())) result.console.push(`${m.type()}: ${m.text()}`.slice(0, 400)); });
  page.on('pageerror', (e) => result.console.push(`pageerror: ${e.message}`.slice(0, 400)));
  await page.addInitScript((c) => { window.__A3D_CONFIG = c; }, args.config);
  const model = 'model/' + encodeURIComponent(path.basename(args.model));
  await page.goto(`http://127.0.0.1:${port}/index.html?snap=1&model=${model}`);
  await page.waitForFunction(() => window.__a3d && (window.__a3d.ready || window.__a3d.error), null, { timeout: args.timeout_ms });
  const state = await page.evaluate(() => ({ error: window.__a3d.error, stats: window.__a3d.stats, errors: window.__a3d.errors }));
  if (state.error) throw new Error(state.error);
  result.stats = state.stats;
  result.page_errors = state.errors;
  for (const v of args.views) {
    await page.evaluate(([az, el]) => window.__a3d.setView(az, el), [v.az, v.el]);
    await page.evaluate(() => window.__a3d.renderFrames(3));
    await page.locator('#a3d-canvas').screenshot({ path: v.path });
    result.views.push(v.path);
  }
  result.webgl = await page.evaluate(() => {
    const gl = window.__a3d.renderer.getContext();
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    return { version: gl.getParameter(gl.VERSION), renderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER) };
  });
  result.ok = true;
} catch (e) {
  result.error = String(e && e.message || e);
} finally {
  if (browser) await browser.close();
  server.close();
  fs.writeFileSync(resultPath, JSON.stringify(result));
}
