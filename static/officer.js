// Ward-officer dashboard: priority queue, review queue, ticket detail and actions.
import {
  api, getMeta, escapeHtml, timeAgo, fmtCountdown, slaClass, catInfo, catBadge, statusPill, sevDots,
  authBadge, riskBadge, osmLayer, store, pct, getSession, setToken, clearToken, dash, gradientColor, textColorFor,
  isSupervisor,
} from '/static/common.js';
import { mountDepthViewer, renderDepthSummary } from '/static/viewer3d.js';
import { mountMultiView, renderMvSummary, mvStatusHtml } from '/static/mv3d.js';
import {
  createHeatLayer, heatLegendHtml, heatQuery, fillSelect, SCOPES, METRICS, CELL_SIZES,
} from '/static/heatmap.js';

const REFRESH_MS = 10000;
const PRIORITY_REFRESH_MS = 15000;
const ACTIVE = new Set(['open', 'acknowledged', 'in_progress']);
const $ = (id) => document.getElementById(id);

const state = {
  tab: 'queue',
  ward: store.get('ct_officer_ward') || '',
  tickets: [],
  fetchedAt: Date.now(),
  selectedId: null,
  detail: null,
  authed: false,
  loopsStarted: false,
};
let meta;
let detailMap = null;

const actor = () => ($('officer-name').value.trim() || (getSession() || {}).name || 'Ward officer');

// ---------------------------------------------------------------- auth ----

function authRequired() {
  return !!(meta && meta.auth_required);
}

function showLogin(msg, kind = 'error') {
  state.authed = false;
  $('dash-view').classList.add('hidden');
  $('login-view').classList.remove('hidden');
  $('btn-logout').classList.add('hidden');
  $('session-info').classList.add('hidden');
  $('tab-approvals').classList.add('hidden');
  const box = $('login-msg');
  if (msg) {
    box.className = `alert ${kind}`;
    box.textContent = msg;
  } else {
    box.className = 'alert error hidden';
  }
  $('login-name').value = $('login-name').value || store.get('ct_officer_name') || '';
  ($('login-name').value ? $('login-pin') : $('login-name')).focus();
}

/** If `e` is a 401, go back to the login screen and return true. */
function handleAuthError(e) {
  if (e && e.status === 401 && authRequired()) {
    clearToken();
    showLogin('Your session has expired or is not valid any more — please log in again.');
    return true;
  }
  return false;
}

function showDash() {
  state.authed = true;
  $('login-view').classList.add('hidden');
  $('dash-view').classList.remove('hidden');
  const sess = getSession();
  if (sess && authRequired()) {
    $('btn-logout').classList.remove('hidden');
    const info = $('session-info');
    const sup = isSupervisor();
    info.innerHTML = `👤 ${escapeHtml(sess.name || 'Officer')}${sess.ward && sess.ward !== 'all' ? ` · ${escapeHtml(sess.ward)}` : ''}
      <span class="badge role ${sup ? 'supervisor' : ''}" title="${sup ? 'Can approve force-closes and rejections the AI disagrees with' : 'Force-closes and disputed rejections need a supervisor'}">${sup ? 'Supervisor' : 'Officer'}</span>`;
    info.classList.remove('hidden');
    if (sess.name) {
      $('officer-name').value = sess.name;
      store.set('ct_officer_name', sess.name);
    }
  }
  $('tab-approvals').classList.toggle('hidden', !isSupervisor());
  if (state.tab === 'approvals' && !isSupervisor()) state.tab = 'queue';
  if (state.tab === 'insights') loadInsights();
  else refreshList();
  refreshApprovalsCount();
  if (!state.loopsStarted) {
    state.loopsStarted = true;
    setInterval(() => {
      if (!state.authed) return;
      if (state.tab !== 'insights') refreshList();
      refreshApprovalsCount();
    }, REFRESH_MS);
    setInterval(() => {
      if (state.authed && state.tab === 'priority' && !document.hidden) { loadPriority(); loadHeat(); }
    }, PRIORITY_REFRESH_MS);
    setInterval(tickSla, 1000);
  }
}

async function onLogin(e) {
  e.preventDefault();
  const name = $('login-name').value.trim();
  const pin = $('login-pin').value;
  const box = $('login-msg');
  if (!name || !pin) {
    box.className = 'alert error';
    box.textContent = 'Enter your name and PIN.';
    return;
  }
  const btn = $('login-submit');
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span> Checking…';
  try {
    const res = await api('/api/officer/login', { method: 'POST', body: { name, pin }, auth: false });
    setToken({
      token: res.token, name: res.name || name, ward: res.ward || 'all', role: res.role || 'officer', expires_at: res.expires_at || null,
    });
    $('login-pin').value = '';
    // An officer bound to one ward starts on that ward.
    if (res.ward && res.ward !== 'all' && (meta.wards || []).some((w) => w.id === res.ward)) {
      $('ward-select').value = res.ward;
      state.ward = res.ward;
      store.set('ct_officer_ward', state.ward);
    }
    showDash();
  } catch (ex) {
    box.className = 'alert error';
    box.textContent = ex.status === 429 ? `Too many attempts: ${ex.message}` : ex.message;
  } finally {
    btn.disabled = false;
    btn.textContent = 'Log in';
  }
}

function logout() {
  clearToken();
  closeDetail();
  showLogin('You are logged out.', 'ok');
}

// ---------------------------------------------------------------- list ----

function listUrl() {
  const p = new URLSearchParams();
  // the priority tab keeps the (hidden) queue fresh too, so the stats tiles stay current
  if (state.tab === 'queue' || state.tab === 'priority') { p.set('view', 'queue'); p.set('status', 'active'); }
  if (state.tab === 'review') { p.set('view', 'review'); p.set('status', 'all'); }
  if (state.tab === 'resolved') { p.set('status', 'resolved'); }
  if (state.tab === 'approvals') return '/api/approvals';
  if (state.ward) p.set('ward', state.ward);
  return `/api/tickets?${p.toString()}`;
}

/** Seconds left now, given the server's value and when we fetched it. */
function remainingNow(baseRem, fetchedAt = state.fetchedAt) {
  return baseRem - (Date.now() - fetchedAt) / 1000;
}

/** Live SLA countdown span; tickSla() updates it every second. */
function slaSpan(baseRem, slaHours, fetchedAt) {
  if (baseRem === null || baseRem === undefined || Number.isNaN(Number(baseRem))) return '—';
  const rem = remainingNow(baseRem, fetchedAt);
  return `<span class="${slaClass(rem, slaHours)}" data-rem="${baseRem}" data-at="${fetchedAt}" data-slah="${slaHours || ''}">${escapeHtml(fmtCountdown(rem))}</span>`;
}

function slaCell(t) {
  if (!ACTIVE.has(t.status)) {
    return `<span class="muted">${t.status === 'resolved' ? 'Closed ' : ''}${escapeHtml(timeAgo(t.updated_at))}</span>`;
  }
  return slaSpan(t.sla_remaining_s, t.sla_hours, state.fetchedAt);
}

function flagBadges(t) {
  const out = [];
  if (t.hidden) out.push('<span class="badge fake" title="All reports look fake — hidden from the public map">Hidden</span>');
  const rb = riskBadge(meta, t.max_fake_risk);
  if (rb && !t.hidden) out.push(rb);
  if (t.needs_review) out.push(`<span class="badge review" title="${escapeHtml(t.review_reason || 'Needs review')}">Review</span>`);
  if (t.possible_duplicate_of) out.push(`<span class="badge dup" title="Possible duplicate">Dup of #${escapeHtml(t.possible_duplicate_of)}?</span>`);
  if (t.depth && t.depth.depth_band && t.depth.reliable !== false && t.depth.depth_band !== 'none') {
    const m = t.depth.metric;
    const cm = m && m.depth_cm && m.depth_cm.mean !== null && m.depth_cm.mean !== undefined ? ` ≈${Math.round(m.depth_cm.mean)} cm` : '';
    out.push(`<span class="badge review" title="3D estimate">3D: ${escapeHtml(t.depth.depth_band)}${escapeHtml(cm)}</span>`);
  }
  if (t.mv3d && t.mv3d.status === 'done') {
    const cm = t.mv3d.depth_cm && t.mv3d.depth_cm.max;
    out.push(`<span class="badge mv" title="3D model fused from ${escapeHtml(t.mv3d.views_used)} photos">🧊 ${escapeHtml(t.mv3d.views_used)} angles${cm !== null && cm !== undefined ? ` · ${Math.round(cm)} cm` : ''}</span>`);
  }
  if (t.trusted_reporters > 0) out.push(`<span class="badge trusted" title="Reported by ${escapeHtml(t.trusted_reporters)} trusted citizen(s) — prioritised">⭐ trusted${t.best_trust ? ` ${pct(t.best_trust)}` : ''}</span>`);
  if (t.pending_action) {
    const pa = t.pending_action;
    out.push(`<span class="badge pending" title="${escapeHtml(pa.reason || '')}">⏳ ${pa.action === 'reject' ? 'Reject' : 'Force close'} awaits supervisor</span>`);
  }
  if (t.closure_verified === true) out.push('<span class="badge ok" title="Proof-of-fix checks passed">Closure ✓</span>');
  if (t.closure_verified === false) out.push('<span class="badge unverified" title="Closed by supervisor approval although proof-of-fix checks failed">Closure unverified</span>');
  return out.join(' ');
}

/** "(7.4 weighted)" when the trust-weighted count differs meaningfully from the raw count. */
function weightedNote(t) {
  const w = Number(t.weighted_reports);
  if (t.weighted_reports === null || t.weighted_reports === undefined || Number.isNaN(w)) return '';
  if (t.report_count < 2 || Math.abs(w - t.report_count) < 0.25 * t.report_count) return '';   // only when trust really changes the crowd size
  return ` <small class="muted" title="Reports weighted by reporter trust">(${escapeHtml(w.toFixed(1))} weighted)</small>`;
}

