// Multi-view 3D model of a pothole / open manhole, fused from several citizens' photos taken at
// different angles (API_V3 §1). Data: GET /api/tickets/{id}/mv3d
//   points  [x, y, z, ...] metres in the road-plane frame: z UP, road surface z = 0, hole near the origin
//   colors  [r, g, b, ...] 0..255 (photo colours)
//   hole    [0/1, ...]     1 = point inside the detected hole
//   cameras [{report_id, position, look, up, fov_deg, thumb_url}]
// The scene keeps that frame and sets camera.up = +Z, so the model renders upright.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { api, escapeHtml, gradientColor } from '/static/common.js';

const isNum = (v) => v !== null && v !== undefined && v !== '' && !Number.isNaN(Number(v));
function nice(v) {
  if (!isNum(v)) return '–';
  const n = Number(v);
  return Math.abs(n) < 10 ? String(Math.round(n * 10) / 10) : String(Math.round(n));
}
function area(v) {
  if (!isNum(v)) return '–';
  return Math.abs(Number(v)) < 1 ? Number(v).toFixed(2) : nice(v);
}
function rng(r, fmt = nice) {
  return Array.isArray(r) && r.length === 2 && isNum(r[0]) && isNum(r[1]) ? `${fmt(r[0])}–${fmt(r[1])}` : '';
}

const CONF_BADGE = { high: 'ok', medium: 'review', low: 'unverified' };

/** One-line headline: "≈ 10 cm deep · 0.36 m² · ≈ 19 L → ~43 kg cold mix" */
export function mvHeadline(s) {
  if (!s) return '';
  const d = s.depth_cm || {};
  const a = s.area_m2 || {};
  const v = s.volume_l || {};
  return [
    isNum(d.max) ? `≈ ${nice(d.max)} cm deep` : '',
    isNum(a.value) ? `${area(a.value)} m²` : '',
    isNum(v.value) ? `≈ ${nice(v.value)} L` + (isNum(s.cold_mix_kg) ? ` → ~${nice(s.cold_mix_kg)} kg cold mix` : '') : '',
  ].filter(Boolean).join(' · ');
}

/** Full measurement summary of a multi-view model (TicketSummary.mv3d / summary). */
export function renderMvSummary(s, { reportId = null } = {}) {
  if (!s) return '<p class="muted">No 3D model.</p>';
  const d = s.depth_cm || {};
  const a = s.area_m2 || {};
  const v = s.volume_l || {};
  const size = Array.isArray(s.size_m) && s.size_m.length === 2 ? `${nice(s.size_m[0])} m × ${nice(s.size_m[1])} m` : '–';
  const notes = (s.notes || []).map((n) => `<li>${escapeHtml(n)}</li>`).join('');
  const rejected = (s.rejected_views || []).map((r) => `<li><b>#${escapeHtml(r.report_id)}</b> — ${escapeHtml(r.reason || 'not used')}</li>`).join('');
  const perView = (s.per_view || []).map((p) => `<tr${reportId !== null && Number(p.report_id) === Number(reportId) ? ' class="mine"' : ''}>
      <td>#${escapeHtml(p.report_id)}</td><td>${escapeHtml(nice(p.depth_max_cm))} cm</td><td>${escapeHtml(area(p.area_m2))} m²</td></tr>`).join('');
  const agree = isNum(s.spread_cm) ? `angles agree within ±${nice(s.spread_cm)} cm` : '';
  return `<div class="metric mv-summary">
      <div class="metric-head">🧊 ${escapeHtml(mvHeadline(s) || 'Measurements unavailable')}</div>
      <dl class="kv">
        <dt>Depth</dt><dd>${isNum(d.mean) || isNum(d.max) ? `mean ${nice(d.mean)} cm · max ${nice(d.max)} cm${rng(d.range) ? ` <span class="muted">(range ${rng(d.range)} cm)</span>` : ''}` : '–'}</dd>
        <dt>Area</dt><dd>${isNum(a.value) ? `${area(a.value)} m²${rng(a.range, area) ? ` <span class="muted">(${rng(a.range, area)})</span>` : ''}` : '–'}</dd>
        <dt>Size</dt><dd>${size}</dd>
        <dt>Volume</dt><dd>${isNum(v.value) ? `${nice(v.value)} L${rng(v.range) ? ` <span class="muted">(${rng(v.range)})</span>` : ''}` : '–'}</dd>
        <dt>Cold mix</dt><dd>${isNum(s.cold_mix_kg) ? `~${nice(s.cold_mix_kg)} kg` : '–'}</dd>
        <dt>Angles</dt><dd><b>${escapeHtml(isNum(s.views_used) ? s.views_used : '–')}</b> of ${escapeHtml(isNum(s.views_total) ? s.views_total : '–')} photos used${isNum(s.points) ? ` <span class="muted">· ${Number(s.points).toLocaleString()} points</span>` : ''}</dd>
        <dt>Agreement</dt><dd>${agree ? escapeHtml(agree) : '–'}</dd>
        <dt>Confidence</dt><dd><span class="badge ${CONF_BADGE[s.confidence] || 'unverified'}">${escapeHtml(s.confidence || '–')}</span>
          ${s.method ? `<span class="muted"> · ${escapeHtml(s.method)}</span>` : ''}</dd>
      </dl>
      ${perView ? `<details class="relative"><summary class="muted">Per-photo estimates</summary>
        <table class="mini-table"><thead><tr><th>Photo</th><th>Max depth</th><th>Area</th></tr></thead><tbody>${perView}</tbody></table></details>` : ''}
      ${rejected ? `<div class="mv-rejected"><b>Not used:</b><ul class="flag-list">${rejected}</ul></div>` : ''}
      ${notes ? `<ul class="flag-list muted assumptions">${notes}</ul>` : ''}
    </div>`;
}

