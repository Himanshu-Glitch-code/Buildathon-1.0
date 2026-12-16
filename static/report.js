// Citizen report flow: photo (live camera or gallery) + GPS pin + text/voice note -> POST /api/reports.
import {
  api, getMeta, escapeHtml, getReporterId, osmLayer, catInfo, sevDots, pct, statusPill, timeAgo,
} from '/static/common.js';
import { mountDepthViewer, renderDepthSummary } from '/static/viewer3d.js';

const $ = (id) => document.getElementById(id);

const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;
const MAX_CAPTURE_SIDE = 1600;
const MAX_VOICE_SECONDS = 30;

const state = {
  photo: null,          // Blob
  photoName: 'photo.jpg',
  captureMode: 'upload',
  lat: null,
  lng: null,
  accuracy: null,       // metres; null once the user drags the pin by hand
  voice: null,          // Blob
  voiceExt: 'webm',
  tilt: null,           // {beta, gamma, screen_angle} recorded at the moment of a live capture
};

// Live-camera proof: a single-use token from POST /api/capture/start (API_V2 §2).
const capTok = { token: null, expiresAt: 0, pending: null };
// Latest DeviceOrientationEvent reading while the camera is open.
const orient = { beta: null, gamma: null, listening: false };

let meta;
let map;
let marker;
let accCircle;
let camStream = null;
let previewUrl = null;

// ---------------------------------------------------------------- photo ----

function cameraSupported() {
  return !!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
}

function setPhoto(blob, name, mode) {
  state.photo = blob;
  state.photoName = name;
  state.captureMode = mode;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = URL.createObjectURL(blob);
  const img = $('preview-img');
  img.onerror = () => {
    img.classList.add('hidden');
    $('photo-meta').textContent = 'Preview not available for this format — it will still be uploaded and checked.';
  };
  img.classList.remove('hidden');
  img.src = previewUrl;
  const kb = Math.round(blob.size / 1024);
  $('photo-meta').textContent = `${mode === 'live_camera' ? 'Live camera photo' : 'From gallery'} · ${kb} KB`;
  $('photo-preview').classList.remove('hidden');
  $('photo-buttons').classList.add('hidden');
  $('camera-panel').classList.add('hidden');
}

function clearPhoto() {
  state.photo = null;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = null;
  $('file-input').value = '';
  $('photo-preview').classList.add('hidden');
  $('photo-buttons').classList.remove('hidden');
}

// ------------------------------------------------- live-capture proof + tilt ----

/** Fetch (or reuse) the single-use capture token. Never throws: a missing token only means "unverified". */
async function ensureCaptureToken(force = false) {
  const fresh = capTok.token && Date.now() < capTok.expiresAt - 15000;
  if (fresh && !force) return capTok.token;
  if (capTok.pending) return capTok.pending;
  capTok.pending = api('/api/capture/start', { method: 'POST', auth: false })
    .then((r) => {
      capTok.token = r && r.token ? r.token : null;
      capTok.expiresAt = Date.now() + 1000 * ((r && r.expires_in) || 600);
      return capTok.token;
    })
    .catch((e) => {
      console.info('capture token unavailable:', e.message);
      capTok.token = null;
      return null;
    })
    .finally(() => { capTok.pending = null; });
  return capTok.pending;
}

function onOrientation(e) {
  if (typeof e.beta === 'number') orient.beta = e.beta;
  if (typeof e.gamma === 'number') orient.gamma = e.gamma;
}

/**
 * Start listening to the phone's tilt sensor. On iOS, DeviceOrientationEvent.requestPermission()
 * must be called synchronously inside the click that opens the camera — so this runs before any await.
 */
function startOrientation() {
  if (orient.listening || !('DeviceOrientationEvent' in window)) return;
  // Listening is harmless without permission (no events arrive), so always listen...
  window.addEventListener('deviceorientation', onOrientation);
  orient.listening = true;
  // ...and ask where the browser requires it (iOS Safari, newer Chrome). Denied -> the 3D map
  // falls back to the road-plane-only method.
  const DOE = window.DeviceOrientationEvent;
  if (typeof DOE.requestPermission === 'function') {
    try {
      DOE.requestPermission().catch(() => {});
    } catch { /* not in a gesture */ }
  }
}

function stopOrientation() {
  if (!orient.listening) return;
  window.removeEventListener('deviceorientation', onOrientation);
  orient.listening = false;
}

