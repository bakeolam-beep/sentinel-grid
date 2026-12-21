// Sentinel Grid dashboard â€” app.js
// Auth, three-tab feed, detail, MapLibre GL map, SSE. Vanilla JS, no build step.
// All untrusted content passes through escapeHtml() before DOM insertion.

let currentUser = null;
let currentEventId = null;
let allEvents = [];
let alerts = [];
let reviewQueue = [];
let backgroundSignals = [];
let overview = {};
let activeTab = "alerts";
let sse = null;
let map = null;
let mapReady = false;
let detailMap = null;
let bgCanvasAnim = null;
let bgCanvasPaused = true;
let bgCanvasWidth = 0;
let bgCanvasHeight = 0;

// Escape HTML to prevent injection
function escapeHtml(s) {
  if (s === null || s === undefined) return "";
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

// Format ISO timestamp to HH:MM (or date part)
function formatTime(iso) {
  if (!iso) return "";
  return iso.slice(0, 16).replace("T", " ");
}

// MapLibre GL init & layers

async function initMap() {
  if (typeof maplibregl === "undefined") {
    document.getElementById("map-container").classList.add("no-map");
    return;
  }
  const container = document.getElementById("map-el");
  if (map) { map.resize(); return; }
  map = new maplibregl.Map({
    container,
    style: "https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json",
    center: [3.3792, 6.5244],
    zoom: 9,
    attributionControl: false,
  });
  map.on("load", () => {
    mapReady = true;
    // Add zone source+layer
    map.addSource("zones", {
      type: "geojson",
      data: { type: "FeatureCollection", features: [] },
    });
    map.addLayer({
      id: "zones-fill",
      type: "fill",
      source: "zones",
      paint: {
        "fill-color": "rgba(56,189,248,0.05)",
        "fill-outline-color": "rgba(56,189,248,0.35)",
      },
    });
    map.addLayer({
      id: "zones-line",
      type: "line",
      source: "zones",
      paint: {
        "line-color": "rgba(56,189,248,0.5)",
        "line-width": 1.5,
        "line-dasharray": [4, 3],
      },
    });
    // Add event hex+polygon source+layer
    map.addSource("event-hex", {
      type: "geojson",
      data: { type: "FeatureCollection", features: [] },
    });
    map.addLayer({
      id: "event-hex-fill",
      type: "fill",
      source: "event-hex",
      paint: { "fill-color": ["get", "color"], "fill-opacity": 0.28 },
    });
    map.addLayer({
      id: "event-hex-line",
      type: "line",
      source: "event-hex",
      paint: { "line-color": ["get", "color"], "line-width": 1.2 },
    });
    // Add event point source+layer
    map.addSource("event-points", {
      type: "geojson",
      data: { type: "FeatureCollection", features: [] },
    });
    map.addLayer({
      id: "event-points",
      type: "circle",
      source: "event-points",
      paint: {
        "circle-radius": 5,
        "circle-color": ["get", "color"],
        "circle-stroke-width": 1.5,
        "circle-stroke-color": "#04060A",
      },
    });
    // Click to load detail
    map.on("click", "event-points", (e) => {
      const f = e.features[0];
      if (f?.properties?.event_id) loadDetail(f.properties.event_id);
    });
    map.on("click", "event-hex-fill", (e) => {
      const f = e.features[0];
      if (f?.properties?.event_id) loadDetail(f.properties.event_id);
    });
    // Cursor on hover
    map.on("mouseenter", "event-points", () => map.getCanvas().style.cursor = "pointer");
    map.on("mouseleave", "event-points", () => {
      map.getCanvas().style.cursor = "";
    });
    // Resize after layout settle
    setTimeout(() => map.resize(), 100);
  });
}

// Update all map sources from current state
function updateMapLayers() {
  if (!mapReady) return;
  const hexFeatures = [];
  const ptFeatures = [];
  const alertIds = new Set(alerts.map((a) => a.event_id));
  for (const ev of allEvents) {
    if (!ev.h3_polygon) continue;
    const isAlert = alertIds.has(ev.event_id);
    // Color based on severity, brighter for alerts
    let color;
    if (isAlert) {
      if (ev.severity === "critical") color = "#F43F5E";
      else if (ev.severity === "high") color = "#F59E0B";
      else color = "#38BDF8";
    } else {
      color = "#475569";
    }
    hexFeatures.push({
      type: "Feature",
      geometry: ev.h3_polygon,
      properties: { event_id: ev.event_id, color },
    });
    if (ev.h3_center) {
      ptFeatures.push({
        type: "Feature",
        geometry: {
          type: "Point",
          coordinates: [ev.h3_center.lon, ev.h3_center.lat],
        },
        properties: { event_id: ev.event_id, color },
      });
    }
  }
  map.getSource("event-hex")?.setData({
    type: "FeatureCollection",
    features: hexFeatures,
  });
  map.getSource("event-points")?.setData({
    type: "FeatureCollection",
    features: ptFeatures,
  });
}

// Load zones from API
async function loadZones() {
  try {
    const data = await api("/v1/zones");
    if (!mapReady) return;
    const features = (data.zones || []).map((z) => ({
      type: "Feature",
      geometry: z.polygon_geojson,
      properties: { zone_id: z.zone_id, name: z.name },
    }));
    map.getSource("zones")?.setData({
      type: "FeatureCollection",
      features,
    });
  } catch (e) {
    console.error("loadZones failed", e);
  }
}

// Rendering functions

function renderKPIStrip() {
  document.querySelector("[data-kpi=alerts_24h]").textContent =
    overview.alerts_24h === undefined ? "â€”" : overview.alerts_24h;
  document.querySelector(
    "[data-kpi=telegram_sent_24h]"
  ).textContent =
    overview.telegram_sent_24h === undefined ? "â€”" : overview.telegram_sent_24h;
  const failedEl = document.querySelector("[data-kpi=telegram_failed_24h]");
  failedEl.textContent =
    overview.telegram_failed_24h === undefined
      ? "â€”"
      : overview.telegram_failed_24h;
  if ((overview.telegram_failed_24h || 0) > 0)
    failedEl.parentElement.setAttribute("data-alert", "fail");
  else failedEl.parentElement.removeAttribute("data-alert");
  document.querySelector("[data-kpi=review_pending]").textContent =
    overview.review_pending === undefined
      ? "â€”"
      : overview.review_pending;
  document.querySelector("[data-kpi=zones_active]").textContent =
    overview.zones_active === undefined ? "â€”" : overview.zones_active;
}

function renderAlertsTab() {
  const container = document.getElementById("tab-alerts");
  document.getElementById("count-alerts").textContent = alerts.length;
  if (!alerts.length) {
    container.innerHTML =
      '<p class="empty-state">NO ALERTS IN LAST 24H</p>' +
      '<p class="empty-subtitle">Alerts appear here when a zone-matched event crosses its threshold and the outbox delivers it.</p>';
    return;
  }
  container.innerHTML = alerts
    .map(renderAlertRow)
    .join("");
  // Delegate card clicks
  container
    .querySelectorAll("[data-event-id]")
    .forEach((el) =>
      el.addEventListener("click", () => loadDetail(el.dataset.eventId))
    );
}

// Render a single alert row
function renderAlertRow(a) {
  const cm = categoryMeta(a.category);
  const place = a.brief?.place || "UNRESOLVED LOCATION";
  const headline = a.brief?.headline || `${a.category} event`;
  // First-hand flag: does any origin source_types include 'report'?
  const origins = a.brief?.origins || [];
  const hasReport =
    origins &&
    origins.length > 0 &&
    origins.some(
      (o) => (o.source_types || []).includes("report")
    );
  const deliveryStatus = a.delivery_status || "pending";
  const deliveryClass = deliveryStatus; // 'delivered' | 'failed' | 'pending'
  return `<div class="alert-row ${a.severity}" data-event-id="${escapeHtml(
    a.event_id
  )}">
    <div class="alert-row-top">
      <span class="cat-tag" data-category="${escapeHtml(
        a.category
      )}">${icon(cm.icon)} ${escapeHtml(a.category.toUpperCase())}</span>
      <span class="sev-badge" data-sev="${escapeHtml(
        a.severity
      )}">${escapeHtml(a.severity.toUpperCase())}</span>
      ${hasReport
        ? `<span class="source-badge firsthand">FIRSTHAND</span>`
        : ""}
      <span class="ver-tag">v${a.version}</span>
    </div>
    <div class="alert-row-place">${escapeHtml(place)}</div>
    <div class="alert-row-headline">${escapeHtml(headline)}</div>
    <div class="alert-row-meta">
      <span>${escapeHtml(a.zone_name || "â€”")}</span>
      <span>conf ${Number(a.confidence).toFixed(2)}</span>
      <span class="delivery-badge ${deliveryClass}">
        ${icon("check")}
        ${escapeHtml((a.channel || "").toUpperCase())}
        ${deliveryStatus === "delivered"
          ? `DELIVERED Â· ${escapeHtml(
              formatTime(a.sent_at).slice(11, 19)
            )}`
          : deliveryStatus === "failed"
          ? `FAILED`
          : `PENDING`}
        ${deliveryStatus === "failed" && a.last_error
          ? `<span>${escapeHtml(a.last_error.slice(0, 32))}</span>`
          : ""}
      </span>
    </div>
  </div>`;
}

function renderReviewTab() {
  const container = document.getElementById("tab-review");
  document.getElementById("count-review").textContent = reviewQueue.length;
  if (!reviewQueue.length) {
    container.innerHTML =
      '<p class="empty-state">REVIEW QUEUE EMPTY</p>' +
      '<p class="empty-subtitle">Mid-confidence events appear here for analyst confirmation.</p>';
    return;
  }
  container.innerHTML = reviewQueue.map(renderReviewRow).join("");
  // Delegate card clicks (but not button clicks)
  container.querySelectorAll("[data-event-id]").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      loadDetail(el.dataset.eventId);
    });
  });
  // Delegate confirm/reject buttons
  container.querySelectorAll("[data-action=confirm]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const eid = btn.closest("[data-event-id]").dataset.eventId;
      submitReview(eid, "confirm");
    });
  });
  container.querySelectorAll("[data-action=reject]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const eid = btn.closest("[data-event-id]").dataset.eventId;
      submitReview(eid, "reject");
    });
  });
}

