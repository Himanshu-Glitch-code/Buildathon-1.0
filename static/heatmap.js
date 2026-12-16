// Shared density heatmap (API_V2 §7): white = few reports, red = many. Used by the officer
// "Priority & heatmap" tab and the public map. Colours come from the server (cell.color); every
// cell also prints its number, and labels are hidden when the cell is too small on screen to read.
import { escapeHtml, catInfo, gradientColor, textColorFor } from '/static/common.js';

const MIN_LABEL_PX = 24;        // a cell this wide on screen gets its number
const MIN_STRONG_LABEL_PX = 13; // smaller cells only show the number when they are hot (intensity >= 0.5)

export const SCOPES = [
  ['active', 'Active issues'], ['7d', 'Last 7 days'], ['30d', 'Last 30 days'], ['all', 'All time'],
];
export const METRICS = [['reports', 'Reports'], ['tickets', 'Tickets']];
export const CELL_SIZES = [100, 200, 500];

/** Query string for GET /api/heatmap from a {scope, metric, cell_m, category} object. */
export function heatQuery(o) {
  const p = new URLSearchParams({
    cell_m: String(o.cell_m || 200), scope: o.scope || 'active', metric: o.metric || 'reports', category: o.category || 'all',
  });
  return `/api/heatmap?${p.toString()}`;
}

function fmtNum(n) {
  const x = Number(n);
  if (!Number.isFinite(x)) return '–';
  return x >= 100 ? Math.round(x).toLocaleString() : (Math.round(x * 10) / 10).toLocaleString();
}

function cellPopup(c, res, meta) {
  const cat = c.top_category ? catInfo(meta, c.top_category) : null;
  const unit = res.metric === 'tickets' ? 'tickets' : 'reports';
  return `<div class="popup heat-popup">
    <div class="heat-pop-num"><b>${escapeHtml(c.count)}</b> ${unit} in this ${escapeHtml(res.cell_m)} m cell</div>
    <dl class="kv">
      <dt>Reports</dt><dd>${escapeHtml(c.reports)}</dd>
      <dt>Tickets</dt><dd>${escapeHtml(c.tickets)}</dd>
      <dt>Danger</dt><dd>${c.danger ? `<b style="color:var(--danger)">${escapeHtml(c.danger)}</b>` : '0'}</dd>
      <dt>Density</dt><dd>${escapeHtml(fmtNum(c.density_km2))} /km²</dd>
      ${cat ? `<dt>Mostly</dt><dd>${escapeHtml(cat.icon || '')} ${escapeHtml(cat.label)}</dd>` : ''}
    </dl></div>`;
}

/**
 * Heat layer on a Leaflet map. Cells go in pane `${pane}` and their numbers in `${pane}-labels`,
 * both below the overlay pane (400) so ticket markers stay on top and clickable.
 */
export function createHeatLayer(map, { pane = 'heat', zIndex = 330 } = {}) {
  if (!map.getPane(pane)) {
    map.createPane(pane);
    map.getPane(pane).style.zIndex = String(zIndex);
  }
  const labelPane = `${pane}-labels`;
  if (!map.getPane(labelPane)) {
    map.createPane(labelPane);
    map.getPane(labelPane).style.zIndex = String(zIndex + 5);
    map.getPane(labelPane).style.pointerEvents = 'none';
  }
  const cells = L.layerGroup().addTo(map);
  const labels = L.layerGroup().addTo(map);
  let last = null;
  let items = [];   // [{cell, marker}]

  function cellPx(c) {
    const a = map.latLngToContainerPoint(c.bounds[0]);
    const b = map.latLngToContainerPoint(c.bounds[1]);
    return Math.min(Math.abs(b.x - a.x), Math.abs(b.y - a.y));
  }

  function updateLabels() {
    for (const it of items) {
      const px = cellPx(it.cell);
      const show = px >= MIN_LABEL_PX || (px >= MIN_STRONG_LABEL_PX && (it.cell.intensity || 0) >= 0.5);
      const el = it.marker.getElement();
      if (el) {
        el.style.display = show ? '' : 'none';
        el.firstElementChild && (el.firstElementChild.style.fontSize = `${Math.max(10, Math.min(16, px / 2.6))}px`);
      }
    }
  }
  map.on('zoomend', updateLabels);

  function render(res, meta) {
    last = res;
    cells.clearLayers();
    labels.clearLayers();
    items = [];
    const grad = meta && meta.gradient;
    for (const c of (res && res.cells) || []) {
      if (!c.bounds) continue;
      const fill = c.color || gradientColor(c.intensity || 0, grad);
      L.rectangle(c.bounds, {
        pane, color: '#999', weight: 0.5, opacity: 0.9, fillColor: fill, fillOpacity: 0.75,
      }).bindTooltip(`${c.count} ${res.metric === 'tickets' ? 'ticket' : 'report'}${c.count === 1 ? '' : 's'} · ${fmtNum(c.density_km2)} /km²`, { sticky: true })
        .bindPopup(cellPopup(c, res, meta), { maxWidth: 240 })
        .addTo(cells);
      const marker = L.marker([c.lat, c.lng], {
        pane: labelPane,
        interactive: false,
        keyboard: false,
        icon: L.divIcon({
          className: 'heat-label',
          html: `<span style="color:${textColorFor(fill)}">${escapeHtml(c.count)}</span>`,
          iconSize: null,
        }),
      }).addTo(labels);
      items.push({ cell: c, marker });
    }
    updateLabels();
  }

  function clear() {
    last = null;
    items = [];
    cells.clearLayers();
    labels.clearLayers();
  }

  /** LatLngBounds of all cells, or null. */
  function bounds() {
    if (!last || !last.cells || !last.cells.length) return null;
    return L.latLngBounds(last.cells.flatMap((c) => c.bounds));
  }

  return { render, clear, bounds, get data() { return last; } };
}

/** Legend HTML: gradient bar from res.legend (values under the stops) + max / total / cell size. */
export function heatLegendHtml(res, meta) {
  if (!res) return '';
  const unit = res.metric === 'tickets' ? 'Tickets' : 'Reports';
  const stops = (res.legend && res.legend.length) ? res.legend
    : ((meta && meta.gradient) || []).map((g) => ({ value: Math.round((res.max || 0) * g.t), color: g.color }));
  const css = stops.map((s, i) => `${s.color} ${Math.round((i / Math.max(1, stops.length - 1)) * 100)}%`).join(', ');
  const ticks = stops.map((s) => `<span>${escapeHtml(s.value)}</span>`).join('');
  return `<div class="heat-legend">
    <div class="heat-legend-title">${unit} per cell <span class="muted">(white = low, red = high)</span></div>
    <div class="heat-bar" style="background:linear-gradient(to right, ${css})"></div>
    <div class="heat-ticks">${ticks}</div>
    <div class="muted heat-meta">max ${escapeHtml(res.max ?? 0)} · total ${escapeHtml(res.total ?? 0)} · cell ${escapeHtml(res.cell_m)} m</div>
  </div>`;
}

/** Fill a <select> from [[value, label], ...] and select `current`. */
export function fillSelect(sel, options, current) {
  sel.innerHTML = options.map(([v, l]) => `<option value="${escapeHtml(v)}" ${String(v) === String(current) ? 'selected' : ''}>${escapeHtml(l)}</option>`).join('');
}