function screenAngle() {
  const a = (screen.orientation && typeof screen.orientation.angle === 'number') ? screen.orientation.angle
    : (typeof window.orientation === 'number' ? window.orientation : 0);
  return ((a % 360) + 360) % 360;
}

function stopCamera() {
  if (camStream) camStream.getTracks().forEach((t) => t.stop());
  camStream = null;
  $('video').srcObject = null;
}

async function openCamera() {
  hideError();
  startOrientation();                 // must run inside the click, before any await (iOS)
  ensureCaptureToken();               // in parallel with the camera permission prompt
  try {
    camStream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: 'environment' }, width: { ideal: 1920 }, height: { ideal: 1080 } },
      audio: false,
    });
  } catch (e) {
    showError(`Could not open the camera (${e.name || e.message}). Allow camera access, or choose a photo from your gallery.`);
    return;
  }
  $('video').srcObject = camStream;
  $('camera-panel').classList.remove('hidden');
  $('photo-buttons').classList.add('hidden');
}

function capture() {
  const video = $('video');
  const vw = video.videoWidth;
  const vh = video.videoHeight;
  if (!vw || !vh) {
    showError('Camera is not ready yet — wait a second and try again.');
    return;
  }
  const scale = Math.min(1, MAX_CAPTURE_SIDE / Math.max(vw, vh));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(vw * scale);
  canvas.height = Math.round(vh * scale);
  canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
  // Tilt at the moment of capture (null on laptops / when the sensor is denied).
  const tilt = (typeof orient.beta === 'number' && typeof orient.gamma === 'number')
    ? { beta: orient.beta, gamma: orient.gamma, screen_angle: screenAngle() } : null;
  canvas.toBlob((blob) => {
    if (!blob) { showError('Could not capture the photo. Please try again.'); return; }
    stopCamera();
    stopOrientation();
    setPhoto(blob, `live_${Date.now()}.jpg`, 'live_camera');
    state.tilt = tilt;
    if (tilt) $('photo-meta').textContent += ` · tilt ${Math.round(tilt.beta)}°`;
  }, 'image/jpeg', 0.88);
}

function onFileChosen(e) {
  const file = e.target.files && e.target.files[0];
  if (!file) return;
  if (file.size > MAX_UPLOAD_BYTES) {
    showError(`That photo is ${(file.size / 1048576).toFixed(1)} MB — please pick one under 25 MB.`);
    e.target.value = '';
    return;
  }
  // Upload the original file untouched so the server can read its EXIF (date, camera, GPS).
  setPhoto(file, file.name || 'upload.jpg', 'upload');
  state.tilt = null;
}

// ------------------------------------------------------------- location ----

function setPin(lat, lng, accuracy, recenter) {
  state.lat = lat;
  state.lng = lng;
  state.accuracy = accuracy;
  if (!marker) {
    marker = L.marker([lat, lng], { draggable: true, title: 'Issue location', keyboard: true }).addTo(map);
    marker.on('dragend', () => {
      const p = marker.getLatLng();
      setPin(p.lat, p.lng, null, false);
      $('gps-status').textContent = `Pin moved by hand: ${p.lat.toFixed(5)}, ${p.lng.toFixed(5)}`;
    });
  } else {
    marker.setLatLng([lat, lng]);
  }
  if (accCircle) { accCircle.remove(); accCircle = null; }
  if (accuracy) {
    accCircle = L.circle([lat, lng], { radius: accuracy, color: '#0b5cad', weight: 1, fillOpacity: 0.08 }).addTo(map);
  }
  if (recenter) map.setView([lat, lng], Math.max(map.getZoom(), 17));
}

function locate() {
  const status = $('gps-status');
  if (!navigator.geolocation) {
    status.textContent = 'This browser has no GPS access. Tap the map to drop a pin on the problem.';
    return;
  }
  status.innerHTML = '<span class="spinner"></span> Getting your GPS location…';
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      const { latitude, longitude, accuracy } = pos.coords;
      setPin(latitude, longitude, accuracy, true);
      const acc = Math.round(accuracy);
      status.textContent = `GPS fixed: ${latitude.toFixed(5)}, ${longitude.toFixed(5)} (±${acc} m)` +
        (acc > 50 ? ' — accuracy is low, please check the pin.' : '');
    },
    (err) => {
      const why = err.code === 1 ? 'permission denied' : err.code === 3 ? 'timed out' : 'unavailable';
      status.textContent = `GPS ${why}${window.isSecureContext ? '' : ' (GPS needs HTTPS or localhost)'}. ` +
        'Tap the map to drop a pin on the exact spot.';
    },
    { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 },
  );
}

