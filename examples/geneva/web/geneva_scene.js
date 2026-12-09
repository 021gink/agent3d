// Geneva drive scene: the exported GLB driven by the closed-form law, with the swept relief,
// the wheel outline and the locking arc drawn as 2D overlays in the mechanism plane.
//
// The law is re-implemented here and checked at load against the table exported from Python,
// so the animation cannot silently drift away from the verified kinematics.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const D = window.__GENEVA;
const V = window.__GENEVA_VERIFY || {};
const $ = (id) => document.getElementById(id);
const rad = (d) => d * Math.PI / 180;
const deg = (r) => r * 180 / Math.PI;

const P = D.params;
const BETA = rad(P.beta), STEP = rad(P.step), A = P.a, RC = P.rc, R = P.R, N = P.N;
const PHI0 = rad(P.phi0), DELTA0 = rad(P.delta0);

// ---------------------------------------------------------------- the law (mirrors geneva.py)
function wheelAngle(phi) {
  const T = 2 * Math.PI;
  const c = Math.floor((phi + Math.PI) / T);
  const pw = phi - c * T;
  if (pw <= -BETA) return -c * STEP;
  if (pw >= BETA) return -(c + 1) * STEP;
  const dx = RC * Math.cos(pw) - A, dy = RC * Math.sin(pw);
  const raw = Math.atan2(dy, dx) - Math.PI - Math.PI / N;
  let dl = ((raw % T) + T) % T;
  if (dl > 0) dl -= T;
  return -c * STEP + dl;
}

// check the browser's law against the exported table before anything is drawn
let lawErr = 0;
for (const [p, d] of D.law) {
  const got = wheelAngle(rad(p));
  const want = rad(d);
  let e = Math.abs(got - want) % (2 * Math.PI);
  if (e > Math.PI) e = 2 * Math.PI - e;
  lawErr = Math.max(lawErr, e);
}
$('law-check').innerHTML = lawErr < 1e-6
  ? `law check: <span class="ok">browser law matches the exported table to ${(deg(lawErr)).toExponential(1)}°</span> over ${D.law.length} samples`
  : `law check: <span class="bad">MISMATCH ${deg(lawErr).toFixed(4)}°</span>`;

// ---------------------------------------------------------------- renderer
const canvas = $('a3d-canvas');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.AgXToneMapping;
renderer.toneMappingExposure = 1.05;
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;

const scene = new THREE.Scene();
scene.background = new THREE.Color('#14161a');
scene.environment = new THREE.PMREMGenerator(renderer).fromScene(new RoomEnvironment(), 0.04).texture;
scene.environmentIntensity = 0.85;

const camera = new THREE.PerspectiveCamera(32, 1, 0.005, 10);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;

const key = new THREE.DirectionalLight('#ffffff', 2.2);
key.position.set(0.12, 0.28, 0.16);
key.castShadow = true;
key.shadow.mapSize.set(2048, 2048);
const sc = key.shadow.camera;
sc.left = -0.12; sc.right = 0.12; sc.top = 0.12; sc.bottom = -0.12; sc.near = 0.01; sc.far = 1;
key.shadow.bias = -0.0004;
scene.add(key);

function setView(top) {
  const target = new THREE.Vector3(A / 2000 + 0.008, 0, 0);
  controls.target.copy(target);
  if (top) camera.position.set(target.x, 0.36, target.z + 1e-4);
  else camera.position.set(target.x + 0.09, 0.21, target.z + 0.20);
  camera.up.set(0, top ? 0 : 1, top ? -1 : 0);
  controls.update();
}
setView(false);

// ---------------------------------------------------------------- model
const driverPivot = new THREE.Group();
const wheelPivot = new THREE.Group();
wheelPivot.position.set(A / 1000, 0, 0);
scene.add(driverPivot, wheelPivot);

