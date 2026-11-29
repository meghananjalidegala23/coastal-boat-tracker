from __future__ import annotations

import asyncio
import json
import logging
import random
from datetime import datetime, timezone
from typing import Any, Optional

import websockets

from .config import Settings
from .models import StreamStatus
from .store import VesselStore

try:
    from .parser import parse_aisstream_envelope as _external_parse_aisstream_envelope
except ImportError:
    _external_parse_aisstream_envelope = None

logger = logging.getLogger(__name__)


def _fallback_parse_aisstream_envelope(
    envelope: dict[str, Any],
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[str]]:
    if "error" in envelope and envelope["error"]:
        return None, None, str(envelope["error"])

    message_type = envelope.get("MessageType") or envelope.get("message_type")
    meta = envelope.get("MetaData") or envelope.get("metadata") or {}
    message = envelope.get("Message") or envelope.get("message") or {}

    if not isinstance(meta, dict):
        meta = {}
    if not isinstance(message, dict):
        message = {}

    mmsi = meta.get("MMSI") or meta.get("mmsi")
    if mmsi is None and isinstance(message, dict):
        for payload in message.values():
            if isinstance(payload, dict) and payload.get("UserID") is not None:
                mmsi = payload.get("UserID")
                break

    if mmsi is None:
        return None, None, None

    mmsi_str = str(mmsi).strip()
    ship_name = (meta.get("ShipName") or meta.get("ship_name") or "").strip() or None

    report: Optional[dict[str, Any]] = None
    static: Optional[dict[str, Any]] = None

    pos_payload: Optional[dict[str, Any]] = None
    for key in (
        "PositionReport",
        "StandardClassBPositionReport",
        "ExtendedClassBPositionReport",
    ):
        if isinstance(message.get(key), dict):
            pos_payload = message[key]
            break

    if pos_payload is not None:
        lat = pos_payload.get("Latitude", meta.get("latitude", meta.get("Lat")))
        lon = pos_payload.get("Longitude", meta.get("longitude", meta.get("Lng")))
        if lat is not None and lon is not None:
            report = {
                "mmsi": mmsi_str,
                "ship_name": ship_name,
                "latitude": float(lat),
                "longitude": float(lon),
                "sog": pos_payload.get("Sog"),
                "cog": pos_payload.get("Cog"),
                "heading": pos_payload.get("TrueHeading"),
                "nav_status": pos_payload.get("NavigationalStatus"),
                "message_type": message_type,
                "timestamp_utc": meta.get("time_utc"),
            }

    static_payload = message.get("ShipStaticData")
    if isinstance(static_payload, dict):
        raw_name = (static_payload.get("Name") or ship_name or "").strip() or None
        raw_dest = (static_payload.get("Destination") or "").strip() or None
        static = {
            "mmsi": mmsi_str,
            "ship_name": raw_name,
            "ship_type": static_payload.get("Type"),
            "destination": raw_dest,
        }
    elif ship_name is not None:
        static = {
            "mmsi": mmsi_str,
            "ship_name": ship_name,
            "ship_type": None,
            "destination": None,
        }

    return report, static, None


def parse_aisstream_envelope(
    envelope: dict[str, Any],
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[str]]:
    if _external_parse_aisstream_envelope is not None:
        return _external_parse_aisstream_envelope(envelope)
    return _fallback_parse_aisstream_envelope(envelope)