function renderReviewRow(ev) {
  const cm = categoryMeta(ev.category);
  const place = ev.brief?.place || ev.place || "UNRESOLVED LOCATION";
  return `<div class="review-row" data-event-id="${escapeHtml(
    ev.event_id
  )}">
    <div class="alert-row-top">
      <span class="cat-tag" data-category="${escapeHtml(
        ev.category
      )}">${icon(cm.icon)} ${escapeHtml(ev.category.toUpperCase())}</span>
      <span class="sev-badge" data-sev="${escapeHtml(
        ev.severity
      )}">${escapeHtml(ev.severity.toUpperCase())}</span>
      <span class="ver-tag">conf ${Number(ev.confidence).toFixed(2)}</span>
      <span class="ver-tag">v${ev.current_version || "?"}</span>
    </div>
    <div class="alert-row-place">${escapeHtml(place)}</div>
    <div class="alert-row-headline">
      ${escapeHtml(ev.brief?.headline || "")}
    </div>
    <div class="review-row-actions">
      <button class="btn-confirm" data-action="confirm">CONFIRM</button>
      <button class="btn-reject" data-action="reject">REJECT</button>
    </div>
  </div>`;
}

async function submitReview(eventId, action) {
  try {
    await api("/v1/events/" + eventId + "/review", {
      method: "POST",
      body: JSON.stringify({ action, note: `operator ${action}` }),
    });
    showToast({
      type: action === "confirm" ? "success" : "alert",
      msg: `Event ${action}ed`,
      sub: eventId.slice(0, 8),
    });
    await loadAll();
  } catch (e) {
    showToast({ type: "alert", msg: `Review failed: ${e.message || "error"}` });
  }
}

