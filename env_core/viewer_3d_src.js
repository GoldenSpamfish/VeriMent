/**
 * Veriment Lightweight 3D Engineering Viewport (`env_core/viewer_3d_src.js`)
 *
 * Bundle with esbuild 0.2x and three 0.164.1, from a folder that has both installed:
 *   npx esbuild <repo>/env_core/viewer_3d_src.js --bundle --minify --format=iife --global-name=__VERIMENT_3D__ --outfile=<repo>/env_core/assets/three_viewer.min.js
 *
 * Bundled via esbuild (tree-shaken Three.js + OrbitControls) into
 * `env_core/assets/three_viewer.min.js` for zero-CDN inline MCP Apps and offline HTML.
 *
 * Strictly read-only engineering inspection:
 *   - Solid shaded B-Rep / FEA / CFD / DFM meshes + crisp crease edges
 *   - Setup vs. Result vs. Both layer toggles (BC glyphs, scaled 3D force/flow/CNC arrows,
 *     wireframe printer bed / CFD domain / stock billet, FDM Z-layer triad)
 *   - Hardware clipping planes (Section X / Y / Z slider)
 *   - Live FEA deflection scale morphing (0x..50x) + ghosted undeformed wireframe
 *   - Multi-body assembly Explode slider
 *   - Click-to-inspect raycasting (body, XYZ mm, scalar value, defect tag) for Chat Cut-In
 */

import {
  AlwaysStencilFunc,
  BackSide,
  Box3,
  BoxGeometry,
  BufferAttribute,
  BufferGeometry,
  CanvasTexture,
  Color,
  ConeGeometry,
  CylinderGeometry,
  DecrementWrapStencilOp,
  DirectionalLight,
  DoubleSide,
  EdgesGeometry,
  Float32BufferAttribute,
  FrontSide,
  Group,
  HemisphereLight,
  IncrementWrapStencilOp,
  Line,
  LineBasicMaterial,
  LineSegments,
  Matrix4,
  Mesh,
  MeshBasicMaterial,
  MeshPhongMaterial,
  NotEqualStencilFunc,
  PerspectiveCamera,
  Plane,
  PlaneGeometry,
  Points,
  PointsMaterial,
  Quaternion,
  Raycaster,
  RepeatWrapping,
  ReplaceStencilOp,
  SRGBColorSpace,
  Scene,
  SphereGeometry,
  TorusGeometry,
  Uint32BufferAttribute,
  Vector2,
  Vector3,
  WebGLRenderer,
} from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';

// ---------------------------------------------------------------------------
// Base64 -> TypedArray decoders
// ---------------------------------------------------------------------------

function b64ToBytes(b64) {
  if (!b64 || typeof b64 !== 'string') return new Uint8Array(0);
  const bin = atob(b64);
  const len = bin.length;
  const out = new Uint8Array(len);
  for (let i = 0; i < len; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function b64ToFloat32(b64) {
  const bytes = b64ToBytes(b64);
  return new Float32Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 4));
}

function b64ToUint32(b64) {
  const bytes = b64ToBytes(b64);
  return new Uint32Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 4));
}

async function b64GzToBytes(b64) {
  const raw = b64ToBytes(b64);
  if (!raw.length || typeof DecompressionStream === 'undefined') return raw;
  const ds = new DecompressionStream('gzip');
  const writer = ds.writable.getWriter();
  writer.write(raw);
  writer.close();
  const ab = await new Response(ds.readable).arrayBuffer();
  return new Uint8Array(ab);
}

async function decodeFloat32Field(obj, rawKey, gzKey) {
  if (obj[gzKey]) {
    const bytes = await b64GzToBytes(obj[gzKey]);
    return new Float32Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 4));
  }
  return obj[rawKey] ? b64ToFloat32(obj[rawKey]) : null;
}

async function decodeUint32Field(obj, rawKey, gzKey) {
  if (obj[gzKey]) {
    const bytes = await b64GzToBytes(obj[gzKey]);
    return new Uint32Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 4));
  }
  return obj[rawKey] ? b64ToUint32(obj[rawKey]) : null;
}

export async function decodePositionsField(body) {
  if (body.positions instanceof Float32Array) return body.positions; // put together in the page
  if (body.positions_q16_gz_b64) {
    const bytes = await b64GzToBytes(body.positions_q16_gz_b64);
    const q = new Uint16Array(bytes.buffer, bytes.byteOffset, bytes.byteLength >>> 1);
    const N = (q.length / 3) | 0;
    const [mx, my, mz] = body.pos_min || [0, 0, 0];
    const [sx, sy, sz] = body.pos_span || [1, 1, 1];
    const kx = sx / 65535.0;
    const ky = sy / 65535.0;
    const kz = sz / 65535.0;
    const pos = new Float32Array(N * 3);
    const n2 = N * 2;
    for (let i = 0; i < N; i++) {
      const o = i * 3;
      pos[o] = mx + q[i] * kx;
      pos[o + 1] = my + q[N + i] * ky;
      pos[o + 2] = mz + q[n2 + i] * kz;
    }
    return pos;
  }
  return decodeFloat32Field(body, 'positions_b64', 'positions_gz_b64');
}

/** Surface directions from two 12-bit numbers per point. */
async function decodeNormalsField(body) {
  if (!body.normals_oct_gz_b64) return decodeFloat32Field(body, 'normals_b64', 'normals_gz_b64');
  const raw = await b64GzToBytes(body.normals_oct_gz_b64);
  const M = raw.length >>> 1;
  const N = M >>> 1;
  const out = new Float32Array(N * 3);
  const at = (i) => (((raw[i] << 8) | raw[M + i]) - 2048) / 2047;
  for (let i = 0; i < N; i++) {
    let x = at(i);
    let y = at(N + i);
    const z = 1 - Math.abs(x) - Math.abs(y);
    if (z < 0) {
      const a = x;
      x = (1 - Math.abs(y)) * (a >= 0 ? 1 : -1);
      y = (1 - Math.abs(a)) * (y >= 0 ? 1 : -1);
    }
    const l = Math.hypot(x, y, z) || 1;
    out[i * 3] = x / l;
    out[i * 3 + 1] = y / l;
    out[i * 3 + 2] = z / l;
  }
  return out;
}

/** Real CAD edges as line segments: pairs of points of the body. */
async function decodeEdgesField(body, key, pos) {
  let ix = null;
  if (body[`${key}_u16_shuf_gz_b64`] !== undefined) ix = await decodeIndicesField({ indices_u16_shuf_gz_b64: body[`${key}_u16_shuf_gz_b64`] });
  else if (body[`${key}_gz_b64`] !== undefined) ix = await decodeUint32Field(body, '', `${key}_gz_b64`);
  if (!ix) return null;
  const out = new Float32Array(ix.length * 3);
  for (let i = 0; i < ix.length; i++) for (let k = 0; k < 3; k++) out[i * 3 + k] = pos[ix[i] * 3 + k];
  return new BufferGeometry().setAttribute('position', new BufferAttribute(out, 3));
}

/** Smooth shading for a mesh that came without surface directions: blend neighbors, keep corners sharp. */
export function creased(geo, deg, reindex = true) {
  const p = geo.getAttribute('position').array;
  const ix = geo.index ? geo.index.array : null;
  const n = ix ? ix.length : (p.length / 3) | 0;
  if (n === 0) return new BufferGeometry();
  const ids = new Map();
  const id = new Uint32Array(n);
  const face = new Float32Array(n); // area-weighted, three numbers per triangle
  const faceLen = new Float32Array((n / 3) | 0);
  const pos = new Float32Array(n * 3);
  const OFF = 33554432; // fits +-33,554 mm (+-33.5 m) relative span at 1e-3 mm precision in 26 bits per axis
  const v0 = (ix ? ix[0] : 0) * 3;
  const x0 = p[v0] || 0; const y0 = p[v0 + 1] || 0; const z0 = p[v0 + 2] || 0;
  for (let c = 0; c < n; c++) {
    const v = (ix ? ix[c] : c) * 3;
    const px = p[v]; const py = p[v + 1]; const pz = p[v + 2];
    const co = c * 3;
    pos[co] = px; pos[co + 1] = py; pos[co + 2] = pz;
    const key = (BigInt((Math.round((px - x0) * 1000) + OFF) & 0x3ffffff) << 52n)
      | (BigInt((Math.round((py - y0) * 1000) + OFF) & 0x3ffffff) << 26n)
      | BigInt((Math.round((pz - z0) * 1000) + OFF) & 0x3ffffff);
    let k = ids.get(key);
    if (k === undefined) ids.set(key, (k = ids.size));
    id[c] = k;
  }
  const uniqueCount = ids.size;
  // CSR adjacency list avoids allocating `uniqueCount` JS arrays
  const degCount = new Uint32Array(uniqueCount);
  for (let c = 0; c < n; c++) degCount[id[c]]++;
  const offsets = new Uint32Array(uniqueCount + 1);
  for (let i = 0; i < uniqueCount; i++) offsets[i + 1] = offsets[i] + degCount[i];
  const near = new Uint32Array(n);
  const cursor = new Uint32Array(offsets.subarray(0, uniqueCount));
  for (let t = 0; t < n; t += 3) {
    const a = t * 3;
    const ux = pos[a + 3] - pos[a]; const uy = pos[a + 4] - pos[a + 1]; const uz = pos[a + 5] - pos[a + 2];
    const vx = pos[a + 6] - pos[a]; const vy = pos[a + 7] - pos[a + 1]; const vz = pos[a + 8] - pos[a + 2];
    const fx = uy * vz - uz * vy; const fy = uz * vx - ux * vz; const fz = ux * vy - uy * vx;
    face[t] = fx; face[t + 1] = fy; face[t + 2] = fz;
    faceLen[(t / 3) | 0] = Math.hypot(fx, fy, fz) || 1;
    for (let c = t; c < t + 3; c++) { const vid = id[c]; near[cursor[vid]++] = t; }
  }
  const nor = new Float32Array(n * 3);
  const cos = Math.cos((deg * Math.PI) / 180);
  for (let t = 0; t < n; t += 3) {
    const l = faceLen[(t / 3) | 0];
    const ftx = face[t]; const fty = face[t + 1]; const ftz = face[t + 2];
    for (let c = t; c < t + 3; c++) {
      let x = 0; let y = 0; let z = 0;
      const vid = id[c];
      const start = offsets[vid]; const end = offsets[vid + 1];
      for (let j = start; j < end; j++) {
        const q = near[j];
        const m = faceLen[(q / 3) | 0];
        if ((ftx * face[q] + fty * face[q + 1] + ftz * face[q + 2]) / (l * m) < cos) continue;
        x += face[q]; y += face[q + 1]; z += face[q + 2];
      }
      const m = Math.hypot(x, y, z) || 1;
      const o = c * 3;
      nor[o] = x / m; nor[o + 1] = y / m; nor[o + 2] = z / m;
    }
  }
  if (!reindex) {
    return new BufferGeometry()
      .setAttribute('position', new BufferAttribute(pos, 3))
      .setAttribute('normal', new BufferAttribute(nor, 3));
  }
  // Re-index shared smooth vertices so GPU buffers & raycasts stay compact
  const vMap = new Map();
  const outPos = [];
  const outNor = [];
  const outIdx = new Uint32Array(n);
  for (let c = 0; c < n; c++) {
    const o = c * 3;
    const nx = Math.round(nor[o] * 500) + 512;
    const ny = Math.round(nor[o + 1] * 500) + 512;
    const nz = Math.round(nor[o + 2] * 500) + 512;
    const vKey = (BigInt(id[c]) << 33n) | (BigInt(nx & 0x7ff) << 22n) | (BigInt(ny & 0x7ff) << 11n) | BigInt(nz & 0x7ff);
    let vi = vMap.get(vKey);
    if (vi === undefined) {
      vi = (outPos.length / 3) | 0;
      vMap.set(vKey, vi);
      outPos.push(pos[o], pos[o + 1], pos[o + 2]);
      outNor.push(nor[o], nor[o + 1], nor[o + 2]);
    }
    outIdx[c] = vi;
  }
  const outVerts = (outPos.length / 3) | 0;
  const idxAttr = outVerts < 65536
    ? new BufferAttribute(new Uint16Array(outIdx), 1)
    : new Uint32BufferAttribute(outIdx, 1);
  return new BufferGeometry()
    .setAttribute('position', new BufferAttribute(new Float32Array(outPos), 3))
    .setAttribute('normal', new BufferAttribute(new Float32Array(outNor), 3))
    .setIndex(idxAttr);
}

export async function decodeIndicesField(body) {
  if (body.indices instanceof Uint32Array) return body.indices;
  if (body.indices_u16_shuf_gz_b64) {
    const raw = await b64GzToBytes(body.indices_u16_shuf_gz_b64);
    const M = raw.length >>> 1;
    const idx = new Uint16Array(M);
    for (let i = 0; i < M; i++) idx[i] = (raw[i] << 8) | raw[M + i];
    return idx;
  }
  if (body.indices_u16_gz_b64) {
    const bytes = await b64GzToBytes(body.indices_u16_gz_b64);
    return new Uint16Array(bytes.buffer, bytes.byteOffset, bytes.byteLength >>> 1);
  }
  return decodeUint32Field(body, 'indices_b64', 'indices_gz_b64');
}

// ---------------------------------------------------------------------------
// Perceptual Scientific Colormaps (6-stop piecewise linear RGB in [0..1])
// ---------------------------------------------------------------------------

const COLORMAPS = {
  inferno: [
    [0.001, 0.000, 0.014],
    [0.258, 0.039, 0.406],
    [0.578, 0.148, 0.404],
    [0.865, 0.317, 0.226],
    [0.988, 0.645, 0.039],
    [0.988, 0.998, 0.645],
  ],
  turbo: [
    [0.190, 0.072, 0.232],
    [0.244, 0.435, 0.927],
    [0.133, 0.785, 0.686],
    [0.643, 0.961, 0.275],
    [0.988, 0.604, 0.173],
    [0.479, 0.016, 0.011],
  ],
  coolwarm: [
    [0.230, 0.299, 0.754],
    [0.483, 0.622, 0.975],
    [0.865, 0.865, 0.865],
    [0.958, 0.604, 0.484],
    [0.706, 0.016, 0.150],
  ],
  viridis: [
    [0.267, 0.005, 0.329],
    [0.254, 0.265, 0.530],
    [0.164, 0.471, 0.558],
    [0.135, 0.659, 0.518],
    [0.478, 0.821, 0.318],
    [0.993, 0.906, 0.144],
  ],
};

function sampleColormap(cmapName, tRaw) {
  const stops = COLORMAPS[cmapName] || COLORMAPS.inferno;
  const t = Math.max(0, Math.min(1, Number.isFinite(tRaw) ? tRaw : 0));
  const scaled = t * (stops.length - 1);
  const i0 = Math.min(stops.length - 2, Math.floor(scaled));
  const f = scaled - i0;
  const a = stops[i0];
  const b = stops[i0 + 1];
  return [
    a[0] + (b[0] - a[0]) * f,
    a[1] + (b[1] - a[1]) * f,
    a[2] + (b[2] - a[2]) * f,
  ];
}

export function cssGradientForColormap(cmapName) {
  const stops = COLORMAPS[cmapName] || COLORMAPS.inferno;
  const parts = stops.map((c, idx) => {
    const pct = Math.round((idx / (stops.length - 1)) * 100);
    return `rgb(${Math.round(c[0] * 255)},${Math.round(c[1] * 255)},${Math.round(c[2] * 255)}) ${pct}%`;
  });
  return `linear-gradient(90deg, ${parts.join(', ')})`;
}

// ---------------------------------------------------------------------------
// 3D Primitive Builders (Arrows, Wireframe Boxes, Printer Bed, Triad)
// ---------------------------------------------------------------------------

function makeArrow3D(originArr, dirArr, length, colorRgb, clippingPlanes) {
  const grp = new Group();
  const origin = new Vector3(originArr[0], originArr[1], originArr[2]);
  const dir = new Vector3(dirArr[0], dirArr[1], dirArr[2]);
  if (dir.lengthSq() < 1e-10) dir.set(0, 0, -1);
  dir.normalize();

  const totalLen = Math.max(1e-3, length || 15);
  const headLen = Math.min(totalLen * 0.34, Math.max(totalLen * 0.22, 2.0));
  const shaftLen = Math.max(0.1, totalLen - headLen);
  const shaftR = Math.max(0.28, totalLen * 0.036);
  const headR = shaftR * 2.55;

  const col = new Color(colorRgb[0], colorRgb[1], colorRgb[2]);
  const mat = new MeshPhongMaterial({
    color: col,
    emissive: col.clone().multiplyScalar(0.24),
    shininess: 35,
    clippingPlanes,
  });

  const shaftGeo = new CylinderGeometry(shaftR, shaftR, shaftLen, 12);
  shaftGeo.translate(0, shaftLen * 0.5, 0);
  const shaft = new Mesh(shaftGeo, mat);
  grp.add(shaft);

  const headGeo = new ConeGeometry(headR, headLen, 14);
  headGeo.translate(0, shaftLen + headLen * 0.5, 0);
  const head = new Mesh(headGeo, mat);
  grp.add(head);

  const quat = new Quaternion().setFromUnitVectors(new Vector3(0, 1, 0), dir);
  grp.position.copy(origin);
  grp.quaternion.copy(quat);
  return grp;
}

function makeWireBox(minArr, maxArr, colorRgb) {
  const dx = Math.max(1e-3, maxArr[0] - minArr[0]);
  const dy = Math.max(1e-3, maxArr[1] - minArr[1]);
  const dz = Math.max(1e-3, maxArr[2] - minArr[2]);
  const boxGeo = new BoxGeometry(dx, dy, dz);
  const edges = new EdgesGeometry(boxGeo);
  boxGeo.dispose();
  const mat = new LineBasicMaterial({
    color: new Color(colorRgb[0], colorRgb[1], colorRgb[2]),
    transparent: true,
    opacity: 0.72,
  });
  const wire = new LineSegments(edges, mat);
  wire.position.set(
    0.5 * (minArr[0] + maxArr[0]),
    0.5 * (minArr[1] + maxArr[1]),
    0.5 * (minArr[2] + maxArr[2]),
  );
  return wire;
}

function makeBedPlate(bedSpec) {
  const grp = new Group();
  const sx = Number(bedSpec.size_x || 256);
  const sy = Number(bedSpec.size_y || 256);
  const z = Number(bedSpec.z || 0);
  const cx = Array.isArray(bedSpec.center) ? Number(bedSpec.center[0] || 0) : 0;
  const cy = Array.isArray(bedSpec.center) ? Number(bedSpec.center[1] || 0) : 0;

  // Rectangular grid lines on XY plane at Z=z
  const step = Math.max(10, Math.round(Math.max(sx, sy) / 12 / 5) * 5);
  const verts = [];
  const x0 = cx - sx * 0.5;
  const x1 = cx + sx * 0.5;
  const y0 = cy - sy * 0.5;
  const y1 = cy + sy * 0.5;

  for (let x = x0; x <= x1 + 1e-4; x += step) {
    verts.push(x, y0, z, x, y1, z);
  }
  verts.push(x1, y0, z, x1, y1, z);
  for (let y = y0; y <= y1 + 1e-4; y += step) {
    verts.push(x0, y, z, x1, y, z);
  }
  verts.push(x0, y1, z, x1, y1, z);

  const gridGeo = new BufferGeometry();
  gridGeo.setAttribute('position', new Float32BufferAttribute(verts, 3));
  const gridMat = new LineBasicMaterial({ color: 0x3b4252, transparent: true, opacity: 0.65 });
  grp.add(new LineSegments(gridGeo, gridMat));

  // Crisp outer perimeter outline
  const borderVerts = [
    x0, y0, z, x1, y0, z,
    x1, y0, z, x1, y1, z,
    x1, y1, z, x0, y1, z,
    x0, y1, z, x0, y0, z,
  ];
  const borderGeo = new BufferGeometry();
  borderGeo.setAttribute('position', new Float32BufferAttribute(borderVerts, 3));
  const borderMat = new LineBasicMaterial({ color: 0x60a5fa, transparent: true, opacity: 0.85 });
  grp.add(new LineSegments(borderGeo, borderMat));

  return grp;
}

