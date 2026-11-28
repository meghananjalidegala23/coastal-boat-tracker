/**
 * Coastal Boat Tracker - Real-Time Google Maps & AIS Dashboard
 * No fake counts, no synthetic vessels.
 */

// If deploying frontend separately (e.g. Vercel), set window.COASTAL_API_BASE before app.js loads
const API_BASE = (window.COASTAL_API_BASE || "").replace(/\/$/, "");

const state = {
  config: null,
  map: null,
  geocoder: null,
  infoWindow: null,
  autocomplete: null,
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
  dom.mapLoadingText.textContent = text;
  dom.mapLoading.classList.remove("hidden");
}

function hideLoading() {
  dom.mapLoading.classList.add("hidden");
}

function showMapAlert(message) {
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
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    state.config = await res.json();
    state.areaName = state.config.defaultArea.name;
    state.boundary = state.config.defaultArea.boundary;
    updateAreaLabels();
    sendSubscription();

    if (!state.config.googleMapsConfigured) {
      showMapAlert(
        "Google Maps API key is not configured on the backend (GOOGLE_MAPS_BROWSER_KEY). Add your key in .env to enable the interactive map and coastal search."
      );
      return;
    }

    loadGoogleMapsScript(state.config.googleMapsApiKey);
  } catch (err) {
    showMapAlert("Unable to reach backend configuration endpoint (/api/config).");
    console.error("Config fetch failed:", err);
  }
}