function renderBackgroundTab() {
  const container = document.getElementById("tab-background");
  document.getElementById("count-background").textContent =
    backgroundSignals.length;
  if (!backgroundSignals.length) {
    container.innerHTML =
      '<p class="empty-state">NO BACKGROUND SIGNALS</p>' +
      '<p class="empty-subtitle">Raw signals from RSS, weather, and reports appear here.</p>';
    return;
  }
  container.innerHTML = backgroundSignals
    .map((s) => {
      const firstOrigin = (s.brief?.origins?.[0]?.source_types?.[0]) || "other";
      return `<div class="bg-row" data-event-id="${escapeHtml(
        s.event_id
      )}">
        <span class="source-badge" data-src="${escapeHtml(
          firstOrigin
        )}">${escapeHtml(firstOrigin.toUpperCase())}</span>
        <span
          style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
        >
          ${escapeHtml(s.brief?.place || "unresolved")} Â·
          ${escapeHtml(s.brief?.headline || s.category)}
        </span>
        <span class="bg-row-time">
          ${escapeHtml(
            formatTime(s.first_seen_at).slice(11, 16)
          )}
        </span>
      </div>`;
    })
    .join("");
  container
    .querySelectorAll("[data-event-id]")
    .forEach((el) =>
      el.addEventListener("click", () => loadDetail(el.dataset.eventId))
    );
}

