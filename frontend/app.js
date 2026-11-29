/**
 * Coastal Boat Tracker - Real-Time Leaflet + OpenStreetMap & AIS Dashboard
 * No fake counts, no synthetic vessels.
 */

const API_BASE = (window.COASTAL_API_BASE || "").replace(/\/$/, "");
const LEAFLET_CSS_URL = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
const LEAFLET_JS_URL = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
const OSM_TILE_URL = "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png";
const OSM_ATTRIBUTION = "&copy; OpenStreetMap contributors";

const state = {
  config: null,
  map: null,
  areaName: "Visakhapatnam Coast, India",
  boundaryMode: "auto", // auto | circle | bbox | polygon
  boundary: null,
  overlayShape: null,
  polygonDraftPoints: [],
  polygonDraftMarkers: [],
  polygonDraftLine: null,
  markersByMmsi: new Map(),
  vessels: [],
  ws: null,
  wsReconnectDelay: 1500,
  lastSnapshot: null,
  activeMmsi: null,
};

const dom = {
  searchForm: document.getElementById("search-form"),
  searchInput: document.getElementById("area-search-input"),
  streamBadge: document.getElementById("stream-badge"),
  streamBadgeText: document.getElementById("stream-badge-text"),
  wsIndicator: document.getElementById("ws-indicator"),
  countLiveBox: document.getElementById("count-display-live"),
  countUnavailableBox: document.getElementById("count-display-unavailable"),
  unavailableReason: document.getElementById("unavailable-reason"),
  detectedCount: document.getElementById("detected-count"),
  selectedAreaName: document.getElementById("selected-area-name"),
  boundarySummary: document.getElementById("boundary-summary"),
  validReportsCount: document.getElementById("valid-reports-count"),
  lastUpdatedTime: document.getElementById("last-updated-time"),
  vesselList: document.getElementById("vessel-list"),
  vesselListBadge: document.getElementById("vessel-list-badge"),
  dataSourceText: document.getElementById("data-source-text"),
  limitationsText: document.getElementById("limitations-text"),
  mapLoading: document.getElementById("map-loading"),
  mapLoadingText: document.getElementById("map-loading-text"),
  mapAlert: document.getElementById("map-alert"),
  mapAlertText: document.getElementById("map-alert-text"),
  circleControls: document.getElementById("circle-controls"),
  radiusSlider: document.getElementById("radius-slider"),
  radiusValue: document.getElementById("radius-value"),
  bboxControls: document.getElementById("bbox-controls"),
  fitViewBtn: document.getElementById("fit-view-btn"),
  polygonControls: document.getElementById("polygon-controls"),
  finishPolygonBtn: document.getElementById("finish-polygon-btn"),
  clearPolygonBtn: document.getElementById("clear-polygon-btn"),
  polygonHint: document.getElementById("polygon-hint"),
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function showLoading(text) {
  if (!dom.mapLoading || !dom.mapLoadingText) return;
  dom.mapLoadingText.textContent = text;
  dom.mapLoading.classList.remove("hidden");
}

function hideLoading() {
  if (!dom.mapLoading) return;
  dom.mapLoading.classList.add("hidden");
}

function showMapAlert(message) {
  if (!dom.mapAlert || !dom.mapAlertText) return;
  if (!message) {
    dom.mapAlert.classList.add("hidden");
    return;
  }
  dom.mapAlertText.textContent = message;
  dom.mapAlert.classList.remove("hidden");
}

function formatUtcAndLocal(isoString) {
  if (!isoString) return "—";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  const local = date.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  const utc = date.toISOString().slice(11, 19) + " UTC";
  return `${local} (${utc})`;
}

async function bootstrap() {
  bindUiEvents();
  connectWebSocket();

  try {
    const res = await fetch(`${API_BASE}/api/config`);
    if (res.ok) {
      state.config = await res.json();
      if (state.config?.defaultArea?.name) {
        state.areaName = state.config.defaultArea.name;
      }
      if (state.config?.defaultArea?.boundary) {
        state.boundary = state.config.defaultArea.boundary;
      }
    }
  } catch (err) {
    console.warn("Config fetch failed, using defaults:", err);
  }

  if (!state.boundary) {
    state.boundary = {
      type: "bbox",
      south: 17.4,
      west: 83.0,
      north: 17.9,
      east: 83.6,
    };
  }

  updateAreaLabels();
  sendSubscription();
  await loadLeafletAssets();
  initMap();
}

function loadLeafletAssets() {
  return new Promise((resolve, reject) => {
    if (window.L) {
      resolve();
      return;
    }

    showLoading("Loading OpenStreetMap (Leaflet)…");

    if (!document.querySelector(`link[href="${LEAFLET_CSS_URL}"]`)) {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = LEAFLET_CSS_URL;
      document.head.appendChild(link);
    }

    const existingScript = document.querySelector(`script[src="${LEAFLET_JS_URL}"]`);
    if (existingScript) {
      existingScript.addEventListener("load", () => resolve(), { once: true });
      existingScript.addEventListener("error", () => reject(new Error("Leaflet load error")), {
        once: true,
      });
      return;
    }

    const script = document.createElement("script");
    script.src = LEAFLET_JS_URL;
    script.async = true;
    script.defer = true;
    script.onload = () => resolve();
    script.onerror = () => {
      hideLoading();
      showMapAlert("Failed to load Leaflet map library.");
      reject(new Error("Leaflet script failed to load"));
    };
    document.head.appendChild(script);
  });
}

function initMap() {
  hideLoading();
  if (!window.L) return;

  const defCenter = state.config?.defaultArea?.center || { lat: 17.6868, lng: 83.2185 };
  const defZoom = state.config?.defaultArea?.zoom || 10;

  state.map = L.map("map", {
    center: [defCenter.lat, defCenter.lng],
    zoom: defZoom,
  });

  L.tileLayer(OSM_TILE_URL, {
    maxZoom: 19,
    attribution: OSM_ATTRIBUTION,
  }).addTo(state.map);

  state.map.on("click", (ev) => {
    if (state.boundaryMode !== "polygon") return;
    addPolygonPoint(ev.latlng);
  });

  renderBoundaryShape();
  syncVesselMarkers();
}

function bindUiEvents() {
  if (dom.searchForm) {
    dom.searchForm.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const query = dom.searchInput.value.trim();
      if (!query) return;
      geocodeCoastalArea(query);
    });
  }

  document.querySelectorAll(".chip[data-query]").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll(".chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      const query = chip.getAttribute("data-query");
      if (dom.searchInput) {
        dom.searchInput.value = chip.textContent.trim();
      }
      geocodeCoastalArea(query);
    });
  });

  document.querySelectorAll(".tool-btn[data-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.getAttribute("data-mode");
      switchBoundaryMode(mode);
    });
  });

  if (dom.radiusSlider) {
    dom.radiusSlider.addEventListener("input", () => {
      const km = Number(dom.radiusSlider.value);
      if (dom.radiusValue) {
        dom.radiusValue.textContent = `${km} km`;
      }
      if (state.boundary && state.boundary.type === "circle") {
        state.boundary.radius_km = km;
        if (state.overlayShape && typeof state.overlayShape.setRadius === "function") {
          state.overlayShape.setRadius(km * 1000);
        }
        updateAreaLabels();
        sendSubscription();
      }
    });
  }

  if (dom.fitViewBtn) {
    dom.fitViewBtn.addEventListener("click", () => {
      if (!state.map) return;
      const bounds = state.map.getBounds();
      if (!bounds) return;
      state.boundary = {
        type: "bbox",
        south: Number(bounds.getSouth().toFixed(5)),
        west: Number(bounds.getWest().toFixed(5)),
        north: Number(bounds.getNorth().toFixed(5)),
        east: Number(bounds.getEast().toFixed(5)),
      };
      renderBoundaryShape();
      updateAreaLabels();
      sendSubscription();
    });
  }

  if (dom.finishPolygonBtn) {
    dom.finishPolygonBtn.addEventListener("click", () => {
      if (state.polygonDraftPoints.length < 3) return;
      state.boundary = {
        type: "polygon",
        coordinates: state.polygonDraftPoints.map((pt) => [
          Number(pt.lat.toFixed(5)),
          Number(pt.lng.toFixed(5)),
        ]),
      };
      clearPolygonDraft();
      renderBoundaryShape();
      updateAreaLabels();
      sendSubscription();
    });
  }

  if (dom.clearPolygonBtn) {
    dom.clearPolygonBtn.addEventListener("click", () => {
      clearPolygonDraft();
      removeOverlayShape();
      if (dom.polygonHint) {
        dom.polygonHint.textContent = "Click map to add coastal boundary points (min 3).";
      }
    });
  }
}

