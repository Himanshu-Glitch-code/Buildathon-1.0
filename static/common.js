// Shared helpers for all CivicTriage pages (ES module, no framework).

/** Fallback category table, used only if /api/meta cannot be reached. */
const FALLBACK_META = {
  categories: {
    open_manhole: { label: 'Open manhole', danger: true, color: '#d7263d', icon: '⚠️', sla_h: 4, radius_m: 50 },
    live_wire: { label: 'Live / fallen electric wire', danger: true, color: '#ff6b00', icon: '⚡', sla_h: 2, radius_m: 50 },
    waterlogging: { label: 'Waterlogging / flooding', danger: false, color: '#1b6ca8', icon: '🌊', sla_h: 12, radius_m: 75 },
    pothole: { label: 'Pothole', danger: false, color: '#6c4f3d', icon: '🕳️', sla_h: 72, radius_m: 50 },
    fallen_tree: { label: 'Fallen tree / branch', danger: false, color: '#2e7d32', icon: '🌳', sla_h: 12, radius_m: 50 },
    garbage: { label: 'Garbage dump', danger: false, color: '#8d6e00', icon: '🗑️', sla_h: 48, radius_m: 50 },
    streetlight: { label: 'Streetlight not working', danger: false, color: '#7b1fa2', icon: '💡', sla_h: 72, radius_m: 50 },
    other: { label: 'Other / unclear', danger: false, color: '#607d8b', icon: '❓', sla_h: 72, radius_m: 50 },
  },
  statuses: ['open', 'acknowledged', 'in_progress', 'resolved', 'rejected'],
  wards: [],
  map_center: { lat: 12.9345, lng: 77.5345, zoom: 15 },
  thresholds: { fake_suspicious: 30, fake_likely: 60 },
};

// ---------------------------------------------------------- officer auth ----
// The officer token lives in sessionStorage (per tab, gone when the tab closes); in-memory fallback
// when storage is blocked (private mode, sandboxed iframes).
const TOKEN_KEY = 'ct_officer_token';
const memToken = {};

function ssGet(key) {
  try { return window.sessionStorage.getItem(key); } catch { return memToken[key] ?? null; }
}
function ssSet(key, val) {
  try { window.sessionStorage.setItem(key, val); } catch { memToken[key] = val; }
}
function ssDel(key) {
  try { window.sessionStorage.removeItem(key); } catch { /* ignore */ }
  delete memToken[key];
}

/** Officer session: {token, name, ward, expires_at} or null when missing/expired. */
export function getSession() {
  const raw = ssGet(TOKEN_KEY);
  if (!raw) return null;
  try {
    const s = JSON.parse(raw);
    if (!s || !s.token) return null;
    if (s.expires_at && Date.parse(s.expires_at) <= Date.now()) { ssDel(TOKEN_KEY); return null; }
    return s;
  } catch {
    return null;
  }
}
export function getToken() {
  const s = getSession();
  return s ? s.token : null;
}
/** Store the /api/officer/login response. */
export function setToken(session) {
  ssSet(TOKEN_KEY, JSON.stringify(session));
}
export function clearToken() {
  ssDel(TOKEN_KEY);
}
/** 'officer' | 'supervisor' (API_V3 §2); officers logged in before v3 count as plain officers. */
export function getRole() {
  const s = getSession();
  return (s && s.role) || 'officer';
}
export function isSupervisor() {
  return getRole() === 'supervisor';
}

/** Turn a FastAPI error body into a readable sentence. */
function detailText(data, status) {
  let detail = data && data.detail;
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{loc, msg}, ...]
    detail = detail.map((d) => `${(d.loc || []).slice(-1)[0] || ''}: ${d.msg}`).join('; ');
  } else if (detail && typeof detail === 'object') {
    detail = detail.message || detail.msg || detail.detail || JSON.stringify(detail);
  }
  return detail || `HTTP ${status}`;
}

