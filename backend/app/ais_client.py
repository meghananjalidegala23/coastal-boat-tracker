"""Real-time AISstream.io WebSocket client, message parser, and reconnect loop."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from datetime import datetime, timezone
from typing import Any, Optional

import websockets
from websockets.exceptions import WebSocketException

from .config import Settings
from .geo import is_valid_coordinate
from .models import StreamStatus, VesselReport
from .vessel_store import VesselStore

logger = logging.getLogger(__name__)

# Default watch box: Bay of Bengal / Indian East Coast (Visakhapatnam to Chennai)
DEFAULT_COASTAL_BOX = [[11.0, 78.5], [20.5, 86.5]]

POSITION_MESSAGE_TYPES = {
    "PositionReport",
    "StandardClassBPositionReport",
    "ExtendedClassBPositionReport",
}

SUBSCRIBED_MESSAGE_TYPES = [
    "PositionReport",
    "StandardClassBPositionReport",
    "ExtendedClassBPositionReport",
    "ShipStaticData",
]

_AIS_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.(\d+))?\s*([+-]\d{4})?(?:\s*UTC)?$"
)


def parse_ais_timestamp(raw: Optional[str], fallback: Optional[datetime] = None) -> datetime:
    """Parse AISstream MetaData.time_utc string into a UTC datetime."""
    default_dt = fallback or datetime.now(timezone.utc)
    if not raw or not isinstance(raw, str):
        return default_dt

    cleaned = raw.strip()
    match = _AIS_TS_RE.match(cleaned)
    if match:
        date_part, time_part, frac_part, tz_part = match.groups()
        micro = (frac_part or "")[:6].ljust(6, "0") if frac_part else "000000"
        tz_iso = "+00:00"
        if tz_part and len(tz_part) == 5:
            tz_iso = f"{tz_part[:3]}:{tz_part[3:]}"
        try:
            dt = datetime.fromisoformat(f"{date_part}T{time_part}.{micro}{tz_iso}")
            return dt.astimezone(timezone.utc)
        except ValueError:
            return default_dt

    try:
        iso_str = cleaned.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return default_dt


def clean_ais_string(value: Any) -> Optional[str]:
    """Strip AIS '@' padding and whitespace; return None if empty."""
    if not isinstance(value, str):
        return None
    cleaned = value.replace("@", "").strip()
    return cleaned or None


def sanitize_sog(value: Any) -> Optional[float]:
    """Validate AIS Speed Over Ground in knots (102.3 = unavailable)."""
    if not isinstance(value, (int, float)):
        return None
    val = float(value)
    if val < 0.0 or val >= 102.3:
        return None
    return round(val, 1)


def sanitize_cog(value: Any) -> Optional[float]:
    """Validate AIS Course Over Ground in degrees (360.0 = unavailable)."""
    if not isinstance(value, (int, float)):
        return None
    val = float(value)
    if val < 0.0 or val >= 360.0:
        return None
    return round(val, 1)


def sanitize_heading(value: Any) -> Optional[int]:
    """Validate AIS TrueHeading in degrees (511 = unavailable)."""
    if not isinstance(value, (int, float)):
        return None
    val = int(value)
    if val < 0 or val > 359:
        return None
    return val


def extract_mmsi(meta: dict[str, Any], body: dict[str, Any]) -> Optional[str]:
    """Extract normalized MMSI string from AISstream MetaData or Message body."""
    raw = meta.get("MMSI_String") or meta.get("MMSI") or body.get("UserID")
    if raw is None:
        return None
    mmsi = str(raw).strip()
    if not mmsi.isdigit() or len(mmsi) < 7 or mmsi == "0":
        return None
    return mmsi


def parse_aisstream_envelope(
    envelope: dict[str, Any],
    now: Optional[datetime] = None,
) -> tuple[Optional[VesselReport], Optional[dict[str, Any]], Optional[str]]:
    """Parse an AISstream JSON message envelope.

    Returns (vessel_report, static_info, error_message).
    """
    if "error" in envelope or "Error" in envelope:
        err = str(envelope.get("error") or envelope.get("Error"))
        return None, None, err

    msg_type = envelope.get("MessageType")
    if not isinstance(msg_type, str):
        return None, None, None

    meta = envelope.get("MetaData") or {}
    message_wrapper = envelope.get("Message") or {}
    body = message_wrapper.get(msg_type)
    if not isinstance(body, dict):
        return None, None, None

    mmsi = extract_mmsi(meta, body)
    if not mmsi:
        return None, None, None

    current_time = now or datetime.now(timezone.utc)
    ship_name = clean_ais_string(meta.get("ShipName")) or clean_ais_string(body.get("Name"))

    if msg_type == "ShipStaticData":
        static = {
            "mmsi": mmsi,
            "ship_name": ship_name,
            "ship_type": body.get("Type") if isinstance(body.get("Type"), int) else None,
            "destination": clean_ais_string(body.get("Destination")),
        }
        return None, static, None

    if msg_type not in POSITION_MESSAGE_TYPES:
        return None, None, None

    lat = body.get("Latitude")
    if lat is None:
        lat = meta.get("latitude")
    lon = body.get("Longitude")
    if lon is None:
        lon = meta.get("longitude")

    try:
        lat_f = float(lat) if lat is not None else None
        lon_f = float(lon) if lon is not None else None
    except (TypeError, ValueError):
        return None, None, None

    if not is_valid_coordinate(lat_f, lon_f):
        return None, None, None

    last_pos_utc = parse_ais_timestamp(meta.get("time_utc"), fallback=current_time)

    report = VesselReport(
        mmsi=mmsi,
        ship_name=ship_name,
        latitude=lat_f,  # type: ignore[arg-type]
        longitude=lon_f,  # type: ignore[arg-type]
        sog=sanitize_sog(body.get("Sog")),
        cog=sanitize_cog(body.get("Cog")),
        true_heading=sanitize_heading(body.get("TrueHeading")),
        nav_status=(
            int(body["NavigationalStatus"])
            if isinstance(body.get("NavigationalStatus"), int)
            else None
        ),
        ship_type=body.get("Type") if isinstance(body.get("Type"), int) else None,
        destination=None,
        message_type=msg_type,
        last_position_utc=last_pos_utc,
        updated_at=current_time,
    )
    return report, None, None


class AISStreamClient:
    """Maintains a resilient WebSocket stream to AISstream.io."""

    def __init__(self, settings: Settings, store: VesselStore) -> None:
        self._settings = settings
        self._store = store
        self._stop_event = asyncio.Event()
        self._resubscribe_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._flush_task: Optional[asyncio.Task[None]] = None
        self._store.set_boxes_changed_callback(self.request_resubscribe)

    def request_resubscribe(self) -> None:
        """Signal the stream loop to update subscription bounding boxes."""
        if self._settings.aisstream_subscription_mode == "dynamic":
            self._resubscribe_event.set()

    async def start(self) -> None:
        self._stop_event.clear()
        self._flush_task = asyncio.create_task(self._periodic_flush_loop())

        if not self._settings.aisstream_api_key.strip():
            self._store.set_stream_status(
                StreamStatus(
                    state="unavailable",
                    available=False,
                    message="Live vessel data unavailable: AISstream API key is not configured on the server.",
                )
            )
            logger.warning("AISSTREAM_API_KEY is empty; live stream disabled")
            return

        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        self._resubscribe_event.set()
        for task in (self._task, self._flush_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        await asyncio.to_thread(self._store.flush_to_db)

    async def _periodic_flush_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.sleep(2.0)
                await asyncio.to_thread(self._store.flush_to_db)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("Error flushing vessels to database: %s", exc)

    def _build_subscription_payload(self) -> dict[str, Any]:
        if self._settings.aisstream_subscription_mode == "global":
            boxes = [[[-90.0, -180.0], [90.0, 180.0]]]
        else:
            boxes = self._store.get_subscription_boxes(DEFAULT_COASTAL_BOX)

        return {
            "APIKey": self._settings.aisstream_api_key.strip(),
            "BoundingBoxes": boxes,
            "FilterMessageTypes": SUBSCRIBED_MESSAGE_TYPES,
        }

    async def _run_loop(self) -> None:
        base_backoff = 5.0
        backoff = base_backoff
        max_backoff = 120.0
        last_message_utc: Optional[datetime] = None

        while not self._stop_event.is_set():
            self._resubscribe_event.clear()
            rate_limited_or_timeout = False
            self._store.set_stream_status(
                StreamStatus(
                    state="connecting" if backoff == base_backoff else "reconnecting",
                    available=False,
                    message="Connecting to live AISstream vessel feed...",
                    last_message_utc=last_message_utc,
                )
            )

            try:
                async with websockets.connect(
                    self._settings.aisstream_ws_url,
                    open_timeout=20,
                    ping_interval=20,
                    ping_timeout=20,
                    close_timeout=5,
                    max_size=2**22,
                ) as ws:
                    sub_payload = self._build_subscription_payload()
                    await ws.send(json.dumps(sub_payload))
                    logger.info(
                        "Subscribed to AISstream (%s mode, %d bounding boxes)",
                        self._settings.aisstream_subscription_mode,
                        len(sub_payload["BoundingBoxes"]),
                    )
                    backoff = base_backoff
                    self._store.set_stream_status(
                        StreamStatus(
                            state="live",
                            available=True,
                            message="Connected to AISstream.io real-time feed.",
                            last_message_utc=last_message_utc,
                        )
                    )

                    while not self._stop_event.is_set():
                        if self._resubscribe_event.is_set():
                            # Debounce rapid map pan/search updates
                            await asyncio.sleep(2.0)
                            self._resubscribe_event.clear()
                            logger.info("Watched coastal areas changed; refreshing AISstream subscription")
                            break

                        try:
                            raw_msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue

                        if isinstance(raw_msg, bytes):
                            raw_msg = raw_msg.decode("utf-8", errors="replace")

                        try:
                            envelope = json.loads(raw_msg)
                        except json.JSONDecodeError:
                            continue

                        report, static, err = parse_aisstream_envelope(envelope)
                        if err:
                            logger.error("AISstream upstream error: %s", err)
                            self._store.set_stream_status(
                                StreamStatus(
                                    state="unavailable",
                                    available=False,
                                    message=f"Live vessel data unavailable: {err}",
                                    last_message_utc=last_message_utc,
                                )
                            )
                            backoff = max(backoff, 20.0)
                            delay = min(backoff + random.uniform(0.5, 2.5), max_backoff)
                            backoff = min(backoff * 2.0, max_backoff)
                            await asyncio.sleep(delay)
                            break

                        now_utc = datetime.now(timezone.utc)
                        if static is not None:
                            self._store.update_static_info(
                                mmsi=static["mmsi"],
                                ship_name=static.get("ship_name"),
                                ship_type=static.get("ship_type"),
                                destination=static.get("destination"),
                            )
                        if report is not None:
                            if self._store.upsert_vessel(report):
                                last_message_utc = now_utc
                                self._store.set_stream_status(
                                    StreamStatus(
                                        state="live",
                                        available=True,
                                        message="Connected to AISstream.io real-time feed.",
                                        last_message_utc=last_message_utc,
                                    )
                                )

            except asyncio.CancelledError:
                break
            except (WebSocketException, OSError, asyncio.TimeoutError) as exc:
                exc_text = str(exc).lower()
                if "429" in exc_text or "handshake" in exc_text or "timeout" in exc_text:
                    rate_limited_or_timeout = True
                logger.warning("AISstream connection lost: %s", exc)
                self._store.set_stream_status(
                    StreamStatus(
                        state="unavailable",
                        available=False,
                        message="Live vessel data unavailable: upstream AIS stream disconnected. Reconnecting...",
                        last_message_utc=last_message_utc,
                    )
                )
                if not self._stop_event.is_set():
                    if rate_limited_or_timeout:
                        backoff = max(backoff, 20.0)
                    delay = min(backoff + random.uniform(0.5, 2.5), max_backoff)
                    backoff = min(backoff * 2.0, max_backoff)
                    await asyncio.sleep(delay)
            except Exception as exc:
                logger.exception("Unexpected error in AISstream loop: %s", exc)
                self._store.set_stream_status(
                    StreamStatus(
                        state="unavailable",
                        available=False,
                        message="Live vessel data unavailable due to stream error.",
                        last_message_utc=last_message_utc,
                    )
                )
                if not self._stop_event.is_set():
                    delay = min(backoff + random.uniform(0.5, 2.5), max_backoff)
                    backoff = min(backoff * 2.0, max_backoff)
                    await asyncio.sleep(delay)