function renderRows() {
  const body = $('ticket-rows');
  if (!state.tickets.length) {
    const msg = state.tab === 'queue' ? 'No active tickets in this ward. 🎉'
      : state.tab === 'review' ? 'Nothing waiting for review.'
        : state.tab === 'approvals' ? 'No requests waiting for a supervisor. ✅' : 'No resolved tickets yet.';
    body.innerHTML = `<tr><td colspan="10" class="empty">${msg}</td></tr>`;
    return;
  }
  body.innerHTML = state.tickets.map((t, i) => {
    const c = catInfo(meta, t.category);
    const dangerActive = t.danger && ACTIVE.has(t.status);
    const cls = [dangerActive ? 'danger-row' : '', t.id === state.selectedId ? 'selected' : ''].join(' ');
    return `<tr class="${cls}" data-id="${t.id}" tabindex="0">
      <td>${escapeHtml(t.queue_rank ?? i + 1)}</td>
      <td>${dangerActive ? '<span title="Danger to life" aria-label="Danger to life">⚠️</span>' : ''}</td>
      <td>${catBadge(meta, t.category)}<div class="muted" style="font-size:.78rem">#${t.id}</div></td>
      <td>${sevDots(t.severity)}</td>
      <td><b>${escapeHtml(t.report_count)}</b>${weightedNote(t)}</td>
      <td>${escapeHtml(t.ward_name || t.ward || '—')}</td>
      <td>${escapeHtml(timeAgo(t.created_at))}</td>
      <td>${slaCell(t)}</td>
      <td>${statusPill(t.status)}</td>
      <td>${flagBadges(t)}</td>
    </tr>`;
  }).join('');
}

function renderTiles(stats) {
  const s = stats || {};
  const tile = (n, label, alarm) =>
    `<div class="tile ${alarm && n > 0 ? 'alarm' : ''}"><div class="n">${escapeHtml(n ?? '–')}</div><div class="l">${label}</div></div>`;
  $('tiles').innerHTML = [
    tile(s.active, 'Active'),
    tile(s.danger_active, 'Danger to life', true),
    tile(s.sla_breached, 'SLA breached', true),
    tile(s.duplicates_merged, 'Duplicates merged'),
    tile(s.fakes_flagged, 'Fakes flagged'),
    tile(s.needs_review, 'Needs review'),
  ].join('');
  $('count-queue').textContent = s.active ?? '–';
  $('count-review').textContent = s.needs_review ?? '–';
}

async function refreshList() {
  if (!state.authed || state.tab === 'insights') return;
  try {
    const res = await api(listUrl());
    state.tickets = res.tickets || [];
    state.fetchedAt = Date.now();
    renderRows();
    if (res.stats) renderTiles(res.stats);
    if (state.tab === 'approvals') $('count-approvals').textContent = state.tickets.length;
    $('list-error').classList.add('hidden');
    $('last-refresh').textContent = `Updated ${new Date().toLocaleTimeString()}`;
  } catch (e) {
    if (handleAuthError(e)) return;
    $('list-error').textContent = `Could not load tickets: ${e.message}`;
    $('list-error').classList.remove('hidden');
  }
}

/** Supervisor only: badge count on the Approvals tab. */
async function refreshApprovalsCount() {
  if (!state.authed || !isSupervisor() || state.tab === 'approvals') return;   // the tab itself sets the count
  try {
    const res = await api('/api/approvals');
    const n = (res.tickets || []).length;
    const el = $('count-approvals');
    el.textContent = n;
    el.classList.toggle('alarm', n > 0);
  } catch (e) {
    handleAuthError(e);
  }
}

/** Every second: recompute SLA countdowns from the last server value. */
function tickSla() {
  document.querySelectorAll('.sla[data-rem]').forEach((el) => {
    const rem = remainingNow(Number(el.dataset.rem), Number(el.dataset.at) || state.fetchedAt);
    el.textContent = fmtCountdown(rem);
    el.className = slaClass(rem, Number(el.dataset.slah) || undefined);
  });
}

// --------------------------------------------------------------- modal ----