// Render all three tabs + KPI strip
function renderAll() {
  renderKPIStrip();
  renderAlertsTab();
  renderReviewTab();
  renderBackgroundTab();
  updateMapLayers();
}

// Load all data from API and partition into tabs
async function loadAll() {
  try {
    const [evData, alData, ovData] = await Promise.all([
      api("/v1/events?state=active&limit=200"),
      api("/v1/alerts?limit=100"),
      api("/v1/overview"),
    ]);
    allEvents = evData.events || [];
    alerts = alData.alerts || [];
    overview = ovData || {};
    // Partition
    // Review band: state='active' AND confidence in [0.40, 0.65)
    reviewQueue = allEvents.filter((ev) => {
      const c = Number(ev.confidence || 0);
      return c >= 0.40 && c < 0.65;
    });
    // Background: events NOT alerted and confidence < 0.40
    const alertedEventIds = new Set(alerts.map((a) => a.event_id));
    backgroundSignals = allEvents.filter((ev) => {
      const c = Number(ev.confidence || 0);
      return !alertedEventIds.has(ev.event_id) && c < 0.40;
    });
    renderAll();
  } catch (e) {
    if (e.status === 401) {
      handleAuthLoss();
      return;
    }
    console.error("loadAll failed", e);
  }
}

// Map fit to data bounds
function fitToData() {
  if (!mapReady || !map) return;
  const bounds = new maplibregl.LatLngBounds();
  for (const ev of allEvents) {
    if (ev.h3_center) {
      bounds.extend([ev.h3_center.lat, ev.h3_center.lon]);
    }
  }
  if (bounds.isEmpty()) return;
  map.fitBounds(bounds.extend, { padding: 20 });
}

// Detail view

function showView(which) {
  // Toggle section visibility
  ["login", "feed", "detail"].forEach((v) => {
    const el = document.getElementById(v + "-view");
    if (el) el.classList.toggle("hidden", v !== which);
  });
  // CRITICAL: clear and hide bg canvas when leaving login
  if (which !== "login") {
    bgCanvasPaused = true;
    const canvas = document.getElementById("bg-canvas");
    if (canvas) {
      const ctx = canvas.getContext("2d");
      if (ctx) {
        ctx.clearRect(0, 0, bgCanvasWidth, bgCanvasHeight);
      }
      canvas.style.display = "none";
    }
  } else {
    bgCanvasPaused = false;
    canvas.style.display = "";
    initLoginCanvas();
  }
  // Resize map when showing feed
  if (which === "feed" && map) setTimeout(() => map.resize(), 50);
}