function initMap() {
  const c = meta.map_center || { lat: 12.9345, lng: 77.5345, zoom: 15 };
  map = L.map('minimap', { zoomControl: true }).setView([c.lat, c.lng], c.zoom || 15);
  osmLayer().addTo(map);
  map.on('click', (e) => {
    setPin(e.latlng.lat, e.latlng.lng, null, false);
    $('gps-status').textContent = `Pin dropped: ${e.latlng.lat.toFixed(5)}, ${e.latlng.lng.toFixed(5)}`;
  });
}

// ---------------------------------------------------------------- voice ----

let recorder = null;
let recChunks = [];
let recTimer = null;
let recStart = 0;

function pickMime() {
  const options = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/mp4', 'audio/mpeg'];
  for (const m of options) {
    if (window.MediaRecorder && MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(m)) return m;
  }
  return '';
}

function extFor(mime) {
  if (!mime) return 'webm';
  if (mime.includes('webm')) return 'webm';
  if (mime.includes('ogg')) return 'ogg';
  if (mime.includes('mp4') || mime.includes('aac')) return 'm4a';
  if (mime.includes('mpeg')) return 'mp3';
  if (mime.includes('wav')) return 'wav';
  return 'webm';
}

async function toggleRecording() {
  if (recorder && recorder.state === 'recording') {
    recorder.stop();
    return;
  }
  hideError();
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (e) {
    showError(`Could not open the microphone (${e.name || e.message}). You can type the note instead.`);
    return;
  }
  const mime = pickMime();
  try {
    recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
  } catch (e) {
    stream.getTracks().forEach((t) => t.stop());
    showError('Voice recording is not supported here — please type the note.');
    return;
  }
  recChunks = [];
  recorder.ondataavailable = (ev) => { if (ev.data && ev.data.size) recChunks.push(ev.data); };
  recorder.onstop = () => {
    stream.getTracks().forEach((t) => t.stop());
    clearInterval(recTimer);
    const type = recorder.mimeType || mime || 'audio/webm';
    const blob = new Blob(recChunks, { type });
    $('btn-rec').textContent = '🎙️ Re-record voice note';
    if (!blob.size) {
      $('rec-status').textContent = 'Nothing was recorded — try again.';
      return;
    }
    state.voice = blob;
    state.voiceExt = extFor(type);
    $('voice-audio').src = URL.createObjectURL(blob);
    $('voice-preview').classList.remove('hidden');
    const secs = Math.round((Date.now() - recStart) / 1000);
    $('rec-status').textContent = `Voice note ready (${secs} s). It will be transcribed on our server.`;
  };
  recorder.start(250);
  recStart = Date.now();
  $('btn-rec').textContent = '⏹ Stop';
  const tick = () => {
    const s = Math.floor((Date.now() - recStart) / 1000);
    $('rec-status').innerHTML = `<span class="rec-dot" aria-hidden="true"></span> Recording… ${s}s / ${MAX_VOICE_SECONDS}s`;
    if (s >= MAX_VOICE_SECONDS && recorder.state === 'recording') recorder.stop();
  };
  tick();
  recTimer = setInterval(tick, 250);
}

function deleteVoice() {
  state.voice = null;
  $('voice-audio').removeAttribute('src');
  $('voice-preview').classList.add('hidden');
  $('rec-status').textContent = '';
  $('btn-rec').textContent = '🎙️ Record voice note';
}

// --------------------------------------------------------------- submit ----

function showError(msg) {
  const el = $('form-error');
  el.textContent = msg;
  el.classList.remove('hidden');
  el.scrollIntoView({ behavior: 'smooth', block: 'center' });
}
function hideError() { $('form-error').classList.add('hidden'); }