class AISStreamClient:
    def __init__(self, settings: Settings, store: VesselStore) -> None:
        self._settings = settings
        self._store = store
        self._stop_event = asyncio.Event()
        self._resubscribe_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="aisstream-client")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def request_resubscribe(self) -> None:
        self._resubscribe_event.set()

    def _build_subscription_payload(self) -> dict[str, Any]:
        bounding_boxes = self._store.get_bounding_boxes()
        if not bounding_boxes:
            bounding_boxes = [[[-90.0, -180.0], [90.0, 180.0]]]

        return {
            "APIKey": self._settings.aisstream_api_key,
            "BoundingBoxes": bounding_boxes,
            "FilterMessageTypes": [
                "PositionReport",
                "ShipStaticData",
                "StandardClassBPositionReport",
                "ExtendedClassBPositionReport",
            ],
        }

    async def _run_loop(self) -> None:
        base_backoff = 5.0
        backoff = base_backoff
        max_backoff = 120.0
        last_message_utc: Optional[datetime] = None

        while not self._stop_event.is_set():
            self._resubscribe_event.clear()

            connected_at: Optional[float] = None
            resubscribe = False
            upstream_error: Optional[str] = None
            rate_limited_or_timeout = False

            self._store.set_stream_status(
                StreamStatus(
                    state="connecting",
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
                    connected_at = asyncio.get_running_loop().time()

                    payload = self._build_subscription_payload()
                    await ws.send(json.dumps(payload))

                    logger.info(
                        "AISstream WebSocket connected; subscription sent "
                        "(mode=%s, boxes=%d)",
                        self._settings.aisstream_subscription_mode,
                        len(payload["BoundingBoxes"]),
                    )

                    self._store.set_stream_status(
                        StreamStatus(
                            state="connecting",
                            available=False,
                            message=(
                                "AISstream connected; waiting for vessel "
                                "position reports..."
                            ),
                            last_message_utc=last_message_utc,
                        )
                    )

                    while not self._stop_event.is_set():
                        if self._resubscribe_event.is_set():
                            await asyncio.sleep(2.0)
                            self._resubscribe_event.clear()

                            logger.info(
                                "Watched areas changed; reconnecting "
                                "to refresh AIS subscription"
                            )

                            resubscribe = True
                            break

                        try:
                            raw_msg = await asyncio.wait_for(
                                ws.recv(),
                                timeout=15.0,
                            )
                        except asyncio.TimeoutError:
                            continue

                        if isinstance(raw_msg, bytes):
                            raw_msg = raw_msg.decode("utf-8", errors="replace")

                        try:
                            envelope = json.loads(raw_msg)
                        except json.JSONDecodeError:
                            logger.warning(
                                "Ignoring invalid JSON received from AISstream"
                            )
                            continue

                        if not isinstance(envelope, dict):
                            continue

                        report, static, err = parse_aisstream_envelope(envelope)

                        if err:
                            upstream_error = err
                            logger.error(
                                "AISstream returned an error frame: %s",
                                err,
                            )

                            self._store.set_stream_status(
                                StreamStatus(
                                    state="unavailable",
                                    available=False,
                                    message=(
                                        "AISstream rejected the subscription: "
                                        f"{err}"
                                    ),
                                    last_message_utc=last_message_utc,
                                )
                            )

                            await ws.close()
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
                                        message=(
                                            "Receiving live vessel "
                                            "positions from AISstream."
                                        ),
                                        last_message_utc=last_message_utc,
                                    )
                                )

            except asyncio.CancelledError:
                break

            except Exception as exc:
                exc_text = str(exc).lower()
                if "429" in exc_text or "handshake" in exc_text or "timeout" in exc_text:
                    rate_limited_or_timeout = True

                logger.warning(
                    "AISstream connection failed (%s): %s",
                    type(exc).__name__,
                    exc,
                )

                self._store.set_stream_status(
                    StreamStatus(
                        state="unavailable",
                        available=False,
                        message=(
                            "AISstream connection lost: "
                            f"{type(exc).__name__}: {exc}"
                        ),
                        last_message_utc=last_message_utc,
                    )
                )

            if self._stop_event.is_set():
                break

            if resubscribe:
                continue

            if connected_at is not None and not rate_limited_or_timeout:
                uptime = asyncio.get_running_loop().time() - connected_at
                if uptime >= 60:
                    backoff = base_backoff

            if rate_limited_or_timeout:
                backoff = max(backoff, 20.0)

            jitter = random.uniform(0.5, 2.5)
            delay = min(backoff + jitter, max_backoff)
            backoff = min(backoff * 2.0, max_backoff)

            if upstream_error:
                logger.warning(
                    "AISstream subscription error; retrying in %.1f seconds",
                    delay,
                )
            else:
                logger.info(
                    "AISstream reconnecting in %.1f seconds",
                    delay,
                )

            await asyncio.sleep(delay)