function openModal(title, bodyHtml, { wide = false } = {}) {
  const root = $('modal-root');
  root.innerHTML = `
    <div class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="modal-title">
      <div class="modal ${wide ? 'wide' : ''}">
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
  const first = backdrop.querySelector('input, textarea, select, button:not([data-close])');
  if (first) first.focus();
  return { el: backdrop, close, setOnClose: (fn) => { onClose = fn; } };
}

function detailAlert(msg, kind = 'error') {
  const box = $('detail-msg');
  if (!box) return;
  box.className = `alert ${kind}`;
  box.textContent = msg;
}

// -------------------------------------------------------------- actions ----

async function setStatus(id, status, note) {
  await api(`/api/tickets/${id}/status`, { method: 'POST', body: { status, note: note || null, actor: actor() } });
}

/** Run an action, reload list + detail, then show `fn`'s returned message (or okMsg). */
async function runAction(fn, okMsg) {
  try {
    const msg = await fn();
    await Promise.all([refreshList(), loadDetail(state.selectedId), state.tab === 'priority' ? loadPriority() : null]);
    if (msg || okMsg) detailAlert(msg || okMsg, 'ok');
  } catch (e) {
    if (handleAuthError(e)) return;
    detailAlert(e.message, 'error');
  }
}

function cameraSupported() {
  return !!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
}

const CHECK_ICON = { pass: '✅', fail: '❌', skip: '➖' };
const CHECK_LABEL = {
  live_capture: 'Live in-app photo', gps: 'Officer at the spot', gps_accuracy: 'GPS accuracy',
  authenticity: 'Photo authenticity (AI)', not_same_photo: 'New photo', same_spot: 'Same place',
  hole_filled: 'Hole filled (3D)', after_created: 'Taken after the report',
};

/** Proof-of-fix checks list (API_V2 §4 / API_V3 §2 verification object). */
function checksHtml(v) {
  if (!v || !Array.isArray(v.checks) || !v.checks.length) return '<p class="muted">No checks recorded.</p>';
  return `<ul class="checks">${v.checks.map((c) => `
    <li class="check-${escapeHtml(c.status)}"><span aria-hidden="true">${CHECK_ICON[c.status] || '•'}</span>
      <b>${escapeHtml(CHECK_LABEL[c.code] || c.code)}</b> <span class="sr-only">${escapeHtml(c.status)}</span>
      <span class="muted">— ${escapeHtml(c.msg || '')}</span></li>`).join('')}</ul>`;
}

function closureBadge(t) {
  if (t.closure_verified === true) return '<span class="badge ok">Closure verified</span>';
  if (t.closure_verified === false) {
    const by = t.closure && t.closure.approved_by;
    return `<span class="badge unverified">Closure UNVERIFIED${by ? ` — approved by ${escapeHtml(by)}` : ' (forced)'}</span>`;
  }
  return '';
}

const ACTION_LABEL = { force_close: 'Close without proof of fix', reject: 'Reject the ticket' };

/** Amber "waiting for a supervisor" block (TicketSummary.pending_action). */
function pendingHtml(pa, { compact = false } = {}) {
  if (!pa) return '';
  return `<div class="pending-banner" role="status">
    <div class="row" style="gap:.4rem"><b>⏳ Waiting for a supervisor:</b> ${escapeHtml(ACTION_LABEL[pa.action] || pa.action)}
      ${pa.reject_kind ? `<span class="badge src">${escapeHtml(pa.reject_kind)}</span>` : ''}</div>
    <dl class="kv">
      <dt>Requested by</dt><dd>${escapeHtml(pa.requested_by || '—')}${pa.requested_at ? ` <span class="muted">· ${escapeHtml(timeAgo(pa.requested_at))}</span>` : ''}</dd>
      <dt>Reason</dt><dd>${escapeHtml(pa.reason || '—')}</dd>
      ${pa.ai_says ? `<dt>AI says</dt><dd class="ai-says">🤖 ${escapeHtml(pa.ai_says)}</dd>` : ''}
    </dl>
    ${!compact && pa.verification ? `<details><summary>Proof-of-fix checks behind this request</summary>${checksHtml(pa.verification)}</details>` : ''}
  </div>`;
}

/**
 * Proof-of-fix: after photo + officer GPS -> POST /resolve (API_V3 §2).
 * With meta.fix_requires_live the after photo can ONLY come from the in-app live camera (with a capture
 * token), exactly like a citizen's verified photo — no gallery uploads.
 * 409 -> show the failed checks; the officer can only *request* a supervisor's approval (202).
 */
function resolveModal(t) {
  const camOk = cameraSupported();
  const liveOnly = !!meta.fix_requires_live;
  const supNeeded = meta.supervisor_required !== false;
  const sourceHtml = liveOnly
    ? `<div class="alert info" style="margin:0">📷 <b>Live camera only.</b> The after photo must be taken now with the in-app camera at the spot —
         gallery photos are not accepted. The same fake-photo AI that checks citizens checks you.</div>
       ${camOk ? '<button type="button" id="rs-cam" class="grow">📷 Open live camera</button>'
    : '<div class="alert error" style="margin:0">The live camera needs HTTPS (or localhost) and camera permission — this device cannot close tickets.</div>'}`
    : `<div class="row">
        <input id="after-photo" type="file" accept="image/*" capture="environment" class="grow">
        ${camOk ? '<button type="button" class="small secondary" id="rs-cam">📷 Live camera</button>' : ''}
      </div>`;
  const m = openModal(`Close ticket #${t.id} — proof of fix`, `
    <form id="resolve-form" class="stack" novalidate>
      <p class="muted" style="margin:0">Take the <b>after</b> photo standing at the same spot as the citizens' photos.
        We check that it is a live photo, your GPS (and its accuracy), that it is a genuine new photo of the same place${t.category === 'pothole' || t.category === 'open_manhole' ? ', and that the hole is gone in 3D' : ''}.</p>
      <label>After photo</label>
      ${sourceHtml}
      <div id="rs-cam-panel" class="stack hidden">
        <div class="camera-box"><video id="rs-video" playsinline muted autoplay aria-label="Live camera preview"></video></div>
        <div class="row">
          <button type="button" id="rs-capture" class="grow">⏺ Capture</button>
          <button type="button" class="secondary" id="rs-cam-cancel">Cancel</button>
        </div>
      </div>
      <img id="rs-preview" class="preview hidden" alt="After photo preview" style="max-height:200px">
      <small id="rs-photo-meta" class="muted"></small>
      <div class="row">
        <span id="rs-gps" class="muted grow" aria-live="polite">Getting your GPS location…</span>
        <button type="button" class="small secondary" id="rs-gps-retry">📍 Retry GPS</button>
      </div>
      <label for="resolve-note">Note (optional)</label>
      <textarea id="resolve-note" placeholder="e.g. Pothole filled with cold mix, 2 m²"></textarea>
      <div id="rs-result" aria-live="polite"></div>
      <div class="alert error hidden" id="resolve-err" role="alert"></div>
      <button type="submit" id="resolve-submit" ${liveOnly && !camOk ? 'disabled' : ''}>Verify &amp; close</button>
      <div id="rs-force" class="force-box stack hidden">
        <label for="force-reason">${supNeeded ? 'Ask a supervisor to approve closing without proof — reason (required, logged)'
    : 'Close anyway — reason (required, logged; marked unverified)'}</label>
        <textarea id="force-reason" placeholder="e.g. Repaired at night; GPS unavailable under the flyover"></textarea>
        <small class="muted">The request carries your new live photo and its failed checks. A supervisor (not you) decides; until then the ticket stays open.</small>
        <button type="button" class="danger" id="rs-force-btn">${supNeeded ? 'Request supervisor approval' : 'Close anyway'}</button>
      </div>
    </form>`);
  const q = (sel) => m.el.querySelector(sel);
  const st = { blob: null, name: 'after.jpg', token: null, used: false, lat: null, lng: null, accuracy: null, stream: null, previewUrl: null, done: false };

  const stopCam = () => {
    if (st.stream) st.stream.getTracks().forEach((tr) => tr.stop());
    st.stream = null;
    const v = q('#rs-video');
    if (v) v.srcObject = null;
  };
  m.setOnClose(() => {
    stopCam();
    if (st.previewUrl) URL.revokeObjectURL(st.previewUrl);
  });

  const setPhoto = (blob, name, token) => {
    st.blob = blob; st.name = name; st.token = token || null; st.used = false;
    if (st.previewUrl) URL.revokeObjectURL(st.previewUrl);
    st.previewUrl = URL.createObjectURL(blob);
    const img = q('#rs-preview');
    img.src = st.previewUrl;
    img.classList.remove('hidden');
    q('#rs-photo-meta').textContent = token ? '📷 Live in-app photo (verified capture)'
      : liveOnly ? '⚠️ No capture token — the live-capture check will fail' : '🖼️ From file (will be checked for authenticity)';
    q('#resolve-err').classList.add('hidden');
  };

  // ---- GPS ----
  const locate = () => {
    const el = q('#rs-gps');
    if (!navigator.geolocation) { el.textContent = 'No GPS in this browser — the GPS check will fail.'; return; }
    el.innerHTML = '<span class="spinner"></span> Getting your GPS location…';
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        st.lat = pos.coords.latitude; st.lng = pos.coords.longitude; st.accuracy = pos.coords.accuracy;
        el.textContent = `📍 ${st.lat.toFixed(5)}, ${st.lng.toFixed(5)} (±${Math.round(st.accuracy)} m)` +
          (st.accuracy > 50 ? ' — accuracy worse than 50 m will fail the check; step into the open and retry' : '');
      },
      (err) => {
        const why = err.code === 1 ? 'permission denied' : err.code === 3 ? 'timed out' : 'unavailable';
        el.textContent = `GPS ${why}${window.isSecureContext ? '' : ' (needs HTTPS or localhost)'} — retry, or the GPS check will fail.`;
      },
      { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 },
    );
  };
  q('#rs-gps-retry').addEventListener('click', locate);
  locate();

  // ---- photo sources ----
  const fileInput = q('#after-photo');
  if (fileInput) {
    fileInput.addEventListener('change', (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) setPhoto(f, f.name || 'after.jpg', null);
    });
  }
  const openCam = async () => {
    // a fresh single-use capture token for every live capture
    const tokenP = api('/api/capture/start', { method: 'POST', auth: false }).then((r) => r && r.token).catch(() => null);
    try {
      st.stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false });
    } catch (e) {
      q('#resolve-err').textContent = `Could not open the camera (${e.name || e.message}).${liveOnly ? ' Allow camera access — closing needs a live photo.' : ' Use the file picker instead.'}`;
      q('#resolve-err').classList.remove('hidden');
      return;
    }
    st.pendingToken = tokenP;
    q('#rs-video').srcObject = st.stream;
    q('#rs-cam-panel').classList.remove('hidden');
  };
  if (camOk && q('#rs-cam')) {
    q('#rs-cam').addEventListener('click', openCam);
    q('#rs-cam-cancel').addEventListener('click', () => { stopCam(); q('#rs-cam-panel').classList.add('hidden'); });
    q('#rs-capture').addEventListener('click', () => {
      const v = q('#rs-video');
      if (!v.videoWidth) return;
      const scale = Math.min(1, 1600 / Math.max(v.videoWidth, v.videoHeight));
      const c = document.createElement('canvas');
      c.width = Math.round(v.videoWidth * scale);
      c.height = Math.round(v.videoHeight * scale);
      c.getContext('2d').drawImage(v, 0, 0, c.width, c.height);
      c.toBlob(async (blob) => {
        if (!blob) return;
        stopCam();
        q('#rs-cam-panel').classList.add('hidden');
        if (fileInput) fileInput.value = '';
        setPhoto(blob, `after_live_${Date.now()}.jpg`, await (st.pendingToken || Promise.resolve(null)));
        const camBtn = q('#rs-cam');
        if (camBtn) camBtn.textContent = '📷 Retake live photo';
      }, 'image/jpeg', 0.88);
    });
  }

  // ---- submit ----
  const err = q('#resolve-err');
  const btn = q('#resolve-submit');
  const fbtn = q('#rs-force-btn');
  const showVerification = (v, kind, title) => {
    q('#rs-result').innerHTML = `<div class="alert ${kind}"><b>${title}</b>${checksHtml(v)}
      ${v && v.after_overlay_url ? `<img src="${escapeHtml(v.after_overlay_url)}" alt="3D check of the after photo" class="preview" style="max-height:180px;margin-top:.4rem">` : ''}</div>`;
  };
  const finish = (msg) => {
    st.done = true;
    q('#rs-force').classList.add('hidden');
    btn.textContent = 'Done';
    btn.disabled = false;
    btn.type = 'button';
    btn.onclick = () => m.close();
    Promise.all([refreshList(), loadDetail(t.id), refreshApprovalsCount()]).then(() => detailAlert(msg, 'ok'));
  };

  const send = async (force) => {
    err.classList.add('hidden');
    if (!st.blob) { err.textContent = liveOnly ? 'Take the after photo with the live camera first.' : 'Please attach or take the after photo.'; err.classList.remove('hidden'); return; }
    if (liveOnly && st.used) {
      err.textContent = 'Each live photo can be used once. Retake the after photo with the live camera, then try again.';
      err.classList.remove('hidden');
      if (camOk) openCam();
      return;
    }
    const reason = q('#force-reason').value.trim();
    if (force && !reason) { err.textContent = 'A reason is required.'; err.classList.remove('hidden'); q('#force-reason').focus(); return; }
    const fd = new FormData();
    fd.append('photo', st.blob, st.name);
    const note = q('#resolve-note').value.trim();
    if (note) fd.append('note', note);
    fd.append('actor', actor());
    if (st.lat !== null) {
      fd.append('lat', String(st.lat));
      fd.append('lng', String(st.lng));
      if (st.accuracy !== null) fd.append('accuracy', String(st.accuracy));
    }
    if (st.token) fd.append('capture_token', st.token);
    if (force) { fd.append('force', '1'); fd.append('force_reason', reason); }
    btn.disabled = true; fbtn.disabled = true;
    (force ? fbtn : btn).innerHTML = '<span class="spinner"></span> Checking…';
    try {
      const res = await api(`/api/tickets/${t.id}/resolve`, { method: 'POST', body: fd });
      if (res && res.pending) {
        // 202: not closed — a supervisor has to approve
        showVerification(res.verification, 'warn', '⏳ Sent to a supervisor for approval — the ticket stays open until they decide.');
        q('#rs-result').insertAdjacentHTML('beforeend', pendingHtml(res.pending, { compact: true }));
        finish(`Ticket #${t.id}: close-without-proof request sent to a supervisor.`);
      } else {
        const v = res && res.verification;
        const forced = v && v.forced;
        showVerification(v, forced ? 'warn' : 'ok', forced ? 'Closed without verification.' : 'Proof of fix verified — ticket closed.');
        finish(forced ? `Ticket #${t.id} closed (unverified).` : `Ticket #${t.id} closed — proof of fix verified.`);
      }
    } catch (ex) {
      if (handleAuthError(ex)) { m.close(); return; }
      // 409 body: {detail, verification} (or verification nested in an object detail)
      const ver = ex.data && (ex.data.verification || (ex.data.detail && ex.data.detail.verification));
      if (ex.status === 409 && ver) {
        showVerification(ver, 'warn', 'Proof of fix failed — the ticket stays open.');
        q('#rs-force').classList.remove('hidden');
      }
      err.textContent = ex.message + (liveOnly ? ' Retake the live photo before trying again (each capture is single-use).' : '');
      err.classList.remove('hidden');
    } finally {
      // a capture token is single use: this photo cannot be submitted again
      st.token = null;
      st.used = true;
      if (!st.done) {
        btn.disabled = liveOnly && !camOk; btn.textContent = 'Verify & close';
        fbtn.disabled = false; fbtn.textContent = supNeeded ? 'Request supervisor approval' : 'Close anyway';
        if (liveOnly) q('#rs-photo-meta').textContent = '⚠️ This live photo has been used — retake it to submit again.';
      }
    }
  };
  q('#resolve-form').addEventListener('submit', (e) => { e.preventDefault(); if (!st.done) send(false); });
  fbtn.addEventListener('click', () => send(true));
}

const REJECT_KINDS = [
  ['other', 'Other'],
  ['fake', 'Fake / downloaded photo (lowers the reporters\' trust)'],
  ['invalid', 'Not a civic issue / out of scope'],
  ['duplicate', 'Duplicate of another ticket'],
];

