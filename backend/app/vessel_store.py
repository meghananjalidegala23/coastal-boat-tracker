"""In-memory + persisted store for unique real-time vessel positions."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from .database import VesselDatabase
from .geo import boundary_to_ais_bbox, is_valid_coordinate, point_in_boundary
from .models import AreaBoundary, StreamStatus, VesselReport

logger = logging.getLogger(__name__)


class VesselStore:
    """Thread/async-safe store of latest valid vessel positions deduplicated by MMSI."""

    def __init__(
        self,
        db: Optional[VesselDatabase] = None,
        ttl_seconds: int = 900,
    ) -> None:
        self._db = db
        self._ttl_seconds = max(30, ttl_seconds)
        self._vessels: dict[str, VesselReport] = {}
        self._static_info: dict[str, dict[str, object]] = {}
        self._dirty_mmsis: set[str] = set()
        self._watched_boundaries: dict[str, AreaBoundary] = {}
        self._status = StreamStatus(
            state="connecting",
            available=False,
            message="Initializing live vessel stream...",
        )
        self._last_updated_utc: datetime = datetime.now(timezone.utc)
        self._listeners: set[asyncio.Queue[dict]] = set()
        self._on_boxes_changed: Optional[Callable[[], None]] = None

    def set_boxes_changed_callback(self, callback: Callable[[], None]) -> None:
        self._on_boxes_changed = callback

    def load_from_db(self) -> int:
        """Hydrate active vessels within TTL from database on startup."""
        if self._db is None:
            return 0
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=self._ttl_seconds)
        recent = self._db.load_recent(cutoff)
        for v in recent:
            if is_valid_coordinate(v.latitude, v.longitude):
                self._vessels[v.mmsi] = v
        if recent:
            self._last_updated_utc = max(v.updated_at for v in recent)
        logger.info("Loaded %d recent vessels from database", len(self._vessels))
        return len(self._vessels)

    def flush_to_db(self) -> int:
        """Persist dirty vessel updates and prune expired rows."""
        if self._db is None:
            return 0
        dirty_keys = list(self._dirty_mmsis)
        self._dirty_mmsis.clear()
        vessels_to_save = [
            self._vessels[mmsi] for mmsi in dirty_keys if mmsi in self._vessels
        ]
        saved = self._db.upsert_many(vessels_to_save) if vessels_to_save else 0
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=self._ttl_seconds)
        self._db.prune_stale(cutoff)
        return saved

    def update_static_info(
        self,
        mmsi: str,
        ship_name: Optional[str] = None,
        ship_type: Optional[int] = None,
        destination: Optional[str] = None,
    ) -> None:
        """Store real ShipStaticData fields to enrich future or existing reports."""
        entry = self._static_info.setdefault(mmsi, {})
        if ship_name:
            entry["ship_name"] = ship_name
        if ship_type is not None:
            entry["ship_type"] = ship_type
        if destination:
            entry["destination"] = destination

        existing = self._vessels.get(mmsi)
        if existing is not None:
            updated = existing.model_copy(
                update={
                    "ship_name": ship_name or existing.ship_name,
                    "ship_type": ship_type if ship_type is not None else existing.ship_type,
                    "destination": destination or existing.destination,
                }
            )
            self._vessels[mmsi] = updated
            self._dirty_mmsis.add(mmsi)

    def upsert_vessel(self, report: VesselReport) -> bool:
        """Store or update the latest valid position report for an MMSI.

        Returns True if the position report was valid and stored.
        """
        if not is_valid_coordinate(report.latitude, report.longitude):
            return False

        existing = self._vessels.get(report.mmsi)
        static = self._static_info.get(report.mmsi, {})

        merged = report.model_copy(
            update={
                "ship_name": (
                    report.ship_name
                    or static.get("ship_name")  # type: ignore[arg-type]
                    or (existing.ship_name if existing else None)
                ),
                "ship_type": (
                    report.ship_type
                    if report.ship_type is not None
                    else static.get("ship_type")  # type: ignore[arg-type]
                    if static.get("ship_type") is not None
                    else (existing.ship_type if existing else None)
                ),
                "destination": (
                    report.destination
                    or static.get("destination")  # type: ignore[arg-type]
                    or (existing.destination if existing else None)
                ),
            }
        )

        # Avoid overwriting newer position with an older delayed timestamp
        if existing and merged.last_position_utc < existing.last_position_utc:
            return False

        self._vessels[merged.mmsi] = merged
        self._dirty_mmsis.add(merged.mmsi)
        self._last_updated_utc = datetime.now(timezone.utc)
        self._notify_listeners({"type": "vessel_update", "mmsi": merged.mmsi})
        return True

    def prune_expired(self, now: Optional[datetime] = None) -> int:
        """Remove vessels whose latest position report is older than TTL."""
        current = now or datetime.now(timezone.utc)
        cutoff = current - timedelta(seconds=self._ttl_seconds)
        expired = [
            mmsi for mmsi, v in self._vessels.items() if v.updated_at < cutoff
        ]
        for mmsi in expired:
            del self._vessels[mmsi]
        return len(expired)

    def query(
        self,
        boundary: Optional[AreaBoundary] = None,
        now: Optional[datetime] = None,
    ) -> tuple[list[VesselReport], int]:
        """Return (vessels_inside_boundary, total_active_valid_vessels)."""
        self.prune_expired(now=now)
        all_active = list(self._vessels.values())
        total_valid = len(all_active)

        if boundary is None:
            matched = all_active
        else:
            matched = [
                v
                for v in all_active
                if point_in_boundary(v.latitude, v.longitude, boundary)
            ]

        matched.sort(key=lambda v: v.last_position_utc, reverse=True)
        return matched, total_valid

    def set_stream_status(self, status: StreamStatus) -> None:
        changed = (
            status.state != self._status.state
            or status.available != self._status.available
            or status.message != self._status.message
        )
        self._status = status
        if changed:
            self._notify_listeners({"type": "status_update"})

    def get_stream_status(self) -> StreamStatus:
        return self._status.model_copy(
            update={"watched_boxes_count": len(self._watched_boundaries)}
        )

    @property
    def last_updated_utc(self) -> datetime:
        return self._last_updated_utc

    def register_client_boundary(
        self, client_id: str, boundary: Optional[AreaBoundary]
    ) -> None:
        if boundary is None:
            removed = self._watched_boundaries.pop(client_id, None)
            if removed is not None and self._on_boxes_changed:
                self._on_boxes_changed()
            return
        prev = self._watched_boundaries.get(client_id)
        self._watched_boundaries[client_id] = boundary
        if prev != boundary and self._on_boxes_changed:
            self._on_boxes_changed()

    def get_subscription_boxes(self, default_box: list[list[float]]) -> list[list[list[float]]]:
        """Return deduplicated AISstream bounding boxes for all watched boundaries."""
        if not self._watched_boundaries:
            return [default_box]
        boxes: list[list[list[float]]] = []
        seen: set[tuple[float, float, float, float]] = set()
        for boundary in self._watched_boundaries.values():
            box = boundary_to_ais_bbox(boundary)
            # Round to 2 decimal places (~1 km) to avoid rapid reconnect churn
            key = (
                round(box[0][0], 2),
                round(box[0][1], 2),
                round(box[1][0], 2),
                round(box[1][1], 2),
            )
            if key not in seen:
                seen.add(key)
                boxes.append([[key[0], key[1]], [key[2], key[3]]])
        # AISstream recommends bounding box count stay concise
        return boxes[:25] if boxes else [default_box]

    def subscribe_events(self) -> asyncio.Queue[dict]:
        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=64)
        self._listeners.add(queue)
        return queue

    def unsubscribe_events(self, queue: asyncio.Queue[dict]) -> None:
        self._listeners.discard(queue)

    def _notify_listeners(self, event: dict) -> None:
        for queue in list(self._listeners):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass
