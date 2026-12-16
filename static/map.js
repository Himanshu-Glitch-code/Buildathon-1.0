// Public map: every non-hidden ticket, coloured by category, sized by report count.
import {
  api, getMeta, escapeHtml, timeAgo, fmtCountdown, slaClass, catInfo, catBadge, statusPill, osmLayer, store,
  gradientColor, textColorFor,
} from '/static/common.js';
import {
  createHeatLayer, heatLegendHtml, heatQuery, fillSelect, SCOPES, METRICS, CELL_SIZES,
} from '/static/heatmap.js';

const REFRESH_MS = 15000;
const ACTIVE = new Set(['open', 'acknowledged', 'in_progress']);

let meta;
let map;
let layer;          // markers
let hsLayer;        // predicted hotspot cells (drawn under the markers)
let pulseLayer;     // danger rings (non-interactive, drawn under the circles)
let heat;           // white → red density cells (own panes, under everything else)
let heatLegend;     // legend control, shown only while the heatmap is on
let heatLegendOn = false;
const markersById = new Map();
let priTickets = [];
let tickets = [];
let fetchedAt = Date.now();
let openTicketId = null;
let firstFit = true;
const hiddenCats = new Set(JSON.parse(store.get('ct_map_hidden_cats') || '[]'));

function markerRadius(count) {
  return Math.min(26, 7 + 4 * Math.log2(1 + (count || 1)));
}

function liveRemaining(t) {
  if (t.sla_remaining_s === null || t.sla_remaining_s === undefined) return null;
  return t.sla_remaining_s - (Date.now() - fetchedAt) / 1000;
}

function popupHtml(t) {
  const c = catInfo(meta, t.category);
  const active = ACTIVE.has(t.status);
  const rem = liveRemaining(t);
  const cover = t.cover_thumb_url || t.cover_url;
  let photos = cover ? `<img src="${escapeHtml(cover)}" alt="Photo of ${escapeHtml(c.label)}" loading="lazy">` : '';
  if (t.after_url) {
    photos = `<div class="ba">
      <figure>${cover ? `<img src="${escapeHtml(cover)}" alt="Before">` : ''}<figcaption>Before</figcaption></figure>
      <figure><img src="${escapeHtml(t.after_url)}" alt="After repair"><figcaption>After</figcaption></figure>
    </div>`;
  }
  return `<div class="popup">
    ${photos}
    <div class="row" style="gap:.3rem;margin-bottom:.25rem">${catBadge(meta, t.category)} ${statusPill(t.status)}
      ${t.danger && active ? '<span class="badge danger">Danger to life</span>' : ''}</div>
    <div><b>${escapeHtml(t.report_count)}</b> citizen report${t.report_count === 1 ? '' : 's'} · ticket #${escapeHtml(t.id)}</div>
    <div class="muted">Reported ${escapeHtml(timeAgo(t.created_at))}${t.ward_name ? ` · ${escapeHtml(t.ward_name)}` : ''}</div>
    ${active ? `<div class="${slaClass(rem, t.sla_hours)}">SLA: ${escapeHtml(fmtCountdown(rem))}</div>` : ''}
    ${mvLine(t)}
    ${t.status === 'resolved' && t.closure_verified === true ? '<div class="closure-line ok">Closure verified ✓ <small class="muted">(after photo checked at the spot)</small></div>' : ''}
    ${t.status === 'resolved' && t.closure_verified === false ? `<div class="closure-line warn">Closure approved by supervisor without photo proof${t.closure && t.closure.approved_by ? ` <small class="muted">(${escapeHtml(t.closure.approved_by)})</small>` : ''}</div>` : ''}
    <a href="/report" style="font-size:.8rem">Seeing this too? Report it — we will merge it.</a>
  </div>`;
}

/** "3D model from N angles" + View 3D button (API_V3 §1); wired in the popupopen handler. */
function mvLine(t) {
  const mv = t.mv3d;
  if (!mv) return '';
  if (mv.status === 'done') {
    const cm = mv.depth_cm && mv.depth_cm.max;
    const a = mv.area_m2 && mv.area_m2.value;
    return `<div class="mv-line">🧊 <b>3D model from ${escapeHtml(mv.views_used ?? mv.views_total ?? '?')} angles</b>
      ${cm !== null && cm !== undefined ? `<small class="muted">≈ ${escapeHtml(Math.round(cm))} cm deep${a !== null && a !== undefined ? `, ${escapeHtml(Number(a).toFixed(2))} m²` : ''}</small>` : ''}
      <button type="button" class="small secondary" data-mv3d="${escapeHtml(t.id)}">View 3D</button></div>`;
  }
  if (mv.status === 'queued' || mv.status === 'running') return '<div class="mv-line muted">🧊 3D model building…</div>';
  if (mv.status === 'insufficient') return '<div class="mv-line muted">🧊 One more photo from another angle would give a 3D model.</div>';
  return '';
}

/** Minimal modal for the 3D viewer (same markup/styles as the officer page). */
function openModal(title, bodyHtml) {
  const root = document.getElementById('modal-root');
  root.innerHTML = `
    <div class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="modal-title">
      <div class="modal wide">
        <div class="modal-head"><h2 id="modal-title">${escapeHtml(title)}</h2>
          <button type="button" class="ghost" data-close aria-label="Close">✕</button></div>
        <div class="modal-body">${bodyHtml}</div>
      </div>
    </div>`;
  const backdrop = root.firstElementChild;
  let onClose = null;
  const close = () => {
    if (onClose) onClose();
    root.innerHTML = '';
    document.removeEventListener('keydown', onKey);
  };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  document.addEventListener('keydown', onKey);
  backdrop.addEventListener('click', (e) => { if (e.target === backdrop || e.target.closest('[data-close]')) close(); });
  backdrop.querySelector('[data-close]').focus();
  return { el: backdrop, close, setOnClose: (fn) => { onClose = fn; } };
}

async function openMv3d(ticketId) {
  const m = openModal(`3D model — ticket #${ticketId}`, '<div id="mv3d-host"></div>');
  try {
    const mod = await import('/static/mv3d.js');
    const viewer = await mod.mountMultiView(m.el.querySelector('#mv3d-host'), ticketId);
    m.setOnClose(() => viewer.dispose());
  } catch (e) {
    m.el.querySelector('#mv3d-host').innerHTML = `<div class="alert error">3D viewer failed to load: ${escapeHtml(e.message)}</div>`;
  }
}

function passesFilter(t) {
  const sel = document.getElementById('status-filter').value;
  if (hiddenCats.has(t.category)) return false;
  if (sel === 'active') return ACTIVE.has(t.status);
  if (sel === 'resolved') return t.status === 'resolved';
  return t.status !== 'rejected';
}

function draw() {
  layer.clearLayers();
  pulseLayer.clearLayers();
  const shown = tickets.filter(passesFilter);
  const byId = markersById;
  byId.clear();
  for (const t of shown) {
    if (t.lat === null || t.lng === null || t.lat === undefined) continue;
    const c = catInfo(meta, t.category);
    const resolved = t.status === 'resolved';
    if (t.danger && ACTIVE.has(t.status)) {
      L.marker([t.lat, t.lng], {
        icon: L.divIcon({ className: 'pulse-ring', html: '<span></span>', iconSize: [22, 22] }),
        interactive: false,
        keyboard: false,
      }).addTo(pulseLayer);
    }
    const m = L.circleMarker([t.lat, t.lng], {
      radius: markerRadius(t.report_count),
      color: resolved ? '#1e7d3c' : (t.danger ? '#d7263d' : '#ffffff'),
      weight: resolved ? 3 : 2,
      fillColor: c.color || '#607d8b',
      fillOpacity: resolved ? 0.3 : 0.85,
      opacity: resolved ? 0.8 : 1,
    }).addTo(layer);
    m.bindPopup(() => popupHtml(t), { maxWidth: 280 });
    m.bindTooltip(`${c.icon || ''} ${c.label} · ${t.report_count} report${t.report_count === 1 ? '' : 's'}`);
    m.on('popupopen', () => { openTicketId = t.id; });
    m.on('popupclose', () => { if (openTicketId === t.id) openTicketId = null; });
    byId.set(t.id, m);
  }
  if (openTicketId !== null && byId.has(openTicketId)) byId.get(openTicketId).openPopup();
  if (firstFit && shown.length) {
    const pts = shown.filter((t) => t.lat !== null && t.lat !== undefined).map((t) => [t.lat, t.lng]);
    if (pts.length) map.fitBounds(pts, { padding: [40, 40], maxZoom: 17 });
    firstFit = false;
  }
}

function renderStats(stats, list) {
  const el = document.getElementById('stats');
  const s = stats || {};
  const active = s.active ?? list.filter((t) => ACTIVE.has(t.status)).length;
  const danger = s.danger_active ?? list.filter((t) => t.danger && ACTIVE.has(t.status)).length;
  const resolved = list.filter((t) => t.status === 'resolved').length;
  const parts = [
    `<span><b>${escapeHtml(active)}</b> active</span>`,
    `<span><b style="color:var(--danger)">${escapeHtml(danger)}</b> danger to life</span>`,
    `<span><b>${escapeHtml(resolved)}</b> resolved</span>`,
  ];
  if (s.duplicates_merged !== undefined) parts.push(`<span><b>${escapeHtml(s.duplicates_merged)}</b> duplicate reports merged</span>`);
  if (s.reports_total !== undefined) parts.push(`<span><b>${escapeHtml(s.reports_total)}</b> reports</span>`);
  el.innerHTML = parts.join('');
}

async function refresh() {
  if (document.getElementById('heat-toggle').checked) loadHeat();
  if (!document.getElementById('pri-panel').classList.contains('hidden')) loadPriority();
  try {
    const res = await api('/api/public/tickets?status=all');
    tickets = Array.isArray(res) ? res : (res.tickets || []);
    fetchedAt = Date.now();
    renderStats(Array.isArray(res) ? null : res.stats, tickets);
    draw();
  } catch (e) {
    document.getElementById('stats').textContent = `Could not load tickets: ${e.message}`;
  }
}

function buildFilters() {
  const box = document.getElementById('cat-filters');
  box.innerHTML = Object.entries(meta.categories || {}).map(([key, c]) => `
    <label title="${escapeHtml(c.label)}">
      <input type="checkbox" data-cat="${escapeHtml(key)}" ${hiddenCats.has(key) ? '' : 'checked'}>
      <span aria-hidden="true">${escapeHtml(c.icon || '')}</span><span class="sr-only">${escapeHtml(c.label)}</span>
    </label>`).join('');
  box.addEventListener('change', (e) => {
    const key = e.target.dataset.cat;
    if (!key) return;
    if (e.target.checked) hiddenCats.delete(key); else hiddenCats.add(key);
    store.set('ct_map_hidden_cats', JSON.stringify([...hiddenCats]));
    draw();
  });
  document.getElementById('status-filter').addEventListener('change', draw);
}

function addLegend() {
  const legend = L.control({ position: 'bottomright' });
  legend.onAdd = () => {
    const div = L.DomUtil.create('div', 'legend');
    div.innerHTML = Object.values(meta.categories || {})
      .map((c) => `<div><i style="background:${escapeHtml(c.color)}"></i>${escapeHtml(c.icon || '')} ${escapeHtml(c.label)}</div>`)
      .join('') +
      '<div class="muted" style="margin-top:.3rem">Bigger circle = more reports<br>Red ring = danger to life<br>Green outline = resolved</div>' +
      '<div class="hs-legend" style="margin-top:.3rem">🔮 Predicted hotspot: ' +
      '<i class="sq" style="background:#d7263d"></i>high <i class="sq" style="background:#e07a00"></i>medium <i class="sq" style="background:#e3b505"></i>low</div>';
    return div;
  };
  legend.addTo(map);
}

// ------------------------------------------------------ predicted hotspots ----

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const LEVEL_COLOR = { high: '#d7263d', medium: '#e07a00', low: '#e3b505' };

function hotspotPopup(h) {
  return `<div class="popup"><b>🔮 ${escapeHtml((h.level || '').toUpperCase())} risk</b> · score ${escapeHtml(Number(h.score || 0).toFixed(1))}
    <p style="margin:.3rem 0">${escapeHtml(h.reason || '')}</p>
    <div class="muted">${escapeHtml(h.tickets)} past ticket(s)${h.recurrences ? ` · ${escapeHtml(h.recurrences)} came back after closure` : ''}${h.last_seen ? ` · last ${escapeHtml(timeAgo(h.last_seen))}` : ''}</div>
    <div class="muted" style="font-size:.75rem;margin-top:.2rem">A prediction from report history, not a live report.</div></div>`;
}