async function submit(e) {
  e.preventDefault();
  hideError();
  if (!state.photo) { showError('Please add a photo of the problem (step 1).'); return; }
  if (state.lat === null || state.lng === null) { showError('Please set the location: allow GPS or tap the map (step 2).'); return; }
  if (recorder && recorder.state === 'recording') { showError('Stop the voice recording first.'); return; }

  const fd = new FormData();
  fd.append('photo', state.photo, state.photoName);
  fd.append('lat', String(state.lat));
  fd.append('lng', String(state.lng));
  if (state.accuracy !== null && state.accuracy !== undefined) fd.append('accuracy', String(state.accuracy));
  const note = $('note').value.trim();
  if (note) fd.append('note', note);
  if (state.voice) fd.append('voice', state.voice, `voice.${state.voiceExt}`);
  fd.append('capture_mode', state.captureMode);
  fd.append('reporter_id', getReporterId());

  const btn = $('btn-submit');
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span> Checking photo, location and duplicates…';
  if (state.captureMode === 'live_camera') {
    const token = await ensureCaptureToken();          // refreshed if it expired while the user typed
    if (token) fd.append('capture_token', token);
    if (state.tilt) {
      fd.append('tilt_beta', String(state.tilt.beta));
      fd.append('tilt_gamma', String(state.tilt.gamma));
      fd.append('screen_angle', String(state.tilt.screen_angle));
    }
  }
  try {
    const res = await api('/api/reports', { method: 'POST', body: fd, auth: false });
    showResult(res);
  } catch (err) {
    if (err.status === 429) {
      showError(`⏳ ${err.message} Your photo and note are still here — try again a little later.`);
    } else {
      showError(`Could not submit: ${err.message}`);
    }
  } finally {
    // The token is single use: the next submit (or retry) asks for a fresh one.
    capTok.token = null;
    btn.disabled = false;
    btn.textContent = 'Submit report';
  }
}

function dedupLine(res) {
  const d = res.dedup || {};
  const tid = escapeHtml(res.ticket_id);
  if (d.decision === 'merged' || res.merged) {
    const others = Math.max(0, (res.ticket_report_count || 1) - 1);
    return `🔗 Merged with <b>${others}</b> other report${others === 1 ? '' : 's'} → <b>Ticket #${tid}</b>`;
  }
  if (d.decision === 'new_possible_duplicate') {
    return `🆕 New ticket <b>#${tid}</b> <span class="badge dup">possible duplicate of #${escapeHtml(d.possible_duplicate_of)}</span> — an officer will check.`;
  }
  return `🆕 New ticket <b>#${tid}</b> — you are the first to report this.`;
}

function liveLine(res) {
  if (res.live_verified === true) return '<dt>Photo</dt><dd><span class="badge ok">Live photo verified ✓</span></dd>';
  if (state.captureMode === 'live_camera' && res.live_verified === false) {
    return '<dt>Photo</dt><dd><span class="badge unverified">Live photo not verified</span> <small class="muted">(the camera session expired — still filed)</small></dd>';
  }
  return '';
}

function authBlock(a) {
  if (!a || a.verdict === 'ok') return '';
  const flags = (a.flags || []).map((f) => `<li>${escapeHtml(f.msg)}</li>`).join('');
  if (a.verdict === 'likely_fake') {
    return `<div class="alert error"><b>We could not verify this photo (risk ${escapeHtml(a.risk)}/100).</b>
      It looks re-used or downloaded, so it goes to an officer for manual review and will not appear on the public map until checked.
      ${flags ? `<ul class="flag-list">${flags}</ul>` : ''}</div>`;
  }
  return `<div class="alert warn"><b>Photo marked “unverified” (risk ${escapeHtml(a.risk)}/100).</b> Your report is filed; an officer may double-check it.
    ${flags ? `<ul class="flag-list">${flags}</ul>` : ''}</div>`;
}