async function geocodeCoastalArea(query) {
  showLoading(`Searching "${query}"…`);
  try {
    const url = `https://nominatim.openstreetmap.org/search?format=json&limit=1&q=${encodeURIComponent(
      query
    )}`;
    const res = await fetch(url, {
      headers: { Accept: "application/json" },
    });
    hideLoading();
    if (!res.ok) {
      showMapAlert(`Could not search "${query}" (HTTP ${res.status}).`);
      return;
    }
    const results = await res.json();
    if (!Array.isArray(results) || !results.length) {
      showMapAlert(`Could not locate "${query}". Try adding state or country name.`);
      return;
    }

    showMapAlert("");
    const top = results[0];
    const lat = Number(top.lat);
    const lng = Number(top.lon);
    let leafletBounds = null;

    if (Array.isArray(top.boundingbox) && top.boundingbox.length === 4) {
      const s = Number(top.boundingbox[0]);
      const n = Number(top.boundingbox[1]);
      const w = Number(top.boundingbox[2]);
      const e = Number(top.boundingbox[3]);
      if ([s, n, w, e].every((v) => !Number.isNaN(v))) {
        leafletBounds = L.latLngBounds([s, w], [n, e]);
      }
    }

    applyGeocodedLocation(top.display_name || query, lat, lng, leafletBounds);
  } catch (err) {
    hideLoading();
    showMapAlert(`Area search failed for "${query}".`);
    console.error("Geocoding failed:", err);
  }
}