function loadGoogleMapsScript(apiKey) {
  showLoading("Loading Google Maps…");
  window.gm_authFailure = () => {
    hideLoading();
    showMapAlert(
      "Google Maps authentication failed. Verify GOOGLE_MAPS_BROWSER_KEY, billing, and HTTP referrer restrictions."
    );
  };
  window.__initCoastalMap = initMap;

  const script = document.createElement("script");
  script.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(
    apiKey
  )}&libraries=places,geometry&callback=__initCoastalMap`;
  script.async = true;
  script.defer = true;
  script.onerror = () => {
    hideLoading();
    showMapAlert("Failed to load Google Maps JavaScript API script.");
  };
  document.head.appendChild(script);
}

function initMap() {
  hideLoading();
  const def = state.config.defaultArea;
  state.map = new google.maps.Map(document.getElementById("map"), {
    center: def.center,
    zoom: def.zoom,
    mapTypeId: "roadmap",
    mapTypeControl: true,
    streetViewControl: false,
    fullscreenControl: true,
    gestureHandling: "greedy",
  });

  state.geocoder = new google.maps.Geocoder();
  state.infoWindow = new google.maps.InfoWindow();

  // Google Places Autocomplete on top search bar
  if (google.maps.places && google.maps.places.Autocomplete) {
    state.autocomplete = new google.maps.places.Autocomplete(dom.searchInput, {
      fields: ["name", "formatted_address", "geometry"],
    });
    state.autocomplete.addListener("place_changed", () => {
      const place = state.autocomplete.getPlace();
      if (place && place.geometry) {
        applyGeocodedPlace(
          place.formatted_address || place.name || dom.searchInput.value.trim(),
          place.geometry
        );
      }
    });
  }

  // Click listener for custom polygon drawing
  state.map.addListener("click", (ev) => {
    if (state.boundaryMode !== "polygon") return;
    addPolygonPoint(ev.latLng);
  });

  // Render initial boundary & any vessels already received over WebSocket
  renderBoundaryShape();
  syncVesselMarkers();
}

function bindUiEvents() {
  dom.searchForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const query = dom.searchInput.value.trim();
    if (!query) return;
    geocodeCoastalArea(query);
  });

  document.querySelectorAll(".chip[data-query]").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll(".chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      const query = chip.getAttribute("data-query");
      dom.searchInput.value = chip.textContent.trim();
      geocodeCoastalArea(query);
    });
  });

  document.querySelectorAll(".tool-btn[data-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.getAttribute("data-mode");
      switchBoundaryMode(mode);
    });
  });

  dom.radiusSlider.addEventListener("input", () => {
    const km = Number(dom.radiusSlider.value);
    dom.radiusValue.textContent = `${km} km`;
    if (state.boundary && state.boundary.type === "circle") {
      state.boundary.radius_km = km;
      if (state.overlayShape && state.overlayShape.setRadius) {
        state.overlayShape.setRadius(km * 1000);
      }
      updateAreaLabels();
      sendSubscription();
    }
  });

  dom.fitViewBtn.addEventListener("click", () => {
    if (!state.map) return;
    const bounds = state.map.getBounds();
    if (!bounds) return;
    const ne = bounds.getNorthEast();
    const sw = bounds.getSouthWest();
    state.boundary = {
      type: "bbox",
      south: Number(sw.lat().toFixed(5)),
      west: Number(sw.lng().toFixed(5)),
      north: Number(ne.lat().toFixed(5)),
      east: Number(ne.lng().toFixed(5)),
    };
    renderBoundaryShape();
    updateAreaLabels();
    sendSubscription();
  });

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

  dom.clearPolygonBtn.addEventListener("click", () => {
    clearPolygonDraft();
    if (state.overlayShape) {
      state.overlayShape.setMap(null);
      state.overlayShape = null;
    }
    dom.polygonHint.textContent = "Click map to add coastal boundary points (min 3).";
  });
}

function geocodeCoastalArea(query) {
  if (!state.geocoder) {
    showMapAlert("Google Maps Geocoder is not ready yet. Check Google Maps API key configuration.");
    return;
  }

  showLoading(`Searching "${query}"…`);
  state.geocoder.geocode({ address: query }, (results, status) => {
    hideLoading();
    if (status !== "OK" || !results || !results.length) {
      showMapAlert(`Could not locate "${query}" (${status}). Try adding state or country name.`);
      return;
    }
    showMapAlert("");
    const top = results[0];
    applyGeocodedPlace(top.formatted_address || query, top.geometry);
  });
}

function applyGeocodedPlace(displayName, geometry) {
  state.areaName = displayName;
  const loc = geometry.location;
  const viewport = geometry.viewport;

  let bbox;
  if (viewport) {
    const ne = viewport.getNorthEast();
    const sw = viewport.getSouthWest();
    let south = sw.lat();
    let west = sw.lng();
    let north = ne.lat();
    let east = ne.lng();

    // Expand narrow town/beach viewports so adjacent offshore waters are covered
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
    const lat = loc.lat();
    const lng = loc.lng();
    bbox = {
      type: "bbox",
      south: Number(Math.max(-90, lat - 0.12).toFixed(5)),
      west: Number(Math.max(-180, lng - 0.12).toFixed(5)),
      north: Number(Math.min(90, lat + 0.12).toFixed(5)),
      east: Number(Math.min(180, lng + 0.12).toFixed(5)),
    };
  }

  // Respect Circle mode if user explicitly chose radius, otherwise switch to geocoded bounds
  if (state.boundaryMode === "circle" && loc) {
    state.boundary = {
      type: "circle",
      center_lat: Number(loc.lat().toFixed(5)),
      center_lon: Number(loc.lng().toFixed(5)),
      radius_km: Number(dom.radiusSlider.value),
    };
  } else {
    state.boundaryMode = "auto";
    setActiveModeButton("auto");
    toggleModeSubcontrols("auto");
    state.boundary = bbox;
  }

  if (state.map) {
    if (viewport) {
      state.map.fitBounds(viewport);
    } else if (loc) {
      state.map.setCenter(loc);
      state.map.setZoom(11);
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
  dom.circleControls.classList.toggle("hidden", mode !== "circle");
  dom.bboxControls.classList.toggle("hidden", mode !== "bbox");
  dom.polygonControls.classList.toggle("hidden", mode !== "polygon");
}

function switchBoundaryMode(mode) {
  state.boundaryMode = mode;
  setActiveModeButton(mode);
  toggleModeSubcontrols(mode);
  clearPolygonDraft();

  if (!state.map) return;
  const center = state.map.getCenter();

  if (mode === "circle" && center) {
    const km = Number(dom.radiusSlider.value);
    state.boundary = {
      type: "circle",
      center_lat: Number(center.lat().toFixed(5)),
      center_lon: Number(center.lng().toFixed(5)),
      radius_km: km,
    };
    renderBoundaryShape();
    updateAreaLabels();
    sendSubscription();
  } else if (mode === "bbox" || mode === "auto") {
    const bounds = state.map.getBounds();
    if (bounds) {
      const ne = bounds.getNorthEast();
      const sw = bounds.getSouthWest();
      state.boundary = {
        type: "bbox",
        south: Number(sw.lat().toFixed(5)),
        west: Number(sw.lng().toFixed(5)),
        north: Number(ne.lat().toFixed(5)),
        east: Number(ne.lng().toFixed(5)),
      };
      renderBoundaryShape();
      updateAreaLabels();
      sendSubscription();
    }
  } else if (mode === "polygon") {
    if (state.overlayShape) {
      state.overlayShape.setMap(null);
      state.overlayShape = null;
    }
    dom.polygonHint.textContent = "Click map to add coastal boundary points (min 3).";
  }
}

function addPolygonPoint(latLng) {
  const pt = { lat: latLng.lat(), lng: latLng.lng() };
  state.polygonDraftPoints.push(pt);

  const marker = new google.maps.Marker({
    position: pt,
    map: state.map,
    icon: {
      path: google.maps.SymbolPath.CIRCLE,
      scale: 5,
      fillColor: "#0ea5e9",
      fillOpacity: 1,
      strokeColor: "#0b2545",
      strokeWeight: 2,
    },
  });
  state.polygonDraftMarkers.push(marker);

  if (state.polygonDraftLine) {
    state.polygonDraftLine.setPath(state.polygonDraftPoints);
  } else {
    state.polygonDraftLine = new google.maps.Polyline({
      path: state.polygonDraftPoints,
      map: state.map,
      strokeColor: "#0369a1",
      strokeWeight: 2.5,
    });
  }

  const count = state.polygonDraftPoints.length;
  dom.finishPolygonBtn.disabled = count < 3;
  dom.polygonHint.textContent =
    count < 3
      ? `${count}/3 points placed — click map to add more.`
      : `${count} points placed — click "Apply Polygon" to count vessels inside.`;
}

function clearPolygonDraft() {
  state.polygonDraftPoints = [];
  state.polygonDraftMarkers.forEach((m) => m.setMap(null));
  state.polygonDraftMarkers = [];
  if (state.polygonDraftLine) {
    state.polygonDraftLine.setMap(null);
    state.polygonDraftLine = null;
  }
  dom.finishPolygonBtn.disabled = true;
}

function renderBoundaryShape() {
  if (!state.map || !state.boundary) return;
  if (state.overlayShape) {
    state.overlayShape.setMap(null);
    state.overlayShape = null;
  }

  const sharedStyle = {
    strokeColor: "#0369a1",
    strokeOpacity: 0.9,
    strokeWeight: 2,
    fillColor: "#0ea5e9",
    fillOpacity: 0.12,
    map: state.map,
  };

  if (state.boundary.type === "bbox") {
    const editable = state.boundaryMode === "bbox";
    const rect = new google.maps.Rectangle({
      ...sharedStyle,
      editable,
      draggable: editable,
      bounds: {
        south: state.boundary.south,
        west: state.boundary.west,
        north: state.boundary.north,
        east: state.boundary.east,
      },
    });
    if (editable) {
      let timer = null;
      rect.addListener("bounds_changed", () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          const b = rect.getBounds();
          if (!b) return;
          state.boundary = {
            type: "bbox",
            south: Number(b.getSouthWest().lat().toFixed(5)),
            west: Number(b.getSouthWest().lng().toFixed(5)),
            north: Number(b.getNorthEast().lat().toFixed(5)),
            east: Number(b.getNorthEast().lng().toFixed(5)),
          };
          updateAreaLabels();
          sendSubscription();
        }, 350);
      });
    }
    state.overlayShape = rect;
  } else if (state.boundary.type === "circle") {
    const circle = new google.maps.Circle({
      ...sharedStyle,
      editable: true,
      draggable: true,
      center: {
        lat: state.boundary.center_lat,
        lng: state.boundary.center_lon,
      },
      radius: state.boundary.radius_km * 1000,
    });
    let timer = null;
    const syncCircle = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        const c = circle.getCenter();
        const km = Math.max(1, Math.min(200, Math.round(circle.getRadius() / 1000)));
        dom.radiusSlider.value = String(Math.min(100, km));
        dom.radiusValue.textContent = `${km} km`;
        state.boundary = {
          type: "circle",
          center_lat: Number(c.lat().toFixed(5)),
          center_lon: Number(c.lng().toFixed(5)),
          radius_km: km,
        };
        updateAreaLabels();
        sendSubscription();
      }, 350);
    };
    circle.addListener("radius_changed", syncCircle);
    circle.addListener("center_changed", syncCircle);
    state.overlayShape = circle;
  } else if (state.boundary.type === "polygon") {
    const polygon = new google.maps.Polygon({
      ...sharedStyle,
      editable: true,
      paths: state.boundary.coordinates.map(([lat, lng]) => ({ lat, lng })),
    });
    const path = polygon.getPath();
    const syncPoly = () => {
      const coords = [];
      for (let i = 0; i < path.getLength(); i += 1) {
        const pt = path.getAt(i);
        coords.push([Number(pt.lat().toFixed(5)), Number(pt.lng().toFixed(5))]);
      }
      if (coords.length >= 3) {
        state.boundary = { type: "polygon", coordinates: coords };
        updateAreaLabels();
        sendSubscription();
      }
    };
    path.addListener("set_at", syncPoly);
    path.addListener("insert_at", syncPoly);
    path.addListener("remove_at", syncPoly);
    state.overlayShape = polygon;
  }
}

function updateAreaLabels() {
  dom.selectedAreaName.textContent = state.areaName;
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
    dom.wsIndicator.textContent = "Live WS";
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
    dom.wsIndicator.textContent = "Reconnecting…";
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
    // Immediate REST fallback while WebSocket is connecting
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

  // Update header stream status pill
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

  // Never show fake counts when AIS live stream is unavailable
  if (status.available) {
    dom.countLiveBox.classList.remove("hidden");
    dom.countUnavailableBox.classList.add("hidden");
    dom.detectedCount.textContent = String(snapshot.detected_count);
    if (state.config?.googleMapsConfigured) {
      showMapAlert("");
    }
  } else {
    dom.countLiveBox.classList.add("hidden");
    dom.countUnavailableBox.classList.remove("hidden");
    dom.unavailableReason.textContent =
      status.message || "Live vessel data unavailable.";
    if (state.config?.googleMapsConfigured) {
      showMapAlert(status.message || "Live vessel data unavailable.");
    }
  }

  dom.selectedAreaName.textContent = snapshot.area_name || state.areaName;
  dom.validReportsCount.textContent = `${snapshot.detected_count} in area / ${snapshot.valid_position_reports_total} active`;
  dom.lastUpdatedTime.textContent = formatUtcAndLocal(snapshot.last_updated_utc);
  dom.vesselListBadge.textContent = String(state.vessels.length);

  if (snapshot.data_source) {
    dom.dataSourceText.innerHTML = `<strong>Source:</strong> ${escapeHtml(snapshot.data_source)}`;
  }
  if (snapshot.limitations) {
    dom.limitationsText.textContent = snapshot.limitations;
  }

  renderVesselList();
  syncVesselMarkers();
}

function renderVesselList() {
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

function buildVesselIcon(vessel) {
  const rotation =
    vessel.true_heading !== null && vessel.true_heading !== undefined
      ? vessel.true_heading
      : vessel.cog !== null && vessel.cog !== undefined
      ? vessel.cog
      : null;

  if (rotation !== null) {
    return {
      // Sleek directional vessel arrow pointing north at rotation 0
      path: "M 0 -10 L 6 8 L 0 4 L -6 8 Z",
      fillColor: "#0ea5e9",
      fillOpacity: 0.95,
      strokeColor: "#061325",
      strokeWeight: 1.4,
      scale: 1.25,
      rotation,
    };
  }

  return {
    path: google.maps.SymbolPath.CIRCLE,
    fillColor: "#1d70b8",
    fillOpacity: 0.9,
    strokeColor: "#ffffff",
    strokeWeight: 1.5,
    scale: 6,
  };
}

function buildInfoWindowHtml(vessel) {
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
  if (!state.map) return;

  const activeSet = new Set(state.vessels.map((v) => v.mmsi));

  // Remove markers no longer inside boundary / expired
  for (const [mmsi, marker] of state.markersByMmsi.entries()) {
    if (!activeSet.has(mmsi)) {
      marker.setMap(null);
      state.markersByMmsi.delete(mmsi);
      if (state.activeMmsi === mmsi && state.infoWindow) {
        state.infoWindow.close();
        state.activeMmsi = null;
      }
    }
  }

  // Add or update active vessel markers in-place
  for (const vessel of state.vessels) {
    const pos = { lat: vessel.latitude, lng: vessel.longitude };
    const icon = buildVesselIcon(vessel);
    let marker = state.markersByMmsi.get(vessel.mmsi);

    if (!marker) {
      marker = new google.maps.Marker({
        position: pos,
        map: state.map,
        icon,
        title: vessel.ship_name || `MMSI ${vessel.mmsi}`,
      });
      marker.addListener("click", () => {
        const latest = state.vessels.find((v) => v.mmsi === vessel.mmsi) || vessel;
        openVesselInfo(latest, marker);
      });
      state.markersByMmsi.set(vessel.mmsi, marker);
    } else {
      marker.setPosition(pos);
      marker.setIcon(icon);
      marker.setTitle(vessel.ship_name || `MMSI ${vessel.mmsi}`);
      if (state.activeMmsi === vessel.mmsi && state.infoWindow) {
        state.infoWindow.setContent(buildInfoWindowHtml(vessel));
      }
    }
  }
}

function openVesselInfo(vessel, marker) {
  if (!state.infoWindow || !state.map) return;
  state.activeMmsi = vessel.mmsi;
  state.infoWindow.setContent(buildInfoWindowHtml(vessel));
  state.infoWindow.open({ anchor: marker, map: state.map });
}

function focusVesselOnMap(mmsi) {
  const vessel = state.vessels.find((v) => v.mmsi === mmsi);
  const marker = state.markersByMmsi.get(mmsi);
  if (!vessel || !marker || !state.map) return;
  state.map.panTo({ lat: vessel.latitude, lng: vessel.longitude });
  if (state.map.getZoom() < 12) {
    state.map.setZoom(12);
  }
  openVesselInfo(vessel, marker);
}

document.addEventListener("DOMContentLoaded", bootstrap);