async function loadDetail(eventId) {
  currentEventId = eventId;
  showView("detail");
  document.getElementById("detail-uuid").textContent = eventId;
  const container = document.getElementById("detail-content");
  container.innerHTML = `<div class="panel" style="max-width:900px;margin:40px auto;">
    <div class="skeleton-line tall short"></div>
  </div>`;
  try {
    const detail = await api("/v1/events/" + encodeURIComponent(eventId));
    renderDetail(detail);
  } catch (e) {
    if (e.status === 401) {
      handleAuthLoss();
      return;
    }
    container.innerHTML = `<div class="error-box">Failed to load event: ${escapeHtml(
      e.message || "unknown error"
    )}</div>`;
  }
}

// Build detail left panel (brief + gauge + signals + versions)
function renderDetail(detail) {
  const ev = detail.event || {};
  const versions = detail.versions || [];
  const signals = detail.signals || [];
  const reviews = detail.reviews || [];
  const place = ev.brief?.place || "UNRESOLVED LOCATION";
  const cm = categoryMeta(ev.category);
  const conf = Number(ev.confidence || 0);
  const sev = ev.severity || "low";

  // Determine delivery status from alerts list
  const matchingAlerts = alerts.filter((a) => a.event_id === ev.event_id);
  const deliveryHtml = matchingAlerts.length
    ? `<div class="panel" style="margin-top:14px;">
        <div class="section-title" style="margin-top:0;">ALERT DELIVERY</div>
        ${matchingAlerts
          .map(
            (a) => `<div class="alert-row-meta" style="margin:6px 0;">
              <span class="delivery-badge ${a.delivery_status || "pending"}">
                ${icon("check")}
                ${escapeHtml((a.channel || "").toUpperCase())}
                ${escapeHtml(
                  (a.delivery_status || "pending").toUpperCase()
                )}
              </span>
              <span>${escapeHtml(a.zone_name || "")}</span>
              ${a.sent_at
                ? `<span>Â· ${escapeHtml(formatTime(a.sent_at))}</span>`
                : ""}
              ${a.last_error
                ? `<span>Â· ${escapeHtml(
                    a.last_error.slice(0, 40)
                  )}</span>`
                : ""}
            </div>`
          )
          .join("")}
      </div>`
    : "";

  // Build left panel HTML
  const leftHtml = `<div class="detail-left">
    <div class="event-hero">
      <span class="cat-tag" data-category="${escapeHtml(
        ev.category
      )}">${icon(cm.icon)} ${escapeHtml(ev.category.toUpperCase())}</span>
      <span class="sev-badge" data-sev="${escapeHtml(
        sev
      )}">${escapeHtml(sev.toUpperCase())}</span>
      <div class="confidence-pill">
        <div class="conf-number" style="color: ${confidenceColor(
          conf
        )}">${conf.toFixed(2)}</div>
        <span class="conf-label-text">confidence</span>
      </div>
      <div class="conf-bar-detail">
        <div class="conf-fill-detail"
          style="width: ${conf * 100}%; background: ${confidenceBarColor(
          conf
        )}"></div>
      </div>
    </div>
    <div class="detail-place">${escapeHtml(place)}</div>
    <div class="detail-headline">${escapeHtml(
      ev.brief?.headline || ""
    )}</div>
  </div>`;

  // Build right panel: map + delivery + metadata + reviews + raw JSON
  const rightHtml = `<div class="detail-right">
    <div id="detail-map"></div>
    <div id="detail-map-fallback">VECTOR ENGINE OFFLINE</div>
    ${deliveryHtml}
    <div class="metadata-card">
      <h3 class="detail-heading">Metadata</h3>
      <div class="meta-grid">
        <div>
          <span class="meta-row-label">Event ID</span>
          <div class="meta-row-value">${escapeHtml(
            String(ev.event_id || "")
          )}</div>
        </div>
        <div>
          <span class="meta-row-label">Category</span>
          <div class="meta-row-value">${escapeHtml(ev.category)}</div>
        </div>
        <div>
          <span class="meta-row-label">Severity</span>
          <div class="meta-row-value ${severityClass(
            sev
          )}">${escapeHtml(sev)}</div>
        </div>
        <div>
          <span class="meta-row-label">Confidence</span>
          <div class="meta-row-value">${conf.toFixed(2)}</div>
        </div>
        <div>
          <span class="meta-row-label">State</span>
          <div class="meta-row-value">${escapeHtml(
            String(ev.state || "active")
          )}</div>
        </div>
        <div>
          <span class="meta-row-label">H3 R7</span>
          <div class="meta-row-value">${escapeHtml(
            String(ev.h3_r7 || "â€”")
          )}</div>
        </div>
        <div>
          <span class="meta-row-label">H3 R8</span>
          <div class="meta-row-value">${escapeHtml(
            String(ev.h3_r8 || "â€”")
          )}</div>
        </div>
        <div>
          <span class="meta-row-label">Precision</span>
          <div class="meta-row-value">${escapeHtml(
            String(ev.location_precision || "â€”")
          )}</div>
        </div>
        <div>
          <span class="meta-row-label">First seen</span>
          <div class="meta-row-value">${escapeHtml(
            formatTime(ev.first_seen_at)
          )}</div>
        </div>
        <div>
          <span class="meta-row-label">Last updated</span>
          <div class="meta-row-value">${escapeHtml(
            formatTime(ev.last_updated_at)
          )}</div>
        </div>
      </div>
    </div>
    <div class="reviews-card">
      <h3 class="detail-heading">Review history</h3>
      ${reviews.length > 0
        ? reviews
            .map(
              (r) => `
            <div class="review-row">
              <span class="review-action ${
                "review-" + (r.action || "unknown").toLowerCase()
              }">
                ${escapeHtml(String(r.action || "").toUpperCase())
              }</span>
              <div class="review-info">
                <span class="review-actor">${escapeHtml(
                  String(r.actor || "").slice(0, 8)
                )}</span>
                @ ${escapeHtml(formatTime(r.at))}
                ${r.detail
                  ? `<div class="review-note">${escapeHtml(r.detail)}</div>`
                  : ""}
              </div>
            </div>`
            )
            .join("")
        : ""}
    </div>`;

  document.getElementById("detail-content").innerHTML = `
    <div class="detail-grid">
      ${leftHtml}
      <div class="detail-right-col">
        ${rightHtml}
      </div>
    </div>`;
  // Init detail map
  initDetailMap(ev);
  animateGauge();
}