function applyGeocodedLocation(displayName, lat, lng, leafletBounds) {
  state.areaName = displayName;

  let bbox;
  if (leafletBounds && leafletBounds.isValid()) {
    let south = leafletBounds.getSouth();
    let west = leafletBounds.getWest();
    let north = leafletBounds.getNorth();
    let east = leafletBounds.getEast();

    const minSpan = 0.14;
    if (north - south < minSpan) {
      const pad = (minSpan - (north - south)) / 2;
      south = Math.max(-90, south - pad);
      north = Math.min(90, north + pad);
    }
    if (east >= west && east - west < minSpan) {
      const pad = (minSpan - (east - west)) / 2;
      west = Math.max(-180, west - pad);
      east = Math.min(180, east + pad);
    }

    bbox = {
      type: "bbox",
      south: Number(south.toFixed(5)),
      west: Number(west.toFixed(5)),
      north: Number(north.toFixed(5)),
      east: Number(east.toFixed(5)),
    };
  } else {
    bbox = {
      type: "bbox",
      south: Number(Math.max(-90, lat - 0.12).toFixed(5)),
      west: Number(Math.max(-180, lng - 0.12).toFixed(5)),
      north: Number(Math.min(90, lat + 0.12).toFixed(5)),
      east: Number(Math.min(180, lng + 0.12).toFixed(5)),
    };
  }

  if (state.boundaryMode === "circle" && !Number.isNaN(lat) && !Number.isNaN(lng)) {
    state.boundary = {
      type: "circle",
      center_lat: Number(lat.toFixed(5)),
      center_lon: Number(lng.toFixed(5)),
      radius_km: Number(dom.radiusSlider?.value || 25),
    };
  } else {
    state.boundaryMode = "auto";
    setActiveModeButton("auto");
    toggleModeSubcontrols("auto");
    state.boundary = bbox;
  }

  if (state.map) {
    if (leafletBounds && leafletBounds.isValid()) {
      state.map.fitBounds(leafletBounds.pad(0.15));
    } else if (!Number.isNaN(lat) && !Number.isNaN(lng)) {
      state.map.setView([lat, lng], 11);
    }
    renderBoundaryShape();
  }

  updateAreaLabels();
  sendSubscription();
}

