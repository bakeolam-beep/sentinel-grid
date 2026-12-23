/* Sentinel Grid — tactical C2 HUD application */
"use strict";

/* ---------- constants ---------- */
const MAP_CENTER = [3.3792, 6.5244];
const MAP_ZOOM = 9.5;
const MAP_PITCH = 45;
const MAP_BEARING = -15;
const MAP_STYLE = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';
const CATEGORY_COLORS = {
  fire: '#ff3d58', security: '#ffd166', accident: '#fca311', flood: '#06b6d4',
  weather: '#94a3b8', protest: '#fb923c', utility: '#818cf8', health: '#22c55e', other: '#64748b',
};
const BLAST_RADII = {
  fire: [300, 800, 1500], security: [500, 1200, 2200], accident: [200, 500, 1000],
  flood: [1000, 2500, 4000], weather: [5000, 12000, 20000], protest: [400, 1000, 1800],
  utility: [800, 1800, 3000], health: [400, 1000, 1800], other: [300, 800, 1500],
};
const EMPTY_FC = { type: 'FeatureCollection', features: [] };
/* Literal color constants for MapLibre paint properties — CSS var() is invalid in MapLibre API calls */
const MAP_COLORS = {
  cyan: '#00f0ff', cyanDim: 'rgba(0,240,255,0.10)', cyanMid: 'rgba(0,240,255,0.22)',
  crimson: '#ff2a55', amber: '#ffaa00', green: '#00ff88',
  alert: '#f43f5e', warning: '#f59e0b', success: '#10b981', signal: '#38bdf8',
  fire: '#ef4444', accident: '#f97316', security: '#dc2626', protest: '#a855f7',
  utility: '#eab308', flood: '#3b82f6', weather: '#38bdf8', health: '#10b981',
  other: '#64748b', muted: '#64748b', text: '#d1d5db', border: '#1e3a4a',
  bg: '#040a12', dark: '#0a1c2b', lagoon: '#082a3a',
};
const FALLBACK_STYLE = {
  version: 8,
  sources: {},
  layers: [
    { id: 'bg', type: 'background', paint: { 'background-color': MAP_COLORS.bg } }
  ]
};

/* ---------- state ---------- */
const S = {
  me: null,
  map: null,
  mapReady: false,
  alerts: [],
  events: [],
  zones: [],
  overview: {},
  selectedId: null,
  selectedDetail: null,
  selectedAlert: null,
  tab: 'alerts',
  sse: null,
  radarCtx: null,
  radarW: 0,
  radarH: 0,
  radarFrame: null,
  radarRunning: false,
  radarT: 0,
  loginInFlight: false,
  scrubTime: null,
  anomalies: [],
  usingFallbackStyle: false,
};
let mapInitialized = false;

/* ---------- elements ---------- */
const $ = (id) => document.getElementById(id);

