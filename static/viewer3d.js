// 3D viewer for a report's monocular depth map (three.js, render-on-demand).
//
// Data comes from GET /api/reports/{id}/depth: row-major grids (top-left first) of
//   depth  : 0..1, 1 = nearest to camera
//   relief : height relative to the fitted road plane (negative = below the road = a hole)
//   mask   : 1 where the backend detected the depression
// The grid maps 1:1 onto THREE.PlaneGeometry vertices, which are also ordered row by row
// from the top-left corner, so vertex i <-> data[i].
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { api, escapeHtml } from '/static/common.js';

const MODE_SCALE = { relief: 1.0, depth: 0.25 }; // world units per data unit at 1x exaggeration

const isNum = (v) => v !== null && v !== undefined && !Number.isNaN(Number(v));
/** Round for display: 1 decimal under 10, else integer. */
function nice(v) {
  if (!isNum(v)) return '–';
  const n = Number(v);
  return Math.abs(n) < 10 ? String(Math.round(n * 10) / 10) : String(Math.round(n));
}
/** Areas: 2 decimals under 1 m² (0.42), else nice(). */
function area(v) {
  if (!isNum(v)) return '–';
  return Math.abs(Number(v)) < 1 ? Number(v).toFixed(2) : nice(v);
}
function range(r, unit = '') {
  return Array.isArray(r) && r.length === 2 && isNum(r[0]) && isNum(r[1]) ? `${nice(r[0])}–${nice(r[1])}${unit}` : '';
}

/**
 * Measured 3D block (`summary.metric`, API_V2 §3):
 * "≈ 6 cm deep (5–14), 0.42 m², ≈ 26 L → ~59 kg cold mix" + details and assumptions.
 */
export function renderMetric(m) {
  if (!m) return '';
  const d = m.depth_cm || {};
  const a = m.area_m2 || {};
  const v = m.volume_l || {};
  const dr = range(d.range);
  const headline = [
    isNum(d.mean) ? `≈ ${nice(d.mean)} cm deep${dr ? ` (${dr})` : ''}` : '',
    isNum(a.value) ? `${area(a.value)} m²` : '',
    isNum(v.value) ? `≈ ${nice(v.value)} L` + (isNum(m.cold_mix_kg) ? ` → ~${nice(m.cold_mix_kg)} kg cold mix` : '') : '',
  ].filter(Boolean).join(', ');
  const method = m.method === 'imu' ? 'Phone tilt sensor + road plane' : m.method === 'plane' ? 'Road plane only (rougher)' : (m.method || '–');
  const size = Array.isArray(m.size_m) && m.size_m.length === 2 ? `${nice(m.size_m[0])} m × ${nice(m.size_m[1])} m` : '–';
  const assumptions = (m.assumptions || []).map((x) => `<li>${escapeHtml(x)}</li>`).join('');
  return `<div class="metric">
      <div class="metric-head">📏 ${escapeHtml(headline || 'Measured size unavailable')}</div>
      <dl class="kv">
        <dt>Depth</dt><dd>${isNum(d.mean) ? `mean ${nice(d.mean)} cm · max ${nice(d.max)} cm${dr ? ` <span class="muted">(range ${dr} cm)</span>` : ''}` : '–'}</dd>
        <dt>Area</dt><dd>${isNum(a.value) ? `${area(a.value)} m²${Array.isArray(a.range) && a.range.length === 2 ? ` <span class="muted">(${area(a.range[0])}–${area(a.range[1])})</span>` : ''}` : '–'}</dd>
        <dt>Size</dt><dd>${size}</dd>
        <dt>Volume</dt><dd>${isNum(v.value) ? `${nice(v.value)} L${range(v.range) ? ` <span class="muted">(${range(v.range)})</span>` : ''}` : '–'}</dd>
        <dt>Cold mix</dt><dd>${isNum(m.cold_mix_kg) ? `~${nice(m.cold_mix_kg)} kg` : '–'}</dd>
        <dt>Camera tilt</dt><dd>${isNum(m.camera_tilt_deg) ? `${nice(m.camera_tilt_deg)}° below horizontal` : '–'}</dd>
        <dt>Method</dt><dd>${escapeHtml(method)} · <span class="badge ${m.confidence === 'medium' ? 'review' : 'unverified'}">${escapeHtml(m.confidence || '–')} confidence</span>
          ${isNum(m.consistency_deg) ? `<span class="muted"> · sensor vs depth plane ${nice(m.consistency_deg)}°</span>` : ''}</dd>
      </dl>
      ${assumptions ? `<ul class="flag-list muted assumptions">${assumptions}</ul>` : ''}
    </div>`;
}