function showResult(res) {
  const c = catInfo(meta, res.category);
  const top3 = (res.top3 || []).map((t) => `${escapeHtml(catInfo(meta, t.category).label)} ${pct(t.p)}`).join(' · ');
  const head = res.uncertain
    ? `<div class="result-head"><span class="icon" aria-hidden="true">🤔</span> AI is not sure — an officer will check</div>
       <p class="muted">Best guesses: ${top3 || '—'}</p>`
    : `<div class="result-head"><span class="icon" aria-hidden="true">${escapeHtml(c.icon || '')}</span>${escapeHtml(res.category_label || c.label)}
         <small class="muted">${pct(res.confidence)} sure</small></div>`;
  const danger = res.danger
    ? `<div class="danger-banner">⚠️ Danger to life — sent straight to the top of the ward officer's queue.
         ${res.danger_reason ? `<small>${escapeHtml(res.danger_reason)}</small>` : ''}</div>`
    : '';
  const reasons = ((res.dedup && res.dedup.reasons) || []).map((r) => `<li>${escapeHtml(r)}</li>`).join('');
  const noteBits = [];
  if (res.note_text) noteBits.push(`<dt>Your note${res.note_lang ? ` (${escapeHtml(res.note_lang)})` : ''}</dt><dd>${escapeHtml(res.note_text)}</dd>`);
  if (res.note_en) noteBits.push(`<dt>In English</dt><dd>${escapeHtml(res.note_en)}</dd>`);
  const t = res.timing_ms || {};
  const timing = Object.entries(t).filter(([k]) => k !== 'total').map(([k, v]) => `${escapeHtml(k)} ${escapeHtml(v)}`).join(' · ');

  const el = $('result');
  el.innerHTML = `
    <div class="card">
      <h2>✅ Report #${escapeHtml(res.report_id)} received</h2>
      ${danger}
      ${head}
      <dl class="kv" style="margin-top:.6rem">
        <dt>Severity</dt><dd>${sevDots(res.severity)} ${escapeHtml(res.severity)}/5</dd>
        <dt>Ticket</dt><dd>${dedupLine(res)}</dd>
        ${liveLine(res)}
        ${noteBits.join('')}
      </dl>
      ${reasons ? `<details style="margin-top:.4rem"><summary class="muted">Why we ${res.merged ? 'merged' : 'kept it separate'}</summary><ul class="flag-list">${reasons}</ul></details>` : ''}
      ${authBlock(res.authenticity)}
      <div id="depth-box" class="stack" style="margin-top:.8rem"></div>
      <div id="mv-box" class="stack mv3d-box hidden" style="margin-top:.8rem" aria-live="polite"></div>
      <p class="muted" style="font-size:.8rem;margin-top:.8rem">Analysed on our own server in ${escapeHtml(t.total ?? '—')} ms${timing ? ` (${timing})` : ''}.</p>
      <div class="row" style="margin-top:.6rem">
        <button type="button" id="btn-again" class="grow">Report another</button>
        <a class="btn secondary grow" href="/map">See the public map</a>
        <button type="button" id="btn-result-my" class="secondary grow">📋 My reports</button>
      </div>
    </div>`;
  $('report-form').classList.add('hidden');
  el.classList.remove('hidden');
  el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  $('btn-again').addEventListener('click', () => window.location.reload());
  $('btn-result-my').addEventListener('click', () => openMyReports());
  trackDepth(res.report_id, res.depth_status);
  trackMultiView(res.ticket_id, res.report_id);
}

// ----------------------------------------------- multi-view 3D (API_V3 §1) ----
// The ticket's 3D model is rebuilt whenever another citizen's photo of the same hole arrives; poll
// the public ticket view to tell this citizen whether their photo joined it.

const MV_POLL_MS = 3000;
const MV_POLL_MAX_MS = 90000;

function mvForMe(mv, reportId) {
  const rid = Number(reportId);
  if ((mv.rejected_views || []).some((r) => Number(r.report_id) === rid)) {
    const r = mv.rejected_views.find((x) => Number(x.report_id) === rid);
    return `<div class="alert warn">Your photo could not be matched to the other angles (${escapeHtml(r.reason || 'no common features')}). The model uses the others.</div>`;
  }
  return '';
}