/**
 * fetch wrapper: JSON in/out, throws Error(detail) on non-2xx.
 * Pass a FormData as opts.body for multipart uploads; plain objects are JSON-encoded.
 * The officer token is sent when opts.auth is true, or whenever one exists (unless opts.auth === false).
 * Thrown errors carry .status and .data (the parsed body — e.g. a 409 with `verification`).
 * A 401 on an authenticated request clears the stored token.
 */
export async function api(path, opts = {}) {
  const init = { method: opts.method || (opts.body ? 'POST' : 'GET'), headers: {} };
  if (opts.body instanceof FormData) {
    init.body = opts.body;
  } else if (opts.body !== undefined) {
    init.body = JSON.stringify(opts.body);
    init.headers['Content-Type'] = 'application/json';
  }
  const token = opts.auth === false ? null : getToken();
  if (token) init.headers.Authorization = `Bearer ${token}`;
  let res;
  try {
    res = await fetch(path, init);
  } catch (e) {
    throw new Error('Network error — is the server running? (' + e.message + ')');
  }
  let data = null;
  const text = await res.text();
  if (text) {
    try { data = JSON.parse(text); } catch { data = { detail: text.slice(0, 300) }; }
  }
  if (!res.ok) {
    const err = new Error(detailText(data, res.status));
    err.status = res.status;
    err.data = data;
    if (res.status === 401 && (token || opts.auth)) clearToken();
    throw err;
  }
  return data;
}

let metaPromise = null;
/** /api/meta, fetched once per page. Falls back to a built-in table if the server is down. */
export function getMeta() {
  if (!metaPromise) {
    metaPromise = api('/api/meta').catch((e) => {
      console.warn('meta unavailable, using fallback', e);
      return FALLBACK_META;
    });
  }
  return metaPromise;
}

export function escapeHtml(s) {
  if (s === null || s === undefined) return '';
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/** "5 min ago", "3 h ago", "2 d ago" */
export function timeAgo(iso) {
  if (!iso) return '';
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return '';
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 45) return 'just now';
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h} h ${m % 60 ? (m % 60) + ' min ' : ''}ago`;
  return `${Math.floor(h / 24)} d ago`;
}

function hm(totalSec) {
  const s = Math.abs(Math.round(totalSec));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`;
  return `${m}m ${String(sec).padStart(2, '0')}s`;
}

/** "3h 12m left" or "Breached 1h 05m ago" */
export function fmtCountdown(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return '—';
  return seconds >= 0 ? `${hm(seconds)} left` : `Breached ${hm(seconds)} ago`;
}

/** CSS class for an SLA countdown element. */
export function slaClass(seconds, slaHours) {
  if (seconds === null || seconds === undefined) return 'sla';
  if (seconds < 0) return 'sla breached';
  const total = (slaHours || 24) * 3600;
  return seconds < total * 0.25 ? 'sla soon' : 'sla';
}

export function catInfo(meta, key) {
  const cats = (meta && meta.categories) || FALLBACK_META.categories;
  return cats[key] || { label: key || 'Unknown', color: '#607d8b', icon: '❓' };
}

/** Coloured category badge HTML. */
export function catBadge(meta, key) {
  const c = catInfo(meta, key);
  return `<span class="badge cat" style="background:${escapeHtml(c.color)}">${escapeHtml(c.icon || '')} ${escapeHtml(c.label)}</span>`;
}

export function statusPill(status) {
  const s = status || 'open';
  return `<span class="pill status-${escapeHtml(s)}">${escapeHtml(s.replace('_', ' '))}</span>`;
}

/** Five dots, `sev` of them filled. */
export function sevDots(sev) {
  const n = Math.max(0, Math.min(5, Number(sev) || 0));
  let dots = '';
  for (let i = 1; i <= 5; i++) dots += `<i class="${i <= n ? 'on' : ''}"></i>`;
  return `<span class="sev s${n}" title="Severity ${n}/5" aria-label="Severity ${n} of 5">${dots}</span>`;
}