async function loadHotspots() {
  const note = document.getElementById('hs-note');
  hsLayer.clearLayers();
  if (!document.getElementById('hs-toggle').checked) { note.textContent = ''; return; }
  const month = document.getElementById('hs-month').value;
  const cat = document.getElementById('hs-cat').value;
  note.innerHTML = '<span class="spinner"></span>';
  try {
    const res = await api(`/api/hotspots?category=${encodeURIComponent(cat)}&month=${encodeURIComponent(month)}`);
    const spots = res.hotspots || [];
    const radius = (res.cell_m || 150) / 2;
    for (const h of spots) {
      const color = LEVEL_COLOR[h.level] || '#607d8b';
      L.circle([h.lat, h.lng], { pane: 'hotspots', radius, color, weight: 1, dashArray: '4 3', fillColor: color, fillOpacity: 0.22 })
        .bindPopup(hotspotPopup(h), { maxWidth: 260 })
        .bindTooltip(`🔮 ${h.level} risk in ${MONTHS[Number(month) - 1]}`)
        .addTo(hsLayer);
    }
    const sim = res.based_on && res.based_on.simulated > 0;
    note.innerHTML = `${spots.length} hotspot${spots.length === 1 ? '' : 's'} for ${escapeHtml(MONTHS[Number(month) - 1] || '')}` +
      (sim ? ' · <span class="badge unverified" title="Demo data">includes simulated history (demo)</span>' : '');
  } catch (e) {
    note.textContent = `Hotspots unavailable: ${e.message}`;
  }
}

function buildHotspotControls() {
  const toggle = document.getElementById('hs-toggle');
  const month = document.getElementById('hs-month');
  const cat = document.getElementById('hs-cat');
  const next = (new Date().getMonth() + 1) % 12 + 1;
  month.innerHTML = MONTHS.map((n, i) => `<option value="${i + 1}" ${i + 1 === next ? 'selected' : ''}>${n}</option>`).join('');
  for (const [k, c] of Object.entries(meta.categories || {})) {
    const o = document.createElement('option');
    o.value = k;
    o.textContent = `${c.icon || ''} ${c.label}`;
    cat.appendChild(o);
  }
  toggle.checked = store.get('ct_map_hotspots') === '1';
  const sync = () => {
    month.disabled = !toggle.checked;
    cat.disabled = !toggle.checked;
    store.set('ct_map_hotspots', toggle.checked ? '1' : '0');
    loadHotspots();
  };
  toggle.addEventListener('change', sync);
  month.addEventListener('change', loadHotspots);
  cat.addEventListener('change', loadHotspots);
  sync();
}

// ------------------------------------------------------ density heatmap ----

function heatOpts() {
  return {
    scope: document.getElementById('heat-scope').value,
    metric: document.getElementById('heat-metric').value,
    cell_m: Number(document.getElementById('heat-cell').value) || 200,
    category: 'all',
  };
}

async function loadHeat() {
  const on = document.getElementById('heat-toggle').checked;
  if (!on) {
    heat.clear();
    if (heatLegendOn) { heatLegend.remove(); heatLegendOn = false; }
    return;
  }
  try {
    const res = await api(heatQuery(heatOpts()));
    if (!document.getElementById('heat-toggle').checked) return;   // switched off while loading
    heat.render(res, meta);
    if (!heatLegendOn) { heatLegend.addTo(map); heatLegendOn = true; }
    const box = heatLegend.getContainer();
    if (box) box.innerHTML = heatLegendHtml(res, meta);
  } catch (e) {
    document.getElementById('stats').textContent = `Heatmap unavailable: ${e.message}`;
  }
}

function buildHeatControls() {
  const toggle = document.getElementById('heat-toggle');
  const ids = [['heat-scope', 'ct_map_heat_scope'], ['heat-metric', 'ct_map_heat_metric'], ['heat-cell', 'ct_map_heat_cell']];
  fillSelect(document.getElementById('heat-scope'), SCOPES, store.get('ct_map_heat_scope') || 'active');
  fillSelect(document.getElementById('heat-metric'), METRICS, store.get('ct_map_heat_metric') || 'reports');
  fillSelect(document.getElementById('heat-cell'), CELL_SIZES.map((m) => [m, `${m} m cells`]), store.get('ct_map_heat_cell') || 200);
  toggle.checked = store.get('ct_map_heat') === '1';
  const sync = () => {
    for (const [id] of ids) document.getElementById(id).disabled = !toggle.checked;
    store.set('ct_map_heat', toggle.checked ? '1' : '0');
    loadHeat();
  };
  toggle.addEventListener('change', sync);
  for (const [id, key] of ids) {
    document.getElementById(id).addEventListener('change', (e) => { store.set(key, e.target.value); loadHeat(); });
  }
  sync();
}

// ------------------------------------------------------- priority panel ----