async function trackMultiView(ticketId, reportId) {
  const box = $('mv-box');
  const started = Date.now();
  let viewer = null;
  let mod = null;
  let lastStatus = null;
  let nullPolls = 0;
  for (;;) {
    let t;
    try {
      const res = await api(`/api/public/tickets/${encodeURIComponent(ticketId)}`, { auth: false });
      t = res && res.ticket;
    } catch (e) {
      if (e.status === 404) { box.classList.add('hidden'); return; }   // e.g. held for review
      t = null;
    }
    const mv = t && t.mv3d;
    if (!mv) {
      if (++nullPolls >= 3) return;                                   // no 3D model for this kind of issue
    } else if (mv.status !== lastStatus) {
      lastStatus = mv.status;
      box.classList.remove('hidden');
      if (!mod) mod = await import('/static/mv3d.js');
      const n = mv.views_total ?? '';
      if (mv.status === 'queued' || mv.status === 'running') {
        box.innerHTML = `<p class="muted"><span class="spinner"></span> Building a 3D model of this hole from ${escapeHtml(n || 'several')} citizens' photos…</p>`;
      } else if (mv.status === 'insufficient') {
        box.innerHTML = `<div class="alert info">📐 <b>Need one more photo from a different angle</b> to build a 3D model of this hole.
          If you can do it safely, step a few metres to the side and report it again — or ask a neighbour.</div>`;
        return;
      } else if (mv.status === 'failed') {
        box.innerHTML = `<p class="muted">The 3D model could not be built (${escapeHtml((mv.notes && mv.notes[0]) || 'not enough matching detail')}). Your report is still filed.</p>`;
        return;
      } else if (mv.status === 'done') {
        const used = mv.views_used ?? n;
        box.innerHTML = `
          <div class="alert ok"><b>🧊 Your photo joined a 3D model built from ${escapeHtml(used)} angle${Number(used) === 1 ? '' : 's'}.</b>
            Combining several citizens' photos measures the hole far more accurately than one photo.</div>
          ${mvForMe(mv, reportId)}
          <div id="mv-summary">${mod.renderMvSummary(mv, { reportId })}</div>
          <button type="button" class="secondary" id="btn-mv3d">🧊 View 3D model</button>
          <div id="mv-host"></div>`;
        const btn = box.querySelector('#btn-mv3d');
        btn.addEventListener('click', async () => {
          const host = box.querySelector('#mv-host');
          if (viewer) {
            viewer.dispose();
            viewer = null;
            btn.textContent = '🧊 View 3D model';
            box.querySelector('#mv-summary').classList.remove('hidden');
            return;
          }
          btn.textContent = 'Hide 3D model';
          box.querySelector('#mv-summary').classList.add('hidden');      // the viewer repeats the numbers
          viewer = await mod.mountMultiView(host, ticketId);
        });
        return;
      }
    }
    if (Date.now() - started > MV_POLL_MAX_MS) {
      if (lastStatus === 'queued' || lastStatus === 'running') {
        box.innerHTML = '<p class="muted">The 3D model is still building — it will appear on the public map when ready.</p>';
      }
      return;
    }
    await new Promise((r) => setTimeout(r, MV_POLL_MS));
  }
}

// ---------------------------------------------------- my reports (API_V3 §3) ----

const TRUST_TEXT = { new: 'New reporter', normal: 'Reporter', trusted: 'Trusted reporter ⭐', low: 'Low trust' };

function closureText(r) {
  if (r.status !== 'resolved') return '';
  if (r.closure_verified === true) return '<span class="badge ok" title="The officer\'s after photo passed the AI checks at the spot">Fix verified ✓</span>';
  if (r.closure_verified === false) return '<span class="badge unverified" title="Closed by a supervisor without photo proof">Closed without photo proof</span>';
  return '';
}

function myReportItem(r) {
  const c = catInfo(meta, r.category);
  return `<li class="my-item" data-ticket="${escapeHtml(r.ticket_id)}">
    <div class="my-photos">
      ${r.thumb_url ? `<figure><img src="${escapeHtml(r.thumb_url)}" alt="Your photo" loading="lazy"><figcaption>Your photo</figcaption></figure>` : ''}
      ${r.after_url ? `<figure><img src="${escapeHtml(r.after_url)}" alt="After repair" loading="lazy"><figcaption>After</figcaption></figure>` : ''}
    </div>
    <div class="my-info">
      <div class="row" style="gap:.35rem">${escapeHtml(c.icon || '')} <b>${escapeHtml(r.category_label || c.label)}</b> ${statusPill(r.status)} ${closureText(r)}
        ${r.disputed ? '<span class="badge review">Disputed — under review</span>' : ''}</div>
      <div class="muted" style="font-size:.8rem">Report #${escapeHtml(r.report_id)} · ticket #${escapeHtml(r.ticket_id)} · ${escapeHtml(timeAgo(r.created_at))}</div>
      ${r.can_dispute ? `<button type="button" class="small secondary" data-dispute="${escapeHtml(r.ticket_id)}">⚠️ Not fixed? Dispute</button>
        <form class="dispute-form stack hidden" data-dispute-form="${escapeHtml(r.ticket_id)}">
          <label for="dn-${escapeHtml(r.ticket_id)}">What is still wrong?</label>
          <textarea id="dn-${escapeHtml(r.ticket_id)}" maxlength="500" placeholder="e.g. Still there — the hole was only covered with mud"></textarea>
          <div class="row"><button type="submit" class="small danger">Send dispute</button>
            <button type="button" class="small ghost" data-dispute-cancel>Cancel</button></div>
          <div class="dispute-msg" role="status"></div>
        </form>` : ''}
    </div>
  </li>`;
}