function makeToolSilhouette3D(toolSpec, clippingPlanes) {
  const grp = new Group();
  if (!toolSpec || !Array.isArray(toolSpec.origin) || !Array.isArray(toolSpec.axis)) return grp;
  const origin = new Vector3(toolSpec.origin[0], toolSpec.origin[1], toolSpec.origin[2]);
  const axis = new Vector3(toolSpec.axis[0], toolSpec.axis[1], toolSpec.axis[2]);
  if (axis.lengthSq() < 1e-10) axis.set(0, 0, 1);
  axis.normalize();

  const isBlocked = Boolean(toolSpec.is_blocked);
  const rgb = Array.isArray(toolSpec.color_rgb) ? toolSpec.color_rgb : [0.23, 0.51, 0.96];
  const col = new Color(rgb[0], rgb[1], rgb[2]);

  // High-contrast solid/crisp body + metallic bit tip + dark rubber grip (NO ghostly clear-red-on-red mush!)
  const bodyMat = new MeshPhongMaterial({
    color: col,
    emissive: col.clone().multiplyScalar(isBlocked ? 0.24 : 0.16),
    specular: new Color(0x64748b),
    shininess: 48,
    transparent: isBlocked,
    opacity: isBlocked ? 0.86 : 0.96,
    side: DoubleSide,
    clippingPlanes,
  });
  const metalMat = new MeshPhongMaterial({
    color: isBlocked ? new Color(0xfca5a5) : new Color(0xd8e0ea),
    emissive: isBlocked ? new Color(0x5a1010) : new Color(0x161b24),
    specular: new Color(0xffffff),
    shininess: 75,
    side: DoubleSide,
    clippingPlanes,
  });
  const gripMat = new MeshPhongMaterial({
    color: isBlocked ? new Color(0x7f1d1d) : new Color(0x1f242c),
    emissive: isBlocked ? new Color(0x2d0707) : new Color(0x0b0e14),
    shininess: 22,
    side: DoubleSide,
    clippingPlanes,
  });
  const edgeMat = new LineBasicMaterial({
    color: isBlocked ? 0xffe4e6 : 0xf8fafc,
    transparent: true,
    opacity: isBlocked ? 0.90 : 0.55,
    clippingPlanes,
  });

  const localGrp = new Group();

  // Always render a crisp silver socket-head cap screw right at origin aligned to TRUE screw axis!
  const screwHeadGeo = new CylinderGeometry(3.2, 3.2, 3.0, 16);
  screwHeadGeo.translate(0, -1.2, 0);
  const screwMat = new MeshPhongMaterial({ color: 0xe2e8f0, specular: 0xffffff, shininess: 95, clippingPlanes });
  localGrp.add(new Mesh(screwHeadGeo, screwMat));
  localGrp.add(new LineSegments(new EdgesGeometry(screwHeadGeo, 35), new LineBasicMaterial({ color: 0x0f172a, clippingPlanes })));

  // Separate shaft group so tilted ball-end drivers pivot cleanly at origin while screw stays on true axis!
  const shaftGrp = new Group();
  const tiltDeg = Number(toolSpec.tilt_deg || 0);
  if (tiltDeg > 0.5) {
    // Spherical ball-end tip sitting inside the hex socket
    const ballGeo = new SphereGeometry(2.5, 14, 10);
    ballGeo.translate(0, 0.8, 0);
    localGrp.add(new Mesh(ballGeo, metalMat));
    // Crisp dotted/segmented true-screw-axis guide (0..82 mm along true local +Y) so the 18-22 deg tilt pops unmistakably!
    const axGuideVerts = [];
    for (let gy = 6.0; gy < 82.0; gy += 10.0) {
      axGuideVerts.push(0, gy, 0, 0, Math.min(82.0, gy + 5.5), 0);
    }
    const axGuideGeo = new BufferGeometry();
    axGuideGeo.setAttribute('position', new Float32BufferAttribute(axGuideVerts, 3));
    const axGuideMat = new LineBasicMaterial({ color: 0xf8fafc, transparent: true, opacity: 0.72, clippingPlanes });
    localGrp.add(new LineSegments(axGuideGeo, axGuideMat));
    // Exact right-hand tilt toward +X (handle_dir): rotating +Y by -tiltRad around +Z maps (0,1,0) -> (+sin, cos, 0)!
    shaftGrp.rotation.z = -tiltDeg * Math.PI / 180.0;
  }
  localGrp.add(shaftGrp);

  const segs = Array.isArray(toolSpec.segments) ? toolSpec.segments : [];
  for (let si = 0; si < segs.length; si++) {
    const s = segs[si];
    const z0 = Number(s.z0 || 0);
    const z1 = Number(s.z1 || 20);
    const r = Math.max(0.9, Number(s.dia || 6) * 0.5);
    const h = Math.max(1.0, z1 - z0);
    const cyl = new CylinderGeometry(r, r, h, si === 0 ? 6 : 20);
    cyl.translate(0, z0 + h * 0.5, 0);
    // First slim segment is ALWAYS metallic hex bit/shaft; bevel head on right-angle tools is dark steel; motor uses tool color
    const isBit = si === 0 && (segs.length > 1 || Boolean(toolSpec.fixed_radial_body));
    const isBevelHead = si === 1 && Boolean(toolSpec.fixed_radial_body);
    const useMat = isBit ? metalMat : (isBevelHead ? gripMat : bodyMat);
    shaftGrp.add(new Mesh(cyl, useMat));
    shaftGrp.add(new LineSegments(new EdgesGeometry(cyl, 35), edgeMat));
  }

  // Ergonomic T-handle crossbar for long ball-end T-handle drivers (matches physical T-handle silhouette!)
  if (toolSpec.is_t_handle && segs.length) {
    const zTop = Number(segs[segs.length - 1].z1 || 175) - 8.0;
    const tBarGeo = new CylinderGeometry(7.2, 7.2, 88.0, 16);
    tBarGeo.rotateX(Math.PI * 0.5); // crossbar spans along local Z (perpendicular to tilt plane)
    tBarGeo.translate(0, zTop, 0);
    shaftGrp.add(new Mesh(tBarGeo, bodyMat));
    shaftGrp.add(new LineSegments(new EdgesGeometry(tBarGeo, 35), edgeMat));
  }

  // Curved flexible shaft extension silhouette (quarter-turn braided curve toward +X handle_dir + rear chuck)
  const flexR = Number(toolSpec.flex_bend_radius_mm || 0);
  if (flexR > 1.0 && segs.length) {
    const zStart = Number(segs[segs.length - 1].z1 || 28);
    const nSeg = 12;
    for (let fi = 0; fi < nSeg; fi++) {
      const th0 = (fi / nSeg) * Math.PI * 0.5;
      const th1 = ((fi + 1) / nSeg) * Math.PI * 0.5;
      const p0 = new Vector3(flexR * (1 - Math.cos(th0)), zStart + flexR * Math.sin(th0), 0);
      const p1 = new Vector3(flexR * (1 - Math.cos(th1)), zStart + flexR * Math.sin(th1), 0);
      const d = p1.clone().sub(p0);
      const segGeo = new CylinderGeometry(5.5, 5.5, d.length() + 1.2, 12);
      const segMesh = new Mesh(segGeo, gripMat);
      segMesh.position.copy(p0).addScaledVector(d, 0.5);
      segMesh.quaternion.setFromUnitVectors(new Vector3(0, 1, 0), d.normalize());
      shaftGrp.add(segMesh);
    }
    const tailGeo = new CylinderGeometry(7.0, 7.0, 82.0, 14);
    tailGeo.rotateZ(-Math.PI * 0.5);
    tailGeo.translate(flexR + 41.0, zStart + flexR, 0);
    shaftGrp.add(new Mesh(tailGeo, bodyMat));
    shaftGrp.add(new LineSegments(new EdgesGeometry(tailGeo, 35), edgeMat));
  }

  // Pistol grip + battery pack + clear direction cue for cordless drills & drill extensions!
  if (toolSpec.pistol_grip) {
    const pg = toolSpec.pistol_grip;
    const gz = Number(pg.z || 160);
    const glen = Number(pg.length || 118);
    const gdia = Number(pg.dia || 36);
    const blen = Number(pg.batt_len || 82);
    const bh = Number(pg.batt_h || 40);

    // Ergonomic angled pistol handle extending along +X (exact handle_dir!)
    const handleGeo = new BoxGeometry(glen, gdia * 0.86, gdia * 0.72);
    handleGeo.translate(glen * 0.5 + 12, 0, 0);
    const handleMesh = new Mesh(handleGeo, gripMat);
    handleMesh.position.set(0, gz, 0);
    handleMesh.rotation.z = -0.18; // classic ~10-deg ergonomic pistol rake
    shaftGrp.add(handleMesh);
    const handleEdges = new LineSegments(new EdgesGeometry(handleGeo, 35), edgeMat);
    handleEdges.position.copy(handleMesh.position);
    handleEdges.rotation.copy(handleMesh.rotation);
    shaftGrp.add(handleEdges);

    // Rectangular 18V battery pack foot at end of pistol handle (unmistakable handle direction!)
    const battGeo = new BoxGeometry(bh, blen, gdia * 1.45);
    const battMesh = new Mesh(battGeo, bodyMat);
    battMesh.position.set(glen + 22, gz - 14, 0);
    shaftGrp.add(battMesh);
    const battEdges = new LineSegments(new EdgesGeometry(battGeo, 35), edgeMat);
    battEdges.position.copy(battMesh.position);
    shaftGrp.add(battEdges);
  }

  // Stationary 90-deg powered bevel-gear body (Right-Angle Drill Adapter + Attached Drill / Industrial Nutrunner)
  if (toolSpec.fixed_radial_body) {
    const fb = toolSpec.fixed_radial_body;
    const bz = Number(fb.z || 26);
    const blen = Number(fb.length || 280);
    const isInd = fb.style === 'industrial_nutrunner';

    if (isInd) {
      // Industrial nutrunner: compact black 90° bevel elbow -> black clutch collar -> yellow inline motor -> black battery pack
      const neckR = 11.0;
      const elbowGeo = new CylinderGeometry(neckR * 0.85, neckR * 0.95, 42, 16);
      elbowGeo.rotateZ(-Math.PI * 0.5);
      elbowGeo.translate(21, bz, 0);
      shaftGrp.add(new Mesh(elbowGeo, gripMat));
      shaftGrp.add(new LineSegments(new EdgesGeometry(elbowGeo, 35), edgeMat));

      const clutchGeo = new CylinderGeometry(14.5, 14.5, 36, 18);
      clutchGeo.rotateZ(-Math.PI * 0.5);
      clutchGeo.translate(42 + 18, bz, 0);
      shaftGrp.add(new Mesh(clutchGeo, gripMat));
      shaftGrp.add(new LineSegments(new EdgesGeometry(clutchGeo, 35), edgeMat));

      const motorLen = Math.max(90, blen - 130);
      const motorGeo = new CylinderGeometry(19.0, 20.5, motorLen, 18);
      motorGeo.rotateZ(-Math.PI * 0.5);
      motorGeo.translate(78 + motorLen * 0.5, bz, 0);
      shaftGrp.add(new Mesh(motorGeo, bodyMat));
      shaftGrp.add(new LineSegments(new EdgesGeometry(motorGeo, 35), edgeMat));

      const battGeo = new CylinderGeometry(22.0, 22.0, 50, 18);
      battGeo.rotateZ(-Math.PI * 0.5);
      battGeo.translate(78 + motorLen + 25, bz, 0);
      shaftGrp.add(new Mesh(battGeo, gripMat));
      shaftGrp.add(new LineSegments(new EdgesGeometry(battGeo, 35), edgeMat));
    } else {
      // Right-angle adapter grip (122 mm) -> metallic chuck (38 mm) -> high-contrast attached cordless drill + verified roll pistol grip!
      const adapterLen = 122;
      const adapterR = 14.5;
      const gripGeo = new CylinderGeometry(adapterR * 0.92, adapterR, adapterLen, 16);
      gripGeo.rotateZ(-Math.PI * 0.5);
      gripGeo.translate(14 + adapterLen * 0.5, bz, 0);
      shaftGrp.add(new Mesh(gripGeo, bodyMat));
      shaftGrp.add(new LineSegments(new EdgesGeometry(gripGeo, 35), edgeMat));

      // Black rubber palm wrap in middle of adapter grip
      const wrapGeo = new CylinderGeometry(adapterR * 1.04, adapterR * 1.04, 56, 16);
      wrapGeo.rotateZ(-Math.PI * 0.5);
      wrapGeo.translate(14 + adapterLen * 0.52, bz, 0);
      shaftGrp.add(new Mesh(wrapGeo, gripMat));

      // 1/4" metallic hex shank + keyless drill chuck connecting adapter to the drill
      const chuckGeo = new CylinderGeometry(11.0, 18.0, 38, 16);
      chuckGeo.rotateZ(-Math.PI * 0.5);
      chuckGeo.translate(14 + adapterLen + 19, bz, 0);
      shaftGrp.add(new Mesh(chuckGeo, metalMat));
      shaftGrp.add(new LineSegments(new EdgesGeometry(chuckGeo, 35), edgeMat));

      // High-contrast attached cordless drill body (readable steel-blue/slate against dark background!)
      const drillMat = new MeshPhongMaterial({
        color: isBlocked ? 0x991b1b : 0x7c8ea6,
        emissive: isBlocked ? 0x3b0707 : 0x1e293b,
        specular: new Color(0xcbd5e1),
        transparent: true,
        opacity: 0.92,
        shininess: 42,
        side: DoubleSide,
        clippingPlanes,
      });
      const drillEdgeMat = new LineBasicMaterial({
        color: isBlocked ? 0xffe4e6 : 0xe2e8f0,
        transparent: true,
        opacity: 0.72,
        clippingPlanes,
      });
      const drillBodyGeo = new CylinderGeometry(25.0, 26.0, 128, 18);
      drillBodyGeo.rotateZ(-Math.PI * 0.5);
      drillBodyGeo.translate(14 + adapterLen + 38 + 64, bz, 0);
      shaftGrp.add(new Mesh(drillBodyGeo, drillMat));
      shaftGrp.add(new LineSegments(new EdgesGeometry(drillBodyGeo, 35), drillEdgeMat));

      // Drill pistol grip + battery rotated to exact Python-verified collision-free drill_roll_deg!
      // roll_deg = 0 points +Y (+axis, away from mounting wall); rotation.x = +rollRad matches Python's g_dir = cos(r)*ax + sin(r)*(hdir x ax)!
      const rollRad = Number(fb.drill_roll_deg || 0) * Math.PI / 180.0;
      const drillRollGrp = new Group();
      drillRollGrp.position.set(0, bz, 0);
      drillRollGrp.rotation.x = rollRad;

      const dGripGeo = new BoxGeometry(34, 104, 28);
      const dGrip = new Mesh(dGripGeo, gripMat);
      dGrip.position.set(14 + adapterLen + 38 + 82, 58, 0);
      drillRollGrp.add(dGrip);
      const dGripEd = new LineSegments(new EdgesGeometry(dGripGeo, 35), drillEdgeMat);
      dGripEd.position.copy(dGrip.position);
      drillRollGrp.add(dGripEd);

      const dBattGeo = new BoxGeometry(76, 36, 52);
      const dBatt = new Mesh(dBattGeo, drillMat);
      dBatt.position.set(14 + adapterLen + 38 + 88, 118, 0);
      drillRollGrp.add(dBatt);
      const dBattEd = new LineSegments(new EdgesGeometry(dBattGeo, 35), drillEdgeMat);
      dBattEd.position.copy(dBatt.position);
      drillRollGrp.add(dBattEd);

      shaftGrp.add(drillRollGrp);
    }
  }

  let swingArm = null;
  if (toolSpec.radial_handle) {
    const rh = toolSpec.radial_handle;
    const hz = Number(rh.z || 14);
    const hlen = Number(rh.length || 80);
    const hr = Math.max(1.8, Number(rh.dia || 10) * 0.5);
    swingArm = new Group();
    swingArm.position.set(0, hz, 0);
    const hGeo = new CylinderGeometry(hr, hr, hlen, 14);
    hGeo.rotateZ(-Math.PI * 0.5);
    hGeo.translate(hlen * 0.5, 0, 0);
    swingArm.add(new Mesh(hGeo, bodyMat));
    swingArm.add(new LineSegments(new EdgesGeometry(hGeo, 35), edgeMat));
    shaftGrp.add(swingArm);
  }

  // Exact world basis: local +Y = tool axis, local +X = exact Python-verified handle_dir!
  const yAxis = axis.clone().normalize();
  let xAxis = null;
  if (Array.isArray(toolSpec.handle_dir) && toolSpec.handle_dir.length === 3) {
    const hd = new Vector3(Number(toolSpec.handle_dir[0]), Number(toolSpec.handle_dir[1]), Number(toolSpec.handle_dir[2]));
    hd.addScaledVector(yAxis, -hd.dot(yAxis));
    if (hd.lengthSq() > 1e-6) xAxis = hd.normalize();
  }
  if (!xAxis) {
    const ref = Math.abs(yAxis.z) < 0.9 ? new Vector3(0, 0, 1) : new Vector3(1, 0, 0);
    xAxis = new Vector3().crossVectors(ref, yAxis).normalize();
  }
  const zAxis = new Vector3().crossVectors(xAxis, yAxis).normalize();
  const basis = new Matrix4().makeBasis(xAxis, yAxis, zAxis);
  const quat = new Quaternion().setFromRotationMatrix(basis);

  grp.position.copy(origin);
  grp.quaternion.copy(quat);
  grp.add(localGrp);

  // High-contrast 3D orthogonal yellow impact beacon ALWAYS rendered AFTER transparent crimson drill!
  // (Three.js draws opaque before transparent regardless of renderOrder, so transparent:true + renderOrder:999 guarantees visibility!)
  if (isBlocked && Array.isArray(toolSpec.hit_xyz) && toolSpec.hit_xyz.length === 3) {
    const hitLocal = new Vector3(
      Number(toolSpec.hit_xyz[0]),
      Number(toolSpec.hit_xyz[1]),
      Number(toolSpec.hit_xyz[2]),
    ).sub(origin).applyQuaternion(quat.clone().invert());
    const ringMat = new MeshBasicMaterial({
      color: 0xfacc15,
      transparent: true,
      opacity: 0.98,
      depthTest: false,
      depthWrite: false,
    });
    const beaconGrp = new Group();
    beaconGrp.position.copy(hitLocal);

    const ringXZ = new TorusGeometry(16.0, 2.2, 12, 28);
    ringXZ.rotateX(Math.PI * 0.5);
    const mXZ = new Mesh(ringXZ, ringMat);
    mXZ.renderOrder = 999;
    beaconGrp.add(mXZ);

    const ringXY = new TorusGeometry(16.0, 2.0, 12, 28);
    const mXY = new Mesh(ringXY, ringMat);
    mXY.renderOrder = 999;
    beaconGrp.add(mXY);

    const coreGeo = new SphereGeometry(4.0, 14, 10);
    const coreMesh = new Mesh(coreGeo, ringMat);
    coreMesh.renderOrder = 1000;
    beaconGrp.add(coreMesh);

    localGrp.add(beaconGrp);
  }

  grp.userData = {
    localGrp,
    swingArm,
    origin: origin.clone(),
    axis: axis.clone(),
    motion: toolSpec.motion || 'axial',
    arcRad: ((toolSpec.radial_handle && Number(toolSpec.radial_handle.arc_deg)) || 35) * Math.PI / 180,
  };
  return grp;
}

