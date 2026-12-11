// DeepSeek-V3 token flow, art-directed.
// Brief keywords: 探照灯 (the token is the only light) / 闸门 (8 group arcs, 4 open) / 动脉 (residual stream).
// One camera state, every leg is a tween on it, and the whole film is a pure function of t (seek-safe).
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const LAYERS = 61, DENSE = 3, MOE = LAYERS - DENSE;
const ROUTED = 256, GROUPS = 8, GROUP_SIZE = 32, TOPK_GROUP = 4, TOP_K = 8;
const CTX = 8;
const GAP = 2.0, R = 9.0, TOP = (LAYERS - 1) * GAP;
const ARC_GAP = 12, ARC = 360 / GROUPS - ARC_GAP;
const KV_Z = -17, KV_DX = 3.2;
const DENSE_RINGS = [[3.0, 18], [4.8, 28], [6.6, 40]];
const DURATION = 44;

const query = new URLSearchParams(location.search);
const FILM = !query.has('free');
const CAPTURE = query.has('capture');

// ---------------------------------------------------------------- deterministic routing
function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function pickN(rnd, n, k) {
  const a = Array.from({ length: n }, (_, i) => i);
  for (let i = n - 1; i > 0; i--) { const j = Math.floor(rnd() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
  return a.slice(0, k).sort((x, y) => x - y);
}
const routes = [];
for (let l = 0; l < MOE; l++) {
  const rnd = rng(0x5eed + l * 7919);
  const groups = pickN(rnd, GROUPS, TOPK_GROUP);
  const experts = [];
  for (const g of groups) for (const e of pickN(rnd, GROUP_SIZE, 2)) experts.push(g * GROUP_SIZE + e);
  const w = experts.map(() => 0.35 + rnd());
  const sum = w.reduce((s, x) => s + x, 0);
  routes.push({ groups, experts, w: w.map((x) => x / sum) });
}
const firedData = new Uint8Array(ROUTED * LAYERS), groupData = new Uint8Array(GROUPS * LAYERS);
routes.forEach((r, l) => {
  for (const g of r.groups) groupData[g + l * GROUPS] = 255;
  for (const e of r.experts) firedData[e + l * ROUTED] = 255;
});
const firedTex = new THREE.DataTexture(firedData, ROUTED, LAYERS, THREE.RedFormat, THREE.UnsignedByteType);
const groupTex = new THREE.DataTexture(groupData, GROUPS, LAYERS, THREE.RedFormat, THREE.UnsignedByteType);
for (const t of [firedTex, groupTex]) { t.minFilter = t.magFilter = THREE.NearestFilter; t.needsUpdate = true; }

function expertAngle(e) {
  const g = Math.floor(e / GROUP_SIZE), k = e % GROUP_SIZE;
  return THREE.MathUtils.degToRad(g * (360 / GROUPS) + ARC_GAP / 2 + (k + 0.5) * ARC / GROUP_SIZE);
}

// ---------------------------------------------------------------- scene
const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: CAPTURE });
renderer.setPixelRatio(1);
renderer.setClearColor(0x04060a, 1);
document.body.appendChild(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(50, 16 / 9, 0.5, 900);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;

const U = {
  uToken: { value: 0 }, uGate: { value: 0 }, uFireOn: { value: 0 }, uAttnOn: { value: 0 },
  uFired: { value: firedTex }, uGroup: { value: groupTex }, uTime: { value: 0 },
};

// experts (routed) + dense FFN units in one instanced mesh
const densePerLayer = DENSE_RINGS.reduce((s, r) => s + r[1], 0);
const TOTAL = MOE * ROUTED + DENSE * densePerLayer;
const boxes = new THREE.InstancedMesh(new THREE.BoxGeometry(1, 1, 1), null, TOTAL);
const aInfo = new Float32Array(TOTAL * 4);
{
  const m = new THREE.Matrix4(), q = new THREE.Quaternion(), up = new THREE.Vector3(0, 1, 0);
  const p = new THREE.Vector3(), s = new THREE.Vector3();
  let i = 0;
  for (let l = DENSE; l < LAYERS; l++) {
    for (let e = 0; e < ROUTED; e++, i++) {
      const a = expertAngle(e);
      p.set(Math.cos(a) * R, l * GAP, -Math.sin(a) * R);
      q.setFromAxisAngle(up, Math.PI / 2 - a);
      s.set(0.11, 0.95, 0.45);
      boxes.setMatrixAt(i, m.compose(p, q, s));
      aInfo.set([l, Math.floor(e / GROUP_SIZE), e, 0], i * 4);
    }
  }
  for (let l = 0; l < DENSE; l++) {
    for (const [rad, n] of DENSE_RINGS) {
      for (let k = 0; k < n; k++, i++) {
        const a = (k / n) * Math.PI * 2 + rad;
        p.set(Math.cos(a) * rad, l * GAP, -Math.sin(a) * rad);
        q.setFromAxisAngle(up, Math.PI / 2 - a);
        s.set(0.22, 0.9, 0.22);
        boxes.setMatrixAt(i, m.compose(p, q, s));
        aInfo.set([l, 0, 0, 1], i * 4);
      }
    }
  }
  boxes.instanceMatrix.needsUpdate = true;
}
boxes.geometry.setAttribute('aInfo', new THREE.InstancedBufferAttribute(aInfo, 4));
boxes.material = new THREE.ShaderMaterial({
  uniforms: U, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true,
  vertexShader: /* glsl */`
    attribute vec4 aInfo;
    uniform sampler2D uFired, uGroup;
    uniform float uToken, uGate, uFireOn;
    varying vec4 vInfo; varying float vShade, vFired, vGsel;
    void main() {
      int layer = int(aInfo.x + 0.5), group = int(aInfo.y + 0.5), expert = int(aInfo.z + 0.5);
      float dense = aInfo.w;
      float arcT = abs(float(expert % 32) + 0.5 - 16.0) / 16.0;      // 0 at arc centre, 1 at its ends
      float gsel  = dense > 0.5 ? 0.0 : texelFetch(uGroup, ivec2(group, layer), 0).r * step(arcT, uGate);
      float fired = dense > 0.5 ? 1.0 : texelFetch(uFired, ivec2(expert, layer), 0).r * uFireOn;
      vInfo = aInfo; vFired = fired; vGsel = gsel;
      float cur = exp(-abs(uToken - float(layer)) * 1.1);
      float pop = fired * cur;                                       // only the token's own layer pops
      vec3 p = position;
      p.y *= 1.0 + 0.55 * gsel * (1.0 - fired) + 0.9 * pop;
      p.z = p.z * (1.0 + 0.5 * pop) + 0.45 * pop;
      vShade = 0.55 + 0.45 * normalize(mat3(instanceMatrix) * normal).y;
      gl_Position = projectionMatrix * viewMatrix * modelMatrix * instanceMatrix * vec4(p, 1.0);
    }`,
  fragmentShader: /* glsl */`
    uniform sampler2D uFired;
    uniform float uToken, uFireOn;
    varying vec4 vInfo; varying float vShade, vFired, vGsel;
    void main() {
      int layer = int(vInfo.x + 0.5), expert = int(vInfo.z + 0.5);
      float dense = vInfo.w;
      float fired = dense > 0.5 ? 1.0 : texelFetch(uFired, ivec2(expert, layer), 0).r;
      float d = uToken - float(layer);
      float ad = abs(d);
      float cur   = exp(-ad * 1.1);                                  // the token's own layer
      float vis   = 0.03 + 0.97 * exp(-ad * 0.22);                  // the token is a searchlight
      float trail = step(0.0, d) * (0.28 + 0.50 * exp(-ad * 0.09)); // memory of the layers already passed
      float own   = step(0.5, cur);
      vec3 cIdle  = vec3(0.10, 0.16, 0.28);
      vec3 cGate  = vec3(0.60, 0.32, 0.10);
      vec3 cFired = mix(vec3(1.00, 0.42, 0.06), vec3(0.42, 0.30, 0.95), dense);
      vec3 col = cIdle;
      float inten = 0.07 + 0.12 * vis;
      float g = vGsel * (1.0 - fired);
      col = mix(col, cGate, g * cur);   inten += g * cur * 0.50;
      // the trail must not depend on uFireOn, or it blinks off for most of every layer
      float f = fired * mix(trail, max(cur * uFireOn, dense), own);
      col = mix(col, cFired, f);        inten += f * 0.95;
      gl_FragColor = vec4(col * inten * vShade, 1.0);
    }`,
});
boxes.frustumCulled = false;
scene.add(boxes);

// shared expert collar, one per MoE layer
const collars = new THREE.InstancedMesh(new THREE.TorusGeometry(2.3, 0.2, 8, 48).rotateX(Math.PI / 2), null, MOE);
{
  const m = new THREE.Matrix4();
  for (let i = 0; i < MOE; i++) collars.setMatrixAt(i, m.makeTranslation(0, (i + DENSE) * GAP, 0));
  collars.instanceMatrix.needsUpdate = true;
}
collars.material = new THREE.ShaderMaterial({
  uniforms: U, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true,
  vertexShader: /* glsl */`
    uniform float uToken; varying float vCur, vY;
    void main() {
      vec4 w = modelMatrix * instanceMatrix * vec4(position, 1.0);
      vY = w.y;
      vCur = exp(-abs(uToken - w.y / ${GAP.toFixed(1)}) * 1.1);
      gl_Position = projectionMatrix * viewMatrix * w;
    }`,
  fragmentShader: /* glsl */`
    varying float vCur, vY;
    uniform float uToken;
    void main() {
      float d = uToken - vY / ${GAP.toFixed(1)};
      float vis = 0.03 + 0.97 * exp(-abs(d) * 0.22);
      float hist = step(0.0, d) * (1.0 - vCur);
      gl_FragColor = vec4(vec3(0.10, 0.78, 0.62) * (0.05 + vis * (0.10 * hist + 0.55 * vCur)), 1.0);
    }`,
});
collars.frustumCulled = false;
scene.add(collars);

// residual stream: the artery, with pulses running up it
const artery = new THREE.Mesh(
  new THREE.CylinderGeometry(0.16, 0.16, TOP + 8, 12, 1, true).translate(0, (TOP + 8) / 2 - 4, 0),
  new THREE.ShaderMaterial({
    uniforms: U, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true, side: THREE.DoubleSide,
    vertexShader: /* glsl */`varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }`,
    fragmentShader: /* glsl */`
      uniform float uToken, uTime; varying vec2 vUv;
      void main() {
        float y = vUv.y * ${(TOP + 8).toFixed(1)} - 4.0;
        float d = uToken - y / ${GAP.toFixed(1)};
        float below = step(0.0, d);
        float pulse = 0.5 + 0.5 * sin(vUv.y * 150.0 - uTime * 5.0);
        float core = exp(-abs(d) * 1.6);
        float v = 0.10 + below * (0.16 + 0.20 * pulse) + core * 1.1;
        gl_FragColor = vec4(vec3(0.42, 0.78, 1.0) * v, 1.0);
      }`,
  }));
scene.add(artery);

// embedding / output rings
for (const y of [-3, TOP + 3]) {
  const ring = new THREE.Mesh(new THREE.TorusGeometry(R + 1.2, 0.22, 10, 72).rotateX(Math.PI / 2),
    new THREE.MeshBasicMaterial({ color: 0xf2c542, blending: THREE.AdditiveBlending, transparent: true, opacity: 0.26, depthWrite: false }));
  ring.position.y = y;
  scene.add(ring);
}

// KV cache: 8 context positions x 61 layers
const kvPos = new Float32Array(CTX * LAYERS * 3);
for (let l = 0; l < LAYERS; l++) for (let c = 0; c < CTX; c++) {
  kvPos.set([(c - (CTX - 1) / 2) * KV_DX, l * GAP, KV_Z], (l * CTX + c) * 3);
}
const kvGeo = new THREE.BufferGeometry();
kvGeo.setAttribute('position', new THREE.BufferAttribute(kvPos, 3));
const kv = new THREE.Points(kvGeo, new THREE.ShaderMaterial({
  uniforms: U, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true,
  vertexShader: /* glsl */`
    uniform float uToken, uAttnOn; varying float vA;
    void main() {
      float d = abs(uToken - position.y / ${GAP.toFixed(1)});
      vA = 0.05 + 0.95 * exp(-d * 0.9) * (0.35 + 0.65 * uAttnOn);
      vec4 mv = modelViewMatrix * vec4(position, 1.0);
      gl_PointSize = 220.0 / -mv.z * (0.35 + 0.65 * vA);
      gl_Position = projectionMatrix * mv;
    }`,
  fragmentShader: /* glsl */`
    varying float vA;
    void main() {
      float r = length(gl_PointCoord - 0.5) * 2.0;
      gl_FragColor = vec4(vec3(0.56, 0.82, 1.0) * vA * smoothstep(1.0, 0.0, r), 1.0);
    }`,
}));
kv.frustumCulled = false;
scene.add(kv);

// the token: brightest thing in frame, with a halo so the eye cannot miss it
const token = new THREE.Mesh(new THREE.SphereGeometry(0.95, 32, 24), new THREE.ShaderMaterial({
  uniforms: U, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true,
  vertexShader: /* glsl */`
    varying vec3 vN, vV;
    void main(){ vec4 mv = modelViewMatrix * vec4(position,1.0); vN = normalize(normalMatrix * normal); vV = normalize(-mv.xyz); gl_Position = projectionMatrix * mv; }`,
  fragmentShader: /* glsl */`
    varying vec3 vN, vV;
    void main(){ float f = pow(1.0 - max(dot(vN, vV), 0.0), 2.2); gl_FragColor = vec4(mix(vec3(1.0,0.93,0.80), vec3(1.0,0.62,0.18), f) * (1.25 + 0.9*f), 1.0); }`,
}));
scene.add(token);
const halo = new THREE.Sprite(new THREE.SpriteMaterial({
  map: (() => {
    const c = document.createElement('canvas'); c.width = c.height = 128;
    const g = c.getContext('2d'), gr = g.createRadialGradient(64, 64, 0, 64, 64, 64);
    gr.addColorStop(0, 'rgba(255,224,170,0.95)'); gr.addColorStop(0.22, 'rgba(255,160,60,0.42)'); gr.addColorStop(1, 'rgba(255,120,20,0)');
    g.fillStyle = gr; g.fillRect(0, 0, 128, 128);
    return new THREE.CanvasTexture(c);
  })(), blending: THREE.AdditiveBlending, depthWrite: false, transparent: true,
}));
halo.scale.setScalar(11);
scene.add(halo);

// beams: 8 expert beams (token -> fired expert) + 8 attention beams (KV -> token)
const beamGeo = new THREE.CylinderGeometry(0.085, 0.085, 1, 8);
const beamMat = (rgb) => new THREE.ShaderMaterial({
  uniforms: { ...U, uRgb: { value: new THREE.Vector3(...rgb) }, uA: { value: 0 } },
  blending: THREE.AdditiveBlending, depthWrite: false, transparent: true,
  vertexShader: /* glsl */`varying float vY; void main(){ vY = position.y + 0.5; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }`,
  fragmentShader: /* glsl */`uniform vec3 uRgb; uniform float uA; varying float vY; void main(){ gl_FragColor = vec4(uRgb * uA * (0.35 + 0.65 * vY), 1.0); }`,
});
const expertBeams = Array.from({ length: TOP_K }, () => { const b = new THREE.Mesh(beamGeo, beamMat([1.0, 0.48, 0.10])); scene.add(b); return b; });
const attnBeams = Array.from({ length: CTX }, () => { const b = new THREE.Mesh(beamGeo, beamMat([0.50, 0.80, 1.0])); scene.add(b); return b; });
const _a = new THREE.Vector3(), _b = new THREE.Vector3(), _up = new THREE.Vector3(0, 1, 0);
function span(mesh, a, b) {
  _a.copy(b).sub(a);
  const len = _a.length();
  mesh.position.copy(a).addScaledVector(_a, 0.5);
  mesh.quaternion.setFromUnitVectors(_up, _a.normalize());
  mesh.scale.set(1, len, 1);
}

// ---------------------------------------------------------------- time -> state (pure functions)
const clamp01 = (x) => Math.min(1, Math.max(0, x));
const EASE = {
  linear: (t) => t,
  inOut: (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2),
  out: (t) => 1 - Math.pow(1 - t, 4),
  in: (t) => t * t,
};
// token layer over time: dense layers, then one slow readable MoE layer, then a rise, then a race to the top
const LK = [[0, 0], [8, 3], [11, 4], [14, 4.55], [16, 5.15], [24, 16], [31, 60], [44, 60.98]];
function monotone(xs, ys) {
  const n = xs.length, d = [], m = new Array(n).fill(0);
  for (let i = 0; i < n - 1; i++) d.push((ys[i + 1] - ys[i]) / (xs[i + 1] - xs[i]));
  m[0] = d[0]; m[n - 1] = d[n - 2];
  for (let i = 1; i < n - 1; i++) m[i] = d[i - 1] * d[i] <= 0 ? 0 : (d[i - 1] + d[i]) / 2;
  for (let i = 0; i < n - 1; i++) {
    if (d[i] === 0) { m[i] = m[i + 1] = 0; continue; }
    const a = m[i] / d[i], b = m[i + 1] / d[i], s = a * a + b * b;
    if (s > 9) { const k = 3 / Math.sqrt(s); m[i] = k * a * d[i]; m[i + 1] = k * b * d[i]; }
  }
  return (x) => {
    if (x <= xs[0]) return ys[0];
    if (x >= xs[n - 1]) return ys[n - 1];
    let i = 0; while (x > xs[i + 1]) i++;
    const h = xs[i + 1] - xs[i], t = (x - xs[i]) / h, t2 = t * t, t3 = t2 * t;
    return (2 * t3 - 3 * t2 + 1) * ys[i] + (t3 - 2 * t2 + t) * h * m[i] + (-2 * t3 + 3 * t2) * ys[i + 1] + (t3 - t2) * h * m[i + 1];
  };
}
const tokenLayerAt = monotone(LK.map((k) => k[0]), LK.map((k) => k[1]));

// camera keyframes: one state, legs are tweens on it.
// rel=true means p/q y are offsets from the token's height, so the leg rides the token exactly.
const Y4 = 4 * GAP;
const CAM = [
  { t: 0, p: [18, 5, 30], q: [0, 5, 0], fov: 50, sx: 0.08, ease: 'inOut' },        // start on the token at the embedding ring
  { t: 8, p: [30, 14, 46], q: [0, 16, 0], fov: 55, sx: 0.09, ease: 'out' },        // reveal the tower rising above it
  { t: 11, p: [5, Y4 + 11, 46], q: [0, Y4, 0], fov: 40, sx: 0.06, ease: 'inOut' },  // land on the first MoE ring
  { t: 14, p: [-6, Y4 + 10, 45], q: [0, Y4, 0], fov: 40, sx: 0.06, ease: 'inOut' }, // arc round it
  { t: 16, p: [-6, 10, 45], q: [0, 0, 0], fov: 40, sx: 0.06, rel: true, ease: 'inOut' },
  { t: 24, p: [22, 11, 44], q: [0, 0, 0], fov: 40, sx: 0.06, rel: true, ease: 'inOut' }, // rise with the token, orbiting
  { t: 27, p: [28, 15, 50], q: [0, 3, 0], fov: 46, sx: 0.08, rel: true, ease: 'inOut' },   // it races up; ride with it
  { t: 31, p: [40, 22, 62], q: [0, 4, 0], fov: 50, sx: 0.09, rel: true, ease: 'inOut' },
  { t: 36, p: [46, 24, 58], q: [0, 0, 0], fov: 50, sx: 0.09, rel: true, ease: 'out' },
  { t: DURATION, p: [150, 165, 160], q: [0, 58, 0], fov: 40, sx: 0.09, ease: 'inOut' }, // pull back: all 61 layers
];
function camAt(t, tokenY) {
  let i = 0; while (i < CAM.length - 2 && t > CAM[i + 1].t) i++;
  const A = CAM[i], B = CAM[i + 1], u = EASE[B.ease](clamp01((t - A.t) / (B.t - A.t)));
  const mix = (a, b) => a + (b - a) * u;
  const ry = (k, v) => (k.rel ? tokenY + v : v);
  return {
    p: [mix(A.p[0], B.p[0]), mix(ry(A, A.p[1]), ry(B, B.p[1])), mix(A.p[2], B.p[2])],
    q: [mix(A.q[0], B.q[0]), mix(ry(A, A.q[1]), ry(B, B.q[1])), mix(A.q[2], B.q[2])],
    fov: mix(A.fov, B.fov), sx: mix(A.sx, B.sx),
  };
}

const CAPTIONS = [
  [0, '输入：一个 token 从词嵌入进入模型'],
  [8, '前 3 层是稠密 FFN —— 每个单元都参与计算'],
  [11, '从第 4 层起是 MoE：256 个路由专家，token 只挑 8 个'],
  [16, '每层都一样：8 组里放行 4 组，每组再挑 2 个'],
  [24, '61 层，6710 亿参数'],
  [31, '但每个 token 只激活 370 亿 —— 约 5.5%'],
];

// ---------------------------------------------------------------- HUD
const $ = (id) => document.getElementById(id);
const hud = { stage: $('stage'), layer: $('layer'), attn: $('attn'), groups: $('groups'), experts: $('experts'), shared: $('shared'), cap: $('cap') };
const GROUP_COL = ['#ff8020', '#ffb020', '#ffd166', '#8fd4ff', '#b08cff', '#5ee0b0', '#ff7a9c', '#c9d2e3'];
let lastGroups = '';
function setHud(L) {
  const layer = Math.min(LAYERS - 1, Math.floor(L)), frac = L - Math.floor(L);
  const beat = frac < 0.30 ? '① 注意力：读前文 KV' : frac < 0.55 ? '② 路由：8 组里放行 4 组' : '③ 专家：每组挑 2 个，共 8 个';
  hud.stage.textContent = beat;
  hud.layer.textContent = `${layer + 1} / ${LAYERS}` + (layer < DENSE ? '（稠密）' : '（MoE）');
  hud.attn.textContent = frac < 0.30 ? '读取中' : '完成';
  const r = layer < DENSE ? null : routes[layer - DENSE];
  const key = r ? r.groups.join(',') : 'dense';
  if (key !== lastGroups) {
    lastGroups = key;
    hud.groups.innerHTML = r ? r.groups.map((g) => `<span class="chip" style="background:${GROUP_COL[g]}">${g + 1}</span>`).join('') : '<span class="chip" style="background:#8566f2">全</span>';
    hud.experts.textContent = r ? r.experts.map((e) => e + 1).join(' · ') : '全部单元';
    hud.shared.textContent = r ? '参与' : '—';
  }
}

// ---------------------------------------------------------------- frame
const _p = new THREE.Vector3(), _q = new THREE.Vector3();
function apply(t) {
  const L = tokenLayerAt(t), layer = Math.floor(L), frac = L - layer;
  const tokenY = L * GAP;
  U.uToken.value = L;
  U.uTime.value = t;
  U.uAttnOn.value = frac < 0.30 ? 1 : 0;
  U.uGate.value = clamp01((frac - 0.30) / 0.25);
  U.uFireOn.value = frac >= 0.55 ? 1 : 0;

  token.position.set(0, tokenY, 0);
  halo.position.copy(token.position);
  halo.scale.setScalar(10.5 + 1.0 * Math.sin(t * 3.1));

  const r = layer < DENSE ? null : routes[layer - DENSE];
  for (let i = 0; i < TOP_K; i++) {
    const b = expertBeams[i];
    if (!r || frac < 0.55) { b.visible = false; continue; }
    b.visible = true;
    const a = expertAngle(r.experts[i]);
    _p.set(Math.cos(a) * R, tokenY, -Math.sin(a) * R);
    span(b, token.position, _p);
    b.material.uniforms.uA.value = 0.30 + 0.55 * r.w[i] * 2.2;
  }
  for (let c = 0; c < CTX; c++) {
    const b = attnBeams[c];
    if (frac >= 0.30) { b.visible = false; continue; }
    b.visible = true;
    _p.set((c - (CTX - 1) / 2) * KV_DX, tokenY, KV_Z);
    span(b, _p, token.position);
    b.material.uniforms.uA.value = 0.16 + 0.34 * (0.5 + 0.5 * Math.sin(t * 6 + c));
  }

  const c = camAt(t, tokenY);
  camera.fov = c.fov;
  camera.position.set(...c.p);
  camera.up.set(0, 1, 0);
  camera.lookAt(_q.set(...c.q));
  const w = renderer.domElement.width, h = renderer.domElement.height;
  camera.setViewOffset(w, h, -c.sx * w, 0, w, h);
  camera.updateProjectionMatrix();

  setHud(L);
  const cap = CAPTIONS.filter((k) => t >= k[0]).pop();
  if (cap && hud.cap.textContent !== cap[1]) hud.cap.textContent = cap[1];
}

function resize() {
  const w = window.innerWidth || 1280, h = window.innerHeight || 720;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
}
resize();
window.addEventListener('resize', resize);

let t = parseFloat(query.get('t') || '0') || 0;
const playing = !query.has('pause');
window.__seek = (x) => { t = Math.min(DURATION, Math.max(0, x)); apply(t); renderer.render(scene, camera); };
window.__duration = DURATION;
window.__ready = true;

let last = performance.now();
function loop(now) {
  if (!CAPTURE) {
    const dt = Math.min(0.1, (now - last) / 1000);
    last = now;
    if (playing && FILM) t = (t + dt) % DURATION;
    if (!FILM) controls.update();
    apply(t);
    renderer.render(scene, camera);
  }
  requestAnimationFrame(loop);
}
apply(t);
renderer.render(scene, camera);
requestAnimationFrame(loop);