/**
 * Status line for TicketSummary.mv3d (anything but `done` → a sentence; `done` → the headline).
 * Returns '' when there is no model for this ticket.
 */
export function mvStatusHtml(mv) {
  if (!mv) return '';
  const n = isNum(mv.views_total) ? Number(mv.views_total) : null;
  switch (mv.status) {
    case 'queued':
    case 'running':
      return `<p class="muted mv-status"><span class="spinner"></span> Building 3D model from ${n !== null ? n : 'several'} angle${n === 1 ? '' : 's'}…</p>`;
    case 'insufficient':
      return `<div class="alert info mv-status">📐 <b>Need at least 2 matching photos</b> of the hole from different angles to build the 3D model${n !== null ? ` (have ${n} so far)` : ''}.
        ${(mv.rejected_views || []).length ? `<ul class="flag-list">${mv.rejected_views.map((r) => `<li>#${escapeHtml(r.report_id)}: ${escapeHtml(r.reason || '')}</li>`).join('')}</ul>` : ''}</div>`;
    case 'failed':
      return `<div class="alert warn mv-status">3D model failed: ${escapeHtml((mv.notes && mv.notes[0]) || mv.reason || 'unknown reason')}</div>`;
    case 'done':
      return `<p class="mv-status"><b>🧊 3D model from ${escapeHtml(mv.views_used ?? n ?? '–')} angles</b> · ${escapeHtml(mvHeadline(mv))}</p>`;
    default:
      return '';
  }
}

function webglAvailable() {
  try {
    const c = document.createElement('canvas');
    return !!(window.WebGLRenderingContext && (c.getContext('webgl2') || c.getContext('webgl')));
  } catch {
    return false;
  }
}