function rejectModal(t) {
  const m = openModal(`Reject ticket #${t.id}`, `
    <form id="reject-form" class="stack">
      <label for="reject-kind">Why?</label>
      <select id="reject-kind">${REJECT_KINDS.map(([k, l]) => `<option value="${k}" ${k === (t.max_fake_risk >= ((meta.thresholds || {}).fake_likely || 60) ? 'fake' : 'other') ? 'selected' : ''}>${escapeHtml(l)}</option>`).join('')}</select>
      <label for="reject-reason">Reason (required — shown in the ticket history)</label>
      <textarea id="reject-reason" required placeholder="e.g. Photo downloaded from the internet; nothing found on site"></textarea>
      <div class="alert error hidden" id="reject-err" role="alert"></div>
      <button type="submit" class="danger">Reject ticket</button>
    </form>`);
  m.el.querySelector('#reject-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const reason = m.el.querySelector('#reject-reason').value.trim();
    const kind = m.el.querySelector('#reject-kind').value;
    const err = m.el.querySelector('#reject-err');
    if (!reason) { err.textContent = 'A reason is required.'; err.classList.remove('hidden'); return; }
    const submitBtn = m.el.querySelector('#reject-form button[type=submit]');
    submitBtn.disabled = true;
    try {
      const res = await api(`/api/tickets/${t.id}/status`, { method: 'POST', body: { status: 'rejected', note: reason, reject_kind: kind, actor: actor() } });
      if (res && res.pending) {
        // 202: the AI says this ticket is genuine -> a supervisor must confirm the rejection
        const pa = res.pending;
        m.el.querySelector('#reject-form').innerHTML = `
          <div class="alert warn"><b>🤖 AI disagrees${pa.ai_says ? `: ${escapeHtml(pa.ai_says)}` : '.'}</b><br>
            Your rejection was <b>not applied</b> — it has been sent to a supervisor for approval. The ticket stays in the queue meanwhile.</div>
          ${pendingHtml(pa, { compact: true })}
          <button type="button" data-close>Done</button>`;
        await Promise.all([refreshList(), loadDetail(t.id), refreshApprovalsCount()]);
        detailAlert(`Ticket #${t.id}: rejection sent to a supervisor (AI disagrees).`, 'ok');
        return;
      }
      m.close();
      await Promise.all([refreshList(), loadDetail(t.id)]);
      detailAlert(`Ticket #${t.id} rejected (${kind}).`, 'ok');
    } catch (ex) {
      submitBtn.disabled = false;
      if (handleAuthError(ex)) { m.close(); return; }
      err.textContent = ex.message;
      err.classList.remove('hidden');
    }
  });
}

function categoryModal(t) {
  const opts = Object.entries(meta.categories || {}).map(([k, c]) =>
    `<option value="${escapeHtml(k)}" ${k === t.category ? 'selected' : ''}>${escapeHtml(c.icon || '')} ${escapeHtml(c.label)}</option>`).join('');
  const m = openModal(`Change category — ticket #${t.id}`, `
    <form id="cat-form" class="stack">
      <p class="muted" style="margin:0">Currently <b>${escapeHtml(catInfo(meta, t.category).label)}</b>
        (${t.category_source === 'officer' ? 'set by an officer' : 'AI'}). Your correction re-labels every report in this ticket,
        updates severity and SLA, and teaches the classifier (few-shot).</p>
      <label for="cat-select">Correct category</label>
      <select id="cat-select">${opts}</select>
      <div class="alert error hidden" id="cat-err" role="alert"></div>
      <button type="submit">Save category</button>
    </form>`);
  m.el.querySelector('#cat-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const category = m.el.querySelector('#cat-select').value;
    const err = m.el.querySelector('#cat-err');
    try {
      await api(`/api/tickets/${t.id}/category`, { method: 'POST', body: { category, actor: actor() } });
      m.close();
      await Promise.all([refreshList(), loadDetail(t.id)]);
      detailAlert(`Ticket #${t.id} is now “${catInfo(meta, category).label}”. The classifier will learn from it.`, 'ok');
    } catch (ex) {
      if (handleAuthError(ex)) { m.close(); return; }
      err.textContent = ex.message;
      err.classList.remove('hidden');
    }
  });
}

function mergeModal(t) {
  const m = openModal(`Merge ticket #${t.id}`, `
    <form id="merge-form" class="stack">
      <p>All ${escapeHtml(t.report_count)} report(s) of #${t.id} will move into the target ticket, and #${t.id} will close.</p>
      <label for="merge-target">Target ticket #</label>
      <input id="merge-target" type="number" min="1" required value="${escapeHtml(t.possible_duplicate_of || '')}">
      <div class="alert error hidden" id="merge-err" role="alert"></div>
      <button type="submit">Merge</button>
    </form>`);
  m.el.querySelector('#merge-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const target = Number(m.el.querySelector('#merge-target').value);
    const err = m.el.querySelector('#merge-err');
    if (!target || target === t.id) { err.textContent = 'Enter a different ticket number.'; err.classList.remove('hidden'); return; }
    try {
      const res = await api(`/api/tickets/${t.id}/merge`, { method: 'POST', body: { into_ticket_id: target, actor: actor() } });
      m.close();
      const survivor = (res && res.ticket && res.ticket.id) || target;
      state.selectedId = survivor;
      await Promise.all([refreshList(), loadDetail(survivor)]);
      detailAlert(`Merged #${t.id} into #${survivor}.`, 'ok');
    } catch (ex) {
      if (handleAuthError(ex)) { m.close(); return; }
      err.textContent = ex.message;
      err.classList.remove('hidden');
    }
  });
}

function photoModal(url, title) {
  openModal(title, `<img src="${escapeHtml(url)}" alt="${escapeHtml(title)}" style="width:100%;border-radius:8px">`, { wide: true });
}

async function viewer3dModal(reportId) {
  const m = openModal(`3D map — report #${reportId}`, '<div id="v3d-host"></div>', { wide: true });
  const viewer = await mountDepthViewer(m.el.querySelector('#v3d-host'), reportId);
  m.setOnClose(() => viewer.dispose());
}

// --------------------------------------------------------------- detail ----

function captureLine(r) {
  if (r.capture_mode !== 'live_camera') return '🖼️ Gallery upload';
  if (r.live_verified === true) return '📷 Live camera <span class="badge ok" title="Signed in-app capture">verified ✓</span>';
  if (r.live_verified === false) return '📷 Live camera <span class="badge unverified" title="Capture token missing or invalid">unverified</span>';
  return '📷 Live camera';
}

const TRUST_LEVEL = { new: 'New reporter', trusted: 'Trusted', normal: 'Normal', low: 'Low trust' };
function trustLine(tr) {
  if (!tr || tr.score === null || tr.score === undefined) return '';
  const lvl = tr.level || 'normal';
  return `<div class="trust trust-${escapeHtml(lvl)}" title="Reporter trust from past reports">
    👤 ${escapeHtml(TRUST_LEVEL[lvl] || lvl)} · trust <b>${pct(tr.score)}</b>
    <span class="muted">· ${escapeHtml(dash(tr.confirmed))} confirmed · ${escapeHtml(dash(tr.fakes))} fake</span></div>`;
}

function labelLine(r) {
  if (!r.label) return '';
  if (r.ai_category && r.ai_category !== r.label) {
    return `<div class="label-line">AI said <b>${escapeHtml(catInfo(meta, r.ai_category).label)}</b>, officer: <b>${escapeHtml(catInfo(meta, r.label).label)}</b></div>`;
  }
  return '<div class="label-line ok">✔ Category confirmed by an officer</div>';
}

function reportCard(r, ticket) {
  const c = catInfo(meta, r.category);
  const a = r.authenticity || {};
  const flags = (a.flags || []).map((f) => `<li>${escapeHtml(f.msg)} <span class="muted">(+${escapeHtml(f.points)})</span></li>`).join('');
  const bars = (r.top3 || []).map((t) => `
    <div class="bar"><span>${escapeHtml(catInfo(meta, t.category).label)}</span>
      <span class="track"><span class="fill" style="width:${Math.round((t.p || 0) * 100)}%;background:${escapeHtml(catInfo(meta, t.category).color)}"></span></span>
      <span>${pct(t.p)}</span></div>`).join('');
  const d = r.dedup || {};
  const reasons = (d.reasons || []).map((x) => `<li>${escapeHtml(x)}</li>`).join('');
  const decision = d.decision === 'merged' ? 'Merged' : d.decision === 'new_possible_duplicate'
    ? `New (possible duplicate of #${escapeHtml(d.possible_duplicate_of)})` : 'Opened ticket';
  let depth = '';
  if (r.depth_status === 'done') {
    const met = r.depth_summary && r.depth_summary.metric;
    const cmTxt = met && met.depth_cm && met.depth_cm.mean !== null && met.depth_cm.mean !== undefined
      ? ` · ≈${Math.round(met.depth_cm.mean)} cm${met.area_m2 && met.area_m2.value !== null && met.area_m2.value !== undefined ? `, ${Number(met.area_m2.value).toFixed(2)} m²` : ''}` : '';
    depth = `<details><summary>3D map: <b>${escapeHtml((r.depth_summary && r.depth_summary.depth_band) || 'ready')}</b>${escapeHtml(cmTxt)}</summary>
      ${renderDepthSummary(r.depth_summary)}</details>
      <button type="button" class="small secondary" data-view3d="${r.id}">🧊 View 3D</button>`;
  } else if (r.depth_status === 'queued' || r.depth_status === 'running') {
    depth = '<p class="muted"><span class="spinner"></span> 3D map building…</p>';
  } else if (r.depth_status === 'failed') {
    depth = '<p class="muted">3D map failed for this photo.</p>';
  }
  let mvBadge = '';
  if (r.mv3d && r.mv3d.status === 'registered') {
    mvBadge = `<span class="badge ok" title="This photo was matched to the other angles${r.mv3d.reproj_px !== null && r.mv3d.reproj_px !== undefined ? ` (reprojection error ${Number(r.mv3d.reproj_px).toFixed(1)} px)` : ''}">In 3D model ✓</span>`;
  } else if (r.mv3d && r.mv3d.status === 'rejected') {
    mvBadge = `<span class="badge unverified" title="${escapeHtml(r.mv3d.reason || '')}">Not in 3D model: ${escapeHtml(r.mv3d.reason || 'not matched')}</span>`;
  }
  return `<div class="report-card ${r.counted === false ? 'not-counted' : ''}">
    ${r.photo_url ? `<img src="${escapeHtml(r.thumb_url || r.photo_url)}" alt="Report ${r.id} photo" data-full="${escapeHtml(r.photo_url)}" loading="lazy">` : ''}
    <div class="row" style="justify-content:space-between;margin:.35rem 0">
      <b>Report #${r.id}</b><span class="muted">${escapeHtml(timeAgo(r.created_at))}</span>
    </div>
    <div class="muted" style="font-size:.78rem">${captureLine(r)}
      ${r.accuracy ? ` · GPS ±${Math.round(r.accuracy)} m` : ''}</div>
    ${mvBadge ? `<div class="mv-badge-line">${mvBadge}</div>` : ''}
    ${trustLine(r.reporter_trust)}
    ${r.counted === false ? '<div class="badge fake" style="margin:.3rem 0">Not counted (likely fake)</div>' : ''}
    ${r.note_text ? `<p style="margin:.35rem 0">“${escapeHtml(r.note_text)}”${r.note_lang ? ` <span class="muted">(${escapeHtml(r.note_lang)})</span>` : ''}</p>` : ''}
    ${r.note_en ? `<p class="muted" style="margin:.2rem 0">EN: ${escapeHtml(r.note_en)}</p>` : ''}
    ${r.has_voice && r.voice_url ? `<audio controls preload="none" src="${escapeHtml(r.voice_url)}" aria-label="Voice note"></audio>` : ''}
    <div style="margin:.4rem 0">${catBadge(meta, r.category)} ${r.uncertain ? '<span class="badge review">AI unsure</span>' : `<span class="muted">${pct(r.confidence)}</span>`}
      ${r.danger ? '<span class="badge danger">Danger</span>' : ''} ${sevDots(r.severity)}</div>
    ${labelLine(r)}
    ${bars}
    <details style="margin-top:.4rem" ${a.verdict && a.verdict !== 'ok' ? 'open' : ''}>
      <summary>Authenticity: risk <b>${escapeHtml(a.risk ?? '—')}</b>/100 ${authBadge(a.verdict, a.risk)}</summary>
      ${flags ? `<ul class="flag-list">${flags}</ul>` : '<p class="muted">No red flags.</p>'}
    </details>
    <details style="margin-top:.2rem">
      <summary>Dedup: ${decision}${d.score !== undefined && d.score !== null ? ` · score ${Number(d.score).toFixed(2)}` : ''}</summary>
      ${reasons ? `<ul class="flag-list">${reasons}</ul>` : '<p class="muted">No candidates nearby.</p>'}
    </details>
    <div style="margin-top:.3rem">${depth}</div>
    ${(ticket.reports_len || 0) > 1 ? `<button type="button" class="small ghost" data-split="${r.id}" title="Move this report into its own ticket">↗ Split out</button>` : ''}
    <span class="sr-only">${escapeHtml(c.label)}</span>
  </div>`;
}