// Category metadata helper
function categoryMeta(cat) {
  const icons = {
    fire: "#icon-fire",
    accident: "#icon-accident",
    security: "#icon-security",
    protest: "#icon-protest",
    utility: "#icon-utility",
    flood: "#icon-flood",
    weather: "#icon-weather",
    health: "#icon-health",
    other: "#icon-other",
  };
  const colors = {
    fire: "var(--cat-fire)",
    accident: "var(--cat-accident)",
    security: "var(--cat-security)",
    protest: "var(--cat-protest)",
    utility: "var(--cat-utility)",
    flood: "var(--cat-flood)",
    weather: "var(--cat-weather)",
    health: "var(--cat-health)",
    other: "var(--cat-other)",
  };
  return {
    icon: icons[cat] || icons.other,
    color: colors[cat] || colors.other,
  };
}

// Signal/text helpers
function severityClass(sev) {
  return "sev-" + (sev || "low");
}

function confidenceColor(c) {
  if (c < 0.4) return "var(--sev-low)";
  if (c < 0.65) return "var(--sev-medium)";
  if (c < 0.85) return "var(--sev-high)";
  return "var(--sev-critical)";
}

function confidenceBarColor(c) {
  if (c < 0.4) return "var(--sev-low)";
  if (c < 0.65) return "var(--sev-medium)";
  if (c < 0.85) return "var(--sev-high)";
  return "var(--sev-critical)";
}

function icon(name) {
  switch (name) {
    case "fire":
      return "#icon-fire";
    case "accident":
      return "#icon-accident";
    case "security":
      return "#icon-security";
    case "protest":
      return "#icon-protest";
    case "utility":
      return "#icon-utility";
    case "flood":
      return "#icon-flood";
    case "weather":
      return "#icon-weather";
    case "health":
      return "#icon-health";
    case "check":
      return "#icon-check";
    case "x":
      return "#icon-x";
    case "clock":
      return "#icon-clock";
    default:
      return "#icon-other";
  }
}