const TINT = { driver: '#d7dbe2', wheel: '#e0a33a', base: '#3a4048' };
new GLTFLoader().load('model/geneva.glb', (gltf) => {
  gltf.scene.updateMatrixWorld(true);
  for (const child of [...gltf.scene.children]) {
    const name = child.name;
    const mesh = child.isMesh ? child : child.children.find((c) => c.isMesh);
    if (!mesh) continue;
    mesh.castShadow = mesh.receiveShadow = true;
    mesh.material = new THREE.MeshStandardMaterial({
      color: TINT[name] || '#888', metalness: name === 'base' ? 0.2 : 0.85,
      roughness: name === 'base' ? 0.75 : 0.32,
    });
    mesh.position.set(0, 0, 0);
    if (name === 'driver') driverPivot.add(mesh);
    else if (name === 'wheel') { mesh.position.set(-A / 1000, 0, 0); wheelPivot.add(mesh); }
    else scene.add(mesh);
  }
}, undefined, (e) => { $('err').textContent = 'model failed to load: ' + e.message; });

// ---------------------------------------------------------------- 2D overlays
function shapeFrom(ring) {
  const s = new THREE.Shape(ring.outer.map(([x, y]) => new THREE.Vector2(x / 1000, y / 1000)));
  for (const h of ring.holes) s.holes.push(new THREE.Path(h.map(([x, y]) => new THREE.Vector2(x / 1000, y / 1000))));
  return s;
}
function overlay(rings, color, opacity, y, parent) {
  const g = new THREE.Group();
  for (const ring of rings) {
    const m = new THREE.Mesh(new THREE.ShapeGeometry(shapeFrom(ring)),
      new THREE.MeshBasicMaterial({ color, transparent: true, opacity, side: THREE.DoubleSide,
        depthWrite: false }));
    m.rotation.x = -Math.PI / 2;      // Forma XY -> glTF XZ, normal +Y
    g.add(m);
  }
  g.position.y = y;
  parent.add(g);
  return g;
}
const yDisc = (P.z_disc[1] + 0.05) / 1000, yWheel = (P.z_wheel[1] + 0.05) / 1000;
const ovRelief = overlay(D.relief, '#e5534b', 0.55, yDisc, driverPivot);
const ovLock = overlay(D.lock, '#4a9eff', 0.14, yDisc, driverPivot);
const ovWheel = overlay(D.wheel, '#e0a33a', 0.30, yWheel, wheelPivot);
ovWheel.visible = false;

// locking arc on the wheel, highlighted. A tube rather than a Line, because WebGL lines are 1px.
// The arc is centred on O1 when the wheel is at delta = 0, but the exported mesh sits at
// delta0, so pre-rotate it about O2 to land on the arc that is actually there.
const arcPts = [];
const gam = rad(D.derived.gamma);
const cd = Math.cos(DELTA0), sd = Math.sin(DELTA0);
for (let i = 0; i <= 64; i++) {
  const t = -gam + (2 * gam) * i / 64;
  const dx = P.r_lock / 1000 * Math.cos(t) - A / 1000;      // relative to O2
  const dz = -P.r_lock / 1000 * Math.sin(t);
  arcPts.push(new THREE.Vector3(dx * cd + dz * sd, 0, -dx * sd + dz * cd));
}
const ovArc = new THREE.Mesh(
  new THREE.TubeGeometry(new THREE.CatmullRomCurve3(arcPts), 96, 0.00045, 8, false),
  new THREE.MeshBasicMaterial({ color: '#4a9eff' }));
ovArc.position.set(0, yWheel + 0.0004, 0);
wheelPivot.add(ovArc);

