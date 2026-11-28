# Coastal Boat Tracker

A real-time coastal vessel tracking and automated AIS boat-counting web application built with **FastAPI**, **WebSockets**, **PostgreSQL / SQLite**, and the **Google Maps JavaScript API**.

---

## Core Capabilities

- **Interactive Coastal Search (Google Places + Geocoding)**: Search any coastal location worldwide (e.g., *Visakhapatnam*, *Bheemili*, *Kakinada*, *Chennai*, *Kochi*, *Mumbai*) and automatically pan/zoom to the area with a computed coastal boundary.
- **Flexible Geographic Boundaries**:
  - **Auto Area**: Geocoded coastal bounding box (expanded safely for nearshore waters).
  - **Circle Radius**: Draggable/resizable radius (5–100 km) with Haversine containment.
  - **Box Area**: Draggable/resizable rectangular bounding box or *Use Current Map View*.
  - **Draw Polygon**: Click-to-draw custom coastal/harbor polygon with ray-casting containment.
- **Real-Time AIS Tracking (`AISstream.io`)**:
  - Streams live `PositionReport`, `StandardClassBPositionReport`, `ExtendedClassBPositionReport`, and `ShipStaticData` over WebSocket.
  - Validates coordinates (rejects AIS `91.0/181.0` sentinels, `NaN`, and `(0, 0)`), strips unavailable speed/heading sentinels (`102.3 kn`, `360°`, `511°`), and deduplicates strictly by unique **MMSI**.
  - Auto-reconnects on stream disconnects with exponential backoff and clearly displays **"Live vessel data unavailable"** if the live feed is unreachable or unconfigured—never fabricating fake boat counts or synthetic vessel coordinates.
- **Security**: Secret credentials (`AISSTREAM_API_KEY`, `DATABASE_URL`) stay strictly on the backend and are never exposed to frontend JavaScript.

---

## Accuracy & Limitations

- AIS-based tracking detects **only** vessels carrying an active AIS transponder within coverage of the AISstream.io receiver network.
- Small artisanal boats or non-AIS fishing craft are **not** detected.
- If live AIS data is unavailable, the dashboard displays `Live vessel data unavailable` instead of simulated or stale fake numbers.

---

## Project Structure

```text
coastal-boat-tracker/
├── backend/
│   ├── app/
│   │   ├── ais_client.py      # AISstream.io WebSocket client & parser
│   │   ├── config.py          # Environment-based configuration
│   │   ├── database.py        # PostgreSQL + SQLite persistence
│   │   ├── geo.py             # Haversine, bbox, and polygon ray-casting
│   │   ├── main.py            # FastAPI REST, SSE, WebSocket & static routes
│   │   ├── models.py          # Pydantic schemas
│   │   └── vessel_store.py    # Unique-MMSI store & boundary query engine
│   ├── tests/                 # Automated pytest suite
│   ├── Dockerfile
│   └── requirements.txt
├── frontend/
│   ├── index.html             # Marine monitoring dashboard UI
│   ├── styles.css             # Responsive navy/blue/white ocean theme
│   └── app.js                 # Google Maps, Places/Geocoding, WS live updates
├── .env.example
├── render.yaml                # Render Blueprint (Web Service + PostgreSQL)
├── railway.json               # Railway service config
└── vercel.json                # Optional split frontend config on Vercel
```

---

## 1. Obtaining API Keys

### A. Google Maps API Key
1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or select a project with billing enabled.
2. Enable these APIs:
   - **Maps JavaScript API**
   - **Places API**
   - **Geocoding API**
3. Go to **APIs & Services → Credentials → Create Credentials → API Key**.
4. Under **Application restrictions**, select **Websites (HTTP referrers)** and allow your local URL (`http://localhost:8000/*`) and production HTTPS domain (`https://your-domain.com/*`).
5. Under **API restrictions**, restrict the key to the three APIs enabled above.

### B. AISstream.io API Key
1. Sign up at [aisstream.io](https://aisstream.io/) and generate an API key from your dashboard.
2. Keep this key strictly on the backend in `AISSTREAM_API_KEY`.

---

## 2. Local Setup & Running

```bash
cd coastal-boat-tracker
python -m venv .venv
```

Activate the virtual environment:
- **Windows (PowerShell)**: `.\.venv\Scripts\Activate.ps1`
- **macOS / Linux**: `source .venv/bin/activate`

Install dependencies and configure environment variables:
```bash
pip install -r backend/requirements.txt
cp .env.example .env
```

Edit `.env` and fill in `AISSTREAM_API_KEY` and `GOOGLE_MAPS_BROWSER_KEY`. (Leave `DATABASE_URL` blank for local SQLite, or set your PostgreSQL DSN.)

Run the server:
```bash
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload
```
Open `http://localhost:8000` in your browser.

Run automated tests:
```bash
pytest backend/tests -v
```

---

## 3. Public HTTPS Deployment

### Option A: Single-Service Deployment on Render (Recommended — includes PostgreSQL + HTTPS)
This repository includes a ready-to-use `render.yaml` Blueprint that deploys both the FastAPI backend + frontend static app and a managed PostgreSQL database:
1. Push `coastal-boat-tracker` to a GitHub repository.
2. In [Render Dashboard](https://dashboard.render.com/), choose **New → Blueprint** and select your repository.
3. Render prompts for secret environment variables (`sync: false`):
   - `AISSTREAM_API_KEY`
   - `GOOGLE_MAPS_BROWSER_KEY`
4. Deploy! Render provides a public `https://*.onrender.com` URL with WebSocket (`wss://`) support out of the box.
5. Add `https://<your-render-app>.onrender.com/*` to your Google Maps key HTTP referrer restrictions.

### Option B: Railway (Backend + Frontend + Managed PostgreSQL)
1. Create a new project in [Railway](https://railway.app/) from your GitHub repo and attach a **PostgreSQL** service.
2. `railway.json` configures the start command and `/api/health` check automatically.
3. Set environment variables: `AISSTREAM_API_KEY`, `GOOGLE_MAPS_BROWSER_KEY`, and `DATABASE_URL` (linked from Railway Postgres).
4. Generate a public HTTPS domain in Railway networking settings.

### Option C: Split Frontend (Vercel) + Backend (Render / Railway)
1. Deploy the backend on Render (using `render.yaml`) or Railway, and set `CORS_ORIGINS=https://your-vercel-app.vercel.app`.
2. Edit `frontend/config.js` and set:
   ```js
   window.COASTAL_API_BASE = "https://your-backend.onrender.com";
   ```
3. Deploy the repository root to [Vercel](https://vercel.com/) — `vercel.json` automatically serves the static `frontend/` directory with zero build step.
4. Add `https://your-vercel-app.vercel.app/*` to your Google Maps key HTTP referrer restrictions in Google Cloud Console.
