"""FastAPI application entrypoint for Coastal Boat Tracker."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import TypeAdapter, ValidationError

from .ais_client import AISStreamClient
from .config import get_settings
from .database import VesselDatabase
from .models import AreaBoundary, VesselQueryRequest, VesselQueryResponse
from .vessel_store import VesselStore

settings = get_settings()
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
_boundary_adapter = TypeAdapter(AreaBoundary)

db = VesselDatabase(
    database_url=settings.database_url,
    sqlite_path=settings.sqlite_path,
)
store = VesselStore(db=db, ttl_seconds=settings.vessel_ttl_seconds)
ais_client = AISStreamClient(settings=settings, store=store)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.initialize()
    store.load_from_db()
    await ais_client.start()
    try:
        yield
    finally:
        await ais_client.stop()
        db.close()


app = FastAPI(
    title="Coastal Boat Tracker API",
    version="1.0.0",
    description="Real-time AIS coastal vessel tracking and boundary counting service.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _build_query_response(
    area_name: str,
    boundary: Optional[AreaBoundary],
) -> VesselQueryResponse:
    matched, total_valid = store.query(boundary=boundary)
    stream_status = store.get_stream_status()
    return VesselQueryResponse(
        area_name=area_name,
        boundary=boundary,
        detected_count=len(matched),
        valid_position_reports_total=total_valid,
        vessels=matched,
        stream_status=stream_status,
        last_updated_utc=datetime.now(timezone.utc),
    )


@app.get("/api/health")
def health_check() -> dict[str, Any]:
    """Service health and live AIS stream status."""
    status = store.get_stream_status()
    _, total_valid = store.query(boundary=None)
    return {
        "status": "ok",
        "database": db.backend_name,
        "vessel_ttl_seconds": settings.vessel_ttl_seconds,
        "active_vessels_total": total_valid,
        "stream_status": status.model_dump(mode="json"),
    }


@app.get("/api/config")
def public_config() -> dict[str, Any]:
    """Return non-secret frontend configuration (never exposes AIS or DB secrets)."""
    browser_key = settings.google_maps_browser_key.strip()
    ais_configured = bool(settings.aisstream_api_key.strip())
    return {
        "googleMapsApiKey": browser_key,
        "googleMapsConfigured": bool(browser_key),
        "aisConfigured": ais_configured,
        "vesselTtlSeconds": settings.vessel_ttl_seconds,
        "defaultArea": {
            "name": "Visakhapatnam Coast, India",
            "center": {"lat": 17.6868, "lng": 83.2185},
            "zoom": 11,
            "boundary": {
                "type": "bbox",
                "south": 17.50,
                "west": 83.10,
                "north": 17.90,
                "east": 83.55,
            },
        },
    }


@app.post("/api/vessels/query", response_model=VesselQueryResponse)
def query_vessels(payload: VesselQueryRequest) -> VesselQueryResponse:
    """Query unique active vessels inside a geographic boundary."""
    return _build_query_response(
        area_name=payload.area_name,
        boundary=payload.boundary,
    )


@app.get("/api/stream")
async def sse_stream(
    area_name: str = Query(default="Selected Coastal Area", max_length=200),
    boundary_json: Optional[str] = Query(default=None),
) -> StreamingResponse:
    """Server-Sent Events endpoint pushing live vessel snapshots for a boundary."""
    boundary: Optional[AreaBoundary] = None
    if boundary_json:
        try:
            boundary = _boundary_adapter.validate_json(boundary_json)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc

    client_id = f"sse-{uuid.uuid4().hex}"
    store.register_client_boundary(client_id, boundary)
    queue = store.subscribe_events()

    async def event_generator():
        try:
            initial = _build_query_response(area_name=area_name, boundary=boundary)
            yield f"event: snapshot\ndata: {initial.model_dump_json()}\n\n"

            while True:
                try:
                    await asyncio.wait_for(queue.get(), timeout=10.0)
                    # Coalesce bursty AIS updates briefly
                    await asyncio.sleep(0.4)
                    while not queue.empty():
                        queue.get_nowait()
                except asyncio.TimeoutError:
                    pass

                snapshot = _build_query_response(area_name=area_name, boundary=boundary)
                yield f"event: snapshot\ndata: {snapshot.model_dump_json()}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            store.unsubscribe_events(queue)
            store.register_client_boundary(client_id, None)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.websocket("/ws/vessels")
async def websocket_vessels(websocket: WebSocket) -> None:
    """Bidirectional WebSocket pushing live boundary-filtered vessel snapshots."""
    await websocket.accept()
    client_id = f"ws-{uuid.uuid4().hex}"
    queue = store.subscribe_events()

    state: dict[str, Any] = {
        "area_name": "Selected Coastal Area",
        "boundary": None,
    }
    push_trigger = asyncio.Event()

    async def receive_loop() -> None:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "message": "Invalid JSON payload"})
                continue

            if msg.get("type") == "subscribe":
                area_name = str(msg.get("area_name") or "Selected Coastal Area")[:200]
                raw_boundary = msg.get("boundary")
                parsed_boundary: Optional[AreaBoundary] = None
                if raw_boundary is not None:
                    try:
                        parsed_boundary = _boundary_adapter.validate_python(raw_boundary)
                    except ValidationError as exc:
                        await websocket.send_json(
                            {"type": "error", "message": f"Invalid boundary: {exc}"}
                        )
                        continue
                state["area_name"] = area_name
                state["boundary"] = parsed_boundary
                store.register_client_boundary(client_id, parsed_boundary)
                push_trigger.set()

    async def send_loop() -> None:
        while True:
            try:
                await asyncio.wait_for(
                    _wait_first(queue.get(), push_trigger.wait()),
                    timeout=10.0,
                )
            except asyncio.TimeoutError:
                pass

            if push_trigger.is_set():
                push_trigger.clear()
            else:
                await asyncio.sleep(0.35)

            while not queue.empty():
                queue.get_nowait()

            snapshot = _build_query_response(
                area_name=state["area_name"],
                boundary=state["boundary"],
            )
            await websocket.send_text(
                json.dumps({"type": "snapshot", "payload": snapshot.model_dump(mode="json")})
            )

    recv_task = asyncio.create_task(receive_loop())
    send_task = asyncio.create_task(send_loop())
    try:
        done, pending = await asyncio.wait(
            {recv_task, send_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        for task in done:
            exc = task.exception()
            if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                logger.debug("WebSocket task ended with: %s", exc)
    except WebSocketDisconnect:
        pass
    finally:
        store.unsubscribe_events(queue)
        store.register_client_boundary(client_id, None)


async def _wait_first(coro_a, coro_b) -> None:
    task_a = asyncio.create_task(coro_a)
    task_b = asyncio.create_task(coro_b)
    try:
        _done, pending = await asyncio.wait(
            {task_a, task_b}, return_when=asyncio.FIRST_COMPLETED
        )
        for p in pending:
            p.cancel()
            try:
                await p
            except asyncio.CancelledError:
                pass
    except BaseException:
        for t in (task_a, task_b):
            t.cancel()
        raise


if FRONTEND_DIR.exists():
    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "index.html")

    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