async function loadMyReports() {
  const body = $('my-body');
  body.innerHTML = '<p class="muted"><span class="spinner"></span> Loading…</p>';
  let res;
  try {
    res = await api(`/api/my/reports?reporter_id=${encodeURIComponent(getReporterId())}`, { auth: false });
  } catch (e) {
    body.innerHTML = `<div class="alert error">Could not load your reports: ${escapeHtml(e.message)}</div>`;
    return;
  }
  const tr = res.trust || {};
  const lvl = tr.level || 'new';
  const reports = res.reports || [];
  body.innerHTML = `
    <div class="trust-card trust-${escapeHtml(lvl)}">
      <div class="trust-score">${escapeHtml(pct(tr.score))}</div>
      <div><b>${escapeHtml(TRUST_TEXT[lvl] || lvl)}</b>
        <div class="muted" style="font-size:.82rem">${escapeHtml(tr.confirmed ?? 0)} report(s) confirmed by officers · ${escapeHtml(tr.fakes ?? 0)} flagged as fake</div>
        ${lvl === 'trusted' ? '<div style="font-size:.85rem;margin-top:.2rem">⭐ Your reports are <b>prioritised</b> — the city fixes them sooner.</div>'
    : lvl === 'low' ? '<div style="font-size:.85rem;margin-top:.2rem">Some of your photos looked re-used or downloaded. Take photos on the spot with the live camera to rebuild trust.</div>'
      : '<div style="font-size:.85rem;margin-top:.2rem">Genuine reports that officers confirm raise your trust — <b>trusted reports are prioritised</b>.</div>'}
      </div>
    </div>
    ${reports.length ? `<ul class="my-list">${reports.map(myReportItem).join('')}</ul>`
    : '<p class="muted">No reports from this device yet. Reports are linked to this browser, not to your name.</p>'}`;
  wireDisputes(body);
}

function wireDisputes(body) {
  body.querySelectorAll('[data-dispute]').forEach((b) => b.addEventListener('click', () => {
    const f = body.querySelector(`[data-dispute-form="${b.dataset.dispute}"]`);
    f.classList.remove('hidden');
    b.classList.add('hidden');
    f.querySelector('textarea').focus();
  }));
  body.querySelectorAll('[data-dispute-cancel]').forEach((b) => b.addEventListener('click', () => {
    const f = b.closest('form');
    f.classList.add('hidden');
    body.querySelector(`[data-dispute="${f.dataset.disputeForm}"]`).classList.remove('hidden');
  }));
  body.querySelectorAll('[data-dispute-form]').forEach((f) => f.addEventListener('submit', async (e) => {
    e.preventDefault();
    const tid = f.dataset.disputeForm;
    const note = f.querySelector('textarea').value.trim();
    const msg = f.querySelector('.dispute-msg');
    const btn = f.querySelector('button[type=submit]');
    if (!note) { msg.className = 'dispute-msg alert error'; msg.textContent = 'Please say what is still wrong.'; return; }
    btn.disabled = true;
    try {
      await api(`/api/tickets/${encodeURIComponent(tid)}/dispute`, { method: 'POST', body: { reporter_id: getReporterId(), note }, auth: false });
      msg.className = 'dispute-msg alert ok';
      msg.textContent = `Thanks — ticket #${tid} has been reopened and flagged for review. The closing officer will be asked to explain.`;
      f.querySelector('textarea').disabled = true;
      setTimeout(loadMyReports, 2500);
    } catch (ex) {
      msg.className = 'dispute-msg alert error';
      msg.textContent = ex.status === 403 ? 'Only a device that reported this issue can dispute it.'
        : ex.status === 400 ? `Cannot dispute: ${ex.message}` : `Could not send: ${ex.message}`;
      btn.disabled = false;
    }
  }));
}