function setActiveModeButton(mode) {
  document.querySelectorAll(".tool-btn[data-mode]").forEach((btn) => {
    btn.classList.toggle("active", btn.getAttribute("data-mode") === mode);
  });
}

function toggleModeSubcontrols(mode) {
  if (dom.circleControls) dom.circleControls.classList.toggle("hidden", mode !== "circle");
  if (dom.bboxControls) dom.bboxControls.classList.toggle("hidden", mode !== "bbox");
  if (dom.polygonControls) dom.polygonControls.classList.toggle("hidden", mode !== "polygon");
}

function switchBoundaryMode(mode) {
  state.boundaryMode = mode;
  setActiveModeButton(mode);
  toggleModeSubcontrols(mode);
  clearPolygonDraft();

  if (!state.map) return;
  const center = state.map.getCenter();

  if (mode === "circle" && center) {
    const km = Number(dom.radiusSlider?.value || 25);
    state.boundary = {
      type: "circle",
      center_lat: Number(center.lat.toFixed(5)),
      center_lon: Number(center.lng.toFixed(5)),
      radius_km: km,
    };
    renderBoundaryShape();
    updateAreaLabels();
    sendSubscription();
  } else if (mode === "bbox" || mode === "auto") {
    const bounds = state.map.getBounds();
    if (bounds) {
      state.boundary = {
        type: "bbox",
        south: Number(bounds.getSouth().toFixed(5)),
        west: Number(bounds.getWest().toFixed(5)),
        north: Number(bounds.getNorth().toFixed(5)),
        east: Number(bounds.getEast().toFixed(5)),
      };
      renderBoundaryShape();
      updateAreaLabels();
      sendSubscription();
    }
  } else if (mode === "polygon") {
    removeOverlayShape();
    if (dom.polygonHint) {
      dom.polygonHint.textContent = "Click map to add coastal boundary points (min 3).";
    }
  }
}

function addPolygonPoint(latLng) {
  if (!state.map || !window.L) return;
  const pt = { lat: latLng.lat, lng: latLng.lng };
  state.polygonDraftPoints.push(pt);

  const marker = L.circleMarker([pt.lat, pt.lng], {
    radius: 5,
    color: "#0b2545",
    weight: 2,
    fillColor: "#0ea5e9",
    fillOpacity: 1,
  }).addTo(state.map);
  state.polygonDraftMarkers.push(marker);

  const latLngs = state.polygonDraftPoints.map((p) => [p.lat, p.lng]);
  if (state.polygonDraftLine) {
    state.polygonDraftLine.setLatLngs(latLngs);
  } else {
    state.polygonDraftLine = L.polyline(latLngs, {
      color: "#0369a1",
      weight: 2.5,
    }).addTo(state.map);
  }

  const count = state.polygonDraftPoints.length;
  if (dom.finishPolygonBtn) dom.finishPolygonBtn.disabled = count < 3;
  if (dom.polygonHint) {
    dom.polygonHint.textContent =
      count < 3
        ? `${count}/3 points placed — click map to add more.`
        : `${count} points placed — click "Apply Polygon" to count vessels inside.`;
  }
}

function clearPolygonDraft() {
  state.polygonDraftPoints = [];
  if (state.map) {
    state.polygonDraftMarkers.forEach((m) => state.map.removeLayer(m));
    if (state.polygonDraftLine) {
      state.map.removeLayer(state.polygonDraftLine);
    }
  }
  state.polygonDraftMarkers = [];
  state.polygonDraftLine = null;
  if (dom.finishPolygonBtn) dom.finishPolygonBtn.disabled = true;
}