/* ---------- utils ---------- */
function escapeHtml(v) {
  return String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function fmtTime(iso) {
  if (!iso) return '';
  const d = new Date(iso.replace('Z', '+00:00'));
  return isNaN(d) ? '' : d.toLocaleTimeString(undefined, { hour12: false });
}

function icon(sym) {
  return '<svg class="icon" width="10" height="10"><use href="#icon-' + escapeHtml(sym) + '"/></svg>';
}

function fmtCount(n) {
  if (n == null) return '\u2014';
  if (n > 999) return (n / 1000).toFixed(1).replace('.0', '') + 'k';
  return String(n);
}

function api(path, opts = {}) {
  const headers = Object.assign({ 'X-Requested-With': 'XMLHttpRequest' }, (opts && opts.headers) || {});
  let body = opts.body;
  if (body !== undefined && body !== null) {
    if (typeof body === 'string') {
      // caller already stringified; pass through
    } else {
      body = JSON.stringify(body);
      headers['Content-Type'] = headers['Content-Type'] || 'application/json';
    }
  }
  return fetch(path, Object.assign({}, opts, { headers, body })).then(async (resp) => {
    if (resp.status === 401 && path !== '/v1/auth/me') { showView('login'); throw new Error('unauthorized'); }
    if (!resp.ok) {
      let detail = '';
      try { detail = (await resp.json()).message || ''; } catch (e) {}
      throw new Error(detail || 'HTTP ' + resp.status);
    }
    return resp.json();
  }).catch((err) => {
    console.error('API error', path, err.message);
    throw err;
  });
}

/* ---------- toast notifications ---------- */
function showToast(message, kind) {
  kind = kind || 'success';
  const container = $('toast-container');
  if (!container) return;
  const toast = document.createElement('div');
  toast.className = 'toast ' + (kind === 'error' ? 'error' : (kind === 'success' ? 'success' : ''));
  toast.textContent = message;
  container.appendChild(toast);
  setTimeout(() => {
    if (toast.parentNode) toast.parentNode.removeChild(toast);
  }, 4000);
}

/* ---------- view switching (single source of truth: body.dataset.view) ---------- */
function showView(which) {
  document.body.dataset.view = which;

  const lv = $('login-view');
  const fv = $('feed-view');
  if (which === 'login') {
    lv.hidden = false;  lv.style.display = 'flex';
    fv.hidden = true;    fv.style.display = 'none';
    startLoginCanvas();
    startRadar();
    const emailInput = document.getElementById('login-email');
    if (emailInput) emailInput.focus();
    const errEl = $('login-error');
    if (errEl) errEl.textContent = '';
    const btn = $('login-submit');
    if (btn) { btn.disabled = false; btn.textContent = 'AUTHENTICATE'; }
  } else if (which === 'feed') {
    fv.hidden = false;  fv.style.display = 'block';
    lv.hidden = true;    lv.style.display = 'none';
    stopLoginCanvas();
    const cv = $('bg-canvas');
    if (cv) { const ctx = cv.getContext('2d'); if (ctx) ctx.clearRect(0,0,cv.width,cv.height); }
    if (S.map) setTimeout(() => S.map.resize(), 50);
    if (!mapInitialized) { initMap(); mapInitialized = true; }
    updateTopbarUser();
    startSse();
    startPolling();
    loadAll();
  }
}

/* ---------- checkAuth / enterFeed ---------- */
function checkAuth() {
  api('/v1/auth/me').then((me) => { S.me = me; enterFeed(); }).catch(() => showView('login'));
}

function enterFeed() {
  updateTopbarUser();
  showView('feed');
}

/* ---------- login form handler ---------- */
function onLogin(e) {
  e.preventDefault();
  if (S.loginInFlight) return;
  S.loginInFlight = true;
  const btn = $('login-submit');
  const email = $('login-email').value;
  const password = $('login-password').value;
  const err = $('login-error');
  err.textContent = '';
  btn.disabled = true;
  btn.textContent = 'AUTHENTICATING...';
  api('/v1/auth/login', {
    method: 'POST',
    body: { email, password },
  }).then((me) => {
    S.me = me;
    S.loginInFlight = false;
    err.textContent = '';
    btn.textContent = 'AUTHENTICATED';
    showView('feed');           // HIDES LOGIN, SHOWS FEED synchronously
    connectSSE();
    loadAll();
    setTimeout(() => { btn.disabled = false; btn.textContent = 'AUTHENTICATE'; }, 300);
  }).catch((er) => {
    S.loginInFlight = false;
    btn.disabled = false;
    btn.textContent = 'AUTHENTICATE';
    err.textContent = er.message || 'Authentication failed';
  });
}

/* ---------- logout ---------- */
function onLogout() {
  api('/v1/auth/logout', { method: 'POST', headers: { 'X-Requested-With': 'XMLHttpRequest' } })
    .then(() => { resetState(); stopPolling(); showView('login'); })
    .catch(() => { resetState(); stopPolling(); showView('login'); });
}

function resetState() {
  S.me = null;
  S.selectedId = null;
  S.selectedDetail = null;
  S.alerts = [];
  S.events = [];
  S.overview = {};
  if (S.sse) { S.sse.close(); S.sse = null; }
  setLiveStatus(false);
  setTimeout(() => {
    const emailInput = document.getElementById('login-email');
    if (emailInput) emailInput.focus();
    }, 50);
}

function updateTopbarUser() {
  const me = S.me || {};
  const emailEl = $('user-email');
  const roleEl = $('role-badge');
  if (emailEl) emailEl.textContent = me.email || '\u2014';
  if (roleEl) {
    const r = String(me.role || 'viewer');
    roleEl.setAttribute('data-role', r);
    roleEl.textContent = r.toUpperCase();
  }
}

/* ---------- radar canvas (login background) ---------- */
function initRadar() {
  const canvas = $('bg-canvas');
  if (!canvas || S.radarCtx) return;
  S.radarCtx = canvas.getContext('2d');
  resizeRadar();
  window.addEventListener('resize', resizeRadar);
  startRadar();
}

function resizeRadar() {
  const canvas = $('bg-canvas');
  if (!canvas || !S.radarCtx) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.offsetWidth || window.innerWidth;
  const h = canvas.offsetHeight || window.innerHeight;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  canvas.style.width = w + 'px';
  canvas.style.height = h + 'px';
  S.radarW = w;
  S.radarH = h;
  S.radarCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
}

function startRadar() {
  if (!S.radarCtx || S.radarRunning) return;
  S.radarRunning = true;
  S.radarT = 0;
  let last = 0;
  const loop = (ts) => {
    if (!S.radarRunning) return;
    if (ts - last >= 33) {
      last = ts;
      drawRadarFrame();
    }
    S.radarFrame = requestAnimationFrame(loop);
  };
  S.radarFrame = requestAnimationFrame(loop);
}

function stopRadar() {
  S.radarRunning = false;
  if (S.radarFrame) { cancelAnimationFrame(S.radarFrame); S.radarFrame = null; }
}

function clearRadarCanvas() {
  const ctx = S.radarCtx;
  if (ctx) ctx.clearRect(0, 0, S.radarW || 0, S.radarH || 0);
}

function stopLoginCanvas() {
  S.radarRunning = false;
  if (S.radarFrame) { cancelAnimationFrame(S.radarFrame); S.radarFrame = null; }
}

function startLoginCanvas() {
  S.radarRunning = true;
  S.radarT = 0;
  S.radarFrame = requestAnimationFrame(function loop(ts) {
    if (!S.radarRunning) return;
    if (ts - S.radarT >= 33) { S.radarT = ts; drawRadarFrame(); }
    S.radarFrame = requestAnimationFrame(loop);
  });
}

/* ---------- radar animation ---------- */
function drawRadarFrame() {
  const ctx = S.radarCtx;
  const w = S.radarW;
  const h = S.radarH;
  if (!ctx || !w || !h) return;
  ctx.clearRect(0, 0, w, h);
  S.radarT += 0.015;
  const cx = w / 2;
  const cy = h / 2;
  const t = S.radarT;

  // 1. Dark radial vignette
  const grad = ctx.createRadialGradient(cx, cy, 0, cx, cy, Math.max(w, h));
  grad.addColorStop(0, 'rgba(2, 4, 18, 0.8)');
  grad.addColorStop(1, 'rgba(2, 4, 18, 1)');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, w, h);

  // 2. Lat/Lon graticule every 80px
  ctx.strokeStyle = 'rgba(0, 240, 255, 0.035)';
  ctx.lineWidth = 1;
  const graticuleInterval = 80;
  const stepX = Math.round((cx / (w / 2)) * graticuleInterval);
  const stepY = Math.round((cy / (h / 2)) * graticuleInterval);
  for (let x = -cx; x <= cx; x += stepX) {
    const sx = cx + x;
    if (sx > 0 && sx < w) {
      ctx.beginPath();
      ctx.moveTo(sx, 0);
      ctx.lineTo(sx, h);
      ctx.stroke();
    }
  }
  for (let y = -cy; y <= cy; y += stepY) {
    const sy = cy + y;
    if (sy > 0 && sy < h) {
      ctx.beginPath();
      ctx.moveTo(0, sy);
      ctx.lineTo(w, sy);
      ctx.stroke();
    }
  }
  // Tiny coordinate tick labels (just 4 corners as example)
  ctx.fillStyle = 'rgba(0, 240, 255, 0.4)';
  ctx.font = '9px ' + (ctx.font || 'sans-serif');
  const labels = [
    [Math.round(-cx / (w / 2) * 180), 'W180', -cx],
    [Math.round(cx / (w / 2) * 180), 'E180', cx],
    [Math.round(-cy / (h / 2) * 90), 'S90', -cy],
    [Math.round(cy / (h / 2) * 90), 'N90', cx]
  ];
  for (const [val, txt, x] of labels) {
    const sx = cx + x;
    if (sx > 0 && sx < w) {
      ctx.fillText(txt + '°', sx - 20, 12);
    }
  }
  for (const [val, txt, y] of labels) {
    const sy = cy + y;
    if (sy > 0 && sy < h) {
      ctx.fillText(txt + '°', 3, sy + 4);
    }
  }

  // 3. Flat-top H3 hex mesh in background (lighter, larger cells)
  ctx.strokeStyle = 'rgba(0, 240, 255, 0.045)';
  ctx.lineWidth = 0.75;
  const hexSize = Math.max(20, Math.min(w, h) / 12);
  for (let r = 0; r < 8; r++) {
    for (let c = 0; c < 8; c++) {
      const x = c * hexSize * 1.5;
      const y = r * hexSize * 0.75 + (c % 2) * hexSize * 0.375;
      if (x > w || y > h) continue;
      // flat-top hex: 6 vertices
      ctx.beginPath();
      const hh = hexSize * 0.75;
      const hw = hexSize * 0.5;
      const topY = y;
      const bottomY = y + hh;
      const centerX = x + hw;
      ctx.moveTo(centerX, topY);
      ctx.lineTo(x, bottomY);
      ctx.lineTo(x, topY);
      ctx.lineTo(centerX - hw * 0.6, topY + hh * 0.5);
      ctx.lineTo(centerX + hw * 0.6, topY + hh * 0.5);
      ctx.lineTo(x + hexSize * 1.5, bottomY);
      ctx.lineTo(x + hexSize * 1.5, topY);
      ctx.closePath();
      ctx.stroke();
    }
  }

  // 4. Concentric radar range rings (3 rings, centered slightly off-center)
  const ringCount = 3;
  const ringOffset = {x: cx * 0.15, y: cy * 0.1};
  const ringBaseRadius = Math.min(w, h) * 0.3;
  const ringSpacing = ringBaseRadius / (ringCount + 1);
  ctx.lineWidth = 1;
  for (let i = 1; i <= ringCount; i++) {
    const radius = ringBaseRadius - i * ringSpacing;
    ctx.beginPath();
    const cx0 = cx + ringOffset.x;
    const cy0 = cy + ringOffset.y;
    ctx.arc(cx0, cy0, radius, 0, Math.PI * 2);
    ctx.strokeStyle = 'rgba(0, 240, 255, 0.06)';
    ctx.lineWidth = i % 2 === 0 ? 1 : 1.5;
    ctx.setLineDash(i % 3 === 0 ? [4, 2] : []);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  // 5. Slow radar sweep line — thin radial line + faint trailing gradient
  const sweepAng = (t * 0.3) % (Math.PI * 2);
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(sweepAng);
  ctx.lineWidth = 1;
  ctx.strokeStyle = 'rgba(0, 240, 255, 0.03)';
  ctx.beginPath();
  ctx.moveTo(0, 0);
  ctx.lineTo(0, -Math.max(w, h) * 0.55);
  ctx.stroke();
  // Very faint trailing gradient under the line
  ctx.globalAlpha = 0.08;
  ctx.strokeStyle = 'rgba(0, 240, 255, 0.08)';
  ctx.lineWidth = 6;
  ctx.beginPath();
  ctx.arc(0, 0, Math.max(w, h) * 0.55, 0, sweepAng);
  ctx.stroke();
  ctx.globalAlpha = 1;

  // 6. Pulsing target blips (3-5 small hex/crosshair nodes)
  const blipCount = 4;
  const pulse = (Math.sin(t * 1.5) + 1) / 2; // 0..1
  const blipRadius = 3 + pulse * 2;
  const blipAngStep = (Math.PI * 2) / blipCount;
  for (let i = 0; i < blipCount; i++) {
    const ang = i * blipAngStep + t * 0.1;
    const bx = cx + Math.cos(ang) * (Math.min(w, h) * 0.35);
    const by = cy + Math.sin(ang) * (Math.min(w, h) * 0.35);
    ctx.save();
    ctx.translate(bx, by);
    // pulsing crosshair
    ctx.lineWidth = 1;
    ctx.strokeStyle = 'rgba(0, 240, 255, 0.6 * pulse)';
    ctx.beginPath();
    ctx.moveTo(-blipRadius, 0);
    ctx.lineTo(blipRadius, 0);
    ctx.moveTo(0, -blipRadius);
    ctx.lineTo(0, blipRadius);
    ctx.stroke();
    // pulsing hex
    ctx.beginPath();
    ctx.fillStyle = 'rgba(0, 240, 255, 0.3 * pulse)';
    const bh = blipRadius * 0.8;
    const bw = blipRadius * 0.4;
    ctx.moveTo(0, -bh);
    ctx.lineTo(bw, bh / 2);
    ctx.lineTo(bw, -bh / 2);
    ctx.lineTo(0, bh);
    ctx.lineTo(-bw, bh / 2);
    ctx.lineTo(-bw, -bh / 2);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  ctx.restore();
}

/* ---------- map ---------- */
let fallbackTried = false;
const seenMapErrors = new Set();

function updateMapStatus(msg, isError = false) {
  const el = $('map-status');
  if (!el) return;
  el.textContent = msg;
  el.style.display = 'block';
  el.style.color = isError ? MAP_COLORS.crimson : MAP_COLORS.cyan;
  el.style.borderColor = isError ? MAP_COLORS.crimson : MAP_COLORS.border;
}

function addGridLayer() {
  // Guaranteed graticule grid over Nigeria bbox — replaces the old tiny 5° local grid
  addGraticuleLayer();
}

function addFallbackLandLayers() {
  // Fallback land/coast geometry used when Carto basemap tiles are unreachable.
  // Loads /vendor/nigeria_adm0.geojson (+adm1); falls back to window.FALLBACK_GEO.
  if (!S.map) return;
  try {
    if (!S.map.getSource('land')) S.map.addSource('land', { type: 'geojson', data: EMPTY_FC });
  } catch (e) { console.error('land source failed', e); }
  try {
    if (!S.map.getLayer('land-fill')) {
      S.map.addLayer({ id: 'land-fill', type: 'fill', source: 'land',
        paint: { 'fill-color': '#0a1c2b', 'fill-opacity': 0.85 } });
    }
  } catch (e) { console.error('land-fill failed', e); }
  try {
    if (!S.map.getLayer('land-line')) {
      S.map.addLayer({ id: 'land-line', type: 'line', source: 'land',
        paint: { 'line-color': '#00f0ff', 'line-opacity': 0.6, 'line-width': 1.2 } });
    }
  } catch (e) { console.error('land-line failed', e); }
  try {
    if (!S.map.getSource('states')) S.map.addSource('states', { type: 'geojson', data: EMPTY_FC });
  } catch (e) { console.error('states source failed', e); }
  try {
    if (!S.map.getLayer('states-line')) {
      S.map.addLayer({ id: 'states-line', type: 'line', source: 'states',
        paint: { 'line-color': 'rgba(0,240,255,0.18)', 'line-width': 0.6 } });
    }
  } catch (e) { console.error('states-line failed', e); }
  try {
    if (!S.map.getSource('lagoon')) S.map.addSource('lagoon', { type: 'geojson', data: EMPTY_FC });
  } catch (e) { console.error('lagoon source failed', e); }
  try {
    if (!S.map.getLayer('lagoon-fill')) {
      S.map.addLayer({ id: 'lagoon-fill', type: 'fill', source: 'lagoon',
        paint: { 'fill-color': '#082a3a', 'fill-opacity': 0.6 } });
    }
  } catch (e) { console.error('lagoon-fill failed', e); }
  try {
    if (!S.map.getLayer('lagoon-line')) {
      S.map.addLayer({ id: 'lagoon-line', type: 'line', source: 'lagoon',
        paint: { 'line-color': 'rgba(0,240,255,0.35)', 'line-width': 1 } });
    }
  } catch (e) { console.error('lagoon-line failed', e); }
  try {
    if (!S.map.getSource('coast')) S.map.addSource('coast', { type: 'geojson', data: EMPTY_FC });
  } catch (e) { console.error('coast source failed', e); }
  try {
    if (!S.map.getLayer('coast-line')) {
      S.map.addLayer({ id: 'coast-line', type: 'line', source: 'coast',
        paint: { 'line-color': 'rgba(0,240,255,0.35)', 'line-width': 1 } });
    }
  } catch (e) { console.error('coast-line failed', e); }
  loadBaseGeoData();
}

function loadBaseGeoData() {
  if (!S.map || typeof fetch !== 'function') return;
  fetch('/vendor/nigeria_adm0.geojson')
    .then((r) => { if (!r.ok) throw new Error('adm0 http ' + r.status); return r.json(); })
    .then((fc) => { try { if (S.map && S.map.getSource('land')) S.map.getSource('land').setData(fc); } catch (_) {} })
    .catch(() => {
      if (window.FALLBACK_GEO && S.map && S.map.getSource('land')) {
        try { S.map.getSource('land').setData({ type: 'FeatureCollection', features: [{ type: 'Feature', geometry: window.FALLBACK_GEO.nigeria, properties: {} }] }); } catch (_) {}
      }
    });
  fetch('/vendor/nigeria_adm1.geojson')
    .then((r) => { if (!r.ok) throw new Error('adm1 http ' + r.status); return r.json(); })
    .then((fc) => { try { if (S.map && S.map.getSource('states')) S.map.getSource('states').setData(fc); } catch (_) {} })
    .catch(() => { /* adm1 unavailable — states stay empty */ });
  if (window.FALLBACK_GEO) {
    if (S.map && S.map.getSource('lagoon')) {
      try { S.map.getSource('lagoon').setData({ type: 'FeatureCollection', features: [{ type: 'Feature', geometry: window.FALLBACK_GEO.lagos_lagoon, properties: {} }] }); } catch (_) {}
    }
    if (S.map && S.map.getSource('coast')) {
      try { S.map.getSource('coast').setData({ type: 'FeatureCollection', features: [{ type: 'Feature', geometry: window.FALLBACK_GEO.lagos_coast, properties: {} }] }); } catch (_) {}
    }
  }
}

function addBaseGeoLayers() {
  if (!S.map) return;
  try { addGraticuleLayer(); } catch (e) { console.error('graticule layer failed', e); }
  if (S.usingFallbackStyle) { addFallbackLandLayers(); }
}

function applyFallbackStyle() {
  if (!S.map) return;
  if (S.usingFallbackStyle) return;
  S.usingFallbackStyle = true;
  updateMapStatus('OFFLINE BASEMAP — LOADING FALLBACK GRID', true);
  try {
    S.map.setStyle(FALLBACK_STYLE);
  } catch (e) {
    console.error('fallback style failed', e);
    try {
      S.mapReady = true;
      addBaseGeoLayers();
      ensureAllLayers();
      updateMapStatus('ONLINE (FALLBACK GRID)', false);
    } catch (e2) {
      console.error('fallback layers failed', e2);
      updateMapStatus('VECTOR ENGINE OFFLINE — STYLE FAILED', true);
    }
    return;
  }
  try {
    S.map.once('style.load', () => {
      S.mapReady = true;
      try { addBaseGeoLayers(); } catch (e) { console.error('base geo layers failed', e); }
      ensureAllLayers();
      updateMapStatus('ONLINE (FALLBACK GRID)', false);
    });
    S.map.once('idle', () => {
      try { updateMapLabels(); } catch (e) {}
    });
  } catch (e) {
    console.error('fallback post-load setup failed', e);
  }
}

let mapControlsAdded = false;
function addMapControls() {
  if (!S.map || mapControlsAdded) return;
  mapControlsAdded = true;
  try {
    S.map.addControl(new maplibregl.NavigationControl(), 'top-right');
    S.map.addControl(new maplibregl.ScaleControl({ maxWidth: 100, unit: 'metric' }), 'bottom-left');
  } catch (e) { console.error('map controls failed', e); }
}

let appLayersAdded = false;
function addAppLayers() {
  if (!S.map) return;
  try { addZonesLayer(); } catch (e) { console.error('zones layer failed', e); }
  try { addEventLayers(); } catch (e) { console.error('event layers failed', e); }
  try { addAnomalyLayer(); } catch (e) { console.error('anomaly layer failed', e); }
  try { addSelectedHexLayer(); } catch (e) { console.error('selected hex layer failed', e); }
  try { addBlastLayers(); } catch (e) { console.error('blast layers failed', e); }
  try { addEventPointsLayer(); } catch (e) { console.error('event points layer failed', e); }
  appLayersAdded = true;
}

function ensureAllLayers() {
  if (!S.map || !S.mapReady) return;
  try { addGridLayer(); } catch (e) { console.error('grid/graticule failed', e); }
  if (S.usingFallbackStyle) {
    try { addBaseGeoLayers(); } catch (e) { console.error('base geo layers failed', e); }
  }
  try { addAppLayers(); } catch (e) { console.error('app layers failed', e); }
  try { addMapControls(); } catch (e) { console.error('map controls failed', e); }
  try { updateMapData(); } catch (e) { console.error('map data refresh failed', e); }
  try { loadZones(); } catch (e) { console.error('zones load failed', e); }
  try { scheduleUpdateMapLabels(); } catch (e) { console.error('map labels failed', e); }
}

function renderStaticOverlayFallback() {
  const labels = $('map-overlay-labels');
  if (labels) labels.classList.add('offline-grid');
  const cc = $('cursor-coords');
  if (cc) cc.textContent = 'CURSOR: 6.5240\u00b0N, 3.3792\u00b0E \u00b7 ZOOM 9.5';
}

function graticuleStepForZoom(z) {
  if (z >= 15) return 0.001;
  if (z >= 13) return 0.005;
  if (z >= 11) return 0.01;
  if (z >= 9) return 0.05;
  if (z >= 7) return 0.1;
  return 0.5;
}

function makeGraticuleGeoJSON(step, bbox, maxLines = 200) {
  const features = [];
  const minLon = bbox[0], minLat = bbox[1], maxLon = bbox[2], maxLat = bbox[3];
  const startLon = Math.ceil(minLon / step) * step;
  const startLat = Math.ceil(minLat / step) * step;
  let count = 0;
  for (let lon = startLon; lon <= maxLon + 1e-9 && count < maxLines; lon += step) {
    features.push({ type: 'Feature', properties: { deg: lon }, geometry: { type: 'LineString', coordinates: [[lon, minLat], [lon, maxLat]] } });
    count++;
  }
  count = 0;
  for (let lat = startLat; lat <= maxLat + 1e-9 && count < maxLines; lat += step) {
    features.push({ type: 'Feature', properties: { deg: lat }, geometry: { type: 'LineString', coordinates: [[minLon, lat], [maxLon, lat]] } });
    count++;
  }
  return { type: 'FeatureCollection', features: features };
}

function addGraticuleLayer() {
  if (!S.map) return;
  const bbox = [2.0, 3.5, 15.5, 14.5];
  if (!S.map.getSource('graticule-minor')) {
    S.map.addSource('graticule-minor', { type: 'geojson', data: makeGraticuleGeoJSON(0.5, bbox) });
  }
  if (!S.map.getLayer('graticule-minor-line')) {
    S.map.addLayer({
      id: 'graticule-minor-line', type: 'line', source: 'graticule-minor',
      paint: { 'line-color': 'rgba(0,240,255,0.10)', 'line-width': 0.6 },
    });
  }
  if (!S.map.getSource('graticule-major')) {
    S.map.addSource('graticule-major', { type: 'geojson', data: makeGraticuleGeoJSON(1, bbox) });
  }
  if (!S.map.getLayer('graticule-major-line')) {
    S.map.addLayer({
      id: 'graticule-major-line', type: 'line', source: 'graticule-major',
      paint: { 'line-color': 'rgba(0,240,255,0.22)', 'line-width': 0.9 },
    });
  }
  updateGraticule();
}

function updateGraticule() {
  if (!S.map || !S.mapReady) return;
  try {
    const z = S.map.getZoom();
    const step = graticuleStepForZoom(z);
    const bounds = S.map.getBounds();
    if (!bounds) return;
    const bbox = [bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()];
    const minorData = makeGraticuleGeoJSON(step, bbox);
    const majorData = makeGraticuleGeoJSON(step * 5, bbox);
    const minorSrc = S.map.getSource('graticule-minor');
    const majorSrc = S.map.getSource('graticule-major');
    if (minorSrc) minorSrc.setData(minorData);
    if (majorSrc) majorSrc.setData(majorData);
  } catch (e) {
    console.error('graticule update failed', e);
  }
}

function initMap() {
  if (S.map) return;
  if (typeof maplibregl === 'undefined') {
    updateMapStatus('VECTOR ENGINE OFFLINE — MAPLIBRE NOT LOADED', true);
    renderStaticOverlayFallback();
    const script = document.createElement('script');
    script.src = '/vendor/maplibre-gl.js';
    script.onload = () => {
      if (window.maplibregl) initMap();
      else {
        updateMapStatus('VECTOR ENGINE OFFLINE — MAPLIBRE NOT LOADED', true);
        renderStaticOverlayFallback();
      }
    };
    script.onerror = () => {
      updateMapStatus('VECTOR ENGINE OFFLINE — MAPLIBRE NOT LOADED', true);
      renderStaticOverlayFallback();
    };
    document.head.appendChild(script);
    return;
  }
  updateMapStatus('VECTOR ENGINE: LOADING...', false);

  let styleLoaded = false;
  let tileErrorCount = 0;
  const mapInitTime = Date.now();

  try {
    S.map = new maplibregl.Map({
      container: 'map',
      style: MAP_STYLE,
      center: MAP_CENTER,
      zoom: MAP_ZOOM,
      pitch: MAP_PITCH,
      bearing: MAP_BEARING,
      attributionControl: false,
    });
  } catch (e) {
    console.error('Map construction failed:', e);
    updateMapStatus('VECTOR ENGINE OFFLINE — MAP CONSTRUCTION FAILED', true);
    renderStaticOverlayFallback();
    return;
  }

  S.map.on('style.load', () => {
    styleLoaded = true;
    S.mapReady = true;
    try {
      if (S.usingFallbackStyle) {
        updateMapStatus('OFFLINE BASEMAP — LOADING FALLBACK GRID', true);
        addBaseGeoLayers();
        ensureAllLayers();
        updateMapStatus('ONLINE (FALLBACK GRID — OFFLINE TILES)', false);
      } else {
        addGridLayer();
        ensureAllLayers();
        updateMapStatus('VECTOR ENGINE: ONLINE (BASEMAP)', false);
      }
    } catch (e) {
      console.error('map load layer error:', e);
    }
    try { S.map.resize(); } catch (e) {}
    scheduleUpdateMapLabels();
  });

  S.map.on('error', (e) => {
    const msg = 'map error ' + ((e && (e.error ? (e.error.message || e.error) : e)) || e);
    if (!seenMapErrors.has(msg)) {
      seenMapErrors.add(msg);
      console.warn(msg);
    }
    tileErrorCount++;
    if (tileErrorCount > 12 && styleLoaded && !S.usingFallbackStyle && (Date.now() - mapInitTime) < 15000) {
      applyFallbackStyle();
    }
    if (!fallbackTried && !S.usingFallbackStyle) {
      fallbackTried = true;
      updateMapStatus('OFFLINE BASEMAP — LOADING FALLBACK GRID', true);
      applyFallbackStyle();
    }
  });

  // 2500ms timeout: if style did not load (Carto style unreachable), fall back
  setTimeout(() => {
    if (!styleLoaded && !S.usingFallbackStyle) applyFallbackStyle();
  }, 2500);

  S.map.on('load', () => {
    try { S.map.resize(); } catch (e) {}
    ensureAllLayers();
    scheduleUpdateMapLabels();
  });

  S.map.on('move', scheduleUpdateMapLabels);
  S.map.on('zoom', scheduleUpdateMapLabels);
  S.map.on('resize', scheduleUpdateMapLabels);
  S.map.on('moveend', () => { scheduleUpdateMapLabels(); updateGraticule(); });
  S.map.on('zoomend', () => { scheduleUpdateMapLabels(); updateGraticule(); });

  S.map.on('mousemove', (e) => {
    let ll = null;
    if (e && e.point) {
      try { ll = S.map.unproject([e.point.x, e.point.y]); } catch (_) {}
    } else if (e && e.lngLat) {
      ll = e.lngLat;
    }
    const el = $('cursor-coords');
    if (!el || !ll) return;
    const lat = ll.lat, lng = ll.lng;
    let z = 0;
    try { z = S.map.getZoom(); } catch (_) {}
    const latTxt = Math.abs(lat).toFixed(4) + '\u00b0' + (lat >= 0 ? 'N' : 'S');
    const lngTxt = Math.abs(lng).toFixed(4) + '\u00b0' + (lng >= 0 ? 'E' : 'W');
    el.textContent = 'CURSOR: ' + latTxt + ', ' + lngTxt + ' \u00b7 ZOOM ' + z.toFixed(1);
  });

  S.map.on('click', (e) => {
    const feats = S.map.queryRenderedFeatures(e.point, { layers: ['event-hex-fill', 'event-points'] });
    if (feats.length) {
      selectEvent(feats[0].properties.event_id);
    } else {
      deselectEvent();
    }
  });
}

let mapLabelsRaf = null;
function scheduleUpdateMapLabels() {
  if (mapLabelsRaf) return;
  mapLabelsRaf = requestAnimationFrame(() => {
    mapLabelsRaf = null;
    updateMapLabels();
  });
}

function updateMapLabels() {
  const container = $('map-overlay-labels');
  if (!container || !S.map || !S.mapReady) return;
  let bounds;
  try { bounds = S.map.getBounds(); } catch (e) { return; }
  if (!bounds) return;
  const west = bounds.getWest(), east = bounds.getEast(), south = bounds.getSouth(), north = bounds.getNorth();
  if (!isFinite(west) || !isFinite(east) || !isFinite(south) || !isFinite(north)) return;
  let w = 0, h = 0;
  try {
    const canvas = S.map.getCanvas();
    w = canvas.clientWidth; h = canvas.clientHeight;
  } catch (e) { return; }
  if (!w || !h) return;
  let z = 0;
  try { z = S.map.getZoom(); } catch (e) { return; }
  const step = graticuleStepForZoom(z);
  const decimals = step < 0.01 ? 4 : (step < 0.1 ? 3 : 2);
  let html = '';
  // Lon ticks along top edge (inside view), Lat ticks along left edge
  for (let i = 0; i <= 6; i++) {
    const lon = Math.round((west + (east - west) * (i / 6)) * Math.pow(10, decimals)) / Math.pow(10, decimals);
    let p;
    try { p = S.map.project([lon, north]); } catch (e) { continue; }
    if (p && p.x >= 0 && p.x <= w) {
      html += '<span class="map-label lon" style="left:' + Math.round(p.x) + 'px;top:' + Math.round(p.y) + 'px;">' + lon.toFixed(decimals) + '\u00b0' + (lon >= 0 ? 'E' : 'W') + '</span>';
    }
  }
  for (let i = 0; i <= 6; i++) {
    const lat = Math.round((south + (north - south) * (i / 6)) * Math.pow(10, decimals)) / Math.pow(10, decimals);
    let p;
    try { p = S.map.project([west, lat]); } catch (e) { continue; }
    if (p && p.y >= 0 && p.y <= h) {
      html += '<span class="map-label lat" style="left:' + Math.round(p.x) + 'px;top:' + Math.round(p.y) + 'px;">' + lat.toFixed(decimals) + '\u00b0' + (lat >= 0 ? 'N' : 'S') + '</span>';
    }
  }
  container.innerHTML = html;
  renderSelectedPlaceLabel();
}

let selectedPlaceLabelEl = null;

function renderSelectedPlaceLabel() {
  if (!selectedPlaceLabelEl) selectedPlaceLabelEl = $('selected-place-label');
  if (!selectedPlaceLabelEl) return;
  if (!S.selectedId || !S.map || !S.mapReady) { selectedPlaceLabelEl.style.display = 'none'; return; }
  const ev = (S.events || []).find((e) => e.event_id === S.selectedId);
  if (!ev) { if (selectedPlaceLabelEl) selectedPlaceLabelEl.style.display = 'none'; return; }
  const brief = ev.brief && ev.brief.place ? ev.brief.place : 'Coordinates: ' + (ev.h3_center ? ev.h3_center.join(', ') : '');
  let ll = null;
  try { ll = S.map.project(ev.h3_center ? [ev.h3_center[1], ev.h3_center[0]] : [0, 0]); } catch (e) {}
  if (ll && ll.x >= 0 && ll.x <= window.innerWidth && ll.y >= 0 && ll.y <= window.innerHeight) {
    selectedPlaceLabelEl.style.left = Math.round(ll.x) + 'px';
    selectedPlaceLabelEl.style.top = Math.round(ll.y) + 'px';
    selectedPlaceLabelEl.textContent = brief;
    selectedPlaceLabelEl.style.display = '';
  } else {
    selectedPlaceLabelEl.style.display = 'none';
  }
}

function updateCursorCoords(e) {
  const el = $('cursor-coords');
  if (!el || !S.map) return;
  let ll = null;
  if (e && e.lngLat) ll = e.lngLat;
  else if (e && e.point) {
    try { ll = S.map.unproject([e.point.x, e.point.y]); } catch (err) { return; }
  }
  if (!ll) return;
  const lat = ll.lat, lng = ll.lng;
  let z = 0;
  try { z = S.map.getZoom(); } catch (err) {}
  const latTxt = Math.abs(lat).toFixed(4) + '\u00b0' + (lat >= 0 ? 'N' : 'S');
  const lngTxt = Math.abs(lng).toFixed(4) + '\u00b0' + (lng >= 0 ? 'E' : 'W');
  el.textContent = 'CURSOR: ' + latTxt + ', ' + lngTxt + ' \u00b7 ZOOM ' + z.toFixed(1);
}

function addSelectedHexLayer() {
  if (!S.map) return;
  if (!S.map.getSource('selected-hex')) S.map.addSource('selected-hex', { type: 'geojson', data: EMPTY_FC });
  if (!S.map.getLayer('selected-hex-line')) {
    S.map.addLayer({
      id: 'selected-hex-line', type: 'line', source: 'selected-hex',
      paint: { 'line-color': '#00f0ff', 'line-width': 3, 'line-opacity': 0.95 },
    });
  }
}

function addEventPointsLayer() {
  if (!S.map) return;
  if (!S.map.getSource('event-points')) S.map.addSource('event-points', { type: 'geojson', data: EMPTY_FC });
  if (!S.map.getLayer('event-points')) {
    S.map.addLayer({
      id: 'event-points', type: 'circle', source: 'event-points',
      paint: {
        'circle-radius': ['case', ['==', ['get', 'active'], true], 6, 5],
        'circle-color': ['match', ['get', 'severity'], 'critical', '#ff2a55', 'high', '#ffaa00', '#64748b'],
        'circle-opacity': 0.95,
        'circle-stroke-width': 1.5,
        'circle-stroke-color': '#04060A',
      },
    });
  }
}


function loadZones() {
  api('/v1/zones').then((data) => {
    S.zones = data.zones || [];
    const feats = S.zones.map((z) => {
      const poly = typeof z.polygon_geojson === 'string' ? JSON.parse(z.polygon_geojson) : z.polygon_geojson;
      return { type: 'Feature', geometry: poly, properties: { zone_id: z.zone_id, name: z.name } };
    });
    if (S.mapReady && S.map.getSource('zones')) {
      S.map.getSource('zones').setData({ type: 'FeatureCollection', features: feats });
    }
  }).catch(() => { /* zones route requires admin; skip layer for non-admin */ });
}

function addZonesLayer() {
  if (!S.map) return;
  if (!S.map.getSource('zones')) S.map.addSource('zones', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
  if (!S.map.getLayer('zones-fill')) {
    S.map.addLayer({ id: 'zones-fill', type: 'fill', source: 'zones',
      paint: { 'fill-color': 'rgba(0,240,255,0.04)', 'fill-opacity': 0.04 } });
  }
  if (!S.map.getLayer('zones-line')) {
    S.map.addLayer({ id: 'zones-line', type: 'line', source: 'zones',
      paint: { 'line-color': 'rgba(0,240,255,0.45)', 'line-width': 1, 'line-dasharray': [4, 3] } });
  }
}

function addEventLayers() {
  if (!S.map) return;
  if (!S.map.getSource('event-hex')) S.map.addSource('event-hex', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
  if (!S.map.getLayer('event-hex-fill')) {
    S.map.addLayer({
      id: 'event-hex-fill', type: 'fill', source: 'event-hex',
      paint: {
        'fill-color': [
          'match', ['get', 'category'], 'fire', '#ff3d58', 'security', '#ffd166', 'accident', '#fca311',
          'flood', '#06b6d4', 'weather', '#94a3b8', 'protest', '#fb923c', 'utility', '#818cf8', 'health', '#22c55e', '#64748b',
        ],
        'fill-opacity': ['interpolate', ['linear'], ['zoom'], 0, 0.08, 14, 0.25],
      },
    });
  }
}

function updateMapData() {
  if (!S.mapReady) return;
  const active = (S.events || []).filter((ev) => ev.state === 'active');
  const hexFeats = [];
  const pointFeats = [];
  active.forEach((ev) => {
    if (ev.h3_polygon) {
      hexFeats.push({ type: 'Feature', geometry: ev.h3_polygon, properties: { event_id: ev.event_id, category: ev.category, confidence: ev.confidence || 0 } });
    }
    if (ev.h3_center) {
      pointFeats.push({ type: 'Feature', geometry: { type: 'Point', coordinates: [ev.h3_center[1], ev.h3_center[0]] }, properties: { event_id: ev.event_id, category: ev.category, severity: ev.severity, confidence: ev.confidence || 0, active: ev.state === 'active' } });
    }
  });
  if (S.map.getSource('event-hex')) S.map.getSource('event-hex').setData({ type: 'FeatureCollection', features: hexFeats });
  if (S.map.getSource('event-points')) S.map.getSource('event-points').setData({ type: 'FeatureCollection', features: pointFeats });
}

function circleGeojson(lat, lng, radiusMeters, steps = 64) {
  const coords = [];
  const R = 6371000;
  const latRad = lat * Math.PI / 180;
  for (let i = 0; i <= steps; i++) {
    const angle = (i / steps) * 2 * Math.PI;
    const dLat = (radiusMeters / R) * Math.cos(angle) * (180 / Math.PI);
    const dLng = (radiusMeters / R) * Math.sin(angle) / Math.cos(latRad) * (180 / Math.PI);
    coords.push([lng + dLng, lat + dLat]);
  }
  return { type: 'Polygon', coordinates: [coords] };
}

function createGeoJSONCircle(center, radiusMeters, steps = 64) {
  const [lat, lng] = center;
  const coords = [];
  const R = 6371000;
  const latRad = lat * Math.PI / 180;
  for (let i = 0; i <= steps; i++) {
    const angle = (i / steps) * 2 * Math.PI;
    const dLat = (radiusMeters / R) * Math.cos(angle) * (180 / Math.PI);
    const dLng = (radiusMeters / R) * Math.sin(angle) / Math.cos(latRad) * (180 / Math.PI);
    coords.push([lng + dLng, lat + dLat]);
  }
  return { type: 'Polygon', coordinates: [coords] };
}

function addBlastLayers() {
  if (!S.map) return;
  if (!S.map.getSource('blast-rings')) S.map.addSource('blast-rings', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
  if (!S.map.getLayer('blast-fill')) {
    S.map.addLayer({
      id: 'blast-fill', type: 'fill', source: 'blast-rings',
      paint: {
        'fill-color': [
          'match', ['get', 'ring'],
          'hot', 'rgba(255,42,85,0.20)',
          'evac', 'rgba(255,170,0,0.10)',
          'safe', 'rgba(0,240,255,0.05)',
          'rgba(0,0,0,0)',
        ],
        'fill-opacity': 1,
      },
    });
  }
  if (!S.map.getLayer('blast-line')) {
    S.map.addLayer({
      id: 'blast-line', type: 'line', source: 'blast-rings',
      paint: {
        'line-color': [
          'match', ['get', 'ring'],
          'hot', MAP_COLORS.crimson,
          'evac', MAP_COLORS.amber,
          'safe', MAP_COLORS.cyan,
          MAP_COLORS.cyan,
        ],
        'line-width': 1.5,
        'line-dasharray': [3, 3],
      },
    });
  }
}

function updateBlastRings(eventId) {
  if (!S.mapReady || !S.map.getSource('blast-rings')) return;
  const feat = (S.events || []).find((e) => e.event_id === eventId);
  if (!feat || feat.state !== 'active') {
    S.map.getSource('blast-rings').setData({ type: 'FeatureCollection', features: [] });
    hideTargetLock();
    return;
  }
  const detail = S.selectedDetail;
  let center = null;
  if (detail && detail.event && detail.event.h3_center) center = detail.event.h3_center;
  if (!center && detail && detail.signals && detail.signals.length) {
    const sig = detail.signals[0];
    if (sig.lat != null && sig.lon != null) center = [sig.lat, sig.lon];
  }
  if (!center) {
    hideTargetLock();
    S.map.getSource('blast-rings').setData({ type: 'FeatureCollection', features: [] });
    return;
  }
  const [lat, lng] = center;
  const radii = BLAST_RADII[feat.category] || [300, 800];
  const feats = [
    { type: 'Feature', geometry: createGeoJSONCircle([lat, lng], radii[0]), properties: { ring: 'hot' } },
    { type: 'Feature', geometry: createGeoJSONCircle([lat, lng], radii[1]), properties: { ring: 'evac' } },
    { type: 'Feature', geometry: createGeoJSONCircle([lat, lng], radii[2]), properties: { ring: 'safe' } },
  ];
  S.map.getSource('blast-rings').setData({ type: 'FeatureCollection', features: feats });
  showTargetLock();
  setTimeout(() => hideTargetLock(), 800);
}

function showTargetLock() {
  const el = $('target-lock');
  if (el) el.classList.remove('hidden');
}
function hideTargetLock() {
  const el = $('target-lock');
  if (el) el.classList.add('hidden');
}

/* ---------- selection / dossier ---------- */
function selectEvent(eventId) {
  S.selectedId = eventId;
  document.querySelectorAll('.alert-row.selected').forEach((el) => el.classList.remove('selected'));
  document.querySelectorAll('.review-row.selected').forEach((el) => el.classList.remove('selected'));
  const row = document.querySelector('.alert-row[data-event-id="' + eventId + '"], .review-row[data-event-id="' + eventId + '"], .bg-row[data-event-id="' + eventId + '"]');
  if (row) row.classList.add('selected');
  // Find matching alert from /v1/alerts for dossier TTD/CHANNELS
  let matchingAlert = (S.alerts || []).find((a) => a.event_id === eventId);
  if (!matchingAlert) {
    api('/v1/alerts?limit=500').then((data) => {
      matchingAlert = (data.alerts || []).find((a) => a.event_id === eventId);
      S.selectedAlert = matchingAlert || null;
      if (S.selectedDetail) renderDossier(S.selectedDetail);
    }).catch(() => { S.selectedAlert = null; });
  } else {
    S.selectedAlert = matchingAlert;
  }
  // Fly map to event center once map is ready
  const evForFly = (S.events || []).find((e) => e.event_id === eventId);
  if (evForFly && evForFly.h3_center) {
    const [lat, lng] = evForFly.h3_center;
    try { S.map.flyTo({ center: [lng, lat], zoom: 13.5, pitch: 50, bearing: 15, speed: 1.2, curve: 1.4 }); } catch (_) {}
  }
  updateBlastRings(eventId);
  renderSelectedPlaceLabel();
  api('/v1/events/' + encodeURIComponent(eventId)).then((detail) => {
    S.selectedDetail = detail;
    renderDossier(detail);
  }).catch(() => {});
}

function deselectEvent() {
  S.selectedId = null;
  S.selectedDetail = null;
  document.querySelectorAll('.alert-row.selected').forEach((el) => el.classList.remove('selected'));
  document.querySelectorAll('.review-row.selected').forEach((el) => el.classList.remove('selected'));
  if (selectedPlaceLabelEl) selectedPlaceLabelEl.style.display = 'none';
  if (S.mapReady && S.map.getSource('blast-rings')) {
    S.map.getSource('blast-rings').setData({ type: 'FeatureCollection', features: [] });
  }
  renderEmptyDossier();
}

function renderEmptyDossier() {
  const d = $('hud-dossier');
  d.innerHTML = '<div class="dossier-empty"><div class="section-label">TARGET INTEL DOSSIER</div><div class="dossier-empty-title">TARGET NOT ACQUIRED</div><div class="dossier-empty-sub">Select an event from the feed to load its dossier.</div></div>';
}

function renderDossier(detail) {
  const ev = detail.event || {};
  const brief = ev.brief || {};
  const signals = detail.signals || [];
  const versions = detail.versions || [];
  const reviews = detail.reviews || [];
  const h3c = ev.h3_center;
  const d = $('hud-dossier');
  const conf = ev.confidence || 0;
  const sev = ev.severity || 'low';
  const ringColor = conf >= 0.85 ? '#ff2a55' : conf >= 0.65 ? '#ffaa00' : conf >= 0.40 ? '#00f0ff' : '#64748b';
  const circumference = 2 * Math.PI * 40;
  const offset = circumference * (1 - conf);

  let html = '<div class="section-label">TARGET INTEL DOSSIER</div>';
  html += '<div class="dossier-header">';
  html += '<button class="dossier-close">X</button>';
  html += '<div class="dossier-place-wrapper">';
  const place = (ev.brief && ev.brief.place) || ev.place || null;
  let placeHtml;
  if (place) {
    if (/^-?\d+\.\d+,\s*-?\d+\.\d+$/.test(place)) {
      placeHtml = '<div class="dossier-place coordinate-mono">' + escapeHtml(place) + '</div>';
    } else {
      placeHtml = '<div class="dossier-place">' + escapeHtml(place) + '</div>';
    }
  } else if (h3c) {
    placeHtml = '<div class="dossier-place">' + h3c[0].toFixed(4) + '\u00b0 N, ' + h3c[1].toFixed(4) + '\u00b0 E</div><div class="dossier-place-sublabel">Coordinate fallback (no place name)</div>';
  } else {
    placeHtml = '<div class="dossier-place">UNRESOLVED</div>';
  }
  html += placeHtml;
  html += '<div class="dossier-coords">' + (h3c ? h3c[0].toFixed(6) + '\u00b0 N, ' + h3c[1].toFixed(6) + '\u00b0 E' : '\u2014') + '</div>';
  html += '</div>';
  html += '<div class="dossier-h3">' + escapeHtml(ev.h3_r7 || '\u2014') + '</div>';
  html += '</div>';
  html += '<div class="dossier-badges"><span class="cat-tag">' + escapeHtml((ev.category || 'other').toUpperCase()) + '</span><span class="sev-badge"><span class="sev-dot">\u25cf</span>' + escapeHtml(sev.toUpperCase()) + '</span><span class="ver-tag">V' + (ev.version || 1) + '</span></div>';

  // confidence gauge
  html += '<div class="section-label">CONFIDENCE GAUGE</div>';
  html += '<div class="conf-wrap"><svg class="confidence-gauge" viewBox="0 0 110 110">';
  html += '<circle cx="55" cy="55" r="40" fill="none" stroke="rgba(0,240,255,0.08)" stroke-width="8"/>';
  html += '<circle cx="55" cy="55" r="40" fill="none" stroke="' + ringColor + '" stroke-width="8" stroke-dasharray="' + circumference + '" stroke-dashoffset="' + offset + '" stroke-linecap="round" transform="rotate(-90 55 55)"/>';
  html += '<text class="gauge-label" x="55" y="62">' + conf.toFixed(2) + '</text>';
  html += '<text class="gauge-sub" x="55" y="80">CONFIDENCE</text>';
  html += '</svg></div>';

  // corroboration matrix
  const origins = brief.origins || [];
  html += '<div class="section-label">SIGNAL CORROBORATION</div><div class="corro-matrix">';
  origins.forEach((o) => {
    const st = (o.source_types && o.source_types[0]) || '?';
    html += '<div class="corro-row"><span class="source-badge">' + escapeHtml(st.toUpperCase()) + '</span> ' + escapeHtml((o.signal_count || 0).toString()) + ' signal(s) \u00b7 w=' + (o.weight || 0).toFixed(2) + '</div>';
  });
  const sigTotal = brief.signal_count || 0;
  const oriTotal = brief.origin_count || 0;
  const noisyor = origins.reduce((acc, o) => acc * (1 - (o.weight || 0)), 1);
  html += '<div class="corro-summary">' + sigTotal + ' signals &rarr; ' + oriTotal + ' origins &rarr; noisy-OR = ' + (1 - noisyor).toFixed(2) + '</div></div>';

  // blast radius intel
  const radii = BLAST_RADII[ev.category] || [300, 800];
  html += '<div class="section-label">BLAST RADIUS</div>';
  html += '<div class="blast-line"><span>HOT ZONE:</span> <b>' + radii[0] + 'm</b></div>';
  html += '<div class="blast-line"><span>CAUTION:</span> <b>' + radii[1] + 'm</b></div>';

  // delivery & timing
  let ttd = ev.time_to_detect_seconds != null ? ev.time_to_detect_seconds : null;
  if (S.selectedAlert && S.selectedAlert.time_to_detect_seconds != null) {
    ttd = S.selectedAlert.time_to_detect_seconds;
  }

  // channels from selected alert
  let channels = (ev.channels || []);
  if (S.selectedAlert && S.selectedAlert.channels) channels = S.selectedAlert.channels;

  html += '<div class="section-label">DELIVERY & TIMING</div>';
  if (channels.length === 0) {
    html += '<div class="blast-line"><span>TTD:</span> <b>\u2014 (awaiting dispatch)</b></div>';
    html += '<div class="blast-line"><span>CHANNELS:</span> <b>NOT DISPATCHED \u2014 CONFIRM EVENT TO DISPATCH</b></div>';
  } else {
    html += '<div class="blast-line"><span>TTD:</span> <b>' + (ttd != null ? ttd + 's' : '\u2014') + '</b></div>';
    html += '<div class="blast-line"><span>ACTIVE:</span> <b>' + channels.length + '</b></div>';
    channels.forEach((ch) => {
      const cls = ch.sent_count > 0 ? 'delivered' : (ch.pending_count > 0 ? 'pending' : 'failed');
      html += '<div class="blast-line"><span>CHANNEL ' + escapeHtml(ch.channel.toUpperCase()) + ':</span> <span class="delivery-badge ' + cls + '">' + escapeHtml(ch.channel.toUpperCase()) + ' sent=' + ch.sent_count + ' failed=' + ch.failed_count + ' pending=' + ch.pending_count + '</span>';
      if (ch.last_error) html += ' <span class="meta-note">error: ' + escapeHtml(ch.last_error.slice(0, 60)) + '</span>';
      html += '</div>';
    });
  }

  // spoof audit
  if (signals.length) {
    const audit = computeSpoofAudit(signals);
    html += renderSpoofAudit(audit);
  }

  // signals
  html += '<div class="section-label">SIGNALS (' + signals.length + ')</div><div class="signals-list">';
  signals.forEach((sig) => {
    const st = sig.source_type || 'other';
    html += '<div class="signal-row"><div class="sig-meta">[' + escapeHtml(st.toUpperCase()) + '] ' + escapeHtml(sig.source_id || '\u2014') + ' \u00b7 conf ' + (sig.category_confidence || 0).toFixed(2) + '</div>';
    html += '<div class="sig-text">' + escapeHtml(sig.text || '') + '</div></div>';
  });
  html += '</div>';

  // knowledge graph
  const kg = renderKnowledgeGraph(detail);
  if (kg) html += kg;

  // versions
  html += '<div class="section-label">VERSIONS</div>';
  versions.forEach((v) => {
    const b = v.brief || {};
    const mat = b.last_material_change ? '<span class="material-badge">MATERIAL</span>' : '';
    html += '<div class="version-row"><span class="v-number">V' + (v.version || 1) + '</span> ' + escapeHtml(v.category || '\u2014') + ' ' + escapeHtml((v.severity || 'low').toUpperCase()) + ' ' + (v.confidence || 0).toFixed(2) + ' ' + fmtTime(v.last_updated_at) + ' ' + mat + '</div>';
  });

  // reviews history
  html += '<div class="section-label">REVIEW HISTORY</div>';
  if (reviews.length) {
    reviews.forEach((r) => {
      const det = {};
      try { det = JSON.parse(r.detail || '{}'); } catch (ex) {}
      const action = (r.action || '').replace('event.review.', '').toUpperCase();
      html += '<div class="review-hist-row"><span class="action-badge">' + escapeHtml(action) + '</span> ' + escapeHtml((r.actor || '').slice(0, 8)) + ' ' + fmtTime(r.at) + '</div>';
    });
  } else {
    html += '<div class="review-hist-row">none</div>';
  }

  // metadata footer
  html += '<div class="section-label">METADATA</div><div class="meta-list">';
  html += '<div><span>Event UUID</span> <span class="mono">' + escapeHtml(ev.event_id || '\u2014') + '</span></div>';
  html += '<div><span>H3 R7</span> <span class="mono">' + escapeHtml(ev.h3_r7 || '\u2014') + '</span></div>';
  html += '<div><span>H3 R8</span> <span class="mono">' + escapeHtml(ev.h3_r8 || '\u2014') + '</span></div>';
  html += '<div><span>Precision</span> <span class="mono">' + escapeHtml(ev.location_precision || '\u2014') + '</span></div>';
  html += '<div><span>State</span> <span class="mono">' + escapeHtml(ev.state || '\u2014') + '</span></div>';
  html += '<div><span>First seen</span> <span class="mono">' + fmtTime(ev.first_seen_at || ev.first_seen) + '</span></div>';
  html += '<div><span>Last updated</span> <span class="mono">' + fmtTime(ev.last_updated_at) + '</span></div>';
  html += '</div>';

  d.innerHTML = html;
  const closeBtn = d.querySelector('.dossier-close');
  if (closeBtn) closeBtn.addEventListener('click', () => deselectEvent());
}

/* ---------- spoof audit (client-side) ---------- */
function computeSpoofAudit(signals) {
  if (!signals || signals.length < 3) return { velocity: 0, geoDiversity: 1, textDup: 0, badge: 'NOMINAL' };
  const times = signals.map((s) => s.processed_at || s.added_at || s.ingested_at).filter(Boolean).sort();
  let minGap = Infinity;
  for (let i = 1; i < times.length; i++) {
    const t1 = new Date(times[i].replace('Z', '+00:00')).getTime();
    const t2 = new Date(times[i - 1].replace('Z', '+00:00')).getTime();
    const gap = (t1 - t2) / 1000;
    if (gap < minGap) minGap = gap;
  }
  const velocity = times.length > 1 ? (minGap < 2 ? 1 : 0) : 0;
  const sourceTypes = new Set(signals.map((s) => s.source_type).filter(Boolean));
  const sourceIds = new Set(signals.map((s) => s.source_id).filter(Boolean));
  const geoDiversity = signals.length > 2 && sourceTypes.size < 2 ? 1 : 0;
  const texts = signals.map((s) => (s.text || '').toLowerCase().replace(/\s+/g, ' ').trim()).filter(Boolean);
  let dupCount = 0;
  for (let i = 0; i < texts.length; i++) {
    for (let j = i + 1; j < texts.length; j++) {
      if (texts[i] === texts[j]) { dupCount++; break; }
    }
  }
  const textDup = texts.length > 0 ? dupCount / texts.length : 0;
  const isSuspect = (velocity && geoDiversity) || textDup > 0.6;
  return {
    velocity: velocity ? 1 : 0,
    geoDiversity: geoDiversity ? 1 : 0,
    textDup: Math.round(textDup * 100) / 100,
    badge: isSuspect ? 'SUSPECTED SPOOF' : 'NOMINAL',
  };
}

function renderSpoofAudit(audit) {
  const barColor = audit.badge === 'SUSPECTED SPOOF' ? MAP_COLORS.crimson : MAP_COLORS.green;
  let html = '<div class="section-label">SPOOF AUDIT</div><div class="audit-bars">';
  html += '<div class="audit-bar"><span class="audit-label">VELOCITY</span>';
  html += '<div class="audit-track"><div class="audit-fill" style="width:' + (audit.velocity * 100) + '%;background:' + barColor + '"></div></div></div>';
  html += '<div class="audit-bar"><span class="audit-label">SRC DIV</span>';
  html += '<div class="audit-track"><div class="audit-fill" style="width:' + (audit.geoDiversity * 100) + '%;background:' + barColor + '"></div></div></div>';
  html += '<div class="audit-bar"><span class="audit-label">TXT UNIQ</span>';
  html += '<div class="audit-track"><div class="audit-fill" style="width:' + ((1 - audit.textDup) * 100) + '%;background:' + barColor + '"></div></div></div>';
  html += '<div class="audit-badge" style="color:' + barColor + '">' + audit.badge + '</div>';
  html += '</div>';
  return html;
}

/* ---------- knowledge graph SVG (dossier) ---------- */
function renderKnowledgeGraph(detail) {
  const brief = detail.event?.brief || {};
  const origins = brief.origins || [];
  const signals = detail.signals || [];
  if (!origins.length && !signals.length) return '';
  const cx = 200, cy = 160, r0 = 30;
  let svg = '<svg class="kg-svg" viewBox="0 0 400 320" xmlns="http://www.w3.org/2000/svg">';
  const sourceColors = { report: MAP_COLORS.cyan, rss: MAP_COLORS.amber, weather: MAP_COLORS.green, official: MAP_COLORS.crimson, sensor: '#818cf8', other: MAP_COLORS.muted };
  const originNodes = origins.slice(0, 4);
  const signalNodes = signals.slice(0, 6);
  const oAngStep = (Math.PI * 2) / Math.max(1, originNodes.length);
  const sAngStep = (Math.PI * 2) / Math.max(1, signalNodes.length);
  const oR = 90;
  const sR = 140;
  originNodes.forEach((o, i) => {
    const ang = i * oAngStep - Math.PI / 2;
    const ox = cx + oR * Math.cos(ang);
    const oy = cy + oR * Math.sin(ang);
    const st = (o.source_types && o.source_types[0]) || 'other';
    const col = sourceColors[st] || sourceColors.other;
    svg += '<circle cx="' + ox + '" cy="' + oy + '" r="18" fill="' + col + '" opacity="0.3" stroke="' + col + '" stroke-width="1"/>';
    svg += '<text x="' + ox + '" y="' + oy + '" text-anchor="middle" font-size="8" fill="' + MAP_COLORS.text + '" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">' + escapeHtml(st.toUpperCase()) + '</text>';
    svg += '<line x1="' + cx + '" y1="' + cy + '" x2="' + ox + '" y2="' + oy + '" stroke="rgba(0,240,255,0.4)" stroke-width="1"/>';
  });
  signalNodes.forEach((s, i) => {
    const ang = i * sAngStep - Math.PI / 2;
    const sx = cx + sR * Math.cos(ang);
    const sy = cy + sR * Math.sin(ang);
    const st = s.source_type || 'other';
    const col = sourceColors[st] || sourceColors.other;
    svg += '<circle cx="' + sx + '" cy="' + sy + '" r="12" fill="' + col + '" opacity="0.25" stroke="' + col + '" stroke-width="1" data-sig="' + escapeHtml(s.signal_id || '') + '"/>';
    svg += '<text x="' + sx + '" y="' + sy + '" text-anchor="middle" font-size="7" fill="' + MAP_COLORS.text + '" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">' + escapeHtml((s.signal_id || 'sig').slice(0, 6)) + '</text>';
  });
  svg += '<circle cx="' + cx + '" cy="' + cy + '" r="' + r0 + '" fill="rgba(0,240,255,0.08)" stroke="' + MAP_COLORS.cyan + '" stroke-width="1.5"/>';
  svg += '<text x="' + cx + '" y="' + (cy + 4) + '" text-anchor="middle" font-size="9" fill="' + MAP_COLORS.cyan + '" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">' + escapeHtml((detail.event?.event_id || '').slice(0, 8)) + '</text>';
  svg += '</svg>';
  return '<div class="section-label">KNOWLEDGE GRAPH</div><div class="kg-wrap">' + svg + '</div>';
}

/* ---------- anomalies ---------- */
async function loadAnomalies() {
  try {
    const data = await api('/v1/anomalies');
    S.anomalies = data.anomalies || [];
    if (S.mapReady) renderAnomalyLayer();
  } catch (e) { console.error('loadAnomalies failed', e.message); }
}

function renderAnomalyLayer() {
  if (!S.mapReady || !S.map.getSource('anomalies')) return;
  const feats = (S.anomalies || []).map((a) => {
    if (!a.h3_polygon) return null;
    return { type: 'Feature', geometry: a.h3_polygon, properties: { h3_r7: a.h3_r7, drop: a.drop_ratio } };
  }).filter(Boolean);
  S.map.getSource('anomalies').setData({ type: 'FeatureCollection', features: feats });
}

function addAnomalyLayer() {
  if (!S.map) return;
  if (!S.map.getSource('anomalies')) S.map.addSource('anomalies', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
  if (!S.map.getLayer('anomaly-fill')) {
    S.map.addLayer({
      id: 'anomaly-fill', type: 'fill', source: 'anomalies',
      paint: { 'fill-color': 'rgba(255,170,0,0.08)', 'fill-opacity': 1 },
    });
  }
  if (!S.map.getLayer('anomaly-line')) {
    S.map.addLayer({
      id: 'anomaly-line', type: 'line', source: 'anomalies',
      paint: { 'line-color': MAP_COLORS.amber, 'line-width': 1.5, 'line-dasharray': [3, 3] },
    });
  }
}

/* ---------- chrono scrubber ---------- */
function applyScrubFilter() {
  if (S.scrubTime === null) {
    S.filteredEvents = S.events || [];
    S.filteredAlerts = S.alerts || [];
  } else {
    const cutoff = new Date(S.scrubTime.replace('Z', '+00:00')).getTime();
    S.filteredEvents = (S.events || []).filter((e) => {
      const fs = e.first_seen_at ? new Date(e.first_seen_at.replace('Z', '+00:00')).getTime() : 0;
      return fs <= cutoff;
    });
    const filteredEvtIds = new Set(S.filteredEvents.map((e) => e.event_id));
    S.filteredAlerts = (S.alerts || []).filter((a) => filteredEvtIds.has(a.event_id));
  }
  renderAll();
}

function setScrubTime(pct) {
  if (pct >= 100 || !S.events.length) {
    S.scrubTime = null;
    S.filteredEvents = S.events || [];
  } else {
    const times = (S.events || []).map((e) => e.first_seen_at ? new Date(e.first_seen_at.replace('Z', '+00:00')).getTime() : 0).filter(Boolean);
    if (!times.length) return;
    const minT = Math.min(...times);
    const maxT = Math.max(...times);
    const targetT = minT + (maxT - minT) * (pct / 100);
    S.scrubTime = new Date(targetT).toISOString();
    applyScrubFilter();
  }
}

function initChrono() {
  const slider = $('chrono-slider');
  const liveBtn = $('chrono-live');
  if (!slider || !liveBtn) return;
  slider.addEventListener('input', () => {
    const pct = parseInt(slider.value, 10);
    setScrubTime(pct);
    updateChronoCursor(pct);
  });
  liveBtn.addEventListener('click', () => {
    slider.value = 100;
    S.scrubTime = null;
    S.filteredEvents = S.events || [];
    renderAll();
    updateChronoCursor(100);
  });
}

function updateChronoCursor(pct) {
  const cursor = $('chrono-cursor');
  if (!cursor) return;
  if (pct >= 100 || S.scrubTime === null) {
    cursor.textContent = 'LIVE T-0s';
    cursor.style.color = MAP_COLORS.green;
  } else {
    const t = new Date(S.scrubTime.replace('Z', '+00:00'));
    const pad = (n) => (n < 10 ? '0' + n : String(n));
    cursor.textContent = 'CURSOR ' + pad(t.getUTCHours()) + ':' + pad(t.getUTCMinutes()) + ':' + pad(t.getUTCSeconds()) + 'Z';
    cursor.style.color = MAP_COLORS.amber;
  }
}

/* ---------- tabs ---------- */
function switchTab(name) {
  S.tab = name;
  document.querySelectorAll('.tab').forEach((t) => { t.classList.toggle('active', t.getAttribute('data-tab') === name); });
  ['alerts', 'review', 'background'].forEach((t) => { $('tab-' + t).classList.toggle('hidden', t !== name); });
  if (name === 'alerts') renderAlertsTab();
  else if (name === 'review') renderReviewTab();
  else if (name === 'background') renderBackgroundTab();
  if (name === 'alerts' && !mapInitialized) { initChrono(); mapInitialized = true; }
  applyScrubFilter();
}

function renderAlertsTab() {
  const panel = $('tab-alerts');
  const alerts = (S.alerts || []).filter((a) => {
    if (S.scrubTime === null) return true;
    return a.first_seen_at ? new Date(a.first_seen_at.replace('Z', '+00:00')).getTime() >= new Date(S.scrubTime.replace('Z', '+00:00')).getTime() : true;
  });
  let html = '';
  alerts.forEach((a) => {
    const zonesStr = (a.zones || []).map((z) => escapeHtml(z.name || 'N zones')).join(', ') || '\u2014';
    const channelsHtml = (a.channels || []).map((ch) => {
      const cls = ch.sent_count > 0 ? 'delivered' : (ch.pending_count > 0 ? 'pending' : 'failed');
      const tip = ch.last_error ? ' title="' + escapeHtml(ch.last_error.slice(0, 60)) + '"' : '';
      return '<span class="delivery-badge ' + cls + '"' + tip + '>' + icon(ch.channel.toUpperCase()) + ' ' + escapeHtml(ch.channel.toUpperCase()) + ' ' + ch.sent_count + '</span>';
    }).join('');
    const ttd = a.time_to_detect_seconds != null ? ' \u00b7 TTD ' + a.time_to_detect_seconds + 's' : '';
    html += '<div class="alert-row ' + (a.severity === 'critical' ? 'critical' : a.severity === 'high' ? 'high' : '') + '" data-event-id="' + escapeHtml(a.event_id) + '">';
    html += '<div class="alert-row-top"><span class="cat-tag">' + escapeHtml((a.category || 'other').toUpperCase()) + '</span><span class="sev-badge">' + escapeHtml((a.severity || 'low').toUpperCase()) + '</span><span class="sev-badge">V' + a.version + '</span></div>';
    html += '<div class="alert-row-place">' + escapeHtml(a.brief && a.brief.place ? a.brief.place : '\u2014') + '</div>';
    html += '<div class="alert-row-headline">' + escapeHtml(renderHeadline({category: a.category, brief: a.brief})) + '</div>';
    html += '<div class="alert-row-meta"><span>' + zonesStr + '</span><span>\u00b7 conf ' + (a.confidence || 0).toFixed(2) + '</span>' + (ttd ? '<span>' + ttd + '</span>' : '') + '<span>' + channelsHtml + '</span></div>';
    html += '</div>';
  });
  panel.innerHTML = html || '<div class="empty-note">No alerts</div>';
  $('count-alerts').textContent = alerts.length;
}

function renderReviewTab() {
  const panel = $('tab-review');
  const events = (S.events || []).filter((e) => e.state === 'active' && e.category !== 'other' && e.confidence >= 0.40 && e.confidence < 0.65 && !e.has_review);
  let html = '';
  events.forEach((e) => {
    const brief = e.brief || {};
    html += '<div class="review-row" data-event-id="' + escapeHtml(e.event_id) + '">';
    html += '<div class="review-row-top"><span class="cat-tag">' + escapeHtml((e.category || 'other').toUpperCase()) + '</span><span class="sev-badge">' + escapeHtml((e.severity || 'low').toUpperCase()) + '</span><span class="sev-badge">V' + e.current_version + '</span><span class="conf-pill">' + (e.confidence || 0).toFixed(2) + '</span></div>';
    html += '<div class="review-row-place">' + escapeHtml(e.place || brief.place || '\u2014') + '</div>';
    html += '<div class="review-row-headline">' + escapeHtml(renderHeadline(e)) + '</div>';
    html += '<div class="review-row-actions"><button type="button" class="btn-confirm" data-action="confirm">CONFIRM</button><button type="button" class="btn-reject" data-action="reject">REJECT</button></div>';
    html += '</div>';
  });
  panel.innerHTML = html || '<div class="empty-note">No events in review band</div>';
  $('count-review').textContent = events.length;
}

function renderBackgroundTab() {
  const panel = $('tab-background');
  const events = (S.events || []).filter((e) => e.state === 'active' && (e.confidence || 0) < 0.40);
  let html = '';
  events.forEach((e) => {
    const brief = e.brief || {};
    const st = (brief.origins && brief.origins[0] && brief.origins[0].source_types && brief.origins[0].source_types[0]) || 'other';
    html += '<div class="bg-row" data-event-id="' + escapeHtml(e.event_id) + '">';
    html += '<div class="source-badge ' + escapeHtml(st) + '">' + escapeHtml(st.toUpperCase()) + '</div>';
    html += '<div class="bg-info">' + escapeHtml(renderHeadline(e)) + '</div>';
    html += '<div class="bg-time">' + fmtTime(e.first_seen_at || e.last_updated_at) + '</div>';
    html += '</div>';
  });
  panel.innerHTML = html || '<div class="empty-note">No background events</div>';
  $('count-background').textContent = events.length;
}

/* ---------- data loading ---------- */
function setKpi(id, val) {
  const el = $(id);
  if (!el) return;
  el.textContent = val != null ? String(val) : '\u2014';
}

function renderKPI() {
  const o = S.overview || {};
  setKpi('kpi-alerts-24h', o.alerts_24h);
  setKpi('kpi-tg-sent', o.telegram_sent_24h);
  setKpi('kpi-tg-failed', o.telegram_failed_24h);
  setKpi('kpi-tg-pending', o.telegram_pending_24h);
  setKpi('kpi-review', o.review_pending);
  setKpi('kpi-zones', o.zones_active);
  setKpi('kpi-anomalies', S.anomalies ? S.anomalies.length : 0);
  const n = $('node-count');
  if (n) {
    const total = (o && o.events_active != null) ? o.events_active : (S.events || []).length;
    n.textContent = fmtCount(total);
  }
}

function renderHeadline(ev) {
  const cat = (ev && ev.category) || 'event';
  const catLabel = cat === 'other' ? 'Unclassified' : (cat.charAt(0).toUpperCase() + cat.slice(1));
  const brief = ev && ev.brief ? ev.brief : {};
  const placeStr = brief.place || ev.place || 'Unresolved location';
  const placeShort = placeStr.length > 60 ? placeStr.slice(0, 57) + '...' : placeStr;
  const fs = ev.first_seen_at || '';
  if (fs.length >= 16) {
    const hm = fs.slice(11, 16);
    return `${catLabel} · ${placeShort} · ${hm} UTC`;
  }
  return `${catLabel} · ${placeShort}`;
}

let loadingAll = false;
function loadAll() {
  if (loadingAll) return;
  loadingAll = true;
  Promise.allSettled([
    api('/v1/alerts?limit=500'),
    api('/v1/overview'),
    api('/v1/events?state=active&limit=500'),
    api('/v1/zones'),
    api('/v1/anomalies'),
  ]).then((results) => {
    loadingAll = false;
    const alertsResult = results[0];
    const overviewResult = results[1];
    const eventsResult = results[2];
    const zonesResult = results[3];
    const anomaliesResult = results[4];

    if (alertsResult.status === 'fulfilled') {
      S.alerts = alertsResult.value.alerts || [];
    } else {
      console.error('alerts fetch failed:', alertsResult.reason);
    }

    if (overviewResult.status === 'fulfilled') {
      S.overview = overviewResult.value || {};
    } else {
      console.error('overview fetch failed:', overviewResult.reason);
    }

    if (eventsResult.status === 'fulfilled') {
      const allEvents = eventsResult.value.events || [];
      S.events = allEvents.filter((e) => e.state === 'active');
    } else {
      console.error('events fetch failed:', eventsResult.reason);
      S.events = [];
      const banner = $('events-load-banner');
      if (banner) banner.textContent = 'EVENTS LOAD FAILED — ' + (eventsResult.reason && eventsResult.reason.message ? eventsResult.reason.message : 'network');
    }

    if (zonesResult.status === 'fulfilled') {
      S.zones = zonesResult.value.zones || [];
    } else {
      S.zones = [];
    }

    if (anomaliesResult.status === 'fulfilled') {
      S.anomalies = anomaliesResult.value.anomalies || [];
    } else {
      S.anomalies = [];
    }

    renderAll();
  }).catch((err) => {
    loadingAll = false;
    console.error('loadAll unexpected error:', err.message);
  });
}

function renderAll() {
  try { renderKPI(); } catch (e) { console.error('renderKPI failed', e.message); }
  try {
    if (S.tab === 'alerts') renderAlertsTab();
    else if (S.tab === 'review') renderReviewTab();
    else if (S.tab === 'background') renderBackgroundTab();
  } catch (e) { console.error('tab render failed', e.message); }
  try { updateMapData(); } catch (e) { console.error('updateMapData failed', e.message); }
}

function submitReview(eventId, action) {
  api('/v1/events/' + encodeURIComponent(eventId) + '/review', {
    method: 'POST',
    body: { action, note: 'operator ' + action },
  }).then(() => {
    showToast('Event ' + action + 'ed', 'success');
    loadAll();
    if (S.selectedId === eventId) deselectEvent();
  }).catch((err) => {
    showToast('Review failed: ' + err.message, 'error');
    console.error('review failed', err.message);
  });
}

/* ---------- init ---------- */
document.addEventListener('DOMContentLoaded', () => {
  document.body.dataset.view = 'boot';
  initRadar();
  $('login-form').addEventListener('submit', onLogin);
  $('logout-btn').addEventListener('click', onLogout);
  document.addEventListener('click', (e) => {
    const tab = e.target.closest('.tab[data-tab]');
    if (tab) { switchTab(tab.getAttribute('data-tab')); return; }
    const row = e.target.closest('.alert-row[data-event-id], .review-row[data-event-id], .bg-row[data-event-id]');
    if (row && !e.target.closest('button')) { selectEvent(row.getAttribute('data-event-id')); return; }
  });
  if ($('tab-review')) {
    $('tab-review').addEventListener('click', async (e) => {
      const btn = e.target.closest('button[data-action]');
      if (!btn) return;
      e.stopPropagation();
      e.preventDefault();
      const row = btn.closest('[data-event-id]');
      if (!row) return;
      const eventId = row.dataset.eventId;
      const action = btn.dataset.action;
      btn.disabled = true;
      try {
        await api(`/v1/events/${eventId}/review`, { method:'POST', body: { action, note: `operator ${action}` } });
        row.remove();
        showToast(`Event ${action}ed`, action==='confirm' ? 'success' : 'error');
        await loadAll();
      } catch (err) {
        showToast(`Review failed: ${err.message||'error'}`, 'error');
        console.error('review failed', err);
      } finally { btn.disabled = false; }
    });
  }
  checkAuth();
  setInterval(tickClock, 1000);
  tickClock();
});

// Ensure map resizes when feed view becomes visible or window resizes
function ensureMapSize() {
  if (S.map) {
    setTimeout(() => {
      try { S.map.resize(); } catch (e) { console.error('map resize failed', e); }
    }, 50);
  }
}
window.addEventListener('resize', () => { if (S.map) { try { S.map.resize(); } catch (e) { console.error('map resize failed', e); } } });

/* ---------- SSE live status & connection ---------- */
function setLiveStatus(on) {
  const pill = $('sse-status');
  if (!pill) return;
  const label = pill.querySelector('.live-label');
  pill.classList.toggle('live', !!on);
  pill.classList.toggle('offline', !on);
  if (label) label.textContent = on ? 'SSE LIVE' : 'SSE OFFLINE';
}

function startSse() { connectSSE(); }

function connectSSE() {
  if (S.sse) { try { S.sse.close(); } catch (e) {} S.sse = null; }
  const es = new EventSource('/v1/stream');
  S.sse = es;
  es.onopen = () => { setLiveStatus(true); };
  es.onerror = () => {
    setLiveStatus(false);
    if (S.sse === es) { S.sse = null; }
    es.close();
    setTimeout(connectSSE, 3000);
  };
  es.onmessage = (ev) => {
    try {
      const m = JSON.parse(ev.data);
      if (m && m.event_id) {
        const idx = S.events.findIndex((e) => e.event_id === m.event_id);
        if (idx >= 0) { S.events[idx] = m; } else { S.events.unshift(m); }
        renderKPI();
        if (S.tab === 'alerts') renderAlertsTab();
        else if (S.tab === 'review') renderReviewTab();
        else if (S.tab === 'background') renderBackgroundTab();
        updateMapData();
      }
    } catch (e) { /* ignore malformed stream payloads */ }
  };
}

/* ---------- polling / freshness ---------- */
let pollingInterval = null;
function startPolling() {
  if (pollingInterval) clearInterval(pollingInterval);
  pollingInterval = setInterval(loadAll, 3000);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') loadAll();
  });
}
function stopPolling() {
  if (pollingInterval) { clearInterval(pollingInterval); pollingInterval = null; }
}

function tickClock() {
  const d = new Date();
  const p = (n) => (n < 10 ? '0' + n : String(n));
  const timeStr = p(d.getUTCHours()) + ':' + p(d.getUTCMinutes()) + ':' + p(d.getUTCSeconds()) + 'Z';
  const el = $('utc-clock');
  if (el) el.textContent = timeStr;
  const loginEl = $('login-utc-clock');
  if (loginEl) loginEl.textContent = timeStr;
}