function renderPriority() {
  const list = document.getElementById('pri-list');
  if (!priTickets.length) {
    list.innerHTML = '<li class="muted empty">No active issues. 🎉</li>';
    return;
  }
  list.innerHTML = priTickets.map((t, i) => {
    const rank = t.queue_rank ?? i + 1;
    const col = t.priority_color || gradientColor(t.priority_intensity ?? 0, meta.gradient);
    return `<li><button type="button" class="pri-item ${t.danger && ['open', 'acknowledged', 'in_progress'].includes(t.status) ? 'pri-danger' : ''}" data-id="${t.id}"
        aria-label="Rank ${escapeHtml(rank)}: ${escapeHtml(catInfo(meta, t.category).label)}">
      <span class="rank-chip" style="background:${escapeHtml(col)};color:${textColorFor(col)}">${escapeHtml(rank)}</span>
      <span class="pri-body">
        <span class="pri-line">${catBadge(meta, t.category)} <span><b>${escapeHtml(t.report_count)}</b> report${t.report_count === 1 ? '' : 's'}</span> ${statusPill(t.status)}</span>
        <small class="pri-why">${escapeHtml(t.why || '')}</small>
      </span>
    </button></li>`;
  }).join('');
}

async function loadPriority() {
  const err = document.getElementById('pri-error');
  try {
    const res = await api('/api/priority?limit=10');
    priTickets = res.tickets || [];
    err.classList.add('hidden');
    renderPriority();
  } catch (e) {
    err.textContent = `Priority list unavailable: ${e.message}`;
    err.classList.remove('hidden');
  }
}

function focusTicket(id) {
  const t = priTickets.find((x) => x.id === id) || tickets.find((x) => x.id === id);
  if (!t || t.lat === null || t.lat === undefined) return;
  openTicketId = id;
  map.setView([t.lat, t.lng], Math.max(map.getZoom(), 17), { animate: false });
  const m = markersById.get(id);
  if (m) m.openPopup();
  else L.popup({ maxWidth: 280 }).setLatLng([t.lat, t.lng]).setContent(popupHtml(t)).openOn(map);   // filtered out of view
}

function buildPriorityPanel() {
  const panel = document.getElementById('pri-panel');
  const btn = document.getElementById('pri-toggle');
  const set = (open) => {
    panel.classList.toggle('hidden', !open);
    btn.setAttribute('aria-expanded', String(open));
    store.set('ct_map_priority', open ? '1' : '0');
    if (open) loadPriority();
  };
  btn.addEventListener('click', () => set(panel.classList.contains('hidden')));
  document.getElementById('pri-close').addEventListener('click', () => set(false));
  document.getElementById('pri-list').addEventListener('click', (e) => {
    const b = e.target.closest('[data-id]');
    if (b) focusTicket(Number(b.dataset.id));
  });
  set(store.get('ct_map_priority') === '1');
}

async function init() {
  meta = await getMeta();
  const c = meta.map_center || { lat: 12.9345, lng: 77.5345, zoom: 15 };
  map = L.map('map').setView([c.lat, c.lng], c.zoom || 15);
  osmLayer().addTo(map);
  // "View 3D" buttons live inside popups, which Leaflet re-creates: delegate on open
  map.on('popupopen', (e) => {
    const el = e.popup.getElement();
    if (!el) return;
    el.querySelectorAll('[data-mv3d]').forEach((b) => b.addEventListener('click', () => openMv3d(b.dataset.mv3d)));
  });
  // Hotspot cells get their own pane under the ticket markers so they never steal clicks.
  map.createPane('hotspots');
  map.getPane('hotspots').style.zIndex = 350;
  hsLayer = L.layerGroup().addTo(map);
  // Density cells sit below the hotspot (350) and marker panes so tickets stay clickable.
  heat = createHeatLayer(map, { pane: 'heat', zIndex: 330 });
  heatLegend = L.control({ position: 'bottomleft' });
  heatLegend.onAdd = () => L.DomUtil.create('div', 'legend heat-legend-box');
  pulseLayer = L.layerGroup().addTo(map);
  layer = L.layerGroup().addTo(map);
  addLegend();
  buildFilters();
  buildHotspotControls();
  buildHeatControls();
  buildPriorityPanel();
  await refresh();
  setInterval(refresh, REFRESH_MS);
}

init().catch((e) => {
  document.getElementById('stats').textContent = `Map failed to start: ${e.message}`;
});