function hexToRgb01(hex) {
  const n = parseInt(String(hex).replace('#', ''), 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}

/** Camera frustum (pyramid + "up" tick) as line segments, in the road frame. */
function frustumSegments(cam, length) {
  const P = new THREE.Vector3().fromArray(cam.position);
  const L = new THREE.Vector3().fromArray(cam.look).normalize();
  const U0 = new THREE.Vector3().fromArray(cam.up || [0, 0, 1]);
  const R = new THREE.Vector3().crossVectors(L, U0);
  if (R.lengthSq() < 1e-8) R.set(1, 0, 0);
  R.normalize();
  const U = new THREE.Vector3().crossVectors(R, L).normalize();
  const fov = THREE.MathUtils.degToRad(isNum(cam.fov_deg) ? Number(cam.fov_deg) : 62);
  const hw = Math.tan(fov / 2) * length;    // horizontal half-width
  const hh = hw * 0.75;                      // 4:3
  const C = P.clone().addScaledVector(L, length);
  const corner = (sx, sy) => C.clone().addScaledVector(R, sx * hw).addScaledVector(U, sy * hh);
  const c = [corner(-1, -1), corner(1, -1), corner(1, 1), corner(-1, 1)];
  const seg = [];
  for (const k of c) seg.push(P, k);
  for (let i = 0; i < 4; i++) seg.push(c[i], c[(i + 1) % 4]);
  // small triangle on the top edge marks the camera's "up"
  const top = C.clone().addScaledVector(U, hh * 1.45);
  seg.push(c[3], top, top, c[2]);
  return seg;
}

/**
 * Mount the multi-view 3D model of ticket `ticketId` into `container`. Returns { dispose() }.
 * Shows the server's message instead when the model is not ready (409) or missing.
 */
export async function mountMultiView(container, ticketId) {
  container.innerHTML = '<p class="muted"><span class="spinner"></span> Loading the 3D model…</p>';
  let data;
  try {
    data = await api(`/api/tickets/${encodeURIComponent(ticketId)}/mv3d`);
  } catch (e) {
    container.innerHTML = `<div class="alert ${e.status === 409 ? 'info' : 'error'}">3D model ${e.status === 409 ? 'not ready yet' : 'unavailable'}: ${escapeHtml(e.message)}</div>`;
    return { dispose() {} };
  }
  const pts = Array.isArray(data.points) ? data.points : [];
  const n = Math.floor(pts.length / 3);
  if (!n) {
    container.innerHTML = `<div class="alert error">The 3D model has no points.</div>${renderMvSummary(data.summary)}`;
    return { dispose() {} };
  }
  const cols = Array.isArray(data.colors) && data.colors.length >= n * 3 ? data.colors : null;
  const hole = Array.isArray(data.hole) && data.hole.length >= n ? data.hole : null;
  const cams = Array.isArray(data.cameras) ? data.cameras : [];
  const s = data.summary || {};

  const uid = 'mv' + Math.random().toString(36).slice(2, 8);
  container.innerHTML = `
    <div class="viewer3d mv3d">
      <div class="canvas-wrap"><div class="cam-labels" aria-hidden="true"></div>
        <span class="hint">Drag to rotate · scroll to zoom · right-drag to pan · grid = 10 cm</span></div>
      <div class="controls">
        <label><input id="${uid}-hole" type="checkbox" ${hole ? 'checked' : 'disabled'}> Highlight hole</label>
        <label><input id="${uid}-cams" type="checkbox" ${cams.length ? 'checked' : 'disabled'}> Show cameras (${cams.length})</label>
        <label for="${uid}-size">Point size <input id="${uid}-size" type="range" min="1" max="10" step="1" value="3"></label>
        <label for="${uid}-exag">Depth × <input id="${uid}-exag" type="range" min="1" max="5" step="1" value="1"> <span id="${uid}-exag-v">1×</span></label>
        <button type="button" class="small secondary" id="${uid}-reset">Reset view</button>
        <span class="mv-legend ${hole ? '' : 'hidden'}" id="${uid}-legend" title="Depth below the road surface">
          <span class="heat-bar mv-bar"></span><small>0 → ${escapeHtml(nice(s.depth_cm && s.depth_cm.max))} cm below road</small></span>
      </div>
      <div class="summary">${renderMvSummary(s)}</div>
    </div>`;
  const wrap = container.querySelector('.canvas-wrap');
  const labelsBox = container.querySelector('.cam-labels');
  if (!webglAvailable()) {
    wrap.innerHTML = '<div class="alert warn" style="margin:1rem">This browser has no WebGL, so the 3D model cannot be drawn. The measurements below are still valid.</div>';
    return { dispose() {} };
  }
  const bar = container.querySelector('.mv-bar');
  if (bar) bar.style.background = `linear-gradient(to right, ${[0.2, 0.36, 0.52, 0.68, 0.84, 1].map((t) => gradientColor(t)).join(', ')})`;

  // ---- data -> buffers ----
  const pos = new Float32Array(n * 3);
  const photo = new Float32Array(n * 3);
  const color = new Float32Array(n * 3);
  let minZ = Infinity;
  const box = new THREE.Box3();
  const v = new THREE.Vector3();
  for (let i = 0; i < n; i++) {
    const x = Number(pts[i * 3]) || 0;
    const y = Number(pts[i * 3 + 1]) || 0;
    const z = Number(pts[i * 3 + 2]) || 0;
    pos[i * 3] = x; pos[i * 3 + 1] = y; pos[i * 3 + 2] = z;
    if (hole && hole[i] === 1 && z < minZ) minZ = z;
    box.expandByPoint(v.set(x, y, z));
    for (let k = 0; k < 3; k++) photo[i * 3 + k] = cols ? (Number(cols[i * 3 + k]) || 0) / 255 : 0.7;
  }
  const maxDepth = Number.isFinite(minZ) && minZ < 0 ? -minZ
    : (isNum(s.depth_cm && s.depth_cm.max) ? Number(s.depth_cm.max) / 100 : 0.1);
  // 256-entry white→red lookup for "depth below road"
  const lut = [];
  for (let k = 0; k < 256; k++) lut.push(hexToRgb01(gradientColor(k / 255)));

  // ---- scene ----
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  wrap.prepend(renderer.domElement);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0f1720);

  const center = box.getCenter(new THREE.Vector3());
  const sizeV = box.getSize(new THREE.Vector3());
  const extent = Math.max(0.5, sizeV.x, sizeV.y);

  const camera = new THREE.PerspectiveCamera(45, 1, 0.01, 200);
  camera.up.set(0, 0, 1);                                 // data is z-up
  const target = new THREE.Vector3(0, 0, 0);
  if (Math.abs(center.x) > extent || Math.abs(center.y) > extent) target.set(center.x, center.y, 0);
  // frame the hole AND the citizens' cameras around it (the point of the view is "seen from N angles")
  let reach = extent / 2;
  for (const c of cams) {
    if (Array.isArray(c.position)) reach = Math.max(reach, new THREE.Vector3().fromArray(c.position).distanceTo(target));
  }
  reach = Math.min(reach, extent * 4);
  // look from the widest gap between the citizens' cameras, so no frustum sits in front of the hole
  const camAz = cams.filter((c) => Array.isArray(c.position))
    .map((c) => Math.atan2(c.position[1] - target.y, c.position[0] - target.x));
  let homeAz = -Math.PI / 2 + 0.35;                        // default: from the south, slightly east
  if (camAz.length) {
    let best = -1;
    for (let k = 0; k < 72; k++) {
      const az = -Math.PI + (k * Math.PI) / 36;
      const gap = Math.min(...camAz.map((a) => Math.abs(Math.atan2(Math.sin(az - a), Math.cos(az - a)))));
      if (gap > best) { best = gap; homeAz = az; }
    }
  }
  const horiz = reach * 1.65;
  const home = new THREE.Vector3(target.x + horiz * Math.cos(homeAz), target.y + horiz * Math.sin(homeAz), reach * 1.25);
  camera.position.copy(home);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.copy(target);
  controls.enableDamping = false;
  controls.update();

  // grid on the road plane (GridHelper lives in XZ; rotate it into XY). 10 cm cells.
  const gridSize = Math.min(20, Math.max(1, Math.ceil(extent * 1.3 * 10) / 10));
  const divisions = Math.max(2, Math.round(gridSize / 0.1));
  const grid = new THREE.GridHelper(gridSize, divisions, 0x5d7690, 0x2b3a4a);  // centre lines + 10 cm cells
  grid.rotation.x = Math.PI / 2;
  grid.position.set(target.x, target.y, -0.001);
  grid.material.transparent = true;
  grid.material.opacity = 0.55;
  scene.add(grid);

  const cloud = new THREE.Group();
  scene.add(cloud);
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  geometry.setAttribute('color', new THREE.BufferAttribute(color, 3));
  geometry.computeBoundingSphere();
  // spacing-aware default size: ~1.4 x the mean distance between points on the road
  const baseSize = Math.max(0.004, Math.min(0.05, 1.4 * Math.sqrt((sizeV.x * sizeV.y || 1) / n)));
  const material = new THREE.PointsMaterial({ size: baseSize, vertexColors: true, sizeAttenuation: true });
  const points = new THREE.Points(geometry, material);
  cloud.add(points);

  // cameras (frustums) + HTML labels
  const camGroup = new THREE.Group();
  scene.add(camGroup);
  const frustLen = Math.max(0.15, extent * 0.12);
  const segs = [];
  for (const c of cams) {
    if (!Array.isArray(c.position) || !Array.isArray(c.look)) continue;
    segs.push(...frustumSegments(c, frustLen));
  }
  let camGeom = null;
  let camMat = null;
  if (segs.length) {
    camGeom = new THREE.BufferGeometry().setFromPoints(segs);
    camMat = new THREE.LineBasicMaterial({ color: 0x7fd1ff });
    camGroup.add(new THREE.LineSegments(camGeom, camMat));
  }
  // dotted sight lines from each camera to the hole centre
  let sightGeom = null;
  let sightMat = null;
  const sight = [];
  for (const c of cams) {
    if (!Array.isArray(c.position)) continue;
    sight.push(new THREE.Vector3().fromArray(c.position), target.clone());
  }
  if (sight.length) {
    sightGeom = new THREE.BufferGeometry().setFromPoints(sight);
    sightMat = new THREE.LineDashedMaterial({ color: 0x4f8fb8, dashSize: 0.05, gapSize: 0.05, transparent: true, opacity: 0.6 });
    const line = new THREE.LineSegments(sightGeom, sightMat);
    line.computeLineDistances();
    camGroup.add(line);
  }
  const labels = cams.filter((c) => Array.isArray(c.position)).map((c) => {
    const el = document.createElement('span');
    el.className = 'cam-label';
    el.textContent = `#${c.report_id}`;
    labelsBox.appendChild(el);
    return { el, p: new THREE.Vector3().fromArray(c.position) };
  });

  const st = { hole: !!hole, cams: cams.length > 0, size: 3, exag: 1 };
  const tmp = new THREE.Vector3();

  function applyColors() {
    for (let i = 0; i < n; i++) {
      if (st.hole && hole && hole[i] === 1) {
        // shallow rim starts at pale pink (not pure white) so the hole stands out from the grey road
        const t = 0.2 + 0.8 * Math.max(0, Math.min(1, -pos[i * 3 + 2] / maxDepth));
        const c = lut[Math.round(t * 255)];
        color[i * 3] = c[0]; color[i * 3 + 1] = c[1]; color[i * 3 + 2] = c[2];
      } else {
        color[i * 3] = photo[i * 3]; color[i * 3 + 1] = photo[i * 3 + 1]; color[i * 3 + 2] = photo[i * 3 + 2];
      }
    }
    geometry.attributes.color.needsUpdate = true;
  }

  function placeLabels() {
    const w = wrap.clientWidth;
    const h = wrap.clientHeight;
    for (const l of labels) {
      if (!st.cams) { l.el.style.display = 'none'; continue; }
      tmp.copy(l.p).project(camera);
      const visible = tmp.z < 1 && tmp.z > -1 && Math.abs(tmp.x) <= 1.05 && Math.abs(tmp.y) <= 1.05;
      l.el.style.display = visible ? '' : 'none';
      if (visible) {
        l.el.style.left = `${((tmp.x + 1) / 2) * w}px`;
        l.el.style.top = `${((1 - tmp.y) / 2) * h}px`;
      }
    }
  }

  function render() {
    renderer.render(scene, camera);
    placeLabels();
  }

  function resize() {
    const w = wrap.clientWidth || 300;
    const h = wrap.clientHeight || 300;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    render();
  }

  applyColors();
  resize();
  controls.addEventListener('change', render);
  const ro = new ResizeObserver(() => resize());
  ro.observe(wrap);

  const $ = (sel) => container.querySelector(sel);
  $(`#${uid}-hole`).addEventListener('change', (e) => {
    st.hole = e.target.checked;
    $(`#${uid}-legend`).classList.toggle('hidden', !st.hole);
    applyColors();
    render();
  });
  $(`#${uid}-cams`).addEventListener('change', (e) => { st.cams = e.target.checked; camGroup.visible = st.cams; render(); });
  $(`#${uid}-size`).addEventListener('input', (e) => { st.size = Number(e.target.value); material.size = baseSize * (st.size / 3); render(); });
  $(`#${uid}-exag`).addEventListener('input', (e) => {
    st.exag = Number(e.target.value);
    $(`#${uid}-exag-v`).textContent = `${st.exag}×`;
    cloud.scale.set(1, 1, st.exag);                    // exaggerates the hole only; cameras stay true to scale
    render();
  });
  $(`#${uid}-reset`).addEventListener('click', () => {
    camera.position.copy(home);
    controls.target.copy(target);
    controls.update();
    render();
  });

  return {
    dispose() {
      ro.disconnect();
      controls.dispose();
      geometry.dispose();
      material.dispose();
      if (camGeom) camGeom.dispose();
      if (camMat) camMat.dispose();
      if (sightGeom) sightGeom.dispose();
      if (sightMat) sightMat.dispose();
      grid.geometry.dispose();
      grid.material.dispose();
      renderer.dispose();
      container.innerHTML = '';
    },
  };
}