function sourceBadge(t) {
  if (!t.category_source) return '';
  return t.category_source === 'officer'
    ? '<span class="badge src officer" title="Category set by an officer">✔ Officer</span>'
    : '<span class="badge src" title="Category from the AI">AI</span>';
}

function closureHtml(t) {
  if (!t.closure) return '';
  const v = t.closure;
  return `<div class="closure ${t.closure_verified === false ? 'warn' : 'ok'}">
    <div class="row" style="gap:.4rem"><b>Proof of fix</b> ${closureBadge(t)}</div>
    ${v.force_reason || v.reason ? `<div class="muted" style="font-size:.82rem">Reason: ${escapeHtml(v.force_reason || v.reason)}</div>` : ''}
    ${checksHtml(v)}
  </div>`;
}

/** Multi-view 3D section of the ticket detail (TicketSummary.mv3d, API_V3 §1). */
function mv3dSectionHtml(t) {
  const mv = t.mv3d;
  if (!mv) return '';
  const body = mv.status === 'done'
    ? `${renderMvSummary(mv)}
       <button type="button" class="secondary" data-mv3d="${t.id}">🧊 View 3D model (${escapeHtml(mv.views_used ?? mv.views_total ?? '?')} angles)</button>`
    : mvStatusHtml(mv);
  return `<section class="mv3d-box" id="mv3d-box" aria-label="Multi-view 3D model">
    <h3>🧊 Multi-view 3D <small class="muted">— built from citizens' photos taken at different angles</small></h3>
    ${body}
    ${mv.updated_at ? `<small class="muted">Updated ${escapeHtml(timeAgo(mv.updated_at))}</small>` : ''}
  </section>`;
}

/** Supervisor decision box under a pending action. */
function approveHtml(t) {
  const pa = t.pending_action;
  if (!pa) return '';
  const me = ((getSession() || {}).name || actor()).trim().toLowerCase();
  const mine = (pa.requested_by || '').trim().toLowerCase() === me;
  if (!isSupervisor()) {
    return '<p class="muted" style="font-size:.85rem;margin:.2rem 0 .6rem">A supervisor has to approve or deny this request.</p>';
  }
  if (mine) {
    return '<p class="muted" style="font-size:.85rem;margin:.2rem 0 .6rem">You made this request — another supervisor must decide it.</p>';
  }
  return `<form id="approve-form" class="approve-box stack">
    <label for="approve-note">Supervisor note (optional)</label>
    <textarea id="approve-note" placeholder="e.g. Checked the site photo from the contractor"></textarea>
    <div class="row">
      <button type="button" data-approve="1">✅ Approve ${pa.action === 'reject' ? 'rejection' : 'closing without proof'}</button>
      <button type="button" class="secondary" data-approve="0">✋ Deny</button>
    </div>
  </form>`;
}

function renderDetail(data, fetchedAt = Date.now()) {
  const t = data.ticket;
  const reports = data.reports || [];
  t.reports_len = reports.length;
  const active = ACTIVE.has(t.status);
  const rem = t.sla_remaining_s;
  const events = (data.events || []).slice().reverse().map((ev) => `
    <li><b>${escapeHtml(ev.kind)}</b> · ${escapeHtml(ev.detail || '')}
      <div class="muted" style="font-size:.75rem">${escapeHtml(ev.actor || '')} · ${escapeHtml(timeAgo(ev.at))}</div></li>`).join('');
  const before = t.cover_url;
  const overlay = t.closure && t.closure.after_overlay_url;
  const ba = t.after_url ? `
    <div class="ba-grid ${overlay ? 'three' : ''}">
      <figure>${before ? `<img src="${escapeHtml(before)}" alt="Before" data-full="${escapeHtml(before)}">` : ''}<figcaption>Before</figcaption></figure>
      <figure><img src="${escapeHtml(t.after_url)}" alt="After" data-full="${escapeHtml(t.after_url)}"><figcaption>After</figcaption></figure>
      ${overlay ? `<figure><img src="${escapeHtml(overlay)}" alt="After — 3D check" data-full="${escapeHtml(overlay)}"><figcaption>After — 3D check</figcaption></figure>` : ''}
    </div>` : '';

  const el = $('detail');
  el.innerHTML = `
    <div class="detail-head">
      <div>
        <h2>Ticket #${t.id}</h2>
        <div class="row" style="gap:.3rem">${catBadge(meta, t.category)} ${sourceBadge(t)} ${statusPill(t.status)}
          ${t.danger && active ? '<span class="badge danger">⚠️ Danger to life</span>' : ''} ${flagBadges(t)}</div>
      </div>
      <button type="button" class="ghost" id="detail-close" aria-label="Close detail">✕</button>
    </div>
    <div id="detail-msg" class="hidden" role="status"></div>
    ${pendingHtml(t.pending_action)}
    ${approveHtml(t)}
    <dl class="kv" style="margin-top:.6rem">
      <dt>Severity</dt><dd>${sevDots(t.severity)} ${escapeHtml(t.severity)}/5 · priority ${escapeHtml(t.priority !== undefined && t.priority !== null ? Math.round(t.priority) : '—')}</dd>
      <dt>Reports</dt><dd><b>${escapeHtml(t.report_count)}</b> counted (${reports.length} total)${weightedNote(t)}</dd>
      ${t.trusted_reporters > 0 ? `<dt>Trust</dt><dd>⭐ ${escapeHtml(t.trusted_reporters)} trusted reporter${t.trusted_reporters === 1 ? '' : 's'} (best ${pct(t.best_trust)}) — prioritised</dd>` : ''}
      <dt>Ward</dt><dd>${escapeHtml(t.ward_name || t.ward || '—')}</dd>
      <dt>Location</dt><dd>${Number(t.lat).toFixed(5)}, ${Number(t.lng).toFixed(5)}</dd>
      <dt>Opened</dt><dd>${escapeHtml(timeAgo(t.created_at))}</dd>
      ${active ? `<dt>SLA (${escapeHtml(t.sla_hours)} h)</dt><dd>${slaSpan(rem, t.sla_hours, fetchedAt)}</dd>` : ''}
      ${t.review_reason ? `<dt>Review</dt><dd>${escapeHtml(t.review_reason)}</dd>` : ''}
      ${t.possible_duplicate_of ? `<dt>Possible dup</dt><dd>of ticket #${escapeHtml(t.possible_duplicate_of)}</dd>` : ''}
    </dl>
    <div class="actions">
      ${t.status === 'open' ? '<button type="button" data-act="acknowledged">Acknowledge</button>' : ''}
      ${t.status === 'open' || t.status === 'acknowledged' ? '<button type="button" data-act="in_progress">Start work</button>' : ''}
      ${active ? '<button type="button" data-act="resolve">✅ Resolve…</button>' : ''}
      ${active ? '<button type="button" class="danger" data-act="reject">Reject…</button>' : ''}
      ${active ? '<button type="button" class="secondary" data-act="merge">Merge into…</button>' : ''}
      <button type="button" class="secondary" data-act="category">Change category…</button>
      ${!active ? '<button type="button" class="secondary" data-act="open">Reopen</button>' : ''}
    </div>
    ${ba}
    ${closureHtml(t)}
    ${mv3dSectionHtml(t)}
    <div id="detail-map" class="detail-map" role="application" aria-label="Map of this ticket's reports"></div>
    <h3>Citizen reports (${reports.length})</h3>
    <div class="report-grid">${reports.map((r) => reportCard(r, t)).join('')}</div>
    <h3 style="margin-top:1rem">History</h3>
    <ul class="timeline">${events || '<li class="muted">No events.</li>'}</ul>`;

  el.classList.remove('hidden');
  $('officer-main').classList.add('has-detail');
  drawDetailMap(t, reports);
  wireDetail(t);
  watchMv3d(t);
}

/** While the multi-view model is building, re-check every 4 s and re-render when its status changes. */
let mvTimer = null;
function watchMv3d(t) {
  clearTimeout(mvTimer);
  const mv = t.mv3d;
  if (!mv || (mv.status !== 'queued' && mv.status !== 'running')) return;
  const id = t.id;
  const was = mv.status;
  mvTimer = setTimeout(async () => {
    if (state.selectedId !== id || !state.authed) return;
    try {
      const data = await api(`/api/tickets/${id}`);
      if (state.selectedId !== id) return;
      const now = data.ticket && data.ticket.mv3d;
      if (!now || now.status !== was) { state.detail = data; renderDetail(data, Date.now()); return; }
      watchMv3d(data.ticket);
    } catch (e) {
      handleAuthError(e);
    }
  }, 4000);
}

async function mv3dModal(ticketId) {
  const m = openModal(`3D model — ticket #${ticketId} (from several citizens' photos)`, '<div id="mv3d-host"></div>', { wide: true });
  const viewer = await mountMultiView(m.el.querySelector('#mv3d-host'), ticketId);
  m.setOnClose(() => viewer.dispose());
}