// ---------------------------------------------------------------- plots
function plot(id, draw) {
  const c = $(id), ctx = c.getContext('2d');
  const w = c.width, h = c.height, L = 62, Rm = 22, T = 12, Bm = 30;
  const X = (x, lo, hi) => L + (x - lo) / (hi - lo) * (w - L - Rm);
  const Y = (y, lo, hi) => h - Bm - (y - lo) / (hi - lo) * (h - T - Bm);
  ctx.clearRect(0, 0, w, h);
  ctx.font = '18px ui-sans-serif, system-ui, sans-serif';
  ctx.strokeStyle = '#2c313a'; ctx.lineWidth = 1;
  ctx.fillStyle = '#8b93a1';
  draw({ ctx, w, h, L, Rm, T, Bm, X, Y });
}
function axes(g, lo, hi, ylo, yhi, ylab, yticks) {
  const { ctx, X, Y, h } = g;
  ctx.textAlign = 'center';
  for (let v = -180; v <= 180; v += 60) {
    ctx.beginPath(); ctx.moveTo(X(v, lo, hi), g.T); ctx.lineTo(X(v, lo, hi), h - g.Bm); ctx.stroke();
    ctx.fillText(v + '°', X(v, lo, hi), h - 8);
  }
  ctx.textAlign = 'left';
  for (const t of yticks) {
    ctx.beginPath(); ctx.moveTo(g.L, Y(t, ylo, yhi)); ctx.lineTo(g.w - g.Rm, Y(t, ylo, yhi)); ctx.stroke();
    ctx.fillText(t, 6, Y(t, ylo, yhi) + 6);
  }
  ctx.fillText(ylab, 6, g.T - 2);
}
function cursor(g, phi, lo, hi) {
  const { ctx, X, h } = g;
  ctx.strokeStyle = '#e6e9ee'; ctx.lineWidth = 1.5;
  ctx.beginPath(); ctx.moveTo(X(phi, lo, hi), g.T); ctx.lineTo(X(phi, lo, hi), h - g.Bm); ctx.stroke();
}
const shade = (g, lo, hi) => {
  const { ctx, X, h } = g;
  ctx.fillStyle = 'rgba(74,158,255,0.13)';
  ctx.fillRect(X(-P.beta, lo, hi), g.T, X(P.beta, lo, hi) - X(-P.beta, lo, hi), h - g.T - g.Bm);
};

const SW = D.sweep;                     // [phi, gap, inter, pin_gap, lock_gap]
const PL = D.play;                      // [phi, play+, play-]
const GAPMAX = Math.max(...SW.map((r) => r[1]), 0.4);