function createSectionCapTexture() {
  const size = 64;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    ctx.fillStyle = '#60748e';
    ctx.fillRect(0, 0, size, size);
    ctx.strokeStyle = 'rgba(226, 232, 240, 0.16)';
    ctx.lineWidth = 2;
    for (let o = -size; o <= size * 2; o += 16) {
      ctx.beginPath();
      ctx.moveTo(o, size);
      ctx.lineTo(o + size, 0);
      ctx.stroke();
    }
    ctx.strokeStyle = 'rgba(15, 23, 42, 0.15)';
    ctx.lineWidth = 1;
    for (let o = -size + 2; o <= size * 2; o += 16) {
      ctx.beginPath();
      ctx.moveTo(o, size);
      ctx.lineTo(o + size, 0);
      ctx.stroke();
    }
  }
  const tex = new CanvasTexture(canvas);
  tex.wrapS = RepeatWrapping;
  tex.wrapT = RepeatWrapping;
  tex.colorSpace = SRGBColorSpace;
  tex.repeat.set(36, 36);
  return tex;
}

// ---------------------------------------------------------------------------
// Main VeriMent3DViewport Controller
// ---------------------------------------------------------------------------

export class VeriMent3DViewport {
  constructor(containerEl, options = {}) {
    this.container = containerEl;
    this.onPick = typeof options.onPick === 'function' ? options.onPick : null;
    this.onHover = typeof options.onHover === 'function' ? options.onHover : null;
    this.onHoverChange = typeof options.onHoverChange === 'function' ? options.onHoverChange : null;
    this.onVisibilityChange = typeof options.onVisibilityChange === 'function' ? options.onVisibilityChange : null;
    this.onMeasureChange = typeof options.onMeasureChange === 'function' ? options.onMeasureChange : null;
    this.onMeasureModeChange = typeof options.onMeasureModeChange === 'function' ? options.onMeasureModeChange : null;
    this.onReplayTick = typeof options.onReplayTick === 'function' ? options.onReplayTick : null;

    this.sceneData = null;
    this.layerMode = 'result'; // 'setup' | 'result' | 'both'
    this.showEdges = true;
    this.sectionAxis = 'off'; // 'off' | 'x' | 'y' | 'z' | 'screw'
    this.sectionFrac = 0.5;
    this.sectionFlipped = false;
    this.explodeFrac = 0.0;
    this.dispScale = 0.0;

    // Onshape / SolidWorks hover-hide, restore & X-ray state
    this._userHiddenSet = new Set();
    this._userHiddenStack = [];
    this._userXRaySet = new Set();
    this._shiftGhostActive = false;
    this.hoveredBodyName = null;
    this._hoveredGhostName = null;
    this._lastPickedBodyName = null;
    this._hoveredRec = null;
    this._lastHoverMs = 0;
    this._lastPtrClient = null;

    // 3D Point-to-Point Measure state
    this.measureMode = false;
    this._measurePts = [];
    this._measureMidWorld = null;
    this._measureLabelEl = null;

    // Assembly Replay state
    this.replaySteps = [];
    this.replayStepIdx = 0;
    this.replayProgress = 1.0;
    this.replayPlaying = false;
    this.replaySpeed = 1.0;
    this.replayShowBlocked = false;
    this.replayShowPrevGhost = false;
    this.hasPrevGhost = false;
    this.cutToScrewActive = false;
    this.replayToolIdx = 0;
    this.replayPinIdx = -1;
    this._camAnim = null;
    this._lastFrameMs = 0;
    this._activeToolObj = null;
    this._pinPickables = [];

    this._bounds = new Box3();
    this._center = new Vector3();
    this._radius = 50;
    this._bodyRecords = [];
    this._pickables = [];
    this._annotations = []; // { el, worldPos, layer }
    this._selectedMarker = null;
    this._disposed = false;
    this._rafId = 0;
    this._loadToken = 0;
    this._needsRender = true;
    this._annotCamKey = '';
    this._baseCapSpan = 100;
    this._explodeListeners = new Set();

    this._clipPlane = new Plane(new Vector3(-1, 0, 0), 1e9);
    this._activeClipPlanes = [];
    this._activeClipPlaneActive = false;

    // Mount canvas + floating annotation overlay (NEVER clobber position:absolute on .stage3d-mount!)
    this.container.innerHTML = '';
    if (typeof getComputedStyle === 'function' && getComputedStyle(this.container).position === 'static') {
      this.container.style.position = 'relative';
    }
    this._lastW = 0;
    this._lastH = 0;

    try {
      this.renderer = new WebGLRenderer({
        antialias: true,
        alpha: false,
        stencil: true,
        preserveDrawingBuffer: true,
        powerPreference: 'high-performance',
      });
    } catch (err) {
      this.container.innerHTML = `<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#a3a3a3;font-size:12px;padding:16px;text-align:center;">WebGL unavailable in this browser context (${String(err)}).</div>`;
      this.renderer = null;
      return;
    }

    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setClearColor(0x1c2026, 1);
    this.renderer.localClippingEnabled = true;
    this.renderer.domElement.style.display = 'block';
    this.renderer.domElement.style.width = '100%';
    this.renderer.domElement.style.height = '100%';
    this.container.appendChild(this.renderer.domElement);

    this._overlayEl = document.createElement('div');
    this._overlayEl.style.cssText =
      'position:absolute;inset:0;pointer-events:none;overflow:hidden;z-index:5;';
    this.container.appendChild(this._overlayEl);

    this.scene = new Scene();
    this.scene.background = new Color(0x1c2026);

    this.camera = new PerspectiveCamera(36, 16 / 10, 0.1, 20000);
    this.camera.up.set(0, 0, 1); // Engineering CAD Z-up default

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.rotateSpeed = 0.85;
    this.controls.panSpeed = 0.85;
    this.controls.zoomSpeed = 1.1;
    // Immediately cancel smooth camera glide the instant the user interacts with trackpad/mouse
    this.controls.addEventListener('start', () => { this._camAnim = null; this.requestRender(); });
    this.controls.addEventListener('change', () => { this.requestRender(); });

    // Light that comes with the camera, as in CAD programs: every face you look at is lit, from any side.
    this.scene.add(new HemisphereLight(0xffffff, 0x59616e, 0.95));
    for (const [tone, power, at] of [[0xffffff, 1.35, [-0.55, 0.75, 1]], [0xe4edff, 0.6, [0.9, 0.1, 0.7]], [0xfff1dc, 0.3, [0, -1, 0.35]]]) {
      const light = new DirectionalLight(tone, power);
      light.position.set(...at);
      this.camera.add(light, light.target);
      light.target.position.set(0, 0, 0);
    }
    this.scene.add(this.camera);

    this.rootGroup = new Group();
    this.setupGroup = new Group();
    this.resultGroup = new Group();
    this.replayToolGroup = new Group();
    this.replayPinGroup = new Group();
    this.rootGroup.add(this.setupGroup);
    this.rootGroup.add(this.resultGroup);
    this.rootGroup.add(this.replayToolGroup);
    this.rootGroup.add(this.replayPinGroup);
    this.scene.add(this.rootGroup);

    // Shared 3-pass stencil section-cap materials & full-bounds hatched cap plane
    this._stencilBackMat = new MeshBasicMaterial({
      side: BackSide,
      colorWrite: false,
      depthWrite: false,
      depthTest: false,
      stencilWrite: true,
      stencilFunc: AlwaysStencilFunc,
      stencilFail: IncrementWrapStencilOp,
      stencilZFail: IncrementWrapStencilOp,
      stencilZPass: IncrementWrapStencilOp,
      clippingPlanes: this._activeClipPlanes,
    });
    this._stencilFrontMat = new MeshBasicMaterial({
      side: FrontSide,
      colorWrite: false,
      depthWrite: false,
      depthTest: false,
      stencilWrite: true,
      stencilFunc: AlwaysStencilFunc,
      stencilFail: DecrementWrapStencilOp,
      stencilZFail: DecrementWrapStencilOp,
      stencilZPass: DecrementWrapStencilOp,
      clippingPlanes: this._activeClipPlanes,
    });
    this._sectionCapTex = createSectionCapTexture();
    const capMat = new MeshBasicMaterial({
      color: 0xffffff,
      map: this._sectionCapTex,
      side: DoubleSide,
      stencilWrite: true,
      stencilRef: 0,
      stencilFunc: NotEqualStencilFunc,
      stencilFail: ReplaceStencilOp,
      stencilZFail: ReplaceStencilOp,
      stencilZPass: ReplaceStencilOp,
    });
    this._sectionCapMesh = new Mesh(new PlaneGeometry(1, 1), capMat);
    this._sectionCapMesh.renderOrder = 60;
    this._sectionCapMesh.frustumCulled = false;
    this._sectionCapMesh.visible = false;
    this.scene.add(this._sectionCapMesh);

    // Shared translucent Shift-ghost preview materials for user-hidden parts
    this._shiftGhostMat = new MeshPhongMaterial({
      color: 0x38bdf8,
      emissive: 0x0c4a6e,
      specular: 0x7dd3fc,
      shininess: 22,
      flatShading: true,
      transparent: true,
      opacity: 0.16,
      depthWrite: false,
      side: DoubleSide,
      clippingPlanes: this._activeClipPlanes,
    });
    this._shiftGhostHoverMat = new MeshPhongMaterial({
      color: 0x7dd3fc,
      emissive: 0x0369a1,
      specular: 0xe0f2fe,
      shininess: 32,
      flatShading: true,
      transparent: true,
      opacity: 0.34,
      depthWrite: false,
      side: DoubleSide,
      clippingPlanes: this._activeClipPlanes,
    });
    this._shiftGhostEdgeMat = new LineBasicMaterial({
      color: 0x38bdf8,
      transparent: true,
      opacity: 0.42,
      clippingPlanes: this._activeClipPlanes,
    });

    // Dedicated unclipped group for 3D Point-to-Point measurements
    this._measureGroup = new Group();
    this.scene.add(this._measureGroup);

    // Selection sphere indicator (clipped by active section plane)
    const selGeo = new SphereGeometry(1, 16, 12);
    const selMat = new MeshBasicMaterial({ color: 0x3b82f6, clippingPlanes: this._activeClipPlanes });
    this._selectedMarker = new Mesh(selGeo, selMat);
    this._selectedMarker.visible = false;
    this.scene.add(this._selectedMarker);

    this._raycaster = new Raycaster();
    this._ptrDown = { x: 0, y: 0, active: false, pointerId: -1 };
    this._bindPointerEvents();

    this._resizeObserver = new ResizeObserver(() => this.resize());
    this._resizeObserver.observe(this.container);
    this.resize();
    this.requestRender();
  }

  requestRender() {
    if (this._disposed) return;
    this._needsRender = true;
    if (!this._rafId) {
      this._rafId = requestAnimationFrame(() => this._loop());
    }
  }

  addExplodeListener(fn) {
    if (typeof fn !== 'function') return () => {};
    this._explodeListeners.add(fn);
    return () => { this._explodeListeners.delete(fn); };
  }