function openMyReports() {
  const sec = $('my-reports');
  sec.classList.remove('hidden');
  $('btn-my').setAttribute('aria-expanded', 'true');
  loadMyReports();
  sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function closeMyReports() {
  $('my-reports').classList.add('hidden');
  $('btn-my').setAttribute('aria-expanded', 'false');
}

function depthDone(box, reportId, summary) {
  box.innerHTML = `
    <div class="alert ok"><b>🧊 3D map ready.</b> We rebuilt the surface from your photo.</div>
    <div id="depth-summary">${renderDepthSummary(summary)}</div>
    <button type="button" class="secondary" id="btn-3d">View 3D map</button>
    <div id="viewer-host"></div>`;
  let viewer = null;
  const btn = box.querySelector('#btn-3d');
  const summaryEl = box.querySelector('#depth-summary');
  btn.addEventListener('click', async () => {
    const host = box.querySelector('#viewer-host');
    if (viewer) {
      viewer.dispose();
      viewer = null;
      btn.textContent = 'View 3D map';
      summaryEl.classList.remove('hidden');
      return;
    }
    btn.textContent = 'Hide 3D map';
    summaryEl.classList.add('hidden'); // the viewer shows the same numbers under the 3D view
    viewer = await mountDepthViewer(host, reportId);
  });
}

async function trackDepth(reportId, initialStatus) {
  const box = $('depth-box');
  let status = initialStatus;
  if (status === 'skipped') {
    box.innerHTML = '<p class="muted">3D map not built for this photo.</p>';
    return;
  }
  const started = Date.now();
  while (status === 'queued' || status === 'running') {
    box.innerHTML = '<p class="muted"><span class="spinner"></span> Building a 3D map of the road surface…</p>';
    if (Date.now() - started > 60000) {
      box.innerHTML = '<p class="muted">The 3D map is taking longer than usual — the officer will see it when it is ready.</p>';
      return;
    }
    await new Promise((r) => setTimeout(r, 2000));
    try {
      const rep = await api(`/api/reports/${encodeURIComponent(reportId)}`);
      status = rep.depth_status;
      if (status === 'done') { depthDone(box, reportId, rep.depth_summary); return; }
    } catch (e) {
      box.innerHTML = `<p class="muted">Could not check the 3D map status (${escapeHtml(e.message)}).</p>`;
      return;
    }
  }
  if (status === 'done') {
    try {
      const rep = await api(`/api/reports/${encodeURIComponent(reportId)}`);
      depthDone(box, reportId, rep.depth_summary);
    } catch (e) {
      box.innerHTML = `<p class="muted">3D map is ready but could not be loaded (${escapeHtml(e.message)}).</p>`;
    }
  } else if (status === 'failed') {
    box.innerHTML = '<p class="muted">The 3D map could not be built for this photo. Your report is still filed.</p>';
  } else if (status === 'skipped') {
    box.innerHTML = '<p class="muted">3D map not built for this photo.</p>';
  } else {
    box.innerHTML = '';
  }
}

// ----------------------------------------------------------------- init ----

async function init() {
  meta = await getMeta();
  initMap();
  locate();

  if (cameraSupported()) {
    $('btn-camera').addEventListener('click', openCamera);
  } else {
    $('btn-camera').classList.add('hidden');
    $('camera-unavailable').classList.remove('hidden');
  }
  $('btn-capture').addEventListener('click', capture);
  $('btn-camera-cancel').addEventListener('click', () => {
    stopCamera();
    stopOrientation();
    $('camera-panel').classList.add('hidden');
    $('photo-buttons').classList.remove('hidden');
  });
  $('btn-gallery').addEventListener('click', () => $('file-input').click());
  $('file-input').addEventListener('change', onFileChosen);
  $('btn-photo-clear').addEventListener('click', clearPhoto);
  $('btn-gps').addEventListener('click', locate);

  const canRecord = !!(window.MediaRecorder && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.isSecureContext);
  if (canRecord) {
    $('btn-rec').addEventListener('click', toggleRecording);
  } else {
    $('btn-rec').classList.add('hidden');
    $('rec-unavailable').classList.remove('hidden');
  }
  $('btn-voice-del').addEventListener('click', deleteVoice);
  $('report-form').addEventListener('submit', submit);
  $('btn-my').addEventListener('click', () => ($('my-reports').classList.contains('hidden') ? openMyReports() : closeMyReports()));
  $('btn-my-close').addEventListener('click', closeMyReports);
  if (window.location.hash === '#mine') openMyReports();
  window.addEventListener('pagehide', () => { stopCamera(); stopOrientation(); });
}

init().catch((e) => showError(`Page failed to start: ${e.message}`));