function removeOverlayShape() {
  if (state.map && state.overlayShape) {
    state.map.removeLayer(state.overlayShape);
  }
  state.overlayShape = null;
}

function renderBoundaryShape() {
  if (!state.map || !state.boundary || !window.L) return;
  removeOverlayShape();

  const sharedStyle = {
    color: "#0369a1",
    opacity: 0.9,
    weight: 2,
    fillColor: "#0ea5e9",
    fillOpacity: 0.12,
  };

  if (state.boundary.type === "bbox") {
    const bounds = [
      [state.boundary.south, state.boundary.west],
      [state.boundary.north, state.boundary.east],
    ];
    state.overlayShape = L.rectangle(bounds, sharedStyle).addTo(state.map);
  } else if (state.boundary.type === "circle") {
    state.overlayShape = L.circle(
      [state.boundary.center_lat, state.boundary.center_lon],
      {
        ...sharedStyle,
        radius: state.boundary.radius_km * 1000,
      }
    ).addTo(state.map);
  } else if (state.boundary.type === "polygon") {
    const latLngs = state.boundary.coordinates.map(([lat, lng]) => [lat, lng]);
    state.overlayShape = L.polygon(latLngs, sharedStyle).addTo(state.map);
  }
}

function updateAreaLabels() {
  if (dom.selectedAreaName) {
    dom.selectedAreaName.textContent = state.areaName;
  }
  if (!dom.boundarySummary) return;
  if (!state.boundary) {
    dom.boundarySummary.textContent = "—";
    return;
  }
  if (state.boundary.type === "circle") {
    dom.boundarySummary.textContent = `${state.boundary.radius_km} km Radius`;
  } else if (state.boundary.type === "polygon") {
    dom.boundarySummary.textContent = `Custom Polygon (${state.boundary.coordinates.length} pts)`;
  } else {
    dom.boundarySummary.textContent =
      state.boundaryMode === "bbox" ? "Custom Box Boundary" : "Auto Coastal Bounds";
  }
}

/* Real-Time WebSocket Client */
function connectWebSocket() {
  const baseUrl = API_BASE ? new URL(API_BASE) : window.location;
  const proto = baseUrl.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${proto}//${baseUrl.host}/ws/vessels`;

  const ws = new WebSocket(wsUrl);
  state.ws = ws;

  ws.onopen = () => {
    state.wsReconnectDelay = 1500;
    if (dom.wsIndicator) dom.wsIndicator.textContent = "Live WS";
    sendSubscription();
  };

  ws.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === "snapshot" && msg.payload) {
        applySnapshot(msg.payload);
      }
    } catch (err) {
      console.error("Failed to parse WebSocket payload:", err);
    }
  };

  ws.onclose = () => {
    if (dom.wsIndicator) dom.wsIndicator.textContent = "Reconnecting…";
    setTimeout(connectWebSocket, state.wsReconnectDelay);
    state.wsReconnectDelay = Math.min(state.wsReconnectDelay * 1.5, 15000);
  };

  ws.onerror = () => {
    ws.close();
  };
}

function sendSubscription() {
  if (!state.boundary) return;
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(
      JSON.stringify({
        type: "subscribe",
        area_name: state.areaName,
        boundary: state.boundary,
      })
    );
  } else {
    fetch(`${API_BASE}/api/vessels/query`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        area_name: state.areaName,
        boundary: state.boundary,
      }),
    })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data) applySnapshot(data);
      })
      .catch(() => {});
  }
}