// Back button delegation: listening on #detail-view because the static HTML button exists from page load
document.addEventListener("click", function (e) {
  if (e.target.closest("[data-action=back]")) {
    e.stopPropagation();
    showView("feed");
    loadAll();
  }
});

// SSE connection (if /v1/stream available)
async function initSSE() {
  try {
    const evtSource = new EventSource("/v1/stream");
    evtSource.onmessage = (e) => {
      const msg = e.data;
      // New alert prepended, refresh KPIs
      loadAll();
      showToast({ type: "info", msg: "New alert: " + msg.substring(0, 60) });
    };
    evtSource.onerror = () => {
      console.error("SSE error, retrying in 5s");
      setTimeout(initSSE, 5000);
    };
    sse = evtSource;
  } catch (e) {
    console.error("SSE init failed", e);
    setTimeout(initSSE, 5000);
  }
}

// Login canvas (radar background)
function initLoginCanvas() {
  const canvas = document.getElementById("bg-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  // Resize canvas
  function resize() {
    canvas.width = canvas.parentNode.clientWidth || 800;
    canvas.height = canvas.parentNode.clientHeight || 600;
    bgCanvasWidth = canvas.width;
    bgCanvasHeight = canvas.height;
  }
  resize();
  window.addEventListener("resize", resize);
  // Draw a rotating radar-like sweep
  bgCanvasPaused = false;
  animId = null;
  function animate() {
    if (bgCanvasPaused) return;
    ctx.clearRect(0, 0, bgCanvasWidth, bgCanvasHeight);
    const now = Date.now();
    const cx = bgCanvasWidth / 2;
    const cy = bgCanvasHeight / 2;
    const radius = Math.min(cx, cy) - 20;
    // Outer circle
    ctx.strokeStyle = "rgba(56,189,248,0.4)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, 0, 2 * Math.PI);
    ctx.stroke();
    // Rotating line
    const angle = ((now / 1000) % 6) * Math.PI;
    ctx.save();
    ctx.rotate(angle);
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(cx + radius * 0.8, cy);
    ctx.stroke();
    ctx.restore();
    // Tick marks every 30 degrees
    ctx.strokeStyle = "rgba(56,189,248,0.6)";
    for (let i = 0; i < 12; i++) {
      const a = (i * Math.PI / 6) - angle;
      const x1 = cx + Math.cos(a) * (radius - 10);
      const y1 = cy + Math.sin(a) * (radius - 10);
      const x2 = cx + Math.cos(a) * (radius - 25);
      const y2 = cy + Math.sin(a) * (radius - 25);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }
    bgCanvasAnim = requestAnimationFrame(animate);
  }
  animate();
}

// Auth & toast
function showToast({ type, msg, sub }) {
  const root = document.getElementById("toast-root");
  if (!root) return;
  const div = document.createElement("div");
  div.className = "toast " + type;
  div.textContent = msg + (sub ? " â€¢ " + sub : "");
  root.appendChild(div);
  setTimeout(() => div.remove(), 4000);
}

function handleAuthLoss() {
  currentUser = null;
  showToast({ type: "alert", msg: "Session expired, please sign in again" });
  showView("login");
  document.getElementById("login-error").textContent = "Session expired";
}

// Wiring on DOMContentLoaded
document.addEventListener("DOMContentLoaded", function () {
  checkAuth();
  initSSE();
  initMap();
  loadAll();
  // Tab switching
  document
    .querySelectorAll(".tab-bar .tab")
    .forEach((tab) =>
      tab.addEventListener("click", function () {
        activeTab = tab.dataset.tab;
        switchTab(tab.dataset.tab);
      })
    );
});

// Tab switching
function switchTab(name) {
  activeTab = name;
  document
    .querySelectorAll(".tab-bar .tab")
    .forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  document
    .querySelectorAll(".tab-panel")
    .forEach((p) => p.classList.toggle("hidden", p.id !== "tab-" + name));
}

// Initialize when the script loads
initLoginCanvas();