async function decide(t, approve) {
  const note = (($('approve-note') || {}).value || '').trim();
  try {
    await api(`/api/tickets/${t.id}/approve`, { method: 'POST', body: { approve, note: note || null } });
    await Promise.all([refreshList(), loadDetail(t.id), refreshApprovalsCount(), state.tab === 'priority' ? loadPriority() : null]);
    const what = t.pending_action && t.pending_action.action === 'reject' ? 'rejection' : 'close-without-proof';
    detailAlert(approve ? `Approved: ${what} for ticket #${t.id}.` : `Denied: the ${what} request for ticket #${t.id} was cleared.`, 'ok');
  } catch (e) {
    if (handleAuthError(e)) return;
    detailAlert(e.status === 403 ? `Not allowed: ${e.message}` : e.message, 'error');
  }
}

function drawDetailMap(t, reports) {
  if (detailMap) { detailMap.remove(); detailMap = null; }
  if (t.lat === null || t.lat === undefined) return;
  // No animations: the panel re-renders after every action, and removing a map mid-animation throws in Leaflet.
  detailMap = L.map('detail-map', {
    scrollWheelZoom: false, zoomAnimation: false, fadeAnimation: false, markerZoomAnimation: false,
  }).setView([t.lat, t.lng], 18);
  osmLayer().addTo(detailMap);
  const radius = (catInfo(meta, t.category).radius_m) || 50;
  L.circle([t.lat, t.lng], { radius, color: '#0b5cad', weight: 1, dashArray: '4 4', fillOpacity: 0.05 })
    .bindTooltip(`${radius} m dedup radius`).addTo(detailMap);
  L.marker([t.lat, t.lng], { title: `Ticket #${t.id}` }).bindTooltip(`Ticket #${t.id} (centre)`).addTo(detailMap);
  const pts = [[t.lat, t.lng]];
  for (const r of reports) {
    if (r.lat === null || r.lat === undefined) continue;
    pts.push([r.lat, r.lng]);
    L.circleMarker([r.lat, r.lng], {
      radius: 6,
      color: r.counted === false ? '#d7263d' : '#ffffff',
      dashArray: r.counted === false ? '2 2' : null,
      weight: 2,
      fillColor: catInfo(meta, r.category).color || '#607d8b',
      fillOpacity: 0.9,
    }).bindTooltip(`Report #${r.id}${r.counted === false ? ' (likely fake)' : ''}`).addTo(detailMap);
  }
  if (pts.length > 1) detailMap.fitBounds(pts, { padding: [25, 25], maxZoom: 19, animate: false });
  const thisMap = detailMap;
  setTimeout(() => { if (detailMap === thisMap) thisMap.invalidateSize({ animate: false }); }, 50);
}

function wireDetail(t) {
  const el = $('detail');
  $('detail-close').addEventListener('click', closeDetail);
  el.querySelectorAll('[data-act]').forEach((b) => b.addEventListener('click', () => {
    const act = b.dataset.act;
    if (act === 'resolve') return resolveModal(t);
    if (act === 'reject') return rejectModal(t);
    if (act === 'merge') return mergeModal(t);
    if (act === 'category') return categoryModal(t);
    const label = { acknowledged: 'acknowledged', in_progress: 'marked in progress', open: 'reopened' }[act];
    return runAction(() => setStatus(t.id, act), `Ticket #${t.id} ${label}.`);
  }));
  el.querySelectorAll('[data-split]').forEach((b) => b.addEventListener('click', () => {
    const rid = b.dataset.split;
    runAction(async () => {
      const res = await api(`/api/reports/${rid}/split`, { method: 'POST', body: { actor: actor() } });
      const newId = res && res.ticket && res.ticket.id;
      return `Report #${rid} moved to new ticket #${newId ?? '?'}.`;
    });
  }));
  el.querySelectorAll('[data-view3d]').forEach((b) => b.addEventListener('click', () => viewer3dModal(b.dataset.view3d)));
  el.querySelectorAll('[data-mv3d]').forEach((b) => b.addEventListener('click', () => mv3dModal(b.dataset.mv3d)));
  el.querySelectorAll('[data-approve]').forEach((b) => b.addEventListener('click', () => {
    el.querySelectorAll('[data-approve]').forEach((x) => { x.disabled = true; });
    decide(t, b.dataset.approve === '1');
  }));
  el.querySelectorAll('img[data-full]').forEach((img) => img.addEventListener('click', () => photoModal(img.dataset.full, img.alt)));
}

async function loadDetail(id) {
  if (id === null || id === undefined) return;
  try {
    const data = await api(`/api/tickets/${id}`);
    state.detail = data;
    renderDetail(data, Date.now());
  } catch (e) {
    if (handleAuthError(e)) return;
    const el = $('detail');
    el.classList.remove('hidden');
    el.innerHTML = `<div class="alert error">Could not load ticket #${escapeHtml(id)}: ${escapeHtml(e.message)}</div>
      <button type="button" class="secondary" id="detail-close">Close</button>`;
    $('detail-close').addEventListener('click', closeDetail);
  }
}

function closeDetail() {
  clearTimeout(mvTimer);
  state.selectedId = null;
  state.detail = null;
  if (detailMap) { detailMap.remove(); detailMap = null; }
  $('detail').classList.add('hidden');
  $('detail').innerHTML = '';
  $('officer-main').classList.remove('has-detail');
  renderRows();
  if (state.tab === 'priority') { renderPriorityList(); resizeHeatMap(); }
}

