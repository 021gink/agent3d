// Screenshot examples/geneva/web/geneva.html at a few crank phases and report console errors.
// node shot.mjs <node_modules> <web_dir> <out_dir>
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';

const [nm, webDir, outDir] = process.argv.slice(2);
const require = createRequire(path.join(nm, 'noop.js'));
const { chromium } = require('playwright');

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript',
  '.json': 'application/json', '.glb': 'model/gltf-binary', '.wasm': 'application/wasm' };

const server = http.createServer((req, res) => {
  const p = decodeURIComponent(new URL(req.url, 'http://x').pathname);
  const f = path.join(webDir, p === '/' ? 'geneva.html' : p.slice(1));
  fs.readFile(f, (err, data) => {
    if (err) { res.writeHead(404); res.end('not found'); return; }
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(f).toLowerCase()] || 'application/octet-stream' });
    res.end(data);
  });
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;

const browser = await chromium.launch({
  headless: true,
  args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist',
    '--enable-webgl', '--no-sandbox'],
});
const page = await browser.newPage({ viewport: { width: 1500, height: 900 }, deviceScaleFactor: 1 });
const log = [];
page.on('console', (m) => { if (['error', 'warning'].includes(m.type())) log.push(`${m.type()}: ${m.text()}`.slice(0, 300)); });
page.on('pageerror', (e) => log.push(`pageerror: ${e.message}`.slice(0, 300)));

await page.goto(`http://127.0.0.1:${port}/geneva.html`);
await page.waitForFunction(() => window.__geneva, null, { timeout: 30000 });
await page.waitForTimeout(1500);

fs.mkdirSync(outDir, { recursive: true });
const info = await page.evaluate(() => ({
  lawCheck: document.getElementById('law-check').textContent,
  lawErrDeg: window.__geneva.lawErr * 180 / Math.PI,
  verify: document.getElementById('verify').textContent,
}));
console.log(JSON.stringify(info, null, 1));

const shots = [[0, 'p000'], [-40, 'm040'], [90, 'p090'], [180, 'p180']];
for (const [phi, tag] of shots) {
  await page.evaluate((p) => { window.__geneva.setView(false); window.__geneva.setPhase(p); }, phi);
  await page.waitForTimeout(350);
  await page.screenshot({ path: path.join(outDir, `scene_${tag}.png`) });
}
await page.evaluate(() => { window.__geneva.setView(true); window.__geneva.setPhase(0); });
await page.waitForTimeout(350);
await page.screenshot({ path: path.join(outDir, 'scene_top.png') });

console.log('console:', JSON.stringify(log, null, 1));
await browser.close();
server.close();
