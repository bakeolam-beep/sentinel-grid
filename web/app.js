// Sentinel Grid dashboard — app.js
// Auth, event list, event detail. Vanilla JS, no build step.
// All untrusted content passes through escapeHtml() before DOM insertion.

let currentUser = null;
let currentEventId = null;
let allEvents = [];
let filteredEvents = [];
let activeCategory = 'all';
let searchQuery = '';

async function api(path, options = {}) {
  const method = options.method || 'GET';
  const headers = { 'X-Requested-With': 'XMLHttpRequest' };
  if (options.body) {
    headers['Content-Type'] = 'application/json';
  }
  const res = await fetch(path, {
    method: method,
    headers: headers,
    body: options.body || undefined,
    credentials: 'same-origin',
  });
  let data = null;
  try {
    data = await res.json();
  } catch (e) {
    // non-JSON response
  }
  if (!res.ok) {
    const detail = (data && (data.detail || data.message)) ? (data.detail || data.message) : `HTTP ${res.status}`;
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return data;
}

function escapeHtml(s) {
  if (s === null || s === undefined) return '';
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatTime(iso) {
  if (!iso) return '';
  return iso.slice(0, 16).replace('T', ' ');
}

function confidenceColor(c) {
  if (c < 0.4) return 'var(--sev-low)';
  if (c < 0.65) return 'var(--sev-medium)';
  if (c < 0.85) return 'var(--sev-high)';
  return 'var(--sev-critical)';
}

function confidenceBarColor(c) {
  if (c < 0.4) return 'var(--sev-low)';
  if (c < 0.65) return 'var(--sev-medium)';
  if (c < 0.85) return 'var(--sev-high)';
  return 'var(--sev-critical)';
}

function categoryIcon(cat) {
  switch (cat) {
    case 'fire': return '#icon-fire';
    case 'accident': return '#icon-accident';
    case 'security': return '#icon-security';
    case 'protest': return '#icon-protest';
    case 'utility': return '#icon-utility';
    case 'flood': return '#icon-flood';
    case 'weather': return '#icon-weather';
    case 'health': return '#icon-health';
    default: return '#icon-other';
  }
}

function categoryClass(cat) {
  switch (cat) {
    case 'fire': return 'cat-fire';
    case 'accident': return 'cat-accident';
    case 'security': return 'cat-security';
    case 'protest': return 'cat-protest';
    case 'utility': return 'cat-utility';
    case 'flood': return 'cat-flood';
    case 'weather': return 'cat-weather';
    case 'health': return 'cat-health';
    default: return 'cat-other';
  }
}

function sourceTypeBadge(st) {
  switch (st) {
    case 'report': return { text: 'REPORT', cls: 'source-report' };
    case 'rss': return { text: 'RSS', cls: 'source-rss' };
    case 'weather': return { text: 'WEATHER', cls: 'source-weather' };
    default: return { text: String(st || 'unknown').toUpperCase(), cls: 'source-report' };
  }
}

function isCoords(s) {
  return /^-?\d+\.\d+,\s?-?\d+\.\d+$/.test(s);
}

function severityClass(sev) {
  return 'sev-' + (sev || 'low');
}

function showToast(type, message) {
  const root = document.getElementById('toast-root');
  if (!root) return;
  const div = document.createElement('div');
  div.className = 'toast ' + type;
  div.textContent = message;
  root.appendChild(div);
  setTimeout(function () { div.remove(); }, 4000);
}
// ---------------------------------------------------------------
// Auth
// ---------------------------------------------------------------

async function checkAuth() {
  try {
    const user = await api('/v1/auth/me');
    currentUser = user;
    renderTopbar();
    showView('list');
    await loadEvents();
  } catch (e) {
    if (e.status === 401) {
      currentUser = null;
      renderTopbar();
      showView('login');
    } else {
      console.error('checkAuth failed', e);
      showView('login');
    }
  }
}

async function doLogin(email, password) {
  const btn = document.querySelector('#login-form button[type=submit]');
  if (btn) btn.disabled = true;
  try {
    const user = await api('/v1/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email: email, password: password }),
    });
    currentUser = user;
    document.querySelector('#login-error').textContent = '';
    renderTopbar();
    showView('list');
    await loadEvents();
  } catch (e) {
    document.querySelector('#login-error').textContent =
      e.status === 401 ? 'Invalid email or password' : 'Sign in failed';
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function doLogout() {
  try { await api('/v1/auth/logout', { method: 'POST' }); } catch (e) { /* ignore */ }
  currentUser = null;
  currentEventId = null;
  renderTopbar();
  showView('login');
}

// ---------------------------------------------------------------
// Data loading + filtering
// ---------------------------------------------------------------

function showLoadingState() {
  document.querySelector('#events-list').innerHTML =
    Array.from({ length: 4 })
      .map(() => '<div class="skeleton skeleton-card"></div>')
      .join('');
}

async function loadEvents() {
  showLoadingState();
  try {
    const data = await api('/v1/events?state=active');
    allEvents = data.events || [];
    applyFilters();
    renderList();
  } catch (e) {
    if (e.status === 401) {
      currentUser = null;
      renderTopbar();
      showView('login');
      return;
    }
    document.querySelector('#events-list').innerHTML =
      '<div class="error-box">Failed to load events: ' + escapeHtml(e.message || 'unknown error') + '</div>';
  }
}

function applyFilters() {
  let events = allEvents;
  if (activeCategory !== 'all') {
    events = events.filter(ev => ev.category === activeCategory);
  }
  if (searchQuery) {
    const q = searchQuery.toLowerCase();
    events = events.filter(ev => {
      const place = (ev.brief && ev.brief.place) ? String(ev.brief.place) : '';
      const headline = (ev.brief && ev.brief.headline) ? String(ev.brief.headline) : '';
      return (
        String(ev.category || '').toLowerCase().includes(q) ||
        place.toLowerCase().includes(q) ||
        headline.toLowerCase().includes(q) ||
        String(ev.event_id || '').toLowerCase().includes(q)
      );
    });
  }
  filteredEvents = events;
}
// ---------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------

function renderTopbar() {
  const userControls = document.getElementById('topbar-user');
  if (!userControls) return;
  if (currentUser) {
    userControls.classList.remove('hidden');
    const roleBadge = document.getElementById('role-badge');
    if (roleBadge) {
      roleBadge.textContent = (currentUser.role || 'viewer').toUpperCase();
      roleBadge.className = 'role-badge role-' + (currentUser.role || 'viewer');
    }
    const emailEl = document.getElementById('user-email');
    if (emailEl) emailEl.textContent = currentUser.email || '';
  } else {
    userControls.classList.add('hidden');
  }
}

function renderStats() {
  const strip = document.getElementById('stats-strip');
  if (!strip) return;
  const total = allEvents.length;
  const highSev = allEvents.filter(ev => ['high', 'critical'].includes(ev.severity)).length;
  const corroborated = allEvents.filter(ev => ev.brief && ev.brief.origin_count >= 2).length;
  const singleSource = allEvents.filter(ev => ev.brief && ev.brief.origin_count === 1).length;
  strip.innerHTML =
    '<div class="stat"><span class="stat-value">' + total + '</span><span class="stat-label">Total</span></div>' +
    '<div class="stat"><span class="stat-value" style="color: var(--sev-high)">' + highSev + '</span><span class="stat-label">High Severity</span></div>' +
    '<div class="stat"><span class="stat-value" style="color: var(--accent-emerald)">' + corroborated + '</span><span class="stat-label">Corroborated</span></div>' +
    '<div class="stat"><span class="stat-value" style="color: var(--sev-medium)">' + singleSource + '</span><span class="stat-label">Single Source</span></div>';
}

function renderFilterPills() {
  const root = document.getElementById('filter-pills');
  if (!root) return;
  const present = new Set(allEvents.map(ev => ev.category || 'other'));
  let html = '<button class="filter-pill' + (activeCategory === 'all' ? ' active' : '') + '" data-category="all">All</button>';
  const order = ['fire', 'weather', 'accident', 'security', 'flood', 'utility', 'protest', 'health', 'other'];
  order.forEach(cat => {
    if (present.has(cat)) {
      html += '<button class="filter-pill' + (activeCategory === cat ? ' active' : '') + '" data-category="' + escapeHtml(cat) + '">' +
        escapeHtml(cat.charAt(0).toUpperCase() + cat.slice(1)) + '</button>';
    }
  });
  root.innerHTML = html;
}

function renderEventCard(ev) {
  const cat = ev.category || 'other';
  const conf = typeof ev.confidence === 'number' ? ev.confidence : 0;
  const place = (ev.brief && ev.brief.place) ? ev.brief.place : null;
  const headline = (ev.brief && ev.brief.headline) ? ev.brief.headline : '';
  const coordsPlace = place && isCoords(place);
  const sev = ev.severity || 'low';
  const critical = sev === 'critical';
  const iconRef = categoryIcon(cat);
  const placeHtml = place
    ? (coordsPlace
        ? '<div class="event-place coords">' + escapeHtml(place) + '</div>'
        : '<div class="event-place">' + escapeHtml(place) + '</div>')
    : '<div class="event-place" style="color: var(--text-muted)">Unknown location</div>';
  return (
    '<div class="event-card" data-event-id="' + escapeHtml(ev.event_id) + '" style="--cat-accent: ' + categoryColorOf(cat) + '">' +
      '<span class="event-accent-bar" style="background: ' + categoryColorOf(cat) + '"></span>' +
      '<div class="event-top">' +
        '<span class="event-category-pill ' + categoryClass(cat) + '">' +
          '<svg class="cat-icon" viewBox="0 0 24 24"><use xlink:href="' + escapeHtml(iconRef) + '"/></svg>' +
          ' ' + escapeHtml(cat.toUpperCase()) +
        '</span>' +
        '<span class="event-severity-badge ' + severityClass(sev) + (critical ? ' pulse-badge' : '') + '">' +
          '<span class="sev-dot"></span>' + escapeHtml(sev.toUpperCase()) +
        '</span>' +
      '</div>' +
      placeHtml +
      (headline ? '<div class="event-headline">' + escapeHtml(headline) + '</div>' : '') +
      '<div class="conf-row">' +
        '<span class="conf-label">Conf</span>' +
        '<div class="conf-bar"><div class="conf-fill" style="width: ' + (conf * 100) + '%; background: ' + confidenceBarColor(conf) + '"></div></div>' +
        '<span class="conf-value">' + conf.toFixed(2) + '</span>' +
      '</div>' +
      '<div class="event-bottom">' +
        '<span>' + escapeHtml(formatTime(ev.first_seen_at)) + '</span>' +
        '<span class="event-chip">' + escapeHtml(String(ev.event_id || '').slice(0, 8)) + '</span>' +
      '</div>' +
    '</div>'
  );
}

function categoryColorOf(cat) {
  switch (cat) {
    case 'fire': return 'var(--cat-fire)';
    case 'accident': return 'var(--cat-accident)';
    case 'security': return 'var(--cat-security)';
    case 'protest': return 'var(--cat-protest)';
    case 'utility': return 'var(--cat-utility)';
    case 'flood': return 'var(--cat-flood)';
    case 'weather': return 'var(--cat-weather)';
    case 'health': return 'var(--cat-health)';
    default: return 'var(--cat-other)';
  }
}

function renderList() {
  renderStats();
  renderFilterPills();
  const listEl = document.getElementById('events-list');
  if (!listEl) return;
  if (filteredEvents.length === 0) {
    if (allEvents.length === 0) {
      listEl.innerHTML =
        '<div class="empty-state">' +
          '<svg class="empty-icon" viewBox="0 0 24 24"><use xlink:href="#icon-sentinel"/></svg>' +
          '<h3 class="empty-title">No active events</h3>' +
          '<p class="empty-subtitle">Signals will appear here as they are ingested.</p>' +
        '</div>';
    } else {
      listEl.innerHTML =
        '<div class="empty-state">' +
          '<svg class="empty-icon" viewBox="0 0 24 24"><use xlink:href="#icon-other"/></svg>' +
          '<h3 class="empty-title">No matching events</h3>' +
          '<p class="empty-subtitle">Try a different search or filter.</p>' +
        '</div>';
    }
    return;
  }
  listEl.innerHTML = filteredEvents.map(renderEventCard).join('');
}
// ---------------------------------------------------------------
// Detail view
// ---------------------------------------------------------------

function showView(which) {
  document.querySelectorAll('#main > section.view').forEach(function (el) {
    el.classList.add('hidden');
  });
  const target = document.getElementById(which + '-view');
  if (target) {
    target.classList.remove('hidden');
  }
  if (which === 'login') {
    document.querySelector('#main').style.justifyContent = 'center';
    document.querySelector('#main').style.alignItems = 'center';
  } else {
    document.querySelector('#main').style.justifyContent = '';
    document.querySelector('#main').style.alignItems = '';
  }
}

async function loadDetail(eventId) {
  currentEventId = eventId;
  showView('detail');
  const container = document.getElementById('event-detail');
  container.innerHTML = '<div class="skeleton skeleton-card"></div>';
  try {
    const detail = await api('/v1/events/' + encodeURIComponent(eventId));
    renderDetail(detail);
  } catch (e) {
    if (e.status === 401) {
      currentUser = null;
      renderTopbar();
      showView('login');
      return;
    }
    container.innerHTML =
      '<div class="error-box">Failed to load event: ' + escapeHtml(e.message || 'unknown error') + '</div>';
  }
}

function polygonPoints(polygon) {
  if (!polygon || !polygon.coordinates || !polygon.coordinates.length) return '';
  const ring = polygon.coordinates[0];
  if (!ring || !ring.length) return '';
  return ring.map(function (p) { return p[0] + ',' + p[1]; }).join(' ');
}

function normalizePolygonPoints(polyPointsStr) {
  if (!polyPointsStr) return '';
  const coords = polyPointsStr.split(' ').filter(p => p.trim());
  if (coords.length < 2) return polyPointsStr;
  const points = coords.map(p => {
    const [x, y] = p.split(',').map(parseFloat);
    return { x, y };
  });
  const minX = Math.min(...points.map(p => p.x));
  const maxX = Math.max(...points.map(p => p.x));
  const minY = Math.min(...points.map(p => p.y));
  const maxY = Math.max(...points.map(p => p.y));
  const rangeX = Math.max(maxX - minX, 1);
  const rangeY = Math.max(maxY - minY, 1);
  const normalized = points.map(p => {
    const nx = ((p.x - minX) / rangeX) * 100;
    const ny = ((p.y - minY) / rangeY) * 100;
    return nx + ',' + ny;
  });
  return normalized.join(' ');
}

function renderDetail(detail) {
  const ev = detail.event || {};
  const versions = detail.versions || [];
  const signals = detail.signals || [];
  const reviews = detail.reviews || [];
  const brief = ev.brief || {};
  const cat = ev.category || 'other';
  const sev = ev.severity || 'low';
  const conf = typeof ev.confidence === 'number' ? ev.confidence : 0;
  const container = document.getElementById('event-detail');

  const placeHtml = (brief.place && brief.place !== '')
    ? '<div class="detail-place" ' + (isCoords(brief.place) ? 'style="font-family: var(--font-mono); color: var(--text-secondary)"' : '') + '>' +
        escapeHtml(brief.place) +
      '</div>'
    : '<div class="detail-place" style="color: var(--text-muted)">Unknown location</div>';

  // Server-computed H3 polygon from the API payload (no client-side h3-js).
  const polyPoints = polygonPoints(ev.h3_polygon);
  const center = ev.h3_center;
  const centerText = (center && center.length === 2)
    ? center[0].toFixed(5) + ', ' + center[1].toFixed(5)
    : '';

  const versionsHtml = versions.map(function (v) {
    const vBrief = typeof v.brief === 'object' ? v.brief : {};
    const materialBadge = (vBrief.last_material_change)
      ? '<span class="material-badge">MATERIAL</span>'
      : '';
    const vConf = typeof v.confidence === 'number' ? v.confidence : 0;
    return (
      '<div class="version-card">' +
        '<div class="version-top">' +
          '<span class="version-num">v' + escapeHtml(String(v.version || '?')) + '</span>' +
          '<span class="version-meta">' + escapeHtml(String(v.category || 'other').toUpperCase()) + '</span>' +
          '<span class="version-meta ' + severityClass(String(v.severity || 'low')) + '">' + escapeHtml(String(v.severity || 'low').toUpperCase()) + '</span>' +
          '<span class="version-meta conf-value" style="color: ' + confidenceColor(vConf) + '">' + vConf.toFixed(2) + '</span>' +
        '</div>' +
        '<div class="version-times">' +
          escapeHtml(formatTime(v.first_seen_at)) + ' to ' + escapeHtml(formatTime(v.last_updated_at)) +
        '</div>' +
        materialBadge +
      '</div>'
    );
  }).join('');

  const signalsHtml = signals.map(function (s) {
    const srcBadge = sourceTypeBadge(s.source_type);
    const txt = escapeHtml(s.text || '');
    const sourceColorClass = srcBadge.cls;
    return (
      '<div class="signal-row">' +
        '<span class="source-badge ' + sourceColorClass + '">' + escapeHtml(srcBadge.text) + '</span>' +
        '<div class="signal-text">' + txt + '</div>' +
        '<div class="signal-right">' +
          '<span style="font-size: var(--text-xs); color: var(--text-muted); text-transform: uppercase;">' +
            escapeHtml(String(s.category || 'other').toUpperCase()) +
          '</span>' +
          '<span class="signal-conf">' + (typeof s.confidence === 'number' ? s.confidence.toFixed(2) : '—') + '</span>' +
        '</div>' +
      '</div>'
    );
  }).join('');

  const containerHtml =
    '<div class="detail-back">' +
      '<button id="back-btn" class="ghost-btn">Back to events</button>' +
    '</div>' +
    '<div class="detail-layout">' +
      '<div class="detail-left">' +
        '<div class="detail-card">' +
          '<div style="display:flex; justify-content:space-between; align-items:flex-start; gap: var(--space-3); margin-bottom: var(--space-4);">' +
            '<span class="event-category-pill ' + categoryClass(cat) + '">' +
              '<svg class="cat-icon" viewBox="0 0 24 24"><use xlink:href="' + escapeHtml(categoryIcon(cat)) + '"/></svg>' +
              ' ' + escapeHtml(cat.toUpperCase()) +
            '</span>' +
            '<span class="event-severity-badge ' + severityClass(sev) + (sev === 'critical' ? ' pulse-badge' : '') + '">' +
              '<span class="sev-dot"></span>' + escapeHtml(sev.toUpperCase()) +
            '</span>' +
          '</div>' +
          placeHtml +
          '<div class="detail-headline">' + escapeHtml(brief.headline || '') + '</div>' +
          '<div class="confidence-pill">' +
            '<div class="conf-number" style="color: ' + confidenceColor(conf) + '">' + conf.toFixed(2) + '</div>' +
            '<span class="conf-label-text">confidence</span>' +
          '</div>' +
          '<div class="conf-bar-detail"><div class="conf-fill-detail" style="width: ' + (conf * 100) + '%; background: ' + confidenceBarColor(conf) + '"></div></div>' +
          (polyPoints
            ? '<div class="h3-map"><svg class="h3-polygon-svg" viewBox="0 0 100 100" preserveAspectRatio="xMidYMid meet"><polygon class="h3-polygon-shape" points="' + escapeHtml(normalizePolygonPoints(polyPoints)) + '"/></svg><div class="h3-center">center ' + escapeHtml(centerText) + '</div></div>'
            : '') +
        '</div>' +

        '<div class="detail-section">' +
          '<h3 class="detail-heading">Brief</h3>' +
          '<div class="brief-grid">' +
            '<div class="brief-item">' +
              '<span class="brief-item-label">Signals</span>' +
              '<span class="brief-item-value">' + (brief.signal_count !== undefined ? brief.signal_count : '—') + '</span>' +
            '</div>' +
            '<div class="brief-item">' +
              '<span class="brief-item-label">Origins</span>' +
              '<span class="brief-item-value">' + (brief.origin_count !== undefined ? brief.origin_count : '—') + '</span>' +
            '</div>' +
            '<div class="brief-item">' +
              '<span class="brief-item-label">Last change</span>' +
              '<span class="brief-item-value">' + escapeHtml(String(brief.material_reason || 'none')) + '</span>' +
            '</div>' +
            '<div class="brief-item">' +
              '<span class="brief-item-label">Material</span>' +
              '<span class="brief-item-value">' + (brief.last_material_change ? 'yes' : 'no') + '</span>' +
            '</div>' +
          '</div>' +
          '<div class="raw-json">' +
            '<details><summary>Raw brief JSON</summary>' +
            '<pre><code>' + escapeHtml(JSON.stringify(brief, null, 2)) + '</code></pre>' +
            '</details>' +
          '</div>' +
        '</div>' +

        '<div class="detail-section">' +
          '<h3 class="detail-heading">Versions</h3>' +
          versionsHtml +
        '</div>' +

        '<div class="detail-section">' +
          '<h3 class="detail-heading">Signals</h3>' +
          signalsHtml +
        '</div>' +
      '</div>' +

      '<div class="detail-right">' +
        '<div class="metadata-card">' +
          '<h3 class="detail-heading">Metadata</h3>' +
          '<div class="meta-grid">' +
            '<div><span class="meta-row-label">Event ID</span><div class="meta-row-value">' + escapeHtml(String(ev.event_id || '')) + '</div></div>' +
            '<div><span class="meta-row-label">Category</span><div class="meta-row-value">' + escapeHtml(cat) + '</div></div>' +
            '<div><span class="meta-row-label">Severity</span><div class="meta-row-value ' + severityClass(sev) + '">' + escapeHtml(sev) + '</div></div>' +
            '<div><span class="meta-row-label">Confidence</span><div class="meta-row-value">' + conf.toFixed(2) + '</div></div>' +
            '<div><span class="meta-row-label">State</span><div class="meta-row-value">' + escapeHtml(String(ev.state || 'active')) + '</div></div>' +
            '<div><span class="meta-row-label">H3 R7</span><div class="meta-row-value">' + escapeHtml(String(ev.h3_r7 || '—')) + '</div></div>' +
            '<div><span class="meta-row-label">H3 R8</span><div class="meta-row-value">' + escapeHtml(String(ev.h3_r8 || '—')) + '</div></div>' +
            '<div><span class="meta-row-label">Precision</span><div class="meta-row-value">' + escapeHtml(String(ev.location_precision || '—')) + '</div></div>' +
            '<div><span class="meta-row-label">First seen</span><div class="meta-row-value">' + escapeHtml(formatTime(ev.first_seen_at)) + '</div></div>' +
            '<div><span class="meta-row-label">Last updated</span><div class="meta-row-value">' + escapeHtml(formatTime(ev.last_updated_at)) + '</div></div>' +
          '</div>' +
        '</div>' +

        (reviews.length > 0
          ? ('<div class="reviews-card">' +
              '<h3 class="detail-heading">Review history</h3>' +
              reviews.map(function (r) {
                const actionCls = 'review-' + (r.action || 'unknown').toLowerCase();
                const detailObj = (typeof r.detail === 'string') ? r.detail : '';
                return (
                  '<div class="review-row">' +
                    '<span class="review-action ' + actionCls + '">' + escapeHtml(String(r.action || '').toUpperCase()) + '</span>' +
                    '<div class="review-info">' +
                      '<span class="review-actor">' + escapeHtml(String(r.actor || '').slice(0, 8)) + '</span>' +
                      ' @ ' + escapeHtml(formatTime(r.at)) +
                      (detailObj ? '<div class="review-note">' + escapeHtml(detailObj) + '</div>' : '') +
                    '</div>' +
                  '</div>'
                );
              }).join('') +
            '</div>'
          )
          : ''
        ) +
      '</div>' +
    '</div>';

  container.innerHTML = containerHtml;
}
// ---------------------------------------------------------------
// Wiring
// ---------------------------------------------------------------

function initWiring() {
  // login form
  document.getElementById('login-form').addEventListener('submit', function (e) {
    e.preventDefault();
    const email = document.getElementById('login-email').value;
    const password = document.getElementById('login-password').value;
    doLogin(email, password);
  });

  // logout
  document.getElementById('logout-btn').addEventListener('click', doLogout);

  // refresh
  document.getElementById('refresh-btn').addEventListener('click', function () {
    loadEvents();
  });

  // search input
  document.getElementById('search-input').addEventListener('input', function () {
    searchQuery = document.getElementById('search-input').value;
    applyFilters();
    renderList();
  });

  // filter pills (delegated)
  document.getElementById('filter-pills').addEventListener('click', function (e) {
    const btn = e.target.closest('.filter-pill');
    if (!btn) return;
    activeCategory = btn.getAttribute('data-category');
    applyFilters();
    renderList();
  });

  // events list (delegated click on event cards)
  document.getElementById('events-list').addEventListener('click', function (e) {
    const card = e.target.closest('.event-card');
    if (!card) return;
    const eventId = card.getAttribute('data-event-id');
    if (eventId) loadDetail(eventId);
  });

  // back button (delegated since detail renders its own back button)
  document.getElementById('detail-view').addEventListener('click', function (e) {
    const btn = e.target.closest('#back-btn');
    if (!btn) return;
    showView('list');
    loadEvents();
  });
}

document.addEventListener('DOMContentLoaded', function () {
  initWiring();
  checkAuth();
});