function selectTicket(id) {
  state.selectedId = id;
  renderRows();
  if (pri.res) renderPriorityList();
  loadDetail(id).then(() => {
    if (state.tab === 'priority') resizeHeatMap();
    if (window.innerWidth < 1100) $('detail').scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
}

// ------------------------------------------------------ priority + heatmap ----
// Priority list: GET /api/priority — rank chip coloured white (low) → red (high), stacked bar of the
// four priority terms. Heatmap: GET /api/heatmap — 200 m cells coloured white → red with the count printed.

const pri = { res: null, tickets: [], fetchedAt: Date.now(), wired: false };
let heatMap = null;
let heat = null;
let heatPins = null;
let heatLegend = null;
let heatFitted = false;

function heatOpts() {
  return {
    scope: $('heat-scope').value, metric: $('heat-metric').value,
    cell_m: Number($('heat-cell').value) || 200, category: $('heat-cat').value,
  };
}

function wirePriority() {
  if (pri.wired) return;
  pri.wired = true;
  const cats = Object.entries(meta.categories || {}).map(([k, c]) => [k, `${c.icon || ''} ${c.label}`]);
  fillSelect($('pri-cat'), [['all', 'All categories'], ...cats], store.get('ct_pri_cat') || 'all');
  fillSelect($('heat-scope'), SCOPES, store.get('ct_heat_scope') || 'active');
  fillSelect($('heat-metric'), METRICS, store.get('ct_heat_metric') || 'reports');
  fillSelect($('heat-cell'), CELL_SIZES.map((m) => [m, `${m} m`]), store.get('ct_heat_cell') || 200);
  fillSelect($('heat-cat'), [['all', 'All categories'], ...cats], store.get('ct_heat_cat') || 'all');
  $('pri-cat').addEventListener('change', () => { store.set('ct_pri_cat', $('pri-cat').value); loadPriority(); });
  for (const [id, key] of [['heat-scope', 'ct_heat_scope'], ['heat-metric', 'ct_heat_metric'], ['heat-cell', 'ct_heat_cell'], ['heat-cat', 'ct_heat_cat']]) {
    $(id).addEventListener('change', () => { store.set(key, $(id).value); loadHeat(); });
  }
  const list = $('pri-list');
  list.addEventListener('click', (e) => {
    const b = e.target.closest('[data-id]');
    if (!b) return;
    const id = Number(b.dataset.id);
    selectTicket(id);
    panHeatTo(pri.tickets.find((t) => t.id === id));
  });
}

function priorityUrl() {
  const p = new URLSearchParams({ limit: '25', category: $('pri-cat').value || 'all' });
  if (state.ward) p.set('ward', state.ward);
  return `/api/priority?${p.toString()}`;
}

async function loadPriority() {
  try {
    const res = await api(priorityUrl());
    pri.res = res;
    pri.tickets = res.tickets || [];
    pri.fetchedAt = Date.now();
    $('pri-error').classList.add('hidden');
    $('pri-formula').innerHTML = res.formula ? `Priority = ${escapeHtml(res.formula)}` : '';
    renderPriorityList();
    drawHeatPins();
  } catch (e) {
    if (handleAuthError(e)) return;
    $('pri-error').textContent = `Could not load the priority list: ${e.message}`;
    $('pri-error').classList.remove('hidden');
  }
}

function priColor(t) {
  return t.priority_color || gradientColor(t.priority_intensity ?? 0, meta.gradient);
}

const PART_LABEL = { danger: 'danger', severity: 'severity', crowd: 'crowd', sla: 'SLA used', trust: 'reporter trust' };

/** Stacked bar of the priority terms; a negative trust term is drawn as a hatched "−N" segment. */
function priBar(parts, max) {
  const segs = Object.keys(PART_LABEL).map((k) => {
    const v = Number(parts[k]) || 0;
    if (k === 'trust' && v < 0) return '';
    return v > 0 ? `<i class="p-${k}" style="width:${((v / max) * 100).toFixed(2)}%"></i>` : '';
  }).join('');
  const tr = Number(parts.trust) || 0;
  const neg = tr < 0
    ? `<i class="p-trust-neg" style="width:${((-tr / max) * 100).toFixed(2)}%" title="Low-trust reporters: ${Math.round(tr)}"></i>` : '';
  return { segs: segs + neg, negLabel: tr <= -0.5 ? `<span class="pri-neg" title="Low-trust reporters lower the priority">−${Math.round(-tr)}</span>` : '' };
}

function trustNote(t) {
  if (t.trusted_reporters > 0 && t.best_trust !== null && t.best_trust !== undefined) {
    return `<span class="trust-star" title="${escapeHtml(t.trusted_reporters)} trusted reporter(s) — prioritised">⭐ trusted reporter ${pct(t.best_trust)}</span>`;
  }
  return '';
}

function renderPriorityList() {
  const list = $('pri-list');
  if (!pri.res) return;
  if (!pri.tickets.length) {
    list.innerHTML = '<li class="muted empty">No active tickets here. 🎉</li>';
    return;
  }
  // bar scale: the longest bar (positive terms + any negative trust segment) fills the row
  const barLen = (t) => Object.values(t.priority_parts || {}).reduce((a, v) => a + Math.abs(Number(v) || 0), 0) || Number(t.priority) || 0;
  const max = Math.max(Number(pri.res.max_priority) || 0, ...pri.tickets.map(barLen), 1);
  list.innerHTML = pri.tickets.map((t, i) => {
    const rank = t.queue_rank ?? i + 1;
    const col = priColor(t);
    const parts = t.priority_parts || {};
    const tip = Object.keys(PART_LABEL).filter((k) => k !== 'trust' || parts.trust !== undefined)
      .map((k) => `${PART_LABEL[k]} ${Math.round(Number(parts[k]) || 0)}`).join(' + ').replace(/\+ (reporter trust) -/, '− $1 ') +
      ` = ${Math.round(Number(t.priority) || 0)}`;
    const { segs, negLabel } = priBar(parts, max);
    const dangerActive = t.danger && ACTIVE.has(t.status);
    const c = catInfo(meta, t.category);
    return `<li><button type="button" class="pri-item ${dangerActive ? 'pri-danger' : ''} ${t.id === state.selectedId ? 'selected' : ''}"
        data-id="${t.id}" aria-label="Rank ${escapeHtml(rank)}: ${escapeHtml(c.label)}, ticket ${t.id}">
      <span class="rank-chip" style="background:${escapeHtml(col)};color:${textColorFor(col)}" title="Rank ${escapeHtml(rank)} · priority ${escapeHtml(Math.round(Number(t.priority) || 0))}">${escapeHtml(rank)}</span>
      <span class="pri-body">
        <span class="pri-line">${catBadge(meta, t.category)} ${sevDots(t.severity)}
          <span><b>${escapeHtml(t.report_count)}</b> report${t.report_count === 1 ? '' : 's'}</span>
          <span class="muted">${escapeHtml(t.ward_name || t.ward || '')}</span>
          ${ACTIVE.has(t.status) ? slaSpan(t.sla_remaining_s, t.sla_hours, pri.fetchedAt) : statusPill(t.status)}
          <span class="muted">#${t.id}</span> ${trustNote(t)}</span>
        <span class="pri-bar-row"><span class="pri-bar" title="${escapeHtml(tip)}" role="img" aria-label="${escapeHtml(tip)}">${segs}</span>${negLabel}</span>
        <small class="pri-why">${escapeHtml(t.why || '')}</small>
      </span>
      <span class="pri-score" title="${escapeHtml(tip)}">${escapeHtml(Math.round(Number(t.priority) || 0))}</span>
    </button></li>`;
  }).join('');
}

function ensureHeatMap() {
  if (heatMap) { heatMap.invalidateSize({ animate: false }); return; }
  const c = meta.map_center || { lat: 12.9345, lng: 77.5345, zoom: 15 };
  heatMap = L.map('heat-map', { zoomAnimation: false, fadeAnimation: false, markerZoomAnimation: false })
    .setView([c.lat, c.lng], Math.max(13, (c.zoom || 15) - 1));
  osmLayer().addTo(heatMap);
  heat = createHeatLayer(heatMap, { pane: 'heat', zIndex: 330 });
  heatPins = L.layerGroup().addTo(heatMap);
  heatLegend = L.control({ position: 'bottomleft' });
  heatLegend.onAdd = () => L.DomUtil.create('div', 'legend heat-legend-box');
  heatLegend.addTo(heatMap);
}

function resizeHeatMap() {
  if (!heatMap) return;
  setTimeout(() => heatMap && heatMap.invalidateSize({ animate: false }), 60);
}

async function loadHeat() {
  ensureHeatMap();
  const o = heatOpts();
  try {
    const res = await api(heatQuery(o));
    $('heat-error').classList.add('hidden');
    heat.render(res, meta);
    const box = heatLegend.getContainer();
    if (box) box.innerHTML = heatLegendHtml(res, meta);
    const cells = res.cells || [];
    const unit = res.metric === 'tickets' ? 'tickets' : 'reports';
    $('heat-summary').textContent = cells.length
      ? `${res.total} ${unit} in ${cells.length} cells of ${res.cell_m} m · busiest cell ${res.max} (${Math.round(((cells[0] && cells[0].density_km2) || 0)).toLocaleString()} /km²). Click a cell for details.`
      : `No ${unit} for this scope yet.`;
    if (!heatFitted) {
      const w = state.ward && (meta.wards || []).find((x) => x.id === state.ward);
      const b = heat.bounds();
      if (w) heatMap.setView([w.lat, w.lng], 15, { animate: false });
      else if (b) heatMap.fitBounds(b, { padding: [20, 20], maxZoom: 16, animate: false });
      heatFitted = true;
    }
  } catch (e) {
    if (handleAuthError(e)) return;
    $('heat-error').textContent = `Could not load the heatmap: ${e.message}`;
    $('heat-error').classList.remove('hidden');
  }
}

/** Numbered priority pins on top of the heatmap (click = open the ticket). */
function drawHeatPins() {
  if (!heatPins) return;
  heatPins.clearLayers();
  pri.tickets.forEach((t, i) => {
    if (t.lat === null || t.lat === undefined) return;
    const rank = t.queue_rank ?? i + 1;
    const col = priColor(t);
    L.marker([t.lat, t.lng], {
      zIndexOffset: 1000 - Number(rank),
      title: `#${rank} ${catInfo(meta, t.category).label}`,
      icon: L.divIcon({
        className: 'pri-pin-wrap',
        html: `<span class="pri-pin ${t.danger ? 'danger' : ''}" style="background:${escapeHtml(col)};color:${textColorFor(col)}">${escapeHtml(rank)}</span>`,
        iconSize: [24, 24],
        iconAnchor: [12, 12],
      }),
    }).bindTooltip(`#${rank} · ${catInfo(meta, t.category).icon || ''} ${catInfo(meta, t.category).label} · ${t.report_count} report${t.report_count === 1 ? '' : 's'}`)
      .on('click', () => selectTicket(t.id))
      .addTo(heatPins);
  });
}

function panHeatTo(t) {
  if (!heatMap || !t || t.lat === null || t.lat === undefined) return;
  heatMap.setView([t.lat, t.lng], Math.max(heatMap.getZoom(), 16), { animate: false });
}

function loadPriorityTab() {
  wirePriority();
  ensureHeatMap();
  resizeHeatMap();
  loadPriority();
  loadHeat();
}

// ------------------------------------------------------------- insights ----

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const LEVEL_COLOR = { high: '#d7263d', medium: '#e07a00', low: '#e3b505' };
let hsMap = null;
let hsLayer = null;
let insightsWired = false;

function wireInsights() {
  if (insightsWired) return;
  insightsWired = true;
  const month = $('hs-month');
  const next = (new Date().getMonth() + 1) % 12 + 1; // next month, 1..12
  month.innerHTML = MONTHS.map((n, i) => `<option value="${i + 1}" ${i + 1 === next ? 'selected' : ''}>${n}${i + 1 === next ? ' (next month)' : ''}</option>`).join('');
  const cat = $('hs-cat');
  for (const [k, c] of Object.entries(meta.categories || {})) {
    const o = document.createElement('option');
    o.value = k;
    o.textContent = `${c.icon || ''} ${c.label}`;
    cat.appendChild(o);
  }
  month.addEventListener('change', loadHotspots);
  cat.addEventListener('change', loadHotspots);
}

function ensureHsMap() {
  if (hsMap) { hsMap.invalidateSize({ animate: false }); return; }
  const c = meta.map_center || { lat: 12.9345, lng: 77.5345, zoom: 15 };
  hsMap = L.map('hs-map', { zoomAnimation: false, fadeAnimation: false, markerZoomAnimation: false }).setView([c.lat, c.lng], Math.max(13, (c.zoom || 15) - 1));
  osmLayer().addTo(hsMap);
  hsLayer = L.layerGroup().addTo(hsMap);
}

function hotspotPopup(h) {
  const cats = Object.entries(h.categories || {}).map(([k, n]) => `${escapeHtml(catInfo(meta, k).icon || '')} ${escapeHtml(catInfo(meta, k).label)}: ${escapeHtml(n)}`).join('<br>');
  return `<div class="popup"><b class="lvl-${escapeHtml(h.level)}">${escapeHtml((h.level || '').toUpperCase())} risk</b> · score ${escapeHtml(dash(h.score, (x) => Number(x).toFixed(1)))}
    <p style="margin:.3rem 0">${escapeHtml(h.reason || '')}</p>
    <div class="muted">${escapeHtml(h.tickets)} ticket(s) · ${escapeHtml(h.recurrences || 0)} came back after closure${h.last_seen ? ` · last ${escapeHtml(timeAgo(h.last_seen))}` : ''}</div>
    ${cats ? `<div style="margin-top:.25rem;font-size:.8rem">${cats}</div>` : ''}</div>`;
}

async function loadHotspots() {
  ensureHsMap();
  const month = $('hs-month').value;
  const category = $('hs-cat').value;
  $('hs-error').classList.add('hidden');
  $('hs-list').innerHTML = '<li class="muted"><span class="spinner"></span> Predicting…</li>';
  let res;
  try {
    res = await api(`/api/hotspots?category=${encodeURIComponent(category)}&month=${encodeURIComponent(month)}`);
  } catch (e) {
    if (handleAuthError(e)) return;
    $('hs-error').textContent = `Could not load hotspots: ${e.message}`;
    $('hs-error').classList.remove('hidden');
    $('hs-list').innerHTML = '';
    return;
  }
  const spots = res.hotspots || [];
  const based = res.based_on || {};
  $('hs-note').innerHTML = `Based on ${escapeHtml(dash(based.tickets))} ticket(s)` +
    (based.simulated > 0 ? ` · <span class="badge unverified" title="Demo data">includes simulated history (demo): ${escapeHtml(based.simulated)}</span>` : '');
  hsLayer.clearLayers();
  const radius = (res.cell_m || 150) / 2;
  const markers = [];
  spots.forEach((h, i) => {
    const color = LEVEL_COLOR[h.level] || '#607d8b';
    const c = L.circle([h.lat, h.lng], { radius, color, weight: 2, fillColor: color, fillOpacity: 0.28 })
      .bindPopup(hotspotPopup(h), { maxWidth: 280 })
      .bindTooltip(`#${i + 1} · ${h.level} risk`);
    c.addTo(hsLayer);
    markers.push(c);
  });
  if (spots.length) hsMap.fitBounds(spots.map((h) => [h.lat, h.lng]), { padding: [30, 30], maxZoom: 16, animate: false });
  $('hs-list').innerHTML = spots.length ? spots.slice(0, 10).map((h, i) => `
    <li><button type="button" class="hs-item" data-hs="${i}">
      <span class="badge lvl lvl-${escapeHtml(h.level)}">${escapeHtml(h.level)}</span>
      <b>${escapeHtml(dash(h.score, (x) => Number(x).toFixed(1)))}</b>
      <span>${escapeHtml(h.reason || '')}</span>
      <small class="muted">${escapeHtml(h.tickets)} ticket(s) · ${escapeHtml(h.recurrences || 0)} recurrence(s)${h.last_seen ? ` · last ${escapeHtml(timeAgo(h.last_seen))}` : ''}</small>
    </button></li>`).join('')
    : `<li class="muted">No hotspots predicted for ${escapeHtml(MONTHS[Number(month) - 1] || '')} — not enough history yet.</li>`;
  $('hs-list').querySelectorAll('[data-hs]').forEach((b) => b.addEventListener('click', () => {
    const mk = markers[Number(b.dataset.hs)];
    if (!mk) return;
    hsMap.setView(mk.getLatLng(), 17, { animate: false });
    mk.openPopup();
  }));
}

function qTile(value, label, sub = '') {
  return `<div class="tile"><div class="n">${escapeHtml(value)}</div><div class="l">${escapeHtml(label)}</div>${sub ? `<div class="sub muted">${sub}</div>` : ''}</div>`;
}

async function loadQuality() {
  const box = $('quality');
  $('quality-error').classList.add('hidden');
  let q;
  try {
    q = await api('/api/quality');
  } catch (e) {
    if (handleAuthError(e)) return;
    $('quality-error').textContent = `Could not load model quality: ${e.message}`;
    $('quality-error').classList.remove('hidden');
    box.innerHTML = '';
    return;
  }
  const c = q.classification || {};
  const d = q.dedup || {};
  const f = q.fake || {};
  const s = q.sla || {};
  const p = q.proof_of_fix || {};
  const fewshot = Object.entries(c.fewshot_examples || {})
    .map(([k, n]) => `${escapeHtml(catInfo(meta, k).icon || '')} ${escapeHtml(catInfo(meta, k).label)}: <b>${escapeHtml(n)}</b>`).join(' · ');
  box.innerHTML = `
    <div class="qgrid">
      <section><h3>Classification</h3><div class="tiles q">
        ${qTile(dash(c.accuracy, pct), 'AI accuracy', `${escapeHtml(dash(c.ai_correct))} of ${escapeHtml(dash(c.labeled))} officer-labelled`)}
        ${qTile(dash(c.labeled), 'Officer labels')}
      </div>
      <p class="muted" style="font-size:.85rem">Few-shot examples learned: ${fewshot || '–'}</p></section>
      <section><h3>Duplicates</h3><div class="tiles q">
        ${qTile(dash(d.auto_merges), 'Auto-merges')}
        ${qTile(dash(d.split_after_merge), 'Split by officer')}
        ${qTile(dash(d.false_merge_rate, pct), 'False-merge rate')}
        ${qTile(dash(d.officer_merges), 'Missed (officer merged)')}
      </div></section>
      <section><h3>Fake photos</h3><div class="tiles q">
        ${qTile(dash(f.likely_fake), 'Flagged likely fake')}
        ${qTile(dash(f.confirmed_fake), 'Confirmed by officer')}
        ${qTile(dash(f.overturned), 'Overturned')}
      </div></section>
      <section><h3>SLA &amp; closure</h3><div class="tiles q">
        ${qTile(dash(s.rate, pct), 'Within SLA', `${escapeHtml(dash(s.within_sla))} of ${escapeHtml(dash(s.resolved))} resolved`)}
        ${qTile(dash(s.median_hours, (x) => `${Number(x).toFixed(1)} h`), 'Median time to fix')}
        ${qTile(dash(p.verified), 'Proof-of-fix verified')}
        ${qTile(dash(p.forced), 'Force-closed')}
      </div></section>
    </div>
    ${integrityHtml(q.officers)}`;
}

/** "Officer integrity": the same AI checks applied to ward staff (API_V3 §2). */
function integrityHtml(officers) {
  if (!Array.isArray(officers)) return '';
  const n = (v) => escapeHtml(dash(v));
  const rows = officers.map((o) => {
    const flagged = (Number(o.failed_attempts) || 0) > 0 || (Number(o.disputed) || 0) > 0;
    const denied = (Number(o.force_denied) || 0) + (Number(o.reject_denied) || 0);
    return `<tr class="${flagged ? 'flag-row' : ''}">
      <th scope="row">${escapeHtml(o.name || '—')}${flagged ? ' <span class="badge unverified" title="Failed proof-of-fix attempts or citizen disputes">check</span>' : ''}</th>
      <td>${n(o.verified_closures)}</td>
      <td class="${o.failed_attempts > 0 ? 'bad' : ''}">${n(o.failed_attempts)}</td>
      <td>${n(o.force_requests)}${o.force_denied ? ` <small class="bad">(${n(o.force_denied)} denied)</small>` : ''}</td>
      <td>${n(o.reject_requests)}${o.reject_denied ? ` <small class="bad">(${n(o.reject_denied)} denied)</small>` : ''}</td>
      <td class="${o.disputed > 0 ? 'bad' : ''}">${n(o.disputed)}</td>
      <td>${denied ? `<span class="bad">${escapeHtml(denied)}</span>` : '0'}</td>
    </tr>`;
  }).join('');
  return `<section class="integrity"><h3>👮 Officer integrity <small class="muted">— the AI checks officers too</small></h3>
    <p class="muted" style="font-size:.82rem;margin:.1rem 0 .5rem">Failed proof-of-fix attempts (fake, old, far-away or gallery after-photos), requests a supervisor had to decide,
      and closures citizens disputed. Highlighted rows need a look.</p>
    ${rows ? `<div class="table-wrap"><table class="queue integrity-table">
      <thead><tr><th scope="col">Officer</th><th scope="col">Verified closures</th><th scope="col">Failed attempts</th>
        <th scope="col">Force requests</th><th scope="col">Reject requests</th><th scope="col">Disputed by citizens</th><th scope="col">Denied by supervisor</th></tr></thead>
      <tbody>${rows}</tbody></table></div>` : '<p class="muted">No officer activity yet.</p>'}
  </section>`;
}

function loadInsights() {
  wireInsights();
  loadHotspots();
  loadQuality();
}

// ----------------------------------------------------------------- init ----

function switchTab(tab) {
  state.tab = tab;
  document.querySelectorAll('.tabs [role="tab"]').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === tab)));
  const insights = tab === 'insights';
  const priority = tab === 'priority';
  $('officer-main').classList.toggle('hidden', insights);
  $('insights').classList.toggle('hidden', !insights);
  $('list-view').classList.toggle('hidden', priority);
  $('priority-view').classList.toggle('hidden', !priority);
  if (insights) {
    loadInsights();
    return;
  }
  if (priority) {
    loadPriorityTab();
    refreshList();
    return;
  }
  $('ticket-rows').innerHTML = '<tr><td colspan="10" class="empty"><span class="spinner"></span> Loading…</td></tr>';
  refreshList();
}