function applySnapshot(snapshot) {
  state.lastSnapshot = snapshot;
  state.vessels = snapshot.vessels || [];
  const status = snapshot.stream_status || {};

  if (dom.streamBadge && dom.streamBadgeText) {
    dom.streamBadge.classList.remove("status-live", "status-connecting", "status-unavailable");
    if (status.state === "live" && status.available) {
      dom.streamBadge.classList.add("status-live");
      dom.streamBadgeText.textContent = "AIS Live";
    } else if (status.state === "connecting" || status.state === "reconnecting") {
      dom.streamBadge.classList.add("status-connecting");
      dom.streamBadgeText.textContent =
        status.state === "reconnecting" ? "Reconnecting…" : "Connecting…";
    } else {
      dom.streamBadge.classList.add("status-unavailable");
      dom.streamBadgeText.textContent = "Data Unavailable";
    }
  }

  if (status.available) {
    dom.countLiveBox?.classList.remove("hidden");
    dom.countUnavailableBox?.classList.add("hidden");
    if (dom.detectedCount) dom.detectedCount.textContent = String(snapshot.detected_count);
    showMapAlert("");
  } else {
    dom.countLiveBox?.classList.add("hidden");
    dom.countUnavailableBox?.classList.remove("hidden");
    if (dom.unavailableReason) {
      dom.unavailableReason.textContent = status.message || "Live vessel data unavailable.";
    }
    showMapAlert(status.message || "Live vessel data unavailable.");
  }

  if (dom.selectedAreaName) dom.selectedAreaName.textContent = snapshot.area_name || state.areaName;
  if (dom.validReportsCount) {
    dom.validReportsCount.textContent = `${snapshot.detected_count} in area / ${snapshot.valid_position_reports_total} active`;
  }
  if (dom.lastUpdatedTime) {
    dom.lastUpdatedTime.textContent = formatUtcAndLocal(snapshot.last_updated_utc);
  }
  if (dom.vesselListBadge) dom.vesselListBadge.textContent = String(state.vessels.length);

  if (snapshot.data_source && dom.dataSourceText) {
    dom.dataSourceText.innerHTML = `<strong>Source:</strong> ${escapeHtml(snapshot.data_source)}`;
  }
  if (snapshot.limitations && dom.limitationsText) {
    dom.limitationsText.textContent = snapshot.limitations;
  }

  renderVesselList();
  syncVesselMarkers();
}

function renderVesselList() {
  if (!dom.vesselList) return;
  if (!state.vessels.length) {
    const status = state.lastSnapshot?.stream_status;
    const msg =
      status && !status.available
        ? "Live vessel data unavailable."
        : "No AIS-transmitting vessels currently detected inside this coastal boundary.";
    dom.vesselList.innerHTML = `<div class="empty-state">${escapeHtml(msg)}</div>`;
    return;
  }

  dom.vesselList.innerHTML = state.vessels
    .map((v) => {
      const name = v.ship_name ? escapeHtml(v.ship_name) : "Unnamed Vessel";
      const speed = v.sog !== null && v.sog !== undefined ? `${v.sog} kn` : "Speed N/A";
      const heading =
        v.true_heading !== null && v.true_heading !== undefined
          ? `${v.true_heading}°`
          : v.cog !== null && v.cog !== undefined
          ? `${v.cog}° COG`
          : "Heading N/A";
      return `
        <button type="button" class="vessel-row" data-mmsi="${escapeHtml(v.mmsi)}">
          <div class="vessel-row-top">
            <span class="vessel-name">${name}</span>
            <span class="vessel-mmsi mono">MMSI ${escapeHtml(v.mmsi)}</span>
          </div>
          <div class="vessel-meta">
            <span>${speed}</span>
            <span>${heading}</span>
            <span class="mono">${v.latitude.toFixed(4)}, ${v.longitude.toFixed(4)}</span>
          </div>
        </button>
      `;
    })
    .join("");

  dom.vesselList.querySelectorAll(".vessel-row").forEach((row) => {
    row.addEventListener("click", () => {
      const mmsi = row.getAttribute("data-mmsi");
      focusVesselOnMap(mmsi);
    });
  });
}