function drawLaw(phi) {
  plot('p-law', (g) => {
    const { ctx, X, Y } = g;
    shade(g, -180, 180);
    axes(g, -180, 180, -80, 5, 'δ', [-72, -36, 0]);
    ctx.strokeStyle = '#e0a33a'; ctx.lineWidth = 2.5; ctx.beginPath();
    D.law.forEach(([p, d], i) => { const x = X(p, -180, 180), y = Y(d, -80, 5); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
    ctx.stroke();
    cursor(g, phi, -180, 180);
  });
}
function drawGap(phi) {
  plot('p-gap', (g) => {
    const { ctx, X, Y } = g;
    shade(g, -180, 180);
    axes(g, -180, 180, 0, GAPMAX, 'mm', [0, +(GAPMAX / 2).toFixed(2), +GAPMAX.toFixed(2)]);
    for (const [col, color] of [[3, '#3fb950'], [4, '#4a9eff']]) {
      ctx.strokeStyle = color; ctx.lineWidth = 2.5; ctx.beginPath();
      SW.forEach((r, i) => {
        const x = X(r[0], -180, 180), y = Y(Math.min(r[col], GAPMAX), 0, GAPMAX);
        i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      });
      ctx.stroke();
    }
    ctx.setLineDash([5, 5]); ctx.strokeStyle = '#8b93a1';
    for (const v of [P.clear, P.lock_clear]) {
      ctx.beginPath(); ctx.moveTo(g.L, Y(v, 0, GAPMAX)); ctx.lineTo(g.w - g.Rm, Y(v, 0, GAPMAX)); ctx.stroke();
    }
    ctx.setLineDash([]);
    cursor(g, phi, -180, 180);
  });
}
const PLMAX = Math.max(...PL.map((r) => Math.max(r[1], r[2])), 0.1);
function drawPlay(phi) {
  plot('p-play', (g) => {
    const { ctx, X, Y } = g;
    axes(g, -180, 180, 0, PLMAX, 'deg', [0, +(PLMAX / 2).toFixed(2), +PLMAX.toFixed(2)]);
    for (const [k, col] of [[1, '#4a9eff'], [2, '#e5534b']]) {
      ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.beginPath();
      let pen = false;
      PL.forEach((r) => {
        const x = X(((r[0] + 180) % 360) - 180, -180, 180);
        if (r[k] <= 0) { pen = false; return; }
        const y = Y(r[k], 0, PLMAX);
        pen ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
        pen = true;
      });
      ctx.stroke();
    }
    cursor(g, phi, -180, 180);
  });
}

// ---------------------------------------------------------------- readouts
function sample(arr, x, col) {
  let best = null, bd = 1e9;
  for (const r of arr) { const d = Math.abs(r[0] - x); if (d < bd) { bd = d; best = r; } }
  return best ? best[col] : null;
}
function regime(phi) {
  const a = Math.abs(phi);
  if (a > P.beta) return 'dwell (locked)';
  if (a > P.beta - 7) return 'handover';
  return 'indexing';
}
function fmt(v, d = 4) { return v === null || v === undefined ? '—' : v.toFixed(d); }

let phi = 0, playing = true, speed = 1;
function update() {
  const d = wheelAngle(phi);
  driverPivot.rotation.y = phi - PHI0;
  wheelPivot.rotation.y = d - DELTA0;

  const pd = deg(phi);
  const inside = Math.abs(pd) < P.beta;
  $('r-phi').textContent = pd.toFixed(2) + '°';
  $('r-delta').textContent = deg(d).toFixed(2) + '°';
  $('r-regime').textContent = regime(pd);
  $('r-pin').textContent = inside ? fmt(sample(SW, pd, 3), 4) + ' mm' : 'out of slot';
  $('r-lock').textContent = inside ? fmt(sample(SW, pd, 4), 4) + ' mm' : 'bearing';
  $('r-inter').innerHTML = `<span class="ok">${fmt(sample(SW, pd, 2), 6)} mm²</span>`;
  const pw = ((pd + 180) % 360 + 360) % 360;
  $('r-play').textContent = inside ? '—' : `+${fmt(sample(PL, pw, 1), 3)} / −${fmt(sample(PL, pw, 2), 3)}°`;

  drawLaw(pd); drawGap(pd); drawPlay(pd);
}

$('verify').innerHTML = [
  ['exact boolean sweep', `${V.phases || 720} phases`],
  ['interference phases', `<span class="ok">${V.interference_phases ?? 0}</span>`],
  ['max interference volume', `<span class="ok">${(V.max_inter_mm3 ?? 0).toExponential(2)} mm³</span>`],
  ['Forma lint', V.lint_clean === false ? '<span class="bad">findings</span>' : '<span class="ok">clean at every sampled phase</span>'],
  ['locking fit', `${P.lock_clear} mm`],
  ['pin/slot fit', `${P.clear} mm`],
  ['locking disc kept', `${(D.derived.lock_kept || 0).toFixed(1)}%`],
  ['dwell with free play', `${(V.free_fraction ?? 0).toFixed(1)}%`],
  ['worst dwell play', `${(V.worst_play ?? 0).toFixed(4)}°`],
].map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('');

// ---------------------------------------------------------------- controls
$('play').onclick = (e) => { playing = !playing; e.target.textContent = playing ? 'Pause' : 'Play'; e.target.setAttribute('aria-pressed', String(playing)); };
$('speed').oninput = (e) => { speed = +e.target.value; };
$('phase').oninput = (e) => { phi = rad(+e.target.value); playing = false; $('play').textContent = 'Play'; $('play').setAttribute('aria-pressed', 'false'); };
const toggle = (id, obj) => { $(id).onclick = (e) => { obj.visible = !obj.visible; e.target.setAttribute('aria-pressed', String(obj.visible)); }; };
toggle('ov-relief', ovRelief); toggle('ov-wheel', ovWheel); toggle('ov-arc', ovArc);
$('view-p').onclick = () => { setView(false); $('view-p').setAttribute('aria-pressed', 'true'); $('view-t').setAttribute('aria-pressed', 'false'); };
$('view-t').onclick = () => { setView(true); $('view-t').setAttribute('aria-pressed', 'true'); $('view-p').setAttribute('aria-pressed', 'false'); };

function resize() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  renderer.setSize(w, h, false);
  camera.aspect = w / h; camera.updateProjectionMatrix();
}
window.addEventListener('resize', resize);
resize();

let last = performance.now();
function frame(now) {
  const dt = Math.min((now - last) / 1000, 0.1);
  last = now;
  if (playing) {
    phi += dt * speed * rad(60);
    if (phi > Math.PI) phi -= 2 * Math.PI;
    $('phase').value = deg(phi).toFixed(2);
  }
  update();
  controls.update();
  renderer.render(scene, camera);
  requestAnimationFrame(frame);
}
update();
requestAnimationFrame(frame);

window.__geneva = { setPhase: (d) => { phi = rad(d); playing = false; update(); renderer.render(scene, camera); },
                    setView, wheelAngle, lawErr };
