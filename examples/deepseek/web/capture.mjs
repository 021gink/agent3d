// Deterministic frame capture for the DeepSeek token-flow film.
//   node capture.mjs <args.json>
// args: { node_modules?, dir, out_dir, width, height, fps, t0, t1, times?: number[], shots?: string[] }
// `dir` and `out_dir` are resolved against the folder of the args file, so the checked-in _args*.json work from
// any checkout. `node_modules` (playwright + three) defaults to $A3D_WEB_NODE_MODULES, then to the folder that
// `setup.sh --with-web` fills (~/.cache/agent3d/web/node_modules).
// The page exposes window.__seek(t): the whole film is a pure function of t, so every frame is reproducible.
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';

const argsFile = path.resolve(process.argv[2]);
const args = JSON.parse(fs.readFileSync(argsFile, 'utf8'));
const base = path.dirname(argsFile);
args.dir = path.resolve(base, args.dir ?? '.');
args.out_dir = path.resolve(base, args.out_dir);
args.node_modules = args.node_modules ?? process.env.A3D_WEB_NODE_MODULES
  ?? path.join(os.homedir(), '.cache', 'agent3d', 'web', 'node_modules');
const require = createRequire(path.join(args.node_modules, 'noop.js'));
const { chromium } = require('playwright');
// index.html pins three@0.170.0 on jsDelivr; serve those URLs from the local copy when it is there, so a capture
// needs no network and always uses the exact same three.js build.
const THREE_CDN = 'https://cdn.jsdelivr.net/npm/three@0.170.0/';
const THREE_LOCAL = path.join(args.node_modules, 'three');

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.json': 'application/json', '.png': 'image/png' };
const server = http.createServer((req, res) => {
  const p = decodeURIComponent(new URL(req.url, 'http://x').pathname);
  const f = path.join(args.dir, p === '/' ? 'index.html' : p.slice(1));
  fs.readFile(f, (err, data) => {
    if (err) { res.writeHead(404); res.end('not found'); return; }
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(f).toLowerCase()] || 'application/octet-stream' });
    res.end(data);
  });
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
fs.mkdirSync(args.out_dir, { recursive: true });

const consoleLog = [];
let browser;
try {
  browser = await chromium.launch({
    headless: true,
    executablePath: process.env.A3D_CHROMIUM || undefined,
    args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--enable-webgl', '--no-sandbox'],
  });
  const page = await browser.newPage({ viewport: { width: args.width, height: args.height }, deviceScaleFactor: 1 });
  page.on('console', (m) => { if (['error', 'warning'].includes(m.type())) consoleLog.push(`${m.type()}: ${m.text()}`.slice(0, 300)); });
  page.on('pageerror', (e) => consoleLog.push(`pageerror: ${e.message}`.slice(0, 300)));
  if (fs.existsSync(path.join(THREE_LOCAL, 'build', 'three.module.js'))) {
    await page.route(`${THREE_CDN}**`, (route) => {
      const rel = new URL(route.request().url()).pathname.slice(new URL(THREE_CDN).pathname.length);
      const f = path.join(THREE_LOCAL, rel);
      if (!f.startsWith(THREE_LOCAL + path.sep) || !fs.existsSync(f)) return route.continue();
      return route.fulfill({ path: f, contentType: 'text/javascript' });
    });
  }
  await page.goto(`http://127.0.0.1:${port}/index.html?capture=1`);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 60000 });
  const duration = await page.evaluate(() => window.__duration);

  if (args.times) {
    for (const t of args.times) {
      await page.evaluate((x) => window.__seek(x), t);
      await page.screenshot({ path: path.join(args.out_dir, `t${String(t).replace('.', '_')}.png`) });
    }
  } else {
    const t0 = args.t0 ?? 0, t1 = args.t1 ?? duration, fps = args.fps ?? 24;
    const n = Math.round((t1 - t0) * fps);
    for (let i = 0; i < n; i++) {
      await page.evaluate((x) => window.__seek(x), t0 + i / fps);
      await page.screenshot({ path: path.join(args.out_dir, `f${String(i).padStart(5, '0')}.png`) });
      if (i % 48 === 0) process.stderr.write(`[capture] ${i}/${n}\n`);
    }
  }
  console.log(JSON.stringify({ ok: true, duration, console: consoleLog.slice(-20) }));
} catch (e) {
  console.log(JSON.stringify({ ok: false, error: String(e && e.message || e), console: consoleLog.slice(-20) }));
} finally {
  if (browser) await browser.close();
  server.close();
}