function buildVesselDivIcon(vessel) {
  const rotation =
    vessel.true_heading !== null && vessel.true_heading !== undefined
      ? vessel.true_heading
      : vessel.cog !== null && vessel.cog !== undefined
      ? vessel.cog
      : null;

  if (rotation !== null) {
    return L.divIcon({
      className: "vessel-marker-icon",
      iconSize: [20, 20],
      iconAnchor: [10, 10],
      html: `<div style="transform: rotate(${Number(
        rotation
      )}deg); width: 20px; height: 20px; display: flex; align-items: center; justify-content: center;">
        <svg width="16" height="16" viewBox="0 0 20 20" aria-hidden="true">
          <polygon points="10,1 16,17 10,13 4,17" fill="#0ea5e9" stroke="#061325" stroke-width="1.4" />
        </svg>
      </div>`,
    });
  }

  return L.divIcon({
    className: "vessel-marker-icon",
    iconSize: [14, 14],
    iconAnchor: [7, 7],
    html: `<div style="width: 12px; height: 12px; border-radius: 9999px; background: #1d70b8; border: 2px solid #ffffff; box-shadow: 0 0 4px rgba(0,0,0,0.4);"></div>`,
  });
}

function buildPopupHtml(vessel) {
  const name = vessel.ship_name ? escapeHtml(vessel.ship_name) : "Name not reported";
  const sog =
    vessel.sog !== null && vessel.sog !== undefined ? `${vessel.sog} knots` : "Not reported";
  const heading =
    vessel.true_heading !== null && vessel.true_heading !== undefined
      ? `${vessel.true_heading}° (True)`
      : vessel.cog !== null && vessel.cog !== undefined
      ? `${vessel.cog}° (COG)`
      : "Not reported";

  return `
    <div class="gm-info-card">
      <h4>${name}</h4>
      <dl class="gm-info-grid">
        <dt>MMSI</dt><dd class="mono">${escapeHtml(vessel.mmsi)}</dd>
        <dt>Position</dt><dd class="mono">${vessel.latitude.toFixed(5)}, ${vessel.longitude.toFixed(5)}</dd>
        <dt>Speed</dt><dd>${escapeHtml(sog)}</dd>
        <dt>Heading</dt><dd>${escapeHtml(heading)}</dd>
        <dt>Last Report</dt><dd>${escapeHtml(formatUtcAndLocal(vessel.last_position_utc))}</dd>
      </dl>
    </div>
  `;
}

function syncVesselMarkers() {
  if (!state.map || !window.L) return;

  const activeSet = new Set(state.vessels.map((v) => v.mmsi));

  for (const [mmsi, marker] of state.markersByMmsi.entries()) {
    if (!activeSet.has(mmsi)) {
      state.map.removeLayer(marker);
      state.markersByMmsi.delete(mmsi);
      if (state.activeMmsi === mmsi) {
        state.activeMmsi = null;
      }
    }
  }

  for (const vessel of state.vessels) {
    const latLng = [vessel.latitude, vessel.longitude];
    const icon = buildVesselDivIcon(vessel);
    let marker = state.markersByMmsi.get(vessel.mmsi);

    if (!marker) {
      marker = L.marker(latLng, {
        icon,
        title: vessel.ship_name || `MMSI ${vessel.mmsi}`,
      }).addTo(state.map);
      marker.bindPopup(buildPopupHtml(vessel));
      marker.on("click", () => {
        const latest = state.vessels.find((v) => v.mmsi === vessel.mmsi) || vessel;
        state.activeMmsi = latest.mmsi;
        marker.setPopupContent(buildPopupHtml(latest));
      });
      state.markersByMmsi.set(vessel.mmsi, marker);
    } else {
      marker.setLatLng(latLng);
      marker.setIcon(icon);
      marker.setPopupContent(buildPopupHtml(vessel));
    }
  }
}

function focusVesselOnMap(mmsi) {
  const vessel = state.vessels.find((v) => v.mmsi === mmsi);
  const marker = state.markersByMmsi.get(mmsi);
  if (!vessel || !marker || !state.map) return;
  const targetZoom = Math.max(state.map.getZoom(), 12);
  state.map.setView([vessel.latitude, vessel.longitude], targetZoom);
  marker.setPopupContent(buildPopupHtml(vessel));
  marker.openPopup();
  state.activeMmsi = vessel.mmsi;
}

document.addEventListener("DOMContentLoaded", bootstrap);
