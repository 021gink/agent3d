// agent3d three.js viewer (three r170). Used three ways:
//   1. render.web  - headless Chromium (Playwright) screenshots + glTF/WebGL compatibility stats
//   2. web.package - self-contained viewer folder you can deploy anywhere (static hosting)
//   3. by hand     - serve a folder and open index.html?model=model/asset.glb
// Config comes from window.__A3D_CONFIG (injected) merged with URL params.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { DRACOLoader } from 'three/addons/loaders/DRACOLoader.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { MeshoptDecoder } from 'three/addons/libs/meshopt_decoder.module.js';

const errors = [];
const api = { ready: false, error: null, stats: null, errors };
window.__a3d = api;
window.addEventListener('error', (e) => errors.push(String(e.message || e)));
window.addEventListener('unhandledrejection', (e) => errors.push(String(e.reason && e.reason.message || e.reason)));

const qs = new URLSearchParams(location.search);
const cfg = Object.assign({
  model: 'model/asset.glb', title: '', mode: 'beauty', ui: true, autorotate: false,
  rig: { camera: { az: 35, el: 18, lens: 60 }, lights: [], web: { env: 'room', env_intensity: 1, background: '#cfd1d4', exposure: 1 } },
  framing: 1.15, shadows: true,
}, window.__A3D_CONFIG || {});
for (const k of ['mode', 'title']) if (qs.has(k)) cfg[k] = qs.get(k);
// URLSearchParams decodes the query layer. Encode literal filename components for the HTTP path.
if (qs.has('model')) cfg.model = qs.get('model').split('/').map(encodeURIComponent).join('/');
if (qs.has('snap')) { cfg.ui = false; cfg.autorotate = false; }
if (qs.has('autorotate')) cfg.autorotate = qs.get('autorotate') !== '0';
const web = Object.assign({ env: 'room', env_intensity: 1, background: '#cfd1d4', exposure: 1 }, cfg.rig.web || {});
if (cfg.background) web.background = cfg.background;
if (qs.has('bg')) web.background = '#' + qs.get('bg').replace('#', '');

const canvas = document.getElementById('a3d-canvas');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true, powerPreference: 'high-performance' });
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.setSize(window.innerWidth, window.innerHeight, false);
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.AgXToneMapping;
renderer.toneMappingExposure = web.exposure;
renderer.shadowMap.enabled = !!cfg.shadows;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;

const scene = new THREE.Scene();
scene.background = new THREE.Color(web.background);
const pmrem = new THREE.PMREMGenerator(renderer);
const room = new RoomEnvironment();
scene.environment = pmrem.fromScene(room, 0.04).texture;
room.dispose();
pmrem.dispose();
scene.environmentIntensity = web.env_intensity;

const lens = (cfg.rig.camera && cfg.rig.camera.lens) || 50;
const vfov = THREE.MathUtils.radToDeg(2 * Math.atan(12 / lens)); // 36x24 mm sensor
const camera = new THREE.PerspectiveCamera(vfov, window.innerWidth / window.innerHeight, 0.01, 1000);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;
controls.autoRotate = !!cfg.autorotate;
controls.autoRotateSpeed = 1.2;

function kelvin(k) {
  const t = k / 100;
  const r = t <= 66 ? 255 : 329.698727446 * Math.pow(t - 60, -0.1332047592);
  const g = t <= 66 ? 99.4708025861 * Math.log(t) - 161.1195681661 : 288.1221695283 * Math.pow(t - 60, -0.0755148492);
  const b = t >= 66 ? 255 : (t <= 19 ? 0 : 138.5177312231 * Math.log(t - 10) - 305.0447927307);
  return new THREE.Color(Math.min(255, Math.max(0, r)) / 255, Math.min(255, Math.max(0, g)) / 255, Math.min(255, Math.max(0, b)) / 255);
}

function dir(azDeg, elDeg) {
  const a = THREE.MathUtils.degToRad(azDeg), e = THREE.MathUtils.degToRad(elDeg);
  return new THREE.Vector3(Math.sin(a) * Math.cos(e), Math.sin(e), Math.cos(a) * Math.cos(e));
}