async function init() {
  meta = await getMeta();
  const sel = $('ward-select');
  for (const w of meta.wards || []) {
    const o = document.createElement('option');
    o.value = w.id;
    o.textContent = w.name;
    sel.appendChild(o);
  }
  sel.value = (meta.wards || []).some((w) => w.id === state.ward) ? state.ward : '';
  state.ward = sel.value;
  sel.addEventListener('change', () => {
    state.ward = sel.value;
    store.set('ct_officer_ward', state.ward);
    refreshList();
    if (state.tab === 'priority') {
      loadPriority();
      const w = (meta.wards || []).find((x) => x.id === state.ward);
      if (w && heatMap) heatMap.setView([w.lat, w.lng], 15, { animate: false });
    }
  });

  const name = $('officer-name');
  name.value = store.get('ct_officer_name') || '';
  name.addEventListener('change', () => store.set('ct_officer_name', name.value.trim()));

  document.querySelectorAll('.tabs [role="tab"]').forEach((b) => b.addEventListener('click', () => switchTab(b.dataset.tab)));

  const rows = $('ticket-rows');
  rows.addEventListener('click', (e) => {
    const tr = e.target.closest('tr[data-id]');
    if (tr) selectTicket(Number(tr.dataset.id));
  });
  rows.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const tr = e.target.closest('tr[data-id]');
    if (tr) { e.preventDefault(); selectTicket(Number(tr.dataset.id)); }
  });

  $('login-form').addEventListener('submit', onLogin);
  $('btn-logout').addEventListener('click', logout);

  if (authRequired() && !getSession()) showLogin();
  else showDash();
}

init().catch((e) => {
  $('dash-view').classList.remove('hidden');
  $('list-error').textContent = `Dashboard failed to start: ${e.message}`;
  $('list-error').classList.remove('hidden');
});