/** HTML block describing a depth summary (also used by report/officer pages). */
export function renderDepthSummary(summary) {
  if (!summary) return '<p class="muted">No 3D summary.</p>';
  const s = summary;
  const num = (v, d = 3) => (v === null || v === undefined ? '—' : Number(v).toFixed(d));
  const cm = Array.isArray(s.approx_depth_cm) && s.approx_depth_cm.length === 2
    ? `${s.approx_depth_cm[0]}–${s.approx_depth_cm[1]} cm (rough)` : 'not estimated';
  const notes = (s.notes || []).map((n) => `<li>${escapeHtml(n)}</li>`).join('');
  const warn = s.reliable === false
    ? '<div class="alert warn">3D estimate is unreliable for this photo (no clear flat road surface). Use it as a picture, not a measurement.</div>'
    : '';
  const relative = `
    <dl class="kv">
      <dt>Depth band</dt><dd><b>${escapeHtml(s.depth_band || '—')}</b></dd>
      ${s.metric ? '' : `<dt>Approx. depth</dt><dd>${escapeHtml(cm)}</dd>`}
      <dt>Depression index</dt><dd>${num(s.depression_index)} (max ${num(s.max_depression)})</dd>
      <dt>Area of road</dt><dd>${s.area_fraction === null || s.area_fraction === undefined ? '—' : Math.round(s.area_fraction * 100) + '%'}</dd>
      <dt>Flat-road fit</dt><dd>${s.plane_inlier_ratio === null || s.plane_inlier_ratio === undefined ? '—' : Math.round(s.plane_inlier_ratio * 100) + '% of pixels'}</dd>
    </dl>`;
  if (s.metric) {
    return `${warn}${renderMetric(s.metric)}
      <details class="relative"><summary class="muted">Relative 3D measures (band ${escapeHtml(s.depth_band || '—')})</summary>${relative}</details>
      ${notes ? `<ul class="flag-list muted">${notes}</ul>` : ''}`;
  }
  return `${warn}${relative}
    ${notes ? `<ul class="flag-list muted">${notes}</ul>` : ''}`;
}

function webglAvailable() {
  try {
    const c = document.createElement('canvas');
    return !!(window.WebGLRenderingContext && (c.getContext('webgl2') || c.getContext('webgl')));
  } catch {
    return false;
  }
}

// Heat colour for relief: depression -> orange/red, bump -> teal, flat -> light grey.
function heatColor(relief, inMask, out) {
  const t = Math.max(-1, Math.min(1, -relief / 0.15)); // +1 = deep hole, -1 = bump
  let r, g, b;
  if (t >= 0) { // grey (0.82) -> orange (1, .55, .1) -> red (.85, .1, .1)
    if (t < 0.5) {
      const k = t / 0.5;
      r = 0.82 + (1 - 0.82) * k; g = 0.82 + (0.55 - 0.82) * k; b = 0.82 + (0.1 - 0.82) * k;
    } else {
      const k = (t - 0.5) / 0.5;
      r = 1 + (0.85 - 1) * k; g = 0.55 + (0.1 - 0.55) * k; b = 0.1;
    }
  } else { // grey -> teal
    const k = -t;
    r = 0.82 + (0.1 - 0.82) * k; g = 0.82 + (0.6 - 0.82) * k; b = 0.82 + (0.65 - 0.82) * k;
  }
  if (inMask) { r = Math.min(1, r * 0.6 + 0.5); g *= 0.45; b *= 0.45; }
  out[0] = r; out[1] = g; out[2] = b;
}

/**
 * Mount the viewer into `container`. Returns { dispose() }.
 * Throws (with server detail) if the depth data is not available.
 */