  _bindPointerEvents() {
    const dom = this.renderer.domElement;
    this._onPtrDown = (e) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      this._ptrDown = { x: e.clientX, y: e.clientY, active: true, pointerId: e.pointerId };
    };
    this._onPtrUp = (e) => {
      if (!this._ptrDown.active || e.pointerId !== this._ptrDown.pointerId) return;
      this._ptrDown.active = false;
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      const dx = e.clientX - this._ptrDown.x;
      const dy = e.clientY - this._ptrDown.y;
      if (Math.hypot(dx, dy) <= 5) {
        this._handleClickPick(e);
      }
    };
    this._onPtrCancel = () => {
      this._ptrDown.active = false;
    };
    this._onPtrMove = (e) => {
      this._lastPtrClient = { x: e.clientX, y: e.clientY };
      // Skip hover raycasts while orbiting/panning with mouse button held
      if (e.buttons !== 0) return;
      const now = performance.now();
      if (now - this._lastHoverMs < 35) return;
      this._lastHoverMs = now;
      this._performHoverRaycast(e.clientX, e.clientY);
    };
    this._onPtrLeave = () => {
      this._lastPtrClient = null;
      this._setHoveredTarget(null, false);
    };
    this._onKeyDown = (e) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      let changed = false;
      if (this.measureMode) {
        this.setMeasureMode(false);
        this.clearMeasurements();
        changed = true;
      }
      if ((this._selectedMarker && this._selectedMarker.visible) || this._lastPickedBodyName) {
        if (this._selectedMarker) this._selectedMarker.visible = false;
        this._lastPickedBodyName = null;
        if (this.onPickNone) this.onPickNone();
        changed = true;
      }
      if (changed) this.requestRender();
    };
    dom.addEventListener('pointerdown', this._onPtrDown);
    dom.addEventListener('pointerup', this._onPtrUp);
    dom.addEventListener('pointercancel', this._onPtrCancel);
    dom.addEventListener('pointermove', this._onPtrMove);
    dom.addEventListener('pointerleave', this._onPtrLeave);
    window.addEventListener('keydown', this._onKeyDown);
  }

  _setHoveredTarget(rec, isHiddenGhost) {
    const prevRec = this._hoveredRec;
    const prevWasGhost = Boolean(this._hoveredGhostName);
    const nextName = rec ? rec.name : null;
    const prevName = prevRec ? prevRec.name : null;
    if (prevName === nextName && prevWasGhost === Boolean(isHiddenGhost && rec)) {
      return;
    }
    if (prevRec) {
      prevRec.isHovered = false;
      this._applyBodyVisualState(prevRec);
    }
    this._hoveredRec = rec || null;
    if (rec) {
      rec.isHovered = true;
      this.hoveredBodyName = isHiddenGhost ? null : rec.name;
      this._hoveredGhostName = isHiddenGhost ? rec.name : null;
      this._applyBodyVisualState(rec);
      const info = { name: rec.name, isHiddenGhost: Boolean(isHiddenGhost) };
      if (this.onHoverChange) this.onHoverChange(info);
      if (this.onHover) this.onHover(info);
    } else {
      this.hoveredBodyName = null;
      this._hoveredGhostName = null;
      if (this.onHoverChange) this.onHoverChange(null);
      if (this.onHover) this.onHover(null);
    }
  }

  _performHoverRaycast(clientX, clientY) {
    if (!this.renderer || !this.camera || this._disposed) return;
    const rect = this.renderer.domElement.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const ndc = new Vector2(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      -((clientY - rect.top) / rect.height) * 2 + 1,
    );
    this._raycaster.setFromCamera(ndc, this.camera);

    const pickFirstUnclipped = (targets) => {
      if (!targets.length) return null;
      const hits = this._raycaster.intersectObjects(targets, false);
      for (const h of hits) {
        if (!h.object.visible) continue;
        if (this._activeClipPlanes.length > 0 && this._clipPlane.distanceToPoint(h.point) < -1e-4) {
          continue;
        }
        return h;
      }
      return null;
    };

    // Prioritize faint Shift-ghosted hidden bodies when Shift preview is active
    if (this._shiftGhostActive && this._userHiddenSet.size > 0) {
      const ghostTargets = [];
      for (const rec of this._bodyRecords) {
        if (rec.isPrevGhost || !rec.replayVisible || !rec.userHidden) continue;
        if (rec.wrapper.visible && rec.cadMesh.visible) ghostTargets.push(rec.cadMesh);
      }
      const gHit = pickFirstUnclipped(ghostTargets);
      if (gHit && gHit.object.userData && gHit.object.userData.record) {
        this._setHoveredTarget(gHit.object.userData.record, true);
        return;
      }
    }

    const visTargets = [];
    for (const rec of this._bodyRecords) {
      if (rec.isPrevGhost || !rec.replayVisible || rec.userHidden || !rec.wrapper.visible) continue;
      if (rec.resultMesh && rec.resultMesh.visible) visTargets.push(rec.resultMesh);
      else if (rec.cadMesh && rec.cadMesh.visible) visTargets.push(rec.cadMesh);
    }
    const vHit = pickFirstUnclipped(visTargets);
    if (vHit && vHit.object.userData && vHit.object.userData.record) {
      this._setHoveredTarget(vHit.object.userData.record, false);
    } else {
      this._setHoveredTarget(null, false);
    }
  }

  _snapHitToVertex(hit, clickLocalX, clickLocalY, rect) {
    const fallback = hit.point.clone();
    const mesh = hit.object;
    if (!mesh || !mesh.geometry) return fallback;
    const posAttr = mesh.geometry.getAttribute('position');
    if (!posAttr || posAttr.count === 0) return fallback;

    mesh.updateMatrixWorld(true);
    const matW = mesh.matrixWorld;
    const snapPx = 14.0;
    let bestPx = snapPx;
    let bestPt = null;
    const tmp = new Vector3();
    const proj = new Vector3();

    const evalVert = (idx) => {
      if (idx < 0 || idx >= posAttr.count) return;
      tmp.fromBufferAttribute(posAttr, idx).applyMatrix4(matW);
      if (this._activeClipPlanes.length > 0 && this._clipPlane.distanceToPoint(tmp) < -1e-3) {
        return;
      }
      proj.copy(tmp).project(this.camera);
      if (proj.z < -1 || proj.z > 1) return;
      const sx = (proj.x * 0.5 + 0.5) * rect.width;
      const sy = (-proj.y * 0.5 + 0.5) * rect.height;
      const dPx = Math.hypot(sx - clickLocalX, sy - clickLocalY);
      if (dPx <= bestPx) {
        bestPx = dPx;
        bestPt = tmp.clone();
      }
    };

    // Always evaluate the 3 vertices of the hit triangle first
    if (hit.face) {
      evalVert(hit.face.a);
      evalVert(hit.face.b);
      evalVert(hit.face.c);
    }

    // Also scan nearby surface vertices on the same body within a tight world-space radius
    const vFovRad = ((this.camera.fov || 36) * Math.PI) / 180.0;
    const worldPerPx = (2.0 * Math.max(1.0, hit.distance) * Math.tan(vFovRad * 0.5)) / Math.max(1.0, rect.height);
    const maxWorldR = Math.max(1.5, worldPerPx * snapPx * 1.45);
    const maxWorldRSq = maxWorldR * maxWorldR;
    const hp = hit.point;
    const step = posAttr.count > 60000 ? Math.ceil(posAttr.count / 60000) : 1;
    for (let i = 0; i < posAttr.count; i += step) {
      tmp.fromBufferAttribute(posAttr, i).applyMatrix4(matW);
      if (tmp.distanceToSquared(hp) > maxWorldRSq) continue;
      if (this._activeClipPlanes.length > 0 && this._clipPlane.distanceToPoint(tmp) < -1e-3) continue;
      proj.copy(tmp).project(this.camera);
      if (proj.z < -1 || proj.z > 1) continue;
      const sx = (proj.x * 0.5 + 0.5) * rect.width;
      const sy = (-proj.y * 0.5 + 0.5) * rect.height;
      const dPx = Math.hypot(sx - clickLocalX, sy - clickLocalY);
      if (dPx < bestPx) {
        bestPx = dPx;
        bestPt = tmp.clone();
      }
    }
    return bestPt || fallback;
  }

  _clearMeasureLabel() {
    if (this._measureLabelEl && this._measureLabelEl.parentNode) {
      this._measureLabelEl.parentNode.removeChild(this._measureLabelEl);
    }
    this._measureLabelEl = null;
    this._measureMidWorld = null;
  }

  _rebuildMeasureVisuals() {
    this._clearGroup(this._measureGroup);
    this._clearMeasureLabel();
    this._annotCamKey = '';

    if (!this._measurePts.length) {
      this.requestRender();
      return;
    }

    const r = Math.max(0.7, this._radius * 0.011);
    for (const pt of this._measurePts) {
      const sp = new Mesh(
        new SphereGeometry(r, 14, 10),
        new MeshBasicMaterial({
          color: 0x22d3ee,
          transparent: true,
          opacity: 0.98,
          depthTest: false,
          depthWrite: false,
        }),
      );
      sp.position.copy(pt);
      sp.renderOrder = 998;
      this._measureGroup.add(sp);
    }

    if (this._measurePts.length >= 2) {
      const [p1, p2] = this._measurePts;
      const ln = new Line(
        new BufferGeometry().setFromPoints([p1, p2]),
        new LineBasicMaterial({
          color: 0x22d3ee,
          transparent: true,
          opacity: 0.98,
          depthTest: false,
          depthWrite: false,
        }),
      );
      ln.renderOrder = 997;
      this._measureGroup.add(ln);

      const dx = Math.abs(p2.x - p1.x);
      const dy = Math.abs(p2.y - p1.y);
      const dz = Math.abs(p2.z - p1.z);
      const dist = p1.distanceTo(p2);

      this._measureMidWorld = p1.clone().add(p2).multiplyScalar(0.5);
      const el = document.createElement('div');
      el.style.cssText =
        'position:absolute;transform:translate(-50%,-120%);padding:3px 7px;border-radius:3px;' +
        'font-size:11px;font-weight:600;line-height:1.25;color:#f8fafc;white-space:nowrap;' +
        'background:rgba(15,23,42,0.92);border:1px solid #22d3ee;pointer-events:none;' +
        'font-variant-numeric:tabular-nums;box-shadow:0 2px 6px rgba(0,0,0,0.45);';
      el.innerHTML =
        `<div style="color:#67e8f9">${dist.toFixed(2)} mm</div>` +
        `<div style="font-size:10px;font-weight:500;color:#cbd5e1">ΔX ${dx.toFixed(1)} · ΔY ${dy.toFixed(1)} · ΔZ ${dz.toFixed(1)}</div>`;
      this._overlayEl.appendChild(el);
      this._measureLabelEl = el;

      if (this.onMeasureChange) {
        const f2 = (n) => Number(n.toFixed(2));
        this.onMeasureChange({
          dist_mm: f2(dist),
          dx_mm: f2(dx),
          dy_mm: f2(dy),
          dz_mm: f2(dz),
          p1: [f2(p1.x), f2(p1.y), f2(p1.z)],
          p2: [f2(p2.x), f2(p2.y), f2(p2.z)],
        });
      }
    }
    this._annotCamKey = '';
    this.requestRender();
  }

  _handleMeasureClick(e) {
    if (!this.renderer || !this.camera) return;
    const rect = this.renderer.domElement.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const localX = e.clientX - rect.left;
    const localY = e.clientY - rect.top;
    const ndc = new Vector2((localX / rect.width) * 2 - 1, -(localY / rect.height) * 2 + 1);
    this._raycaster.setFromCamera(ndc, this.camera);

    const targets = [];
    for (const rec of this._bodyRecords) {
      if (rec.isPrevGhost || !rec.replayVisible || rec.userHidden || !rec.wrapper.visible) continue;
      if (rec.resultMesh && rec.resultMesh.visible) targets.push(rec.resultMesh);
      else if (rec.cadMesh && rec.cadMesh.visible) targets.push(rec.cadMesh);
    }
    if (!targets.length) return;
    const hits = this._raycaster.intersectObjects(targets, false);
    let hit = null;
    for (const h of hits) {
      if (!h.object.visible) continue;
      if (this._activeClipPlanes.length > 0 && this._clipPlane.distanceToPoint(h.point) < -1e-4) {
        continue;
      }
      hit = h;
      break;
    }
    if (!hit) return;

    const snapped = this._snapHitToVertex(hit, localX, localY, rect);
    if (this._measurePts.length >= 2) {
      this._measurePts = [snapped];
      this._rebuildMeasureVisuals();
      if (this.onMeasureChange) this.onMeasureChange(null);
    } else {
      this._measurePts.push(snapped);
      this._rebuildMeasureVisuals();
    }
  }

  setMeasureMode(flag) {
    const prev = this.measureMode;
    this.measureMode = Boolean(flag);
    if (this.renderer && this.renderer.domElement) {
      this.renderer.domElement.style.cursor = this.measureMode ? 'crosshair' : '';
    }
    if (!this.measureMode && this._measurePts.length === 1) {
      this.clearMeasurements();
    }
    if (this.onMeasureModeChange && this.measureMode !== prev) {
      this.onMeasureModeChange(this.measureMode);
    }
    return this.measureMode;
  }

  clearMeasurements() {
    this._measurePts = [];
    this._clearGroup(this._measureGroup);
    this._clearMeasureLabel();
    this._annotCamKey = '';
    if (this.onMeasureChange) this.onMeasureChange(null);
    this.requestRender();
  }

  _handleClickPick(e) {
    if (this.measureMode) {
      this._handleMeasureClick(e);
      return;
    }
    if (!this.renderer || !this.camera) return;
    const rect = this.renderer.domElement.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const ndc = new Vector2(
      ((e.clientX - rect.left) / rect.width) * 2 - 1,
      -((e.clientY - rect.top) / rect.height) * 2 + 1,
    );
    this._raycaster.setFromCamera(ndc, this.camera);
    if (this._pinPickables && this._pinPickables.length) {
      const pinHits = this._raycaster.intersectObjects(this._pinPickables, false);
      const clipActive = Boolean(this._clipPlane && (this._activeClipPlaneActive || this._activeClipPlanes.length > 0));
      const pinWorldPos = new Vector3();
      let pinHit = null;
      for (const h of pinHits) {
        if (!h.object.visible) continue;
        if (clipActive) {
          h.object.getWorldPosition(pinWorldPos);
          if (
            this._clipPlane.distanceToPoint(pinWorldPos) < -1e-3 ||
            this._clipPlane.distanceToPoint(h.point) < -1e-3
          ) {
            continue;
          }
        }
        if (h.object.userData && h.object.userData.pinIndex !== undefined) {
          pinHit = h;
          break;
        }
      }
      if (pinHit) {
        const pIdx = pinHit.object.userData.pinIndex;
        this.setReplayPin(pIdx);
        if (this.onPick) {
          this.onPick({
            body: pinHit.object.userData.pinName || 'Fastener',
            defect: `Screw group (${pinHit.object.userData.pinQty || 1}×)`,
            xyz_mm: pinHit.object.userData.pinOrigin || [0, 0, 0],
            pinIndex: pIdx,
          });
        }
        return;
      }
    }
    if (!this._pickables.length) return;
    const hits = this._raycaster.intersectObjects(this._pickables, false);
    // Filter out hidden bodies and hits clipped away by active section plane (allow Shift-ghosts when Shift preview is active)
    let hit = null;
    for (const h of hits) {
      if (!h.object.visible) continue;
      const urec = h.object.userData && h.object.userData.record;
      if (urec) {
        if (!urec.wrapper.visible) continue;
        if (urec.userHidden && !(this._shiftGhostActive && urec.replayVisible)) continue;
      }
      if (this._activeClipPlanes.length > 0 && this._clipPlane.distanceToPoint(h.point) < -1e-4) {
        continue;
      }
      hit = h;
      break;
    }
    if (!hit) {
      if (this._selectedMarker) this._selectedMarker.visible = false;
      this._lastPickedBodyName = null;
      this.requestRender();
      if (this.onPickNone) this.onPickNone();
      return;
    }

    const meta = hit.object.userData || {};
    if (meta.bodyName) this._lastPickedBodyName = meta.bodyName;
    const pt = hit.point.clone();
    const r = Math.max(0.6, this._radius * 0.014);
    this._selectedMarker.scale.setScalar(r);
    this._selectedMarker.position.copy(pt);
    this._selectedMarker.visible = true;
    this.requestRender();

    let scalarVal = null;
    let scalarName = null;
    let scalarUnit = null;
    if (meta.record && meta.record.resultValues && hit.face) {
      const vals = meta.record.resultValues;
      const ia = hit.face.a;
      const ib = hit.face.b;
      const ic = hit.face.c;
      if (ia < vals.length && ib < vals.length && ic < vals.length) {
        scalarVal = (vals[ia] + vals[ib] + vals[ic]) / 3.0;
        scalarName = meta.record.resultName;
        scalarUnit = meta.record.resultUnit;
      }
    }

    const pickInfo = {
      body: meta.bodyName || 'Part',
      defect: meta.defectLabel || null,
      xyz_mm: [Number(pt.x.toFixed(2)), Number(pt.y.toFixed(2)), Number(pt.z.toFixed(2))],
      scalar: scalarVal !== null ? Number(scalarVal.toFixed(3)) : null,
      scalar_name: scalarName,
      scalar_unit: scalarUnit,
      scene_title: (this.sceneData && this.sceneData.title) || '',
      scene_kind: (this.sceneData && this.sceneData.kind) || 'cad',
    };
    if (this.onPick) this.onPick(pickInfo);
  }

  resize() {
    if (!this.renderer || this._disposed) return;
    const w = Math.max(100, this.container.clientWidth || 600);
    const h = Math.max(100, this.container.clientHeight || 360);
    if (w === this._lastW && h === this._lastH) return;
    this._lastW = w;
    this._lastH = h;
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h, false);
    this._annotCamKey = '';
    this.requestRender();
  }

  _clearGroup(grp) {
    if (!grp) return;
    while (grp.children.length > 0) {
      const ch = grp.children[0];
      grp.remove(ch);
      ch.traverse((obj) => {
        if (obj.geometry) obj.geometry.dispose();
        if (obj.material) {
          if (Array.isArray(obj.material)) obj.material.forEach((m) => m.dispose());
          else obj.material.dispose();
        }
      });
    }
  }

  _disposeBodyRecords() {
    const sharedMats = new Set([
      this._stencilBackMat,
      this._stencilFrontMat,
      this._shiftGhostMat,
      this._shiftGhostHoverMat,
      this._shiftGhostEdgeMat,
    ]);
    const disposedGeos = new Set();
    const disposedMats = new Set();
    const disposeMat = (m) => {
      if (m && !sharedMats.has(m) && !disposedMats.has(m)) {
        disposedMats.add(m);
        m.dispose();
      }
    };
    for (const rec of this._bodyRecords) {
      if (rec.wrapper && this.rootGroup) this.rootGroup.remove(rec.wrapper);
      if (rec.wrapper) {
        rec.wrapper.traverse((obj) => {
          if (obj.geometry && !disposedGeos.has(obj.geometry)) {
            disposedGeos.add(obj.geometry);
            obj.geometry.dispose();
          }
          if (obj.material) {
            if (Array.isArray(obj.material)) obj.material.forEach(disposeMat);
            else disposeMat(obj.material);
          }
        });
      }
      disposeMat(rec.cadMat);
      disposeMat(rec.edgeMat);
      if (rec.resultMesh) disposeMat(rec.resultMesh.material);
      if (rec.ghostMesh) disposeMat(rec.ghostMesh.material);
    }
    this._bodyRecords = [];
  }

  async loadScene(sceneData, opts = {}) {
    if (!this.renderer || this._disposed) return null;
    const token = ++this._loadToken;
    const aborted = () => token !== this._loadToken || this._disposed;
    const preserveCamera = Boolean(opts.preserveCamera && this.sceneData);
    this.sceneData = sceneData;

    this._clearGroup(this.setupGroup);
    this._clearGroup(this.resultGroup);
    this._clearGroup(this.replayToolGroup);
    this._clearGroup(this.replayPinGroup);
    this._pinPickables = [];
    this.replaySteps = [];
    this.replayPlaying = false;
    this.replayShowBlocked = false;
    this.replayPinIdx = -1;
    this._activeToolObj = null;
    this._disposeBodyRecords();
    this._pickables = [];
    this._annotations = [];
    this._overlayEl.innerHTML = '';
    this._annotCamKey = '';
    if (this._selectedMarker) this._selectedMarker.visible = false;
    this._userHiddenSet.clear();
    this._userHiddenStack = [];
    this._userXRaySet.clear();
    this._shiftGhostActive = false;
    this.hoveredBodyName = null;
    this._hoveredGhostName = null;
    this._hoveredRec = null;
    this._lastPickedBodyName = null;
    this.sectionFlipped = false;
    this.clearMeasurements();

    const up = String(sceneData.up_axis || 'Z').toUpperCase();
    if (up === 'Y') this.camera.up.set(0, 1, 0);
    else this.camera.up.set(0, 0, 1);

    const bounds = new Box3();
    let maxDispScale = 0;
    let hasResultField = false;
    let hasSetupItems = false;

    this.hasPrevGhost = false;
    this.replayShowPrevGhost = false;
    this.cutToScrewActive = false;
    const bodies = Array.isArray(sceneData.bodies) ? sceneData.bodies : [];
    for (let bi = 0; bi < bodies.length; bi++) {
      if (aborted()) return null;
      const b = bodies[bi];
      const posArr = await decodePositionsField(b);
      if (aborted()) return null;
      if (!posArr || !posArr.length) continue;
      const nrmArr = await decodeNormalsField(b);
      if (aborted()) return null;
      const idxArr = await decodeIndicesField(b);
      if (aborted()) return null;
      const dispArr = await decodeFloat32Field(b, 'disp_b64', 'disp_gz_b64');
      if (aborted()) return null;
      if (dispArr && dispArr.length === posArr.length) {
        maxDispScale = Math.max(maxDispScale, Number(b.default_disp_scale || 15.0));
      }

      let baseGeo = new BufferGeometry();
      baseGeo.setAttribute('position', new BufferAttribute(new Float32Array(posArr), 3));
      if (idxArr && idxArr.length) {
        baseGeo.setIndex(
          idxArr instanceof Uint16Array
            ? new BufferAttribute(idxArr, 1)
            : new Uint32BufferAttribute(idxArr, 1),
        );
      }
      const hasProvidedNormals = Boolean(nrmArr && nrmArr.length === posArr.length);
      const needsSmoothNormals = Boolean(b.result_field || (Array.isArray(b.result_fields) && b.result_fields.length));
      // One body in several colors: `tones` says which of `palette` each triangle has (needs unindexed triangles)
      const toned = Boolean(b.tones && b.palette && !hasProvidedNormals && !needsSmoothNormals && !dispArr);
      if (hasProvidedNormals) {
        baseGeo.setAttribute('normal', new BufferAttribute(new Float32Array(nrmArr), 3));
      } else if (needsSmoothNormals) {
        baseGeo.computeVertexNormals();
      } else if (!dispArr) {
        const rawGeo = baseGeo;
        baseGeo = creased(rawGeo, 32, !toned);
        rawGeo.dispose();
      }
      if (toned) {
        const col = new Float32Array(b.tones.length * 9);
        b.tones.forEach((t, i) => { const c = new Color(...b.palette[t]).toArray(); for (let k = 0; k < 9; k++) col[i * 9 + k] = c[k % 3]; });
        baseGeo.setAttribute('color', new BufferAttribute(col, 3));
      }
      baseGeo.computeBoundingBox();
      if (baseGeo.boundingBox) bounds.union(baseGeo.boundingBox);

      const rgb = toned ? [1, 1, 1] : Array.isArray(b.color_rgb) ? b.color_rgb : [0.72, 0.75, 0.80];
      const isPrevGhost = Boolean(b.is_prev_ghost);
      if (isPrevGhost) this.hasPrevGhost = true;
      const alpha = b.alpha !== undefined ? Number(b.alpha) : (isPrevGhost ? 0.22 : 1.0);

      // Setup / CAD solid mesh (neutral metallic engineering shading; translucent cyan ghost for Prev Rev diff!)
      const cadMat = new MeshPhongMaterial({
        color: isPrevGhost ? new Color(0x38bdf8) : new Color(rgb[0], rgb[1], rgb[2]),
        emissive: isPrevGhost ? new Color(0x0c4a6e) : new Color(0x000000),
        specular: new Color(0x1b1e24),
        shininess: isPrevGhost ? 20 : 26,
        flatShading: !baseGeo.getAttribute('normal'),
        vertexColors: Boolean(toned),
        transparent: isPrevGhost || alpha < 0.99,
        opacity: alpha,
        depthWrite: !isPrevGhost,
        side: DoubleSide,
        clippingPlanes: this._activeClipPlanes,
        polygonOffset: true,
        polygonOffsetFactor: 1,
        polygonOffsetUnits: 1,
      });

      const wrapper = new Group();
      if (isPrevGhost) wrapper.visible = false;
      const cadMesh = new Mesh(baseGeo, cadMat);
      cadMesh.userData = { bodyName: b.name || `Body_${bi}`, isPrevGhost };
      wrapper.add(cadMesh);

      // Feature crease edges (crisp slate on solid CAD; clean cyan lines on Prev Rev ghost!)
      let edgeLines = null;
      let edgeMat = null;
      if (b.show_edges !== false) {
        // The model's own edges when the drawing has them, otherwise wherever the surface turns sharply
        const real = await decodeEdgesField(b, 'edges', posArr);
        if (aborted()) {
          if (real) real.dispose();
          baseGeo.dispose();
          cadMat.dispose();
          return null;
        }
        const edgeGeo = real || new EdgesGeometry(baseGeo, Number(b.edge_angle_deg || 32));
        const dark = !toned && 0.3 * rgb[0] + 0.59 * rgb[1] + 0.11 * rgb[2] < 0.24; // black lines vanish on black parts
        edgeMat = new LineBasicMaterial({
          color: isPrevGhost ? 0x38bdf8 : dark ? 0x7d8794 : 0x0b0f16,
          transparent: true,
          opacity: isPrevGhost ? 0.58 : real ? (dark ? 0.5 : 0.62) : 0.36,
          clippingPlanes: this._activeClipPlanes,
        });
        edgeLines = new LineSegments(edgeGeo, edgeMat);
        wrapper.add(edgeLines);
      }

      // Paired 3-pass stencil clipping group for solid section caps on opaque non-ghost bodies
      let stencilGroup = null;
      let stencilBack = null;
      let stencilFront = null;
      if (!isPrevGhost && alpha >= 0.45 && !b.flat) { // a sheet has no inside to hatch
        stencilGroup = new Group();
        stencilGroup.visible = false;
        stencilBack = new Mesh(baseGeo, this._stencilBackMat);
        stencilBack.renderOrder = 50;
        stencilBack.frustumCulled = false;
        stencilFront = new Mesh(baseGeo, this._stencilFrontMat);
        stencilFront.renderOrder = 51;
        stencilFront.frustumCulled = false;
        stencilGroup.add(stencilBack);
        stencilGroup.add(stencilFront);
        wrapper.add(stencilGroup);
      }

      // Result scalar vertex-colored mesh (if result_field present)
      let resultMesh = null;
      let ghostMesh = null;
      let resultValues = null;
      let resultName = null;
      let resultUnit = null;
      // `result_fields` (switchable) wins over the legacy single `result_field`.
      const resultFields = [];
      const rawFields = Array.isArray(b.result_fields) && b.result_fields.length
        ? b.result_fields
        : (b.result_field ? [b.result_field] : []);
      for (const rf of rawFields) {
        const values = await decodeFloat32Field(rf, 'values_b64', 'values_gz_b64');
        if (aborted()) {
          baseGeo.dispose();
          cadMat.dispose();
          if (edgeLines && edgeLines.geometry) edgeLines.geometry.dispose();
          if (edgeMat) edgeMat.dispose();
          return null;
        }
        if (!values || !values.length) continue;
        resultFields.push({
          name: rf.name || 'Field',
          unit: rf.unit || '',
          cmap: rf.cmap || 'inferno',
          vmin: Number(rf.vmin ?? 0),
          vmax: Number(rf.vmax ?? 1),
          limit: rf.limit === undefined || rf.limit === null ? null : Number(rf.limit),
          values,
        });
      }
      if (resultFields.length) {
        hasResultField = true;
        const f0 = resultFields[0];
        resultValues = f0.values;
        resultName = f0.name;
        resultUnit = f0.unit;
        const { cmap, vmin, vmax } = f0;
        const span = Math.max(1e-9, vmax - vmin);

        const resGeo = baseGeo.clone();
        const nVerts = posArr.length / 3;
        const colArr = new Float32Array(nVerts * 3);
        for (let vi = 0; vi < nVerts; vi++) {
          const val = vi < resultValues.length ? resultValues[vi] : vmin;
          const c = sampleColormap(cmap, (val - vmin) / span);
          colArr[vi * 3] = c[0];
          colArr[vi * 3 + 1] = c[1];
          colArr[vi * 3 + 2] = c[2];
        }
        resGeo.setAttribute('color', new BufferAttribute(colArr, 3));

        const resMat = new MeshPhongMaterial({
          vertexColors: true,
          specular: new Color(0x28303c),
          shininess: 28,
          side: DoubleSide,
          clippingPlanes: this._activeClipPlanes,
          polygonOffset: true,
          polygonOffsetFactor: 1,
          polygonOffsetUnits: 1,
        });
        resultMesh = new Mesh(resGeo, resMat);
        wrapper.add(resultMesh);

        // Ghosted undeformed silhouette when displacement vectors exist
        if (dispArr && dispArr.length === posArr.length) {
          const ghostMat = new MeshBasicMaterial({
            color: 0x64748b,
            wireframe: true,
            transparent: true,
            opacity: 0.18,
            clippingPlanes: this._activeClipPlanes,
          });
          ghostMesh = new Mesh(baseGeo, ghostMat);
          ghostMesh.visible = false;
          wrapper.add(ghostMesh);
        }
      }

      // Face highlight overlays (e.g. FDM overhangs, flat ceilings, thin walls, CNC undercuts)
      const highlightMeshes = [];
      const fhs = Array.isArray(b.face_highlights) ? b.face_highlights : [];
      for (const fh of fhs) {
        const fhPos = b64ToFloat32(fh.positions_b64);
        if (!fhPos.length) continue;
        const fhGeo = new BufferGeometry();
        fhGeo.setAttribute('position', new BufferAttribute(fhPos, 3));
        if (fh.normals_b64) {
          fhGeo.setAttribute('normal', new BufferAttribute(b64ToFloat32(fh.normals_b64), 3));
        } else {
          fhGeo.computeVertexNormals();
        }
        const fcol = Array.isArray(fh.color_rgb) ? fh.color_rgb : [0.94, 0.27, 0.27];
        const fhMat = new MeshPhongMaterial({
          color: new Color(fcol[0], fcol[1], fcol[2]),
          emissive: new Color(fcol[0] * 0.28, fcol[1] * 0.28, fcol[2] * 0.28),
          shininess: 20,
          side: DoubleSide,
          clippingPlanes: this._activeClipPlanes,
          polygonOffset: true,
          polygonOffsetFactor: -1.5,
          polygonOffsetUnits: -1.5,
        });
        const fhMesh = new Mesh(fhGeo, fhMat);
        fhMesh.userData = {
          bodyName: b.name || `Body_${bi}`,
          defectLabel: fh.label || fh.id || 'Defect',
          layer: fh.layer || 'result',
        };
        wrapper.add(fhMesh);
        highlightMeshes.push(fhMesh);
        this._pickables.push(fhMesh);
        if ((fh.layer || 'result') !== 'setup') hasResultField = true;
      }

      const bodyCenter = baseGeo.boundingBox
        ? baseGeo.boundingBox.getCenter(new Vector3())
        : new Vector3();

      const rec = {
        name: b.name || `Body_${bi}`,
        isPrevGhost,
        ghostOf: b.ghost_of || null,
        baseColor: new Color(rgb[0], rgb[1], rgb[2]),
        baseAlpha: alpha,
        wrapper,
        cadMesh,
        cadMat,
        edgeLines,
        edgeMat,
        stencilGroup,
        stencilBack,
        stencilFront,
        resultMesh,
        ghostMesh,
        highlightMeshes,
        basePositions: posArr,
        dispArr,
        resultValues,
        resultName,
        resultUnit,
        resultFields,
        resultFieldIdx: 0,
        bodyCenter,
        replayVisible: !isPrevGhost,
        isActiveStep: false,
        replayBlockerState: 'normal',
        userHidden: false,
        userXRay: false,
        isHovered: false,
        explodeDir: Array.isArray(b.explode_dir)
          ? new Vector3(b.explode_dir[0], b.explode_dir[1], b.explode_dir[2])
          : null,
      };
      cadMesh.userData.record = rec;
      for (const fhMesh of highlightMeshes) fhMesh.userData.record = rec;
      if (!isPrevGhost) this._pickables.push(cadMesh);
      if (resultMesh) {
        resultMesh.userData = { bodyName: rec.name, record: rec };
        this._pickables.push(resultMesh);
      }

      this.rootGroup.add(wrapper);
      this._bodyRecords.push(rec);
    }

    // Compute bounds & fallback explode directions
    if (bounds.isEmpty()) {
      bounds.set(new Vector3(-50, -50, -50), new Vector3(50, 50, 50));
    }
    this._bounds.copy(bounds);
    this._bounds.getCenter(this._center);
    const sizeVec = new Vector3();
    this._bounds.getSize(sizeVec);
    this._radius = Math.max(5, sizeVec.length() * 0.5);
    if (this._sectionCapMesh) {
      const capSpan = Math.max(40, sizeVec.length() * 3.2);
      this._baseCapSpan = capSpan;
      this._sectionCapMesh.scale.set(capSpan, capSpan, 1);
      if (this._sectionCapTex) {
        const rep = Math.max(20, Math.min(72, Math.round(capSpan / 14)));
        this._sectionCapTex.repeat.set(rep, rep);
      }
    }

    for (const rec of this._bodyRecords) {
      if (!rec.explodeDir) {
        const d = rec.bodyCenter.clone().sub(this._center);
        if (d.lengthSq() > 1e-4) d.normalize();
        else d.set(0, 0, 1);
        rec.explodeDir = d;
      }
    }

    // Setup overlays: arrows, fixed BC markers, wireframe boxes, build plate, triad
    const setup = sceneData.setup || {};
    if (setup.bed_plate) {
      hasSetupItems = true;
      const bed = makeBedPlate(setup.bed_plate);
      this.setupGroup.add(bed);
      if (setup.bed_plate.label) {
        const sx = Number(setup.bed_plate.size_x || 256);
        const sy = Number(setup.bed_plate.size_y || 256);
        const cx = Array.isArray(setup.bed_plate.center) ? Number(setup.bed_plate.center[0] || 0) : 0;
        const cy = Array.isArray(setup.bed_plate.center) ? Number(setup.bed_plate.center[1] || 0) : 0;
        this._addAnnotation(
          new Vector3(cx, cy - sy * 0.5, Number(setup.bed_plate.z || 0)),
          setup.bed_plate.label,
          'setup',
          'bed',
        );
      }
    }

    for (const bx of setup.boxes || []) {
      hasSetupItems = true;
      const col = Array.isArray(bx.color_rgb) ? bx.color_rgb : [0.38, 0.65, 0.98];
      this.setupGroup.add(makeWireBox(bx.min, bx.max, col));
      if (bx.label) {
        this._addAnnotation(
          new Vector3(bx.max[0], bx.max[1], bx.max[2]),
          bx.label,
          'setup',
          'box',
        );
      }
    }

    for (const mk of setup.markers || []) {
      const pts = b64ToFloat32(mk.points_b64);
      if (!pts.length) continue;
      hasSetupItems = true;
      const pGeo = new BufferGeometry();
      pGeo.setAttribute('position', new BufferAttribute(pts, 3));
      const c = Array.isArray(mk.color_rgb) ? mk.color_rgb : [0.13, 0.77, 0.37];
      const pMat = new PointsMaterial({
        color: new Color(c[0], c[1], c[2]),
        size: Math.max(3.5, Number(mk.size || 5.0)),
        sizeAttenuation: false,
      });
      this.setupGroup.add(new Points(pGeo, pMat));
      if (mk.label && pts.length >= 3) {
        // Put label at centroid of marker cluster
        let sx = 0, sy = 0, sz = 0;
        const n = pts.length / 3;
        for (let i = 0; i < n; i++) {
          sx += pts[i * 3]; sy += pts[i * 3 + 1]; sz += pts[i * 3 + 2];
        }
        this._addAnnotation(new Vector3(sx / n, sy / n, sz / n), mk.label, 'setup', 'bc');
      }
    }

    for (const arr of setup.arrows || []) {
      hasSetupItems = true;
      const col = Array.isArray(arr.color_rgb) ? arr.color_rgb : [0.94, 0.27, 0.27];
      const len = Number(arr.length || this._radius * 0.38);
      this.setupGroup.add(makeArrow3D(arr.origin, arr.dir, len, col, this._activeClipPlanes));
      if (arr.label) {
        const d = new Vector3(arr.dir[0], arr.dir[1], arr.dir[2]).normalize();
        const tip = new Vector3(arr.origin[0], arr.origin[1], arr.origin[2]).addScaledVector(d, len * 1.08);
        this._addAnnotation(tip, arr.label, 'setup', arr.kind || 'force');
      }
    }

    if (setup.triad && setup.triad.origin) {
      hasSetupItems = true;
      const len = this._radius * 0.28;
      const ax = setup.triad.axis || [0, 0, 1];
      this.setupGroup.add(makeArrow3D(setup.triad.origin, ax, len, [0.98, 0.75, 0.14], []));
      if (setup.triad.label) {
        const d = new Vector3(ax[0], ax[1], ax[2]).normalize();
        const tip = new Vector3(...setup.triad.origin).addScaledVector(d, len * 1.15);
        this._addAnnotation(tip, setup.triad.label, 'setup', 'triad');
      }
    }

    // Result overlays: streamlines + clickable hotspot pins
    const resOv = sceneData.result_overlays || {};
    for (const sl of resOv.streamlines || []) {
      const pts = b64ToFloat32(sl.points_b64);
      if (pts.length < 6) continue;
      hasResultField = true;
      const geo = new BufferGeometry();
      geo.setAttribute('position', new BufferAttribute(pts, 3));
      const scalars = sl.scalars_b64 ? b64ToFloat32(sl.scalars_b64) : null;
      if (scalars && scalars.length === pts.length / 3) {
        const colArr = new Float32Array(pts.length);
        const vmin = Number(sl.vmin ?? 0);
        const vmax = Number(sl.vmax ?? 1.4);
        const span = Math.max(1e-9, vmax - vmin);
        for (let i = 0; i < scalars.length; i++) {
          const c = sampleColormap(sl.cmap || 'turbo', (scalars[i] - vmin) / span);
          colArr[i * 3] = c[0]; colArr[i * 3 + 1] = c[1]; colArr[i * 3 + 2] = c[2];
        }
        geo.setAttribute('color', new BufferAttribute(colArr, 3));
        const mat = new LineBasicMaterial({ vertexColors: true, clippingPlanes: this._activeClipPlanes });
        this.resultGroup.add(new Line(geo, mat));
      } else {
        const mat = new LineBasicMaterial({ color: 0x38bdf8, clippingPlanes: this._activeClipPlanes });
        this.resultGroup.add(new Line(geo, mat));
      }
    }

    for (const hs of resOv.hotspots || []) {
      if (!Array.isArray(hs.xyz) || hs.xyz.length < 3) continue;
      hasResultField = true;
      const pos = new Vector3(hs.xyz[0], hs.xyz[1], hs.xyz[2]);
      const sevCol = hs.severity === 'critical' ? 0xef4444 : (hs.severity === 'warn' ? 0xf59e0b : 0x38bdf8);
      const pinGeo = new SphereGeometry(Math.max(0.8, this._radius * 0.018), 14, 10);
      const pinMat = new MeshBasicMaterial({ color: sevCol, clippingPlanes: this._activeClipPlanes });
      const pin = new Mesh(pinGeo, pinMat);
      pin.position.copy(pos);
      this.resultGroup.add(pin);
      this._addAnnotation(pos, hs.label || 'Hotspot', 'result', hs.severity || 'info', hs);
    }

    // Default layer + displacement scale
    this.dispScale = maxDispScale;
    const requestedDefault = sceneData.default_layer || (hasResultField ? 'result' : 'setup');
    this.setLayerMode(requestedDefault);
    this.setDispScale(this.dispScale);
    this.setSection('off', 0.5);
    this.setExplode(0);

    // Assembly Replay timeline (when kind === 'assembly_replay')
    const tl = sceneData.assembly_timeline;
    if (tl && Array.isArray(tl.steps) && tl.steps.length > 0) {
      this.replaySteps = tl.steps;
      const initStep = Math.max(0, Math.min(tl.steps.length - 1, Number(tl.initial_step || 0)));
      this.replayStepIdx = initStep;
      this.replayProgress = 0.86;
      this.replayPlaying = false;
      this.replayShowBlocked = Boolean(tl.initial_show_blocked);
      this.setReplayStep(initStep, 0.86, { autoFocus: false });
    }

    if (!preserveCamera) {
      if (this.replaySteps.length > 0) {
        this.focusReplayStep(this.replayStepIdx, false);
      } else {
        this.setViewPreset('iso');
      }
    }
    this._syncSectionCapAndStencils();
    this._notifyVisibilityChange();

    return {
      hasResult: hasResultField,
      hasSetup: hasSetupItems,
      hasDisp: maxDispScale > 0,
      hasPrevGhost: this.hasPrevGhost,
      defaultDispScale: maxDispScale,
      bodyCount: this._bodyRecords.length,
      layerMode: this.layerMode,
      replayStepCount: this.replaySteps.length,
    };
  }

  _evalPolylineOffset(offsets, t01) {
    if (!Array.isArray(offsets) || offsets.length === 0) return new Vector3(0, 0, 0);
    if (offsets.length === 1) return new Vector3(offsets[0][0], offsets[0][1], offsets[0][2]);
    const t = Math.max(0, Math.min(1, t01));
    const segs = offsets.length - 1;
    const scaled = t * segs;
    const i0 = Math.min(segs - 1, Math.floor(scaled));
    const f = scaled - i0;
    const a = offsets[i0];
    const b = offsets[i0 + 1];
    return new Vector3(
      a[0] + (b[0] - a[0]) * f,
      a[1] + (b[1] - a[1]) * f,
      a[2] + (b[2] - a[2]) * f,
    );
  }

  setReplayShowBlocked(flag) {
    this.replayShowBlocked = Boolean(flag);
    if (this.replaySteps.length) {
      this.setReplayStep(this.replayStepIdx, this.replayProgress, { autoFocus: false });
      this.focusReplayStep(this.replayStepIdx, true);
    }
  }

  setReplayShowPrevGhost(flag) {
    this.replayShowPrevGhost = Boolean(flag);
    if (this.replaySteps.length) {
      this.setReplayStep(this.replayStepIdx, this.replayProgress, { autoFocus: false });
    }
  }

  setCutToScrew(flag) {
    this.cutToScrewActive = Boolean(flag);
    if (!this.cutToScrewActive) {
      this.setSection('off', 0.5);
      return false;
    }
    const ent = this.getActiveStepEntity();
    if (!ent) {
      this.cutToScrewActive = false;
      this.setSection('off', 0.5);
      return false;
    }
    const alts = Array.isArray(ent.alt_tools) && ent.alt_tools.length ? ent.alt_tools : null;
    const activePass = alts ? alts[Math.min(this.replayToolIdx || 0, alts.length - 1)] : ent.tool;
    const activeTool = this.isShowingBlocked() ? ent.blocked_tool : (activePass || ent.blocked_tool);
    const orgArr = (activeTool && activeTool.origin) || ent.origin;
    const axArr = (activeTool && activeTool.axis) || ent.axis;
    if (!Array.isArray(orgArr) || orgArr.length !== 3) {
      this.cutToScrewActive = false;
      return false;
    }
    const org = new Vector3(Number(orgArr[0]), Number(orgArr[1]), Number(orgArr[2]));
    const ax = Array.isArray(axArr) && axArr.length === 3
      ? new Vector3(Number(axArr[0]), Number(axArr[1]), Number(axArr[2])).normalize()
      : new Vector3(0, 0, 1);

    // Slice away foreground geometry on the camera side right through the screw plane (lengthwise along bolt axis!)
    const camPosNow = (this._camAnim && this._camAnim.toPos) ? this._camAnim.toPos : this.camera.position;
    const camTgtNow = (this._camAnim && this._camAnim.toTgt) ? this._camAnim.toTgt : this.controls.target;
    const camDir = camPosNow.clone().sub(camTgtNow).normalize();
    const cardinals = [
      new Vector3(1, 0, 0), new Vector3(-1, 0, 0),
      new Vector3(0, 1, 0), new Vector3(0, -1, 0),
      new Vector3(0, 0, 1), new Vector3(0, 0, -1),
    ];
    let bestCard = cardinals[0];
    let bestScore = -1e9;
    for (const cd of cardinals) {
      // Align with camera side while preferring a plane that slices LENGTHWISE along the bolt bore (|cd · ax| < 0.7)
      const camAlign = cd.dot(camDir);
      const perpBonus = (1.0 - Math.abs(cd.dot(ax))) * 0.55;
      const sc = camAlign + perpBonus;
      if (sc > bestScore) {
        bestScore = sc;
        bestCard = cd;
      }
    }
    // Keep points behind the screw plane (or flipped opposite side when sectionFlipped is true)
    const keepNormal = this.sectionFlipped ? bestCard.clone() : bestCard.clone().negate();
    this._clipPlane.set(keepNormal, -keepNormal.dot(org) + 0.8);
    if (this._activeClipPlanes.length === 0) {
      this._activeClipPlanes.push(this._clipPlane);
    }
    this.sectionAxis = 'screw';
    this._syncSectionCapAndStencils();
    return true;
  }

  flipSection() {
    this.sectionFlipped = !this.sectionFlipped;
    if (this.sectionAxis === 'off' || this._activeClipPlanes.length === 0) {
      return this.sectionFlipped;
    }
    if (this.sectionAxis === 'screw' && this.cutToScrewActive) {
      this.setCutToScrew(true);
      return this.sectionFlipped;
    }
    this.setSection(this.sectionAxis, this.sectionFrac);
    return this.sectionFlipped;
  }

  _findBodyRecord(name) {
    if (!name) return null;
    for (const rec of this._bodyRecords) {
      if (!rec.isPrevGhost && rec.name === name) return rec;
    }
    return null;
  }

  _applyBodyVisualState(rec) {
    if (!rec || rec.isPrevGhost) return;
    const showSetup = this.layerMode === 'setup' || this.layerMode === 'both';
    const showResult = this.layerMode === 'result' || this.layerMode === 'both';

    rec.wrapper.visible = Boolean(rec.replayVisible);

    if (rec.userHidden) {
      if (rec.resultMesh) rec.resultMesh.visible = false;
      if (rec.ghostMesh) rec.ghostMesh.visible = false;
      for (const fh of rec.highlightMeshes) fh.visible = false;
      if (this._shiftGhostActive && rec.replayVisible) {
        rec.cadMesh.visible = true;
        rec.cadMesh.material = rec.isHovered ? this._shiftGhostHoverMat : this._shiftGhostMat;
        if (rec.edgeLines) {
          rec.edgeLines.visible = true;
          rec.edgeLines.material = this._shiftGhostEdgeMat;
        }
      } else {
        rec.cadMesh.visible = false;
        rec.cadMesh.material = rec.cadMat;
        if (rec.edgeLines) {
          rec.edgeLines.visible = false;
          rec.edgeLines.material = rec.edgeMat;
        }
      }
      return;
    }

    rec.cadMesh.material = rec.cadMat;
    if (rec.edgeLines) rec.edgeLines.material = rec.edgeMat;

    const mat = rec.cadMat;
    let baseOpacity = rec.customAlpha != null ? rec.customAlpha : (rec.baseAlpha !== undefined ? rec.baseAlpha : 1.0);
    let baseEmissive = rec.customEmissiveHex != null ? rec.customEmissiveHex : 0x000000;
    if (rec.replayBlockerState === 'blocker') {
      mat.color.setHex(0xf59e0b);
      baseEmissive = 0x3a1800;
      baseOpacity = 1.0;
    } else if (rec.replayBlockerState === 'muted') {
      const lum = 0.299 * rec.baseColor.r + 0.587 * rec.baseColor.g + 0.114 * rec.baseColor.b;
      mat.color.setRGB(lum, lum, lum).lerp(new Color(0x475569), 0.55);
      baseEmissive = rec.customEmissiveHex != null ? rec.customEmissiveHex : 0x000000;
    } else if (rec.replayBlockerState === 'active') {
      mat.color.copy(rec.baseColor).lerp(new Color(0x60a5fa), 0.16);
      baseEmissive = rec.customEmissiveHex != null ? rec.customEmissiveHex : 0x000000;
    } else {
      mat.color.copy(rec.baseColor);
    }

    if (mat.emissive) {
      if (rec.isHovered) {
        mat.emissive.setHex(
          rec.replayBlockerState === 'blocker'
            ? 0x542c08
            : (rec.customEmissiveHex != null ? rec.customEmissiveHex : 0x1b2d42),
        );
      } else {
        mat.emissive.setHex(baseEmissive);
      }
    }

    if (rec.userXRay) {
      rec.cadMesh.visible = true;
      mat.opacity = 0.16;
      mat.transparent = true;
      mat.depthWrite = false;
      if (rec.resultMesh) rec.resultMesh.visible = false;
      if (rec.ghostMesh) rec.ghostMesh.visible = false;
      if (rec.edgeLines) rec.edgeLines.visible = this.showEdges;
      for (const fh of rec.highlightMeshes) fh.visible = false;
      this.requestRender();
      return;
    }

    mat.opacity = baseOpacity;
    mat.transparent = baseOpacity < 0.99;
    mat.depthWrite = baseOpacity >= 0.99;

    const useResultMesh = Boolean(rec.resultMesh && showResult);
    rec.cadMesh.visible = !useResultMesh;
    if (rec.resultMesh) {
      rec.resultMesh.visible = useResultMesh;
      if (rec.resultMesh.material && rec.resultMesh.material.emissive) {
        rec.resultMesh.material.emissive.setHex(rec.isHovered ? 0x1b2d42 : 0x000000);
      }
    }
    if (rec.ghostMesh) rec.ghostMesh.visible = Boolean(useResultMesh && this.dispScale > 0.01);
    if (rec.edgeLines) rec.edgeLines.visible = this.showEdges && !useResultMesh;
    for (const fh of rec.highlightMeshes) {
      const fl = fh.userData.layer || 'result';
      fh.visible =
        fl === 'both' ||
        (fl === 'setup' && showSetup) ||
        (fl === 'result' && showResult);
    }
    this.requestRender();
  }

  _syncSectionCapAndStencils() {
    const active = this._activeClipPlanes.length > 0;
    this._activeClipPlaneActive = active;
    if (this._sectionCapMesh) {
      this._sectionCapMesh.visible = active;
      if (active) {
        const capSpan = (this._baseCapSpan || 100) * (1 + (this.explodeFrac || 0) * 1.8);
        this._sectionCapMesh.scale.set(capSpan, capSpan, 1);
        const n = this._clipPlane.normal;
        const pt = new Vector3();
        this._clipPlane.projectPoint(this._center, pt);
        this._sectionCapMesh.position.copy(pt);
        if (Math.abs(n.y) > 0.95) this._sectionCapMesh.up.set(0, 0, 1);
        else this._sectionCapMesh.up.set(0, 1, 0);
        this._sectionCapMesh.lookAt(pt.x + n.x, pt.y + n.y, pt.z + n.z);
      }
    }
    for (const rec of this._bodyRecords) {
      if (rec.isPrevGhost) {
        // High-contrast warm amber Prev Rev ghost during section cuts so bore-widening diffs pop vs #60748e cap
        if (rec.cadMat) {
          rec.cadMat.color.setHex(active ? 0xf59e0b : 0x38bdf8);
          if (rec.cadMat.emissive) rec.cadMat.emissive.setHex(active ? 0x78350f : 0x0c4a6e);
          rec.cadMat.opacity = active ? 0.22 : (rec.baseAlpha !== undefined ? rec.baseAlpha : 0.22);
          rec.cadMat.transparent = true;
          rec.cadMat.depthWrite = false;
        }
        if (rec.edgeMat) {
          rec.edgeMat.color.setHex(active ? 0xf59e0b : 0x38bdf8);
          rec.edgeMat.opacity = active ? 0.90 : 0.58;
        }
        if (rec.cadMesh) rec.cadMesh.renderOrder = active ? 65 : 0;
        if (rec.edgeLines) rec.edgeLines.renderOrder = active ? 66 : 0;
        continue;
      }
      if (!rec.stencilGroup) continue;
      const bodySolidVisible =
        active &&
        rec.wrapper.visible &&
        !rec.userHidden &&
        !rec.userXRay &&
        !rec.isPrevGhost &&
        rec.baseAlpha >= 0.45 &&
        (rec.cadMesh.visible || Boolean(rec.resultMesh && rec.resultMesh.visible));
      rec.stencilGroup.visible = bodySolidVisible;
      if (bodySolidVisible && rec.stencilBack && rec.stencilFront) {
        const activeGeo = (rec.resultMesh && rec.resultMesh.visible)
          ? rec.resultMesh.geometry
          : rec.cadMesh.geometry;
        if (rec.stencilBack.geometry !== activeGeo) rec.stencilBack.geometry = activeGeo;
        if (rec.stencilFront.geometry !== activeGeo) rec.stencilFront.geometry = activeGeo;
      }
    }
    this._annotCamKey = '';
    this.requestRender();
  }

  _notifyVisibilityChange() {
    if (this.onVisibilityChange) {
      this.onVisibilityChange(this.getBodyTree());
    }
  }

  getBodyTree() {
    const tree = [];
    for (const rec of this._bodyRecords) {
      if (rec.isPrevGhost) continue;
      tree.push({
        name: rec.name,
        visible: Boolean(rec.replayVisible && !rec.userHidden),
        xray: Boolean(rec.userXRay),
        colorHex: '#' + rec.baseColor.getHexString(),
        isActiveStep: Boolean(rec.isActiveStep),
      });
    }
    return tree;
  }

  hideHoveredBody() {
    const targetName = this.hoveredBodyName || this._lastPickedBodyName;
    if (!targetName) return null;
    const rec = this._findBodyRecord(targetName);
    if (!rec || rec.userHidden || !rec.replayVisible) return null;
    this._userHiddenSet.add(rec.name);
    this._userHiddenStack = this._userHiddenStack.filter((n) => n !== rec.name);
    this._userHiddenStack.push(rec.name);
    rec.userHidden = true;
    if (this._hoveredRec === rec) {
      this._setHoveredTarget(null, false);
    }
    this._applyBodyVisualState(rec);
    this._syncSectionCapAndStencils();
    this._notifyVisibilityChange();
    if (this._lastPtrClient) {
      this._performHoverRaycast(this._lastPtrClient.x, this._lastPtrClient.y);
    }
    return rec.name;
  }

  restoreLastHiddenBody() {
    let targetName = null;
    if (this._hoveredGhostName && this._userHiddenSet.has(this._hoveredGhostName)) {
      targetName = this._hoveredGhostName;
      this._userHiddenStack = this._userHiddenStack.filter((n) => n !== targetName);
    } else {
      while (this._userHiddenStack.length > 0) {
        const cand = this._userHiddenStack.pop();
        if (this._userHiddenSet.has(cand)) {
          targetName = cand;
          break;
        }
      }
      if (!targetName && this._userHiddenSet.size > 0) {
        const vals = Array.from(this._userHiddenSet);
        targetName = vals[vals.length - 1];
      }
    }
    if (!targetName) return null;
    this._userHiddenSet.delete(targetName);
    const rec = this._findBodyRecord(targetName);
    if (rec) {
      rec.userHidden = false;
      if (this._hoveredRec === rec) {
        this._hoveredGhostName = null;
        this.hoveredBodyName = rec.name;
      }
      this._applyBodyVisualState(rec);
    }
    this._syncSectionCapAndStencils();
    this._notifyVisibilityChange();
    if (this._lastPtrClient) {
      this._performHoverRaycast(this._lastPtrClient.x, this._lastPtrClient.y);
    }
    return targetName;
  }

  setShiftGhostPreview(flag) {
    const next = Boolean(flag);
    if (this._shiftGhostActive === next) return;
    this._shiftGhostActive = next;
    for (const rec of this._bodyRecords) {
      if (rec.isPrevGhost || !rec.userHidden) continue;
      if (!next && this._hoveredRec === rec) {
        this._setHoveredTarget(null, false);
      }
      this._applyBodyVisualState(rec);
    }
    this._syncSectionCapAndStencils();
    if (this._lastPtrClient) {
      this._performHoverRaycast(this._lastPtrClient.x, this._lastPtrClient.y);
    }
  }

  setBodyVisible(name, vis) {
    const rec = this._findBodyRecord(name);
    if (!rec) return false;
    const wantVis = Boolean(vis);
    if (wantVis) {
      this._userHiddenSet.delete(rec.name);
      this._userHiddenStack = this._userHiddenStack.filter((n) => n !== rec.name);
      rec.userHidden = false;
      rec.replayVisible = true;
    } else {
      this._userHiddenSet.add(rec.name);
      this._userHiddenStack = this._userHiddenStack.filter((n) => n !== rec.name);
      this._userHiddenStack.push(rec.name);
      rec.userHidden = true;
      if (this._hoveredRec === rec && !this._shiftGhostActive) {
        this._setHoveredTarget(null, false);
      }
    }
    this._applyBodyVisualState(rec);
    this._syncSectionCapAndStencils();
    this._notifyVisibilityChange();
    return true;
  }

  setBodyXRay(name, xray) {
    const rec = this._findBodyRecord(name);
    if (!rec) return false;
    const wantXRay = Boolean(xray);
    if (wantXRay) this._userXRaySet.add(rec.name);
    else this._userXRaySet.delete(rec.name);
    rec.userXRay = wantXRay;
    this._applyBodyVisualState(rec);
    this._syncSectionCapAndStencils();
    this._notifyVisibilityChange();
    return true;
  }

  isolateBody(name) {
    const targetName = name || this.hoveredBodyName || this._lastPickedBodyName;
    if (!targetName) return false;
    const targetRec = this._findBodyRecord(targetName);
    if (!targetRec) return false;
    for (const rec of this._bodyRecords) {
      if (rec.isPrevGhost) continue;
      if (rec.name === targetRec.name) {
        this._userHiddenSet.delete(rec.name);
        this._userHiddenStack = this._userHiddenStack.filter((n) => n !== rec.name);
        rec.userHidden = false;
        rec.replayVisible = true;
      } else if (rec.replayVisible) {
        this._userHiddenSet.add(rec.name);
        this._userHiddenStack = this._userHiddenStack.filter((n) => n !== rec.name);
        this._userHiddenStack.push(rec.name);
        rec.userHidden = true;
        if (this._hoveredRec === rec && !this._shiftGhostActive) {
          this._setHoveredTarget(null, false);
        }
      }
      this._applyBodyVisualState(rec);
    }
    this._syncSectionCapAndStencils();
    this._notifyVisibilityChange();
    return true;
  }

  showAllBodies() {
    this._userHiddenSet.clear();
    this._userHiddenStack = [];
    this._userXRaySet.clear();
    if (this._hoveredGhostName) {
      this._setHoveredTarget(null, false);
    }
    for (const rec of this._bodyRecords) {
      if (rec.isPrevGhost) continue;
      rec.userHidden = false;
      rec.userXRay = false;
      this._applyBodyVisualState(rec);
    }
    this._syncSectionCapAndStencils();
    this._notifyVisibilityChange();
    return true;
  }

  setReplayToolVariant(toolIdx) {
    this.replayShowBlocked = false;
    const st = this.replaySteps[this.replayStepIdx];
    const pin = (st && Array.isArray(st.fastener_pins) && this.replayPinIdx >= 0) ? st.fastener_pins[this.replayPinIdx] : null;
    const src = pin || st;
    const alts = (src && Array.isArray(src.alt_tools) && src.alt_tools.length) ? src.alt_tools : [];
    this.replayToolIdx = alts.length ? ((Math.floor(toolIdx) % alts.length) + alts.length) % alts.length : 0;
    if (this.replaySteps.length) {
      this.setReplayStep(this.replayStepIdx, this.replayProgress, { autoFocus: false });
      this.focusReplayStep(this.replayStepIdx, true);
    }
  }

  setReplayPin(pinIdx) {
    const st = this.replaySteps[this.replayStepIdx];
    if (!st || !Array.isArray(st.fastener_pins) || !st.fastener_pins.length) return;
    this.replayPinIdx = Math.max(0, Math.min(st.fastener_pins.length - 1, Math.floor(pinIdx)));
    this.replayToolIdx = 0;
    this.replayShowBlocked = false;
    this.setReplayStep(this.replayStepIdx, 0.86, { autoFocus: false });
    this.focusReplayStep(this.replayStepIdx, true);
    if (this.cutToScrewActive) this.setCutToScrew(true);
  }

  getActiveStepEntity() {
    const st = this.replaySteps[this.replayStepIdx];
    if (!st) return null;
    if (Array.isArray(st.fastener_pins) && this.replayPinIdx >= 0 && this.replayPinIdx < st.fastener_pins.length) {
      return st.fastener_pins[this.replayPinIdx];
    }
    return st;
  }

  isShowingBlocked() {
    const ent = this.getActiveStepEntity();
    if (!ent) return false;
    const alts = Array.isArray(ent.alt_tools) && ent.alt_tools.length ? ent.alt_tools : null;
    const activePassTool = alts ? alts[Math.min(this.replayToolIdx || 0, alts.length - 1)] : ent.tool;
    const forceBlocked = !activePassTool && Boolean(ent.blocked_tool);
    return Boolean((this.replayShowBlocked || forceBlocked) && ent.blocked_tool);
  }

  _getVisibleBodiesBox() {
    const box = new Box3();
    this.rootGroup.updateMatrixWorld(true);
    for (const rec of this._bodyRecords) {
      if (!rec.wrapper.visible || rec.isPrevGhost || rec.userHidden) continue;
      const b = new Box3().setFromObject(rec.wrapper);
      if (!b.isEmpty()) box.union(b);
    }
    if (box.isEmpty()) box.copy(this._bounds);
    return box;
  }

  _computeFitDistanceForBox(box, target, viewDir, aspect) {
    if (!box || box.isEmpty()) return 260;
    const upRef = Math.abs(viewDir.z) < 0.92 ? new Vector3(0, 0, 1) : new Vector3(0, 1, 0);
    const camRight = new Vector3().crossVectors(upRef, viewDir).normalize();
    const camUp = new Vector3().crossVectors(viewDir, camRight).normalize();

    const mn = box.min;
    const mx = box.max;
    let maxAbsX = 24;
    let maxAbsY = 24;
    let maxNearZ = 0;
    for (let ix = 0; ix < 2; ix++) {
      for (let iy = 0; iy < 2; iy++) {
        for (let iz = 0; iz < 2; iz++) {
          const corner = new Vector3(ix ? mx.x : mn.x, iy ? mx.y : mn.y, iz ? mx.z : mn.z).sub(target);
          maxAbsX = Math.max(maxAbsX, Math.abs(corner.dot(camRight)));
          maxAbsY = Math.max(maxAbsY, Math.abs(corner.dot(camUp)));
          maxNearZ = Math.max(maxNearZ, corner.dot(viewDir));
        }
      }
    }
    const vFov = (this.camera.fov || 36) * Math.PI / 180.0;
    const tanHalfV = Math.tan(vFov * 0.5);
    const tanHalfH = tanHalfV * Math.max(0.75, aspect || 1.45);
    // 1.32x generous framing margin guarantees 100% of tool handles + battery packs stay cleanly inside frame!
    const needV = (maxAbsY / tanHalfV) * 1.32 + maxNearZ;
    const needH = (maxAbsX / tanHalfH) * 1.32 + maxNearZ;
    const minDist = Math.max(15, this._radius * 0.6);
    return Math.max(minDist, needV, needH);
  }

  setReplayPlaying(flag, speed = null) {
    this.replayPlaying = Boolean(flag);
    if (speed !== null && Number.isFinite(Number(speed))) this.replaySpeed = Number(speed);
    this._lastFrameMs = performance.now();
    // Single-step replay: animate ONLY the current step from 0 -> 1 so camera never runs away!
    if (this.replayPlaying && this.replaySteps.length) {
      if (this.replayProgress >= 0.96) {
        this.replayProgress = 0.0;
        this.setReplayStep(this.replayStepIdx, 0.0, { autoFocus: false });
      }
    }
    this.requestRender();
  }

  focusReplayStep(stepIdx = null, animate = true) {
    if (!this.camera || !this.controls || !this.replaySteps.length) return;
    const sIdx = stepIdx === null ? this.replayStepIdx : Math.max(0, Math.min(this.replaySteps.length - 1, Math.floor(stepIdx)));
    const st = this.replaySteps[sIdx];
    if (!st) return;

    this.rootGroup.updateMatrixWorld(true);
    const ent = (sIdx === this.replayStepIdx ? this.getActiveStepEntity() : null) || st;
    const alts = Array.isArray(ent.alt_tools) && ent.alt_tools.length ? ent.alt_tools : null;
    const activePassTool = alts ? alts[Math.min(this.replayToolIdx || 0, alts.length - 1)] : ent.tool;
    const showBlk = Boolean((this.replayShowBlocked || !activePassTool) && ent.blocked_tool);
    const activeTool = showBlk ? ent.blocked_tool : activePassTool;

    const visBox = this._getVisibleBodiesBox();
    const visCtr = visBox.getCenter(new Vector3());
    const visSize = visBox.getSize(new Vector3());
    const visRad = Math.max(5, visSize.length() * 0.5);
    const aspect = Math.max(0.75, (this._lastW || this.container.clientWidth || 1000) / Math.max(1, this._lastH || this.container.clientHeight || 560));

    let target = visCtr.clone();
    let bestDir = new Vector3(-0.88, -0.82, 0.48).normalize();
    const minFrameDist = Math.max(20, this._radius * 0.65);
    let bestDist = Math.max(minFrameDist, Math.min(visRad * 2.25, Math.max(620, visRad * 3.0)));

    if (activeTool && Array.isArray(activeTool.origin) && activeTool.origin.length === 3) {
      const org = new Vector3(Number(activeTool.origin[0]), Number(activeTool.origin[1]), Number(activeTool.origin[2]));
      const ax = (Array.isArray(activeTool.axis) && activeTool.axis.length === 3)
        ? new Vector3(Number(activeTool.axis[0]), Number(activeTool.axis[1]), Number(activeTool.axis[2])).normalize()
        : new Vector3(0, 0, 1);
      const hd = (Array.isArray(activeTool.handle_dir) && activeTool.handle_dir.length === 3)
        ? new Vector3(Number(activeTool.handle_dir[0]), Number(activeTool.handle_dir[1]), Number(activeTool.handle_dir[2])).normalize()
        : new Vector3(-0.707, -0.707, 0.0);

      // Exact world bounding box of currently mounted 3D tool mesh (including handles, battery pack, T-bar, impact ring)
      const toolBox = new Box3();
      if (this._activeToolObj) {
        const prevVis = this._activeToolObj.visible;
        this._activeToolObj.visible = true;
        this._activeToolObj.updateMatrixWorld(true);
        toolBox.setFromObject(this._activeToolObj);
        this._activeToolObj.visible = prevVis;
      }
      if (toolBox.isEmpty()) {
        toolBox.expandByPoint(org);
        toolBox.expandByPoint(org.clone().addScaledVector(ax, 180));
      } else {
        toolBox.expandByPoint(org);
        toolBox.expandByPoint(org.clone().addScaledVector(ax, -18)); // include immediate surrounding part context
      }
      const hitPt = (showBlk && Array.isArray(activeTool.hit_xyz) && activeTool.hit_xyz.length === 3)
        ? new Vector3(Number(activeTool.hit_xyz[0]), Number(activeTool.hit_xyz[1]), Number(activeTool.hit_xyz[2]))
        : null;
      if (hitPt) toolBox.expandByPoint(hitPt);

      const toolCtr = toolBox.getCenter(new Vector3());
      // Center vertically on the tool+screw assembly so long axial drivers zoom ~30% closer without wasted bottom space
      target = org.clone().lerp(toolCtr, 0.78);

      // Collect currently visible OPAQUE CAD meshes + world bounding boxes for fast ray-box coarse pruning
      const hiddenSetF = new Set(Array.isArray(ent.hidden_bodies) ? ent.hidden_bodies : []);
      const occluders = [];
      const occBoxes = [];
      for (const rec of this._bodyRecords) {
        if (rec.isPrevGhost || hiddenSetF.has(rec.name) || rec.userHidden || rec.userXRay) continue;
        if (!rec.wrapper.visible || !rec.cadMesh.visible) continue;
        if (rec.baseAlpha !== undefined && rec.baseAlpha < 0.45) continue;
        occluders.push(rec.cadMesh);
        occBoxes.push(new Box3().setFromObject(rec.cadMesh));
      }

      const screwPt = org.clone().addScaledVector(ax, 6.0);
      const midPt = org.clone().lerp(toolCtr, 0.58);
      const openHint = new Vector3(-0.82, -0.82, 0.45).normalize();

      const isRightAngle = Boolean(activeTool.fixed_radial_body || activeTool.radial_handle);
      const tiltDeg = Number(activeTool.tilt_deg || 0);
      const tiltRad = tiltDeg * Math.PI / 180.0;
      const longVec = isRightAngle
        ? hd.clone().normalize()
        : (tiltDeg > 1.0
          ? ax.clone().multiplyScalar(Math.cos(tiltRad)).addScaledVector(hd, Math.sin(tiltRad)).normalize()
          : ax.clone().normalize());
      const planeN = new Vector3().crossVectors(ax, hd);
      const hasPlaneN = (isRightAngle || tiltDeg > 1.0) && planeN.lengthSq() > 1e-4;
      if (hasPlaneN) planeN.normalize();

      // Unified dense tool-spine visibility probes (independent of pistol-grip centroid offset!)
      // Guarantees NO post or truss beam can hide ANY part of a drill barrel, adapter, chuck, or handle!
      const spinePts = [];
      if (activeTool.fixed_radial_body) {
        const bz = Number(activeTool.fixed_radial_body.z || 26);
        const blen = Math.min(275.0, Number(activeTool.fixed_radial_body.length || 260));
        const bOrg = org.clone().addScaledVector(ax, bz);
        for (let d = 20.0; d <= blen; d += 25.0) {
          spinePts.push(bOrg.clone().addScaledVector(hd, d));
        }
      } else {
        const segs = Array.isArray(activeTool.segments) ? activeTool.segments : [];
        let maxZ = 150.0;
        for (const sg of segs) maxZ = Math.max(maxZ, Number(sg.z1 || 0));
        const useAx = tiltDeg > 1.0 ? longVec : ax;
        for (const frac of [0.35, 0.65, 0.90]) {
          spinePts.push(org.clone().addScaledVector(useAx, maxZ * frac));
        }
      }

      // Generate 18 well-stratified candidate viewing angles (6x 24°, 4x 44°, 4x low, 4x 62°)
      const cands = [];
      for (let i = 0; i < 6; i++) {
        const az = (i / 6) * Math.PI * 2.0;
        const el = 24 * Math.PI / 180;
        cands.push(new Vector3(Math.cos(el) * Math.cos(az), Math.cos(el) * Math.sin(az), Math.sin(el)).normalize());
      }
      for (let i = 0; i < 4; i++) {
        const az = ((i + 0.5) / 4) * Math.PI * 2.0;
        const el = 44 * Math.PI / 180;
        cands.push(new Vector3(Math.cos(el) * Math.cos(az), Math.cos(el) * Math.sin(az), Math.sin(el)).normalize());
      }
      for (let i = 0; i < 4; i++) {
        const az = ((i + 0.25) / 4) * Math.PI * 2.0;
        const el = (ax.z < -0.45 ? -16 : 8) * Math.PI / 180;
        cands.push(new Vector3(Math.cos(el) * Math.cos(az), Math.cos(el) * Math.sin(az), Math.sin(el)).normalize());
      }
      for (let i = 0; i < 4; i++) {
        const az = ((i + 0.5) / 4) * Math.PI * 2.0;
        const el = 62 * Math.PI / 180;
        cands.push(new Vector3(Math.cos(el) * Math.cos(az), Math.cos(el) * Math.sin(az), Math.sin(el)).normalize());
      }

      const ray = new Raycaster();
      const coarseTargets = [];
      const isClear = (fromPos, toPos, tolMm) => {
        const seg = toPos.clone().sub(fromPos);
        const segLen = seg.length();
        if (segLen < 1e-3) return true;
        ray.set(fromPos, seg.divideScalar(segLen));
        ray.near = 1.0;
        ray.far = Math.max(1.5, segLen - tolMm);
        coarseTargets.length = 0;
        for (let oi = 0; oi < occluders.length; oi++) {
          if (ray.ray.intersectsBox(occBoxes[oi])) coarseTargets.push(occluders[oi]);
        }
        if (!coarseTargets.length) return true;
        const hits = ray.intersectObjects(coarseTargets, false);
        return hits.length === 0;
      };

      const spineClearPts = spinePts.length > 5 ? 140 : 320;
      const spineBlockPen = spinePts.length > 5 ? 280 : 480;

      let bestScore = -1e9;
      for (const dir of cands) {
        let dCand = this._computeFitDistanceForBox(toolBox, target, dir, aspect);
        dCand = Math.max(minFrameDist, Math.min(dCand, Math.max(660, visRad * 2.65)));
        const camPos = target.clone().addScaledVector(dir, dCand);

        let sc = 0;
        // Tight raycast tolerances (1.2-2.5 mm) so 4-5 mm exterior walls NEVER get skipped as "clear"!
        const screwClear = isClear(camPos, screwPt, 2.0);
        const bitClear = isClear(camPos, org.clone().addScaledVector(ax, 24.0), 2.5);
        const midClear = isClear(camPos, midPt, 3.0);
        const toolEndClear = isClear(camPos, toolCtr, 3.0);
        const hitClear = hitPt ? isClear(camPos, hitPt, 1.2) : true;
        // Verify small perpendicular offset around screw so we don't peek through a narrow slit past a post!
        const camR = new Vector3().crossVectors(new Vector3(0, 0, 1), dir);
        if (camR.lengthSq() < 1e-4) camR.set(1, 0, 0);
        camR.normalize();
        const wideClear = isClear(camPos, screwPt.clone().addScaledVector(camR, 14.0), 3.0)
          && isClear(camPos, screwPt.clone().addScaledVector(camR, -14.0), 3.0);
        if (screwClear) sc += 1400;
        if (bitClear) sc += 800;
        if (midClear) sc += 700;
        if (toolEndClear) sc += 400;
        if (wideClear) sc += 500;
        if (hitPt && hitClear) sc += 850;
        // Hard disqualification when BOTH screw head & bit tip are hidden behind an exterior wall!
        if (!screwClear && !bitClear) sc -= 1800;
        if (hitPt && !hitClear) sc -= 1200;

        // Dense spine probes along actual tool barrel / right-angle adapter (zero hidden barrels or beam crossings!)
        let allSpineClear = true;
        for (const sp of spinePts) {
          if (isClear(camPos, sp, 3.0)) sc += spineClearPts;
          else { sc -= spineBlockPen; allSpineClear = false; }
        }
        // Full-width +-18 mm barrel flank check on axial tools so corner posts NEVER hide a drill body while centerline grazes!
        if (!activeTool.fixed_radial_body && spinePts.length >= 3) {
          const barrelWideOk = isClear(camPos, spinePts[1].clone().addScaledVector(camR, 18.0), 3.0)
            && isClear(camPos, spinePts[1].clone().addScaledVector(camR, -18.0), 3.0)
            && isClear(camPos, spinePts[2].clone().addScaledVector(camR, 18.0), 3.0)
            && isClear(camPos, spinePts[2].clone().addScaledVector(camR, -18.0), 3.0);
          sc += barrelWideOk ? 500 : -850;
        }

        // Heavily penalize camera sitting right behind an opaque wall/post (< 95 mm from occluder along view ray)
        ray.set(camPos, target.clone().sub(camPos).normalize());
        ray.near = 0.5;
        ray.far = 95.0;
        coarseTargets.length = 0;
        for (let oi = 0; oi < occluders.length; oi++) {
          if (ray.ray.intersectsBox(occBoxes[oi])) coarseTargets.push(occluders[oi]);
        }
        const nearWall = coarseTargets.length > 0 && ray.intersectObjects(coarseTargets, false).length > 0;
        if (nearWall) sc -= 1800;

        // Nonlinear barrel-stare avoidance + broadside L-plane / tilt-plane reward!
        const dLong = Math.abs(dir.dot(longVec));
        if (dLong > 0.68) sc -= ((dLong - 0.68) / 0.32) * 1450.0;
        const dAx = Math.abs(dir.dot(ax));
        if (dAx > 0.78) sc -= ((dAx - 0.78) / 0.22) * 900.0;
        if (hasPlaneN) {
          sc += Math.abs(dir.dot(planeN)) * 540.0;
        } else {
          sc += (1.0 - dLong) * 180.0;
        }
        // Slight preference for seeing the positive approach side of the screw head (not behind the flange!)
        if (dir.dot(ax) > -0.15) sc += 95.0;
        // Gentle open-side tie-break & mild preference for 20-45 deg elevation unless high angle needed for tub clarity
        sc += dir.dot(openHint) * 32.0;
        if (Math.abs(dir.z) < 0.72) sc += 55.0;

        if (sc > bestScore) {
          bestScore = sc;
          bestDir = dir.clone();
          bestDist = dCand;
        }
        // Early exit when we already found an unobstructed broadside view
        if (screwClear && bitClear && midClear && wideClear && hitClear && allSpineClear && !nearWall && dLong < 0.55 && (!hasPlaneN || Math.abs(dir.dot(planeN)) > 0.65)) {
          break;
        }
      }
    }

    const goalPos = target.clone().addScaledVector(bestDir, bestDist);
    this.camera.near = Math.max(0.1, this._radius * 0.0025);
    this.camera.far = Math.max(2000, this._radius * 60);
    this.camera.updateProjectionMatrix();

    if (!animate) {
      this._camAnim = null;
      this.camera.position.copy(goalPos);
      this.controls.target.copy(target);
      this.controls.update();
      this.requestRender();
      return;
    }
    this._camAnim = {
      startMs: performance.now(),
      durMs: 480,
      fromPos: this.camera.position.clone(),
      toPos: goalPos,
      fromTgt: this.controls.target.clone(),
      toTgt: target,
    };
    this.requestRender();
  }

  setReplayStep(stepIdx, progress01 = 1.0, opts = {}) {
    if (!this.replaySteps.length) return null;
    const sIdx = Math.max(0, Math.min(this.replaySteps.length - 1, Math.floor(stepIdx)));
    const p = Math.max(0, Math.min(1, Number(progress01)));
    const stepMoved = sIdx !== this.replayStepIdx;
    const stepChanged = stepMoved || !this._activeToolObj;
    if (stepMoved) {
      this.replayToolIdx = 0;
      this.replayPinIdx = -1;
    }
    this.replayStepIdx = sIdx;
    this.replayProgress = p;

    const curStep = this.replaySteps[sIdx];
    const activeEnt = this.getActiveStepEntity() || curStep;
    const installedSet = new Set();
    for (let k = 0; k < sIdx; k++) {
      for (const bn of (this.replaySteps[k].active_bodies || [])) installedSet.add(bn);
    }
    const activeSet = new Set(curStep.active_bodies || []);
    const allMentioned = new Set();
    for (const st of this.replaySteps) {
      for (const bn of (st.active_bodies || [])) allMentioned.add(bn);
    }

    // Slide active bodies along path during p in [0 .. 0.55]
    const moveT = Math.min(1.0, p / 0.55);
    const activeOffset = this._evalPolylineOffset(curStep.path_offsets, moveT);

    // Auto-show blocked tool on hard-FAIL steps where NO passing tool exists!
    const alts = Array.isArray(activeEnt.alt_tools) && activeEnt.alt_tools.length ? activeEnt.alt_tools : null;
    const activePassTool = alts ? alts[Math.min(this.replayToolIdx, alts.length - 1)] : activeEnt.tool;
    const forceBlocked = !activePassTool && Boolean(activeEnt.blocked_tool);
    const showBlockedNow = Boolean((this.replayShowBlocked || forceBlocked) && activeEnt.blocked_tool);
    const blockerName = showBlockedNow ? activeEnt.blocker_body : null;
    const hiddenSet = new Set(Array.isArray(activeEnt.hidden_bodies) ? activeEnt.hidden_bodies : []);

    for (const rec of this._bodyRecords) {
      if (rec.isPrevGhost) {
        const targetVis = curStep.bench_only
          ? activeSet.has(rec.ghostOf)
          : (installedSet.has(rec.ghostOf) || activeSet.has(rec.ghostOf) || !allMentioned.has(rec.ghostOf));
        rec.wrapper.visible = Boolean(this.replayShowPrevGhost && targetVis && !hiddenSet.has(rec.ghostOf));
        rec.wrapper.position.copy(activeSet.has(rec.ghostOf) ? activeOffset : new Vector3(0, 0, 0));
        continue;
      }
      const isStaticHost = !allMentioned.has(rec.name);
      const isPast = isStaticHost || installedSet.has(rec.name);
      const isAct = activeSet.has(rec.name);
      rec.replayVisible = !hiddenSet.has(rec.name) && (curStep.bench_only ? isAct : (isPast || isAct));
      rec.isActiveStep = isAct;
      rec.userHidden = this._userHiddenSet.has(rec.name);
      rec.userXRay = this._userXRaySet.has(rec.name);
      if (isAct) {
        rec.wrapper.position.copy(activeOffset);
      } else {
        rec.wrapper.position.set(0, 0, 0);
      }
      // Unambiguous blocker contrast: in Blocked mode, desaturate all non-blocker parts (incl. ASA orange!)
      // to calm neutral slate so ONLY the true blocker glows vivid amber-gold!
      if (blockerName && rec.name === blockerName) {
        rec.replayBlockerState = 'blocker';
      } else if (blockerName) {
        rec.replayBlockerState = 'muted';
      } else if (isAct) {
        rec.replayBlockerState = 'active';
      } else {
        rec.replayBlockerState = 'normal';
      }
      this._applyBodyVisualState(rec);
    }
    this._syncSectionCapAndStencils();
    if (stepMoved || stepChanged) {
      this._notifyVisibilityChange();
    }

    // Render clean depth-tested 3D screw-group pins ONLY for inactive fasteners (active screw is shown directly by silver SHCS + bit!)
    const activeOrigin = (activeEnt && Array.isArray(activeEnt.origin)) ? activeEnt.origin : ((activePassTool || activeEnt.blocked_tool || {}).origin || null);
    const pinKey = `${sIdx}:${this.replayPinIdx}:${showBlockedNow}`;
    if (stepChanged || this._activePinKey !== pinKey) {
      this._clearGroup(this.replayPinGroup);
      this._pinPickables = [];
      this._activePinKey = pinKey;
      const pins = Array.isArray(curStep.fastener_pins) ? curStep.fastener_pins : [];
      for (let pi = 0; pi < pins.length; pi++) {
        const pin = pins[pi];
        if (!Array.isArray(pin.origin) || pin.origin.length !== 3) continue;
        // Hide the pin ball on the currently active fastener so it NEVER covers the silver screw head / bit tip!
        const isCurrentPin = pi === this.replayPinIdx || (
          activeOrigin && Math.hypot(
            pin.origin[0] - activeOrigin[0],
            pin.origin[1] - activeOrigin[1],
            pin.origin[2] - activeOrigin[2],
          ) < 1.5
        );
        if (isCurrentPin) continue;
        const pOrg = new Vector3(pin.origin[0], pin.origin[1], pin.origin[2]);
        const pAx = Array.isArray(pin.axis) ? new Vector3(pin.axis[0], pin.axis[1], pin.axis[2]).normalize() : new Vector3(0, 0, 1);
        const pCol = pin.status === 'fail' ? 0xef4444 : (pin.status === 'warn' ? 0xf59e0b : (pin.tier === 'standard' ? 0x10b981 : 0x38bdf8));
        const headGeo = new SphereGeometry(2.8, 12, 10);
        const headMat = new MeshPhongMaterial({
          color: pCol,
          emissive: new Color(pCol).multiplyScalar(0.35),
          depthTest: true,
          clippingPlanes: this._activeClipPlanes,
        });
        const headMesh = new Mesh(headGeo, headMat);
        headMesh.position.copy(pOrg).addScaledVector(pAx, 3.5);
        headMesh.userData = { pinIndex: pi, pinName: pin.name, pinQty: pin.qty, pinOrigin: pin.origin };
        this.replayPinGroup.add(headMesh);
        this._pinPickables.push(headMesh);

        const stemGeo = new CylinderGeometry(0.75, 0.75, 11.0, 8);
        const stemMat = new MeshBasicMaterial({
          color: pCol,
          transparent: true,
          opacity: 0.72,
          depthTest: true,
          clippingPlanes: this._activeClipPlanes,
        });
        const stemMesh = new Mesh(stemGeo, stemMat);
        stemMesh.quaternion.setFromUnitVectors(new Vector3(0, 1, 0), pAx);
        stemMesh.position.copy(pOrg).addScaledVector(pAx, 7.5);
        this.replayPinGroup.add(stemMesh);
      }
    }

    // Rebuild or animate 3D tool silhouette during p in [0.45 .. 1.0]
    const chosenTool = showBlockedNow ? activeEnt.blocked_tool : activePassTool;
    const wantKey = chosenTool ? `${sIdx}:${this.replayPinIdx}:${chosenTool.tool_id}:${showBlockedNow}:${this.replayToolIdx}` : '';
    if (stepChanged || this._activeToolKey !== wantKey) {
      this._clearGroup(this.replayToolGroup);
      this._activeToolObj = null;
      this._activeToolKey = wantKey;
      if (chosenTool) {
        // Never slice the active 3D tool or silver screw with section/Cut-to-Screw planes so bore engagement stays crystal clear!
        this._activeToolObj = makeToolSilhouette3D(chosenTool, []);
        this.replayToolGroup.add(this._activeToolObj);
      }
    }

    if (this._activeToolObj) {
      const toolT = Math.max(0.0, Math.min(1.0, (p - 0.42) / 0.58));
      this._activeToolObj.visible = p >= 0.35;
      const ud = this._activeToolObj.userData;
      if (ud.motion === 'swing_arc' && ud.swingArm) {
        // Engage onto screw head, then swing handle back and forth across clear arc
        const engage = Math.min(1.0, toolT / 0.25);
        this._activeToolObj.position.copy(ud.origin).addScaledVector(ud.axis, (1.0 - engage) * 14.0);
        const swingPhase = Math.max(0.0, (toolT - 0.25) / 0.75);
        ud.swingArm.rotation.y = Math.sin(swingPhase * Math.PI * 2.0) * ud.arcRad;
      } else {
        // Axial plunge onto fastener / insert / pour port
        const approach = 1.0 - Math.min(1.0, toolT / 0.75);
        this._activeToolObj.position.copy(ud.origin).addScaledVector(ud.axis, approach * 26.0);
      }
    }

    // Focus AFTER updating body visibility AND mounting the active tool so raycasts & Box3 are 100% exact!
    if (stepMoved && opts.autoFocus !== false) {
      this.focusReplayStep(sIdx, true);
    }
    if (this.cutToScrewActive && (stepMoved || stepChanged)) {
      this.setCutToScrew(true);
    }

    return curStep;
  }

  _addAnnotation(worldPos, text, layer, styleKind, meta = null) {
    const el = document.createElement('div');
    const bgMap = {
      force: 'rgba(185, 28, 28, 0.88)',
      critical: 'rgba(185, 28, 28, 0.92)',
      bc: 'rgba(21, 128, 61, 0.88)',
      warn: 'rgba(180, 83, 9, 0.90)',
      flow: 'rgba(29, 78, 216, 0.88)',
      tool_axis: 'rgba(37, 99, 235, 0.88)',
      triad: 'rgba(161, 98, 7, 0.88)',
      bed: 'rgba(30, 41, 59, 0.82)',
      box: 'rgba(30, 41, 59, 0.82)',
      info: 'rgba(15, 23, 42, 0.86)',
    };
    const bg = bgMap[styleKind] || 'rgba(20, 20, 20, 0.85)';
    el.textContent = text;
    el.style.cssText =
      `position:absolute;transform:translate(-50%,-115%);padding:2px 6px;border-radius:3px;` +
      `font-size:11px;font-weight:600;line-height:1.2;color:#f8fafc;white-space:nowrap;` +
      `background:${bg};border:1px solid rgba(255,255,255,0.22);pointer-events:${meta ? 'auto' : 'none'};` +
      `cursor:${meta ? 'pointer' : 'default'};font-variant-numeric:tabular-nums;`;
    if (meta && this.onPick) {
      el.addEventListener('click', (e) => {
        e.stopPropagation();
        this.onPick({
          body: meta.label || 'Hotspot',
          defect: meta.detail || meta.label || null,
          xyz_mm: [Number(worldPos.x.toFixed(2)), Number(worldPos.y.toFixed(2)), Number(worldPos.z.toFixed(2))],
          scalar: null,
          scalar_name: null,
          scalar_unit: null,
          scene_title: (this.sceneData && this.sceneData.title) || '',
          scene_kind: (this.sceneData && this.sceneData.kind) || 'cad',
        });
      });
    }
    this._overlayEl.appendChild(el);
    this._annotations.push({ el, worldPos: worldPos.clone(), layer });
  }

  setLayerMode(mode) {
    this.layerMode = mode;
    const showSetup = mode === 'setup' || mode === 'both';
    const showResult = mode === 'result' || mode === 'both';

    this.setupGroup.visible = showSetup;
    this.resultGroup.visible = showResult;

    for (const rec of this._bodyRecords) {
      if (rec.isPrevGhost) continue;
      this._applyBodyVisualState(rec);
    }
    this._syncSectionCapAndStencils();
  }

  setEdgesVisible(flag) {
    this.showEdges = Boolean(flag);
    this.setLayerMode(this.layerMode);
  }

  /** Unique result fields across bodies: [{ name, unit, cmap, vmin, vmax, limit, min, max }]. */
  getResultFields() {
    const out = new Map();
    for (const rec of this._bodyRecords) {
      for (const f of rec.resultFields || []) {
        if (!Number.isFinite(f.min)) {
          f.min = Infinity;
          f.max = -Infinity;
          for (const v of f.values) {
            if (v < f.min) f.min = v;
            if (v > f.max) f.max = v;
          }
        }
        const key = `${f.name}|${f.unit}`;
        const cur = out.get(key);
        if (!cur) {
          out.set(key, { name: f.name, unit: f.unit, cmap: f.cmap, vmin: f.vmin, vmax: f.vmax, limit: f.limit, min: f.min, max: f.max });
        } else {
          cur.min = Math.min(cur.min, f.min);
          cur.max = Math.max(cur.max, f.max);
          cur.vmin = Math.min(cur.vmin, f.vmin);
          cur.vmax = Math.max(cur.vmax, f.vmax);
        }
      }
    }
    return [...out.values()];
  }

  /**
   * Show field `name` on every body that has it, colored over [vmin, vmax].
   * Values above `flagAbove` are painted magenta, so an exceeded limit can't hide in the colormap.
   */
  setResultField(name, vmin, vmax, flagAbove = null) {
    const span = Math.max(1e-9, vmax - vmin);
    for (const rec of this._bodyRecords) {
      const f = (rec.resultFields || []).find((x) => x.name === name);
      if (!f || !rec.resultMesh) continue;
      rec.resultValues = f.values;
      rec.resultName = f.name;
      rec.resultUnit = f.unit;
      const attr = rec.resultMesh.geometry.getAttribute('color');
      const col = attr.array;
      const n = Math.min(f.values.length, col.length / 3);
      for (let i = 0; i < n; i++) {
        const v = f.values[i];
        const c = flagAbove !== null && v > flagAbove ? [1.0, 0.1, 0.85] : sampleColormap(f.cmap, (v - vmin) / span);
        col[i * 3] = c[0];
        col[i * 3 + 1] = c[1];
        col[i * 3 + 2] = c[2];
      }
      attr.needsUpdate = true;
    }
    this.requestRender();
  }

  setDispScale(scale) {
    this.dispScale = Math.max(0, Number(scale || 0));
    for (const rec of this._bodyRecords) {
      if (!rec.resultMesh || !rec.dispArr) continue;
      const posAttr = rec.resultMesh.geometry.getAttribute('position');
      const arr = posAttr.array;
      const base = rec.basePositions;
      const disp = rec.dispArr;
      const s = this.dispScale;
      for (let i = 0; i < arr.length; i++) {
        arr[i] = base[i] + disp[i] * s;
      }
      posAttr.needsUpdate = true;
      rec.resultMesh.geometry.computeVertexNormals();
      rec.resultMesh.geometry.computeBoundingSphere();
      if (rec.ghostMesh) {
        const showResult = this.layerMode === 'result' || this.layerMode === 'both';
        rec.ghostMesh.visible = showResult && s > 0.01 && !rec.userHidden && !rec.userXRay;
      }
    }
    this.requestRender();
  }

  setSection(axis, frac) {
    const cleanAxis = axis || 'off';
    if (cleanAxis === 'screw') {
      this.sectionAxis = 'screw';
      return this.setCutToScrew(true);
    }
    this.cutToScrewActive = false;
    this.sectionFrac = Math.max(0.02, Math.min(0.98, Number(frac ?? 0.5)));
    if (cleanAxis !== 'x' && cleanAxis !== 'y' && cleanAxis !== 'z') {
      this.sectionAxis = 'off';
      this._activeClipPlanes.length = 0;
      this._syncSectionCapAndStencils();
      return;
    }
    this.sectionAxis = cleanAxis;
    const minV = this._bounds.min;
    const maxV = this._bounds.max;
    const sign = this.sectionFlipped ? 1 : -1;
    if (this.sectionAxis === 'x') {
      const cut = minV.x + (maxV.x - minV.x) * this.sectionFrac;
      this._clipPlane.set(new Vector3(sign, 0, 0), -sign * cut);
    } else if (this.sectionAxis === 'y') {
      const cut = minV.y + (maxV.y - minV.y) * this.sectionFrac;
      this._clipPlane.set(new Vector3(0, sign, 0), -sign * cut);
    } else {
      const cut = minV.z + (maxV.z - minV.z) * this.sectionFrac;
      this._clipPlane.set(new Vector3(0, 0, sign), -sign * cut);
    }
    if (this._activeClipPlanes.length === 0) {
      this._activeClipPlanes.push(this._clipPlane);
    }
    this._syncSectionCapAndStencils();
  }

  setExplode(frac) {
    this.explodeFrac = Math.max(0, Math.min(1, Number(frac || 0)));
    for (const fn of this._explodeListeners) {
      try { fn(this.explodeFrac); } catch (_) { /* listener error isolated */ }
    }
    const dist = this.explodeFrac * this._radius * 0.9;
    for (const rec of this._bodyRecords) {
      rec.wrapper.position.copy(rec.explodeDir).multiplyScalar(dist);
    }
    this._syncSectionCapAndStencils();
    this.requestRender();
  }

  setViewPreset(preset) {
    if (!this.camera || !this.controls) return;
    this._camAnim = null;
    const isReplay = Boolean(this.replaySteps && this.replaySteps.length);
    const box = isReplay ? this._getVisibleBodiesBox() : this._bounds;
    const c = box.getCenter(new Vector3());
    const sz = box.getSize(new Vector3());
    const rad = Math.max(0.5, sz.length() * 0.5);
    const vFov = ((this.camera.fov || 36) * Math.PI) / 180;
    const aspectFactor = Math.min(1, this.camera.aspect || 1);
    const d = (rad / Math.max(0.1, Math.sin(vFov * 0.5) * aspectFactor)) * (isReplay ? 1.05 : 1.18);
    const p = new Vector3();
    const customIso = this.sceneData && Array.isArray(this.sceneData.default_view_dir) && this.sceneData.default_view_dir.length === 3
      ? new Vector3(
          Number(this.sceneData.default_view_dir[0]),
          Number(this.sceneData.default_view_dir[1]),
          Number(this.sceneData.default_view_dir[2]),
        ).normalize()
      : null;
    const yUp = this.camera.up.y > 0.5;
    if (yUp) {
      if (preset === 'front') p.set(c.x, c.y, c.z + d);
      else if (preset === 'side') p.set(c.x + d, c.y, c.z);
      else if (preset === 'top') p.set(c.x, c.y + d, c.z + d * 0.02);
      else if (customIso) p.copy(c).addScaledVector(customIso, d);
      else p.set(c.x + d * 0.68, c.y + d * 0.52, c.z + d * 0.68);
    } else {
      if (preset === 'front') p.set(c.x, c.y - d, c.z);
      else if (preset === 'side') p.set(c.x + d, c.y, c.z);
      else if (preset === 'top') p.set(c.x, c.y - d * 0.02, c.z + d);
      else if (customIso) p.copy(c).addScaledVector(customIso, d);
      else p.set(c.x + d * 0.68, c.y - d * 0.68, c.z + d * 0.52); // clean engineering iso
    }

    this.camera.near = Math.max(0.05, this._radius * 0.0025);
    this.camera.far = Math.max(2000, this._radius * 60);
    this.camera.position.copy(p);
    this.controls.target.copy(c);
    this.camera.updateProjectionMatrix();
    this.controls.update();
    this.requestRender();
  }

  _updateAnnotations() {
    if ((!this._annotations.length && !this._measureLabelEl) || !this.renderer) return;
    const w = this._lastW || 1;
    const h = this._lastH || 1;
    const m = this.camera.matrixWorldInverse.elements;
    const camKey = `${w}x${h}|${this.layerMode}|${this._activeClipPlanes.length}|${this._clipPlane.constant.toFixed(3)}|${m[0].toFixed(3)},${m[5].toFixed(3)},${m[10].toFixed(3)},${m[12].toFixed(2)},${m[13].toFixed(2)},${m[14].toFixed(2)}`;
    if (camKey === this._annotCamKey) return;
    this._annotCamKey = camKey;
    const showSetup = this.layerMode === 'setup' || this.layerMode === 'both';
    const showResult = this.layerMode === 'result' || this.layerMode === 'both';
    const clipActive = this._activeClipPlanes.length > 0;
    const v = new Vector3();
    const placed = [];
    for (const a of this._annotations) {
      const layerVis =
        a.layer === 'both' ||
        (a.layer === 'setup' && showSetup) ||
        (a.layer === 'result' && showResult);
      if (!layerVis || (clipActive && this._clipPlane.distanceToPoint(a.worldPos) < -1e-3)) {
        a.el.style.display = 'none';
        continue;
      }
      v.copy(a.worldPos).project(this.camera);
      if (v.z > 1 || v.z < -1) {
        a.el.style.display = 'none';
        continue;
      }
      const px = Math.max(60, Math.min(w - 60, (v.x * 0.5 + 0.5) * w));
      let py = Math.max(24, Math.min(h - 14, (-v.y * 0.5 + 0.5) * h));
      // Lightweight vertical de-overlap so floating callout pills stay crisp & readable
      const estW = Math.max(70, Math.min(240, a.el.textContent.length * 6.4 + 14));
      for (let pass = 0; pass < 4; pass++) {
        let bumped = false;
        for (const p of placed) {
          if (Math.abs(px - p.x) < 0.5 * (estW + p.w) + 6 && Math.abs(py - p.y) < 22) {
            py = Math.max(22, py - 22);
            bumped = true;
          }
        }
        if (!bumped) break;
      }
      placed.push({ x: px, y: py, w: estW });
      a.el.style.display = 'block';
      a.el.style.left = `${px.toFixed(1)}px`;
      a.el.style.top = `${py.toFixed(1)}px`;
    }
    if (this._measureLabelEl && this._measureMidWorld) {
      v.copy(this._measureMidWorld).project(this.camera);
      if (v.z > 1 || v.z < -1) {
        this._measureLabelEl.style.display = 'none';
      } else {
        const px = Math.max(72, Math.min(w - 72, (v.x * 0.5 + 0.5) * w));
        const py = Math.max(26, Math.min(h - 24, (-v.y * 0.5 + 0.5) * h));
        this._measureLabelEl.style.display = 'block';
        this._measureLabelEl.style.left = `${px.toFixed(1)}px`;
        this._measureLabelEl.style.top = `${py.toFixed(1)}px`;
      }
    }
  }

  _loop() {
    this._rafId = 0;
    if (this._disposed) return;
    const now = performance.now();
    let keepGoing = false;
    if (this.replayPlaying && this.replaySteps.length > 0) {
      const dt = Math.min(0.1, Math.max(0.0, (now - (this._lastFrameMs || now)) / 1000.0));
      this._lastFrameMs = now;
      let nextP = this.replayProgress + dt * 0.55 * this.replaySpeed;
      if (nextP >= 1.0) {
        // Hold cleanly at end of active step so the engineer can study it (never runs away!)
        nextP = 1.0;
        this.replayPlaying = false;
      }
      this.setReplayStep(this.replayStepIdx, nextP, { autoFocus: false });
      if (this.onReplayTick) this.onReplayTick(this.replayStepIdx, nextP, this.replayPlaying);
      if (this.replayPlaying) keepGoing = true;
      this._needsRender = true;
    } else {
      this._lastFrameMs = now;
    }
    // Smooth eased camera pan/zoom glide between discrete steps
    if (this._camAnim && this.camera && this.controls) {
      const u = Math.min(1.0, (now - this._camAnim.startMs) / this._camAnim.durMs);
      const ease = 1.0 - Math.pow(1.0 - u, 3);
      this.camera.position.lerpVectors(this._camAnim.fromPos, this._camAnim.toPos, ease);
      this.controls.target.lerpVectors(this._camAnim.fromTgt, this._camAnim.toTgt, ease);
      if (u >= 1.0) this._camAnim = null;
      else keepGoing = true;
      this._needsRender = true;
    }
    const ctrlMoved = Boolean(this.controls && this.controls.update());
    if (ctrlMoved) {
      keepGoing = true;
      this._needsRender = true;
    }
    if (this._needsRender && this.renderer && this.scene && this.camera) {
      this._needsRender = false;
      this.renderer.render(this.scene, this.camera);
      this._updateAnnotations();
    }
    if (keepGoing || this._needsRender) {
      this._rafId = requestAnimationFrame(() => this._loop());
    }
  }

  dispose() {
    this._disposed = true;
    this._loadToken++;
    if (this._rafId) { cancelAnimationFrame(this._rafId); this._rafId = 0; }
    if (this._resizeObserver) { this._resizeObserver.disconnect(); this._resizeObserver = null; }
    if (this.renderer && this.renderer.domElement) {
      const dom = this.renderer.domElement;
      if (this._onPtrDown) dom.removeEventListener('pointerdown', this._onPtrDown);
      if (this._onPtrUp) dom.removeEventListener('pointerup', this._onPtrUp);
      if (this._onPtrCancel) dom.removeEventListener('pointercancel', this._onPtrCancel);
      if (this._onPtrMove) dom.removeEventListener('pointermove', this._onPtrMove);
      if (this._onPtrLeave) dom.removeEventListener('pointerleave', this._onPtrLeave);
    }
    if (this._onKeyDown) window.removeEventListener('keydown', this._onKeyDown);
    this.clearMeasurements();
    this._clearGroup(this.setupGroup);
    this._clearGroup(this.resultGroup);
    this._clearGroup(this.replayToolGroup);
    this._clearGroup(this.replayPinGroup);
    this._disposeBodyRecords();
    if (this._selectedMarker) {
      if (this.scene) this.scene.remove(this._selectedMarker);
      if (this._selectedMarker.geometry) this._selectedMarker.geometry.dispose();
      if (this._selectedMarker.material) this._selectedMarker.material.dispose();
      this._selectedMarker = null;
    }
    this._pickables = [];
    this._pinPickables = [];
    this._annotations = [];
    this._explodeListeners.clear();
    if (this._stencilBackMat) this._stencilBackMat.dispose();
    if (this._stencilFrontMat) this._stencilFrontMat.dispose();
    if (this._shiftGhostMat) this._shiftGhostMat.dispose();
    if (this._shiftGhostHoverMat) this._shiftGhostHoverMat.dispose();
    if (this._shiftGhostEdgeMat) this._shiftGhostEdgeMat.dispose();
    if (this._sectionCapTex) this._sectionCapTex.dispose();
    if (this._sectionCapMesh) {
      if (this._sectionCapMesh.geometry) this._sectionCapMesh.geometry.dispose();
      if (this._sectionCapMesh.material) this._sectionCapMesh.material.dispose();
    }
    if (this.controls) { this.controls.dispose(); this.controls = null; }
    if (this.renderer) {
      this.renderer.dispose();
      this.renderer = null;
    }
  }
}

/** What the workbench's own 3D tools draw with (cut handle, measuring, the build player). */
export { b64GzToBytes };

export const THREE = {
  creased, // smooth shading that keeps corners sharp
  Box3, BoxGeometry, BufferGeometry, Color, ConeGeometry, CylinderGeometry, DoubleSide, EdgesGeometry, Float32BufferAttribute, Group, Line,
  LineBasicMaterial, LineSegments, Mesh, MeshBasicMaterial, MeshPhongMaterial, Plane, PlaneGeometry, Quaternion, Raycaster, SphereGeometry, TorusGeometry, Matrix4, Vector2, Vector3,
};