const lightRig = new THREE.Group();
scene.add(lightRig);
const ground = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.ShadowMaterial({ opacity: 0.28 }));
ground.rotation.x = -Math.PI / 2;
ground.receiveShadow = true;
scene.add(ground);

let subject = null, radius = 1, target = new THREE.Vector3(), originalMaterials = new Map();

function buildLights(camAz) {
  lightRig.children.forEach(light => light.shadow?.dispose());
  lightRig.clear();
  const lights = (cfg.rig.lights && cfg.rig.lights.length) ? cfg.rig.lights
    : [{ name: 'sun', az: 40, el: 50, power: 900, color_k: 5600 }];
  lights.forEach((L, i) => {
    const d = new THREE.DirectionalLight(kelvin(L.color_k || 6500), 1.6 * (L.power || 500) / 900);
    d.position.copy(dir(camAz + (L.az || 0), L.el || 30).multiplyScalar(radius * 6)).add(target);
    d.target.position.copy(target);
    if (i === 0 && cfg.shadows) {
      d.castShadow = true;
      d.shadow.mapSize.set(2048, 2048);
      d.shadow.radius = 6;
      d.shadow.bias = -0.0004;
      d.shadow.normalBias = radius * 0.005;
      const s = d.shadow.camera; s.left = s.bottom = -radius * 2.5; s.right = s.top = radius * 2.5;
      s.near = radius * 0.5; s.far = radius * 14; s.updateProjectionMatrix();
    }
    lightRig.add(d, d.target);
  });
  if (web.sun) lightRig.add(new THREE.HemisphereLight(0xbcd3ff, 0x6b5a45, 0.6));
}

let corners = [], fit = 1;

function setView(az, el, zoom = 1) {
  // Exact perspective fit of the bbox corners: for each corner p (relative to target) with view dir v,
  // right r and up u, the camera distance must satisfy |p.r| <= tan(h/2) (d - p.v), same for u with tan(v/2).
  const tv = Math.tan(THREE.MathUtils.degToRad(camera.fov) / 2), th = tv * camera.aspect;
  const v = dir(az, el), r = new THREE.Vector3().crossVectors(new THREE.Vector3(0, 1, 0), v);
  if (r.lengthSq() < 1e-8) r.set(1, 0, 0);
  r.normalize();
  const u = new THREE.Vector3().crossVectors(v, r).normalize();
  let dist = radius * 0.5;
  for (const c of corners) {
    const p = c.clone().sub(target);
    dist = Math.max(dist, Math.abs(p.dot(r)) / th + p.dot(v), Math.abs(p.dot(u)) / tv + p.dot(v));
  }
  fit = dist * (cfg.framing || 1.15);
  camera.position.copy(v.multiplyScalar(fit * zoom)).add(target);
  controls.minDistance = fit * 0.05;
  controls.maxDistance = fit * 12;
  camera.near = fit / 1000; camera.far = fit * 20; camera.updateProjectionMatrix();
  controls.target.copy(target); controls.update();
  buildLights(az);
  invalidate();
}

// Created once and shared by every mesh: switching modes must not allocate (and leak) GPU materials.
const overrideMaterials = {
  clay: new THREE.MeshStandardMaterial({ color: 0xc9c4bc, roughness: 0.7, metalness: 0 }),
  normals: new THREE.MeshNormalMaterial(),
  wireframe: new THREE.MeshBasicMaterial({ color: 0x23262b, wireframe: true }),
};