export async function mountDepthViewer(container, reportId) {
  container.innerHTML = '<p class="muted"><span class="spinner"></span> Loading 3D map…</p>';
  let data;
  try {
    data = await api(`/api/reports/${encodeURIComponent(reportId)}/depth`);
  } catch (e) {
    container.innerHTML = `<div class="alert error">3D map unavailable: ${escapeHtml(e.message)}</div>`;
    return { dispose() {} };
  }

  const gw = data.grid_w | 0;
  const gh = data.grid_h | 0;
  const n = gw * gh;
  if (!gw || !gh || !Array.isArray(data.depth) || data.depth.length < n) {
    container.innerHTML = '<div class="alert error">3D data is malformed (grid size does not match).</div>';
    return { dispose() {} };
  }
  const relief = Array.isArray(data.relief) && data.relief.length >= n ? data.relief : null;
  const mask = Array.isArray(data.mask) && data.mask.length >= n ? data.mask : new Array(n).fill(0);

  const uid = 'v3d' + Math.random().toString(36).slice(2, 8);
  container.innerHTML = `
    <div class="viewer3d">
      <div class="canvas-wrap"><span class="hint">Drag to rotate · scroll to zoom · right-drag to pan</span></div>
      <div class="controls">
        <label for="${uid}-mode">View
          <select id="${uid}-mode" style="width:auto;min-height:30px;padding:.15rem .4rem">
            ${relief ? '<option value="relief">Road-flattened (hole = dip)</option>' : ''}
            <option value="depth">Raw depth</option>
          </select>
        </label>
        <label for="${uid}-exag">Exaggeration <input id="${uid}-exag" type="range" min="1" max="20" step="1" value="4"> <span id="${uid}-exag-v">4×</span></label>
        <label><input id="${uid}-tex" type="checkbox" checked> Photo texture</label>
        <label><input id="${uid}-mask" type="checkbox" checked> Highlight depression</label>
        <button type="button" class="small secondary" id="${uid}-reset">Reset view</button>
      </div>
      <div class="summary">${renderDepthSummary(data.summary)}</div>
    </div>`;

  const wrap = container.querySelector('.canvas-wrap');
  if (!webglAvailable()) {
    wrap.innerHTML = '<div class="alert warn" style="margin:1rem">This browser has no WebGL, so the 3D view cannot be drawn. The numbers below are still valid.</div>';
    return { dispose() {} };
  }

  // ---- scene ----
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  wrap.prepend(renderer.domElement);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0f1720);
  const width = 2;
  const height = (2 * gh) / gw;
  const camera = new THREE.PerspectiveCamera(45, 1, 0.01, 100);
  camera.up.set(0, 0, 1); // plane lies in XY, displacement along +Z
  const home = new THREE.Vector3(0, -height * 1.25, 1.6);
  camera.position.copy(home);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.set(0, 0, 0);
  controls.enableDamping = false; // render-on-demand: no animation loop
  controls.update();

  scene.add(new THREE.AmbientLight(0xffffff, 0.75));
  const sun = new THREE.DirectionalLight(0xffffff, 1.1);
  sun.position.set(-1.5, -1, 3);
  scene.add(sun);

  const geometry = new THREE.PlaneGeometry(width, height, gw - 1, gh - 1);
  const colors = new Float32Array(n * 3);
  geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  const material = new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide });
  const mesh = new THREE.Mesh(geometry, material);
  scene.add(mesh);

  let texture = null;
  const state = { mode: relief ? 'relief' : 'depth', exag: 4, useTex: true, showMask: true };

  // depth mean, so raw-depth mode is centred around z = 0
  let depthMean = 0;
  for (let i = 0; i < n; i++) depthMean += data.depth[i];
  depthMean /= n;

  function render() {
    renderer.render(scene, camera);
  }

  function applyGeometry() {
    const pos = geometry.attributes.position;
    const src = state.mode === 'relief' ? relief : data.depth;
    const offset = state.mode === 'relief' ? 0 : depthMean;
    const k = state.exag * MODE_SCALE[state.mode];
    for (let i = 0; i < n; i++) pos.setZ(i, (src[i] - offset) * k);
    pos.needsUpdate = true;
    geometry.computeVertexNormals();
    geometry.computeBoundingSphere();
  }

  function applyColors() {
    const c = [0, 0, 0];
    for (let i = 0; i < n; i++) {
      const inMask = state.showMask && mask[i] === 1;
      if (state.useTex && texture) {
        // vertex colour multiplies the texture: white = untouched, reddish = highlighted
        c[0] = 1; c[1] = inMask ? 0.5 : 1; c[2] = inMask ? 0.5 : 1;
      } else {
        heatColor(relief ? relief[i] : -(data.depth[i] - depthMean), inMask, c);
      }
      colors[i * 3] = c[0]; colors[i * 3 + 1] = c[1]; colors[i * 3 + 2] = c[2];
    }
    geometry.attributes.color.needsUpdate = true;
    material.map = state.useTex && texture ? texture : null;
    material.needsUpdate = true;
  }

  function resize() {
    const w = wrap.clientWidth || 300;
    const h = wrap.clientHeight || 300;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    render();
  }

  applyGeometry();
  applyColors();
  resize();

  if (data.texture_url) {
    new THREE.TextureLoader().load(
      data.texture_url,
      (tex) => {
        tex.colorSpace = THREE.SRGBColorSpace;
        texture = tex;
        applyColors();
        render();
      },
      undefined,
      () => {
        state.useTex = false;
        const cb = container.querySelector(`#${uid}-tex`);
        if (cb) { cb.checked = false; cb.disabled = true; }
        applyColors();
        render();
      },
    );
  }

  controls.addEventListener('change', render);
  const ro = new ResizeObserver(() => resize());
  ro.observe(wrap);

  // ---- UI wiring ----
  const $ = (sel) => container.querySelector(sel);
  $(`#${uid}-mode`).value = state.mode;
  $(`#${uid}-mode`).addEventListener('change', (e) => { state.mode = e.target.value; applyGeometry(); applyColors(); render(); });
  $(`#${uid}-exag`).addEventListener('input', (e) => {
    state.exag = Number(e.target.value);
    $(`#${uid}-exag-v`).textContent = `${state.exag}×`;
    applyGeometry();
    render();
  });
  $(`#${uid}-tex`).addEventListener('change', (e) => { state.useTex = e.target.checked; applyColors(); render(); });
  $(`#${uid}-mask`).addEventListener('change', (e) => { state.showMask = e.target.checked; applyColors(); render(); });
  $(`#${uid}-reset`).addEventListener('click', () => {
    camera.position.copy(home);
    controls.target.set(0, 0, 0);
    controls.update();
    render();
  });

  return {
    dispose() {
      ro.disconnect();
      controls.dispose();
      geometry.dispose();
      material.dispose();
      if (texture) texture.dispose();
      renderer.dispose();
      container.innerHTML = '';
    },
  };
}