/** Badge for an authenticity verdict (ok -> nothing). */
export function authBadge(verdict, risk) {
  if (verdict === 'likely_fake') return `<span class="badge fake" title="Fake-photo risk ${risk}/100">Likely fake · ${risk}</span>`;
  if (verdict === 'suspicious') return `<span class="badge unverified" title="Fake-photo risk ${risk}/100">Unverified · ${risk}</span>`;
  return '';
}

/** Badge for a ticket's max_fake_risk using meta thresholds. */
export function riskBadge(meta, risk) {
  const th = (meta && meta.thresholds) || FALLBACK_META.thresholds;
  if (risk === null || risk === undefined) return '';
  if (risk >= th.fake_likely) return authBadge('likely_fake', risk);
  if (risk >= th.fake_suspicious) return authBadge('suspicious', risk);
  return '';
}

const memoryStore = {};
function lsGet(key) {
  try { return window.localStorage.getItem(key); } catch { return memoryStore[key] ?? null; }
}
function lsSet(key, val) {
  try { window.localStorage.setItem(key, val); } catch { memoryStore[key] = val; }
}
export const store = { get: lsGet, set: lsSet };

/** Anonymous random id for this device, kept in localStorage (or memory if storage is blocked). */
export function getReporterId() {
  let id = lsGet('ct_reporter_id');
  if (!id) {
    const rand = (window.crypto && crypto.randomUUID) ? crypto.randomUUID()
      : 'r-' + Math.random().toString(36).slice(2) + Date.now().toString(36);
    id = rand;
    lsSet('ct_reporter_id', id);
  }
  return id;
}

/** OSM tile layer for Leaflet (L must be loaded globally). */
export function osmLayer() {
  return window.L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  });
}

export function pct(p) {
  if (p === null || p === undefined) return '—';
  return `${Math.round(p * 100)}%`;
}

/** "–" for null/undefined, else the value formatted by fn. */
export function dash(v, fn = (x) => x) {
  return v === null || v === undefined || (typeof v === 'number' && Number.isNaN(v)) ? '–' : fn(v);
}

// ------------------------------------------------ white → red colour scale ----
// Same stops as the server (API_V2 §7); meta.gradient overrides when present.
export const DEFAULT_GRADIENT = [
  { t: 0, color: '#ffffff' },
  { t: 1 / 6, color: '#fee0d2' },
  { t: 2 / 6, color: '#fcbba1' },
  { t: 3 / 6, color: '#fc9272' },
  { t: 4 / 6, color: '#fb6a4a' },
  { t: 5 / 6, color: '#de2d26' },
  { t: 1, color: '#a50f15' },
];

function hexToRgb(hex) {
  let h = String(hex || '').trim().replace('#', '');
  if (h.length === 3) h = h.split('').map((c) => c + c).join('');
  const n = parseInt(h, 16);
  if (h.length !== 6 || Number.isNaN(n)) return [255, 255, 255];
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

/** Colour at position t (0..1) of a gradient [{t, color}], linearly interpolated in RGB. */
export function gradientColor(t, gradient) {
  const stops = (gradient && gradient.length ? gradient : DEFAULT_GRADIENT).slice().sort((a, b) => a.t - b.t);
  const x = Math.max(0, Math.min(1, Number(t) || 0));
  for (let i = 1; i < stops.length; i++) {
    const a = stops[i - 1];
    const b = stops[i];
    if (x <= b.t) {
      const f = (x - a.t) / ((b.t - a.t) || 1);
      const ca = hexToRgb(a.color);
      const cb = hexToRgb(b.color);
      return '#' + ca.map((v, k) => Math.round(v + (cb[k] - v) * f).toString(16).padStart(2, '0')).join('');
    }
  }
  return stops[stops.length - 1].color;
}

/** Black-ish or white text, whichever reads better on `hex` (WCAG relative luminance). */
export function textColorFor(hex) {
  const lin = hexToRgb(hex).map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  const L = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
  // contrast with white = 1.05/(L+0.05); with #1c2430 ≈ (L+0.05)/0.066 — pick the larger
  return 1.05 / (L + 0.05) >= (L + 0.05) / 0.066 ? '#ffffff' : '#1c2430';
}