function applyMode(mode) {
  if (!subject) return;
  if (mode !== 'beauty' && !Object.hasOwn(overrideMaterials, mode)) mode = 'beauty';
  invalidate();
  subject.traverse((o) => {
    if (!o.isMesh) return;
    if (!originalMaterials.has(o)) originalMaterials.set(o, o.material);
    o.material = overrideMaterials[mode] || originalMaterials.get(o);
  });
  cfg.mode = mode;
  document.querySelectorAll('[data-mode]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === mode)));
}

function collectStats(gltf, loadMs) {
  let tris = 0, meshes = 0, noUv = 0, noNormals = 0;
  const mats = new Set(), texes = new Map();
  subject.traverse((o) => {
    if (!o.isMesh) return;
    meshes++;
    o.castShadow = true; o.receiveShadow = true;
    const g = o.geometry;
    tris += (g.index ? g.index.count : g.attributes.position.count) / 3;
    if (!g.attributes.uv) noUv++;
    if (!g.attributes.normal) noNormals++;
    for (const m of [].concat(o.material)) {
      mats.add(m);
      for (const k of ['map', 'normalMap', 'roughnessMap', 'metalnessMap', 'emissiveMap', 'aoMap']) {
        const t = m[k];
        if (t && t.image) texes.set(t.uuid, { slot: k, w: t.image.width, h: t.image.height });
      }
    }
  });
  const size = new THREE.Box3().setFromObject(subject).getSize(new THREE.Vector3());
  const tex = [...texes.values()];
  return {
    triangles: Math.round(tris), meshes, materials: mats.size, textures: tex.length,
    max_texture: tex.reduce((a, t) => Math.max(a, t.w, t.h), 0),
    non_pot_textures: tex.filter((t) => (t.w & (t.w - 1)) || (t.h & (t.h - 1))).length,
    meshes_without_uv: noUv, meshes_without_normals: noNormals,
    size_m: [size.x, size.y, size.z].map((v) => +v.toFixed(5)),
    extensions_used: (gltf.parser.json.extensionsUsed || []),
    material_kinds: [...new Set([...mats].map((m) => m.type))],
    load_ms: Math.round(loadMs), three_revision: THREE.REVISION,
  };
}

function renderFrames(n = 2) {
  return new Promise((resolve) => {
    let i = 0;
    const step = () => { controls.update(); renderer.render(scene, camera); if (++i >= n) resolve(renderer.info.render.calls); else requestAnimationFrame(step); };
    requestAnimationFrame(step);
  });
}

let scheduled = false;
function invalidate() {
  if (scheduled || !cfg.ui || !api.ready || document.hidden) return;
  scheduled = true;
  requestAnimationFrame(() => {
    scheduled = false;
    if (document.hidden) return;
    controls.update(); // damping emits change until the camera stops
    renderer.render(scene, camera);
    if (controls.autoRotate) invalidate();
  });
}
controls.addEventListener('change', invalidate);
document.addEventListener('visibilitychange', invalidate);
function resize() {
  const w = window.innerWidth, h = window.innerHeight;
  if (!w || !h) return;
  renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix();
  if (!api.ready) return;
  const pan = controls.target.clone().sub(target);
  setView(THREE.MathUtils.radToDeg(controls.getAzimuthalAngle()),
    90 - THREE.MathUtils.radToDeg(controls.getPolarAngle()), controls.getDistance() / fit);
  controls.target.add(pan); camera.position.add(pan);
  invalidate();
}
window.addEventListener('resize', resize);

function toggleRotation(on = !controls.autoRotate) {
  controls.autoRotate = on;
  document.getElementById('a3d-rotate').setAttribute('aria-pressed', String(on));
  invalidate();
}

function keyboard(event) {
  if (!api.ready || event.ctrlKey || event.altKey || event.metaKey) return;
  const offset = new THREE.Spherical().setFromVector3(camera.position.clone().sub(controls.target));
  const step = Math.PI / 24;
  switch (event.key) {
    case 'ArrowRight': offset.theta += step; break;
    case 'ArrowLeft': offset.theta -= step; break;
    case 'ArrowUp': offset.phi -= step; break;
    case 'ArrowDown': offset.phi += step; break;
    case '+': case '=': offset.radius *= 0.88; break;
    case '-': offset.radius /= 0.88; break;
    case 'Home': setView(cfg.rig.camera.az ?? 35, cfg.rig.camera.el ?? 18); break;
    case ' ': toggleRotation(); break;
    case '1': case '2': case '3': case '4':
      applyMode(['beauty', 'clay', 'normals', 'wireframe'][Number(event.key) - 1]); break;
    default: return;
  }
  event.preventDefault();
  if (event.key.startsWith('Arrow') || ['+', '=', '-'].includes(event.key)) {
    toggleRotation(false);
    offset.makeSafe();
    camera.position.setFromSpherical(offset).add(controls.target);
    controls.update();
    invalidate();
  }
}

function buildUi(stats) {
  if (!cfg.ui) return;
  const bar = document.getElementById('a3d-ui');
  bar.hidden = false;
  document.getElementById('a3d-title').textContent = cfg.title || cfg.model.split('/').pop();
  const chinese = navigator.language.toLowerCase().startsWith('zh');
  if (!chinese) {
    document.documentElement.lang = 'en';
    const labels = { beauty: 'Beauty', clay: 'Clay', normals: 'Normals', wireframe: 'Wire' };
    bar.querySelectorAll('[data-mode]').forEach(b => { b.textContent = labels[b.dataset.mode]; });
    bar.querySelector('.a3d-modes').setAttribute('aria-label', 'Display mode');
    document.getElementById('a3d-rotate').textContent = 'Turntable';
    document.getElementById('a3d-reset').textContent = 'Reset';
    canvas.setAttribute('aria-label', 'Interactive 3D model viewer. Arrow keys to orbit, +/- to zoom, 1–4 to change mode, Space to rotate and Home to reset.');
  }
  const counts = chinese ? `${stats.triangles.toLocaleString()} 个三角面 · ${stats.materials} 种材质` :
    `${stats.triangles.toLocaleString()} tris · ${stats.materials} material${stats.materials === 1 ? '' : 's'}`;
  document.getElementById('a3d-meta').textContent = `${counts} · ${stats.size_m.map(v => v.toFixed(3)).join(' × ')} m`;
  bar.querySelectorAll('[data-mode]').forEach((b) => b.addEventListener('click', () => applyMode(b.dataset.mode)));
  const rot = document.getElementById('a3d-rotate');
  rot.setAttribute('aria-pressed', String(controls.autoRotate));
  rot.addEventListener('click', () => toggleRotation());
  canvas.addEventListener('keydown', keyboard);
  canvas.addEventListener('pointerdown', () => canvas.focus({ preventScroll: true }));
  document.getElementById('a3d-reset').addEventListener('click', () => {
    toggleRotation(false);
    setView(cfg.rig.camera.az ?? 35, cfg.rig.camera.el ?? 18);
  });
}

const draco = new DRACOLoader().setDecoderPath(new URL('./three/examples/jsm/libs/draco/gltf/', location.href).href);
const loader = new GLTFLoader().setDRACOLoader(draco).setMeshoptDecoder(MeshoptDecoder);
const t0 = performance.now();
loader.load(cfg.model, async (gltf) => {
  try {
    subject = gltf.scene;
    const box = new THREE.Box3().setFromObject(subject);
    const c = box.getCenter(new THREE.Vector3());
    subject.position.sub(new THREE.Vector3(c.x, box.min.y, c.z)); // centre on x/z, sit on the ground
    scene.add(subject);
    const b2 = new THREE.Box3().setFromObject(subject);
    radius = Math.max(b2.getBoundingSphere(new THREE.Sphere()).radius, 1e-4);
    target.set(0, (b2.max.y - b2.min.y) * 0.46, 0);
    corners = [];
    for (const x of [b2.min.x, b2.max.x]) for (const y of [b2.min.y, b2.max.y]) for (const z of [b2.min.z, b2.max.z]) corners.push(new THREE.Vector3(x, y, z));
    ground.scale.setScalar(radius * 40);
    const stats = collectStats(gltf, performance.now() - t0);
    applyMode(cfg.mode);
    setView(cfg.rig.camera.az ?? 35, cfg.rig.camera.el ?? 18);
    stats.draw_calls = await renderFrames(3);
    api.stats = stats;
    buildUi(stats);
    api.ready = true;
    invalidate();
  } catch (e) { loadError(e); }
}, undefined, loadError);

function loadError(error) {
  api.error = 'load failed: ' + String(error?.message || error);
  document.getElementById('a3d-error').hidden = false;
}

Object.assign(api, { setView, applyMode, renderFrames, scene, camera, renderer, controls });
