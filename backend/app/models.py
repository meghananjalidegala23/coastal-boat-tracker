"""Pydantic schemas for boundaries, vessels, and live stream status."""

from datetime import datetime
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator, model_validator


class BBoxBoundary(BaseModel):
    """Rectangular geographic bounding box."""

    type: Literal["bbox"] = "bbox"
    south: float = Field(..., ge=-90.0, le=90.0)
    west: float = Field(..., ge=-180.0, le=180.0)
    north: float = Field(..., ge=-90.0, le=90.0)
    east: float = Field(..., ge=-180.0, le=180.0)

    @model_validator(mode="after")
    def validate_lat_order(self) -> "BBoxBoundary":
        if self.south > self.north:
            raise ValueError("south latitude must be <= north latitude")
        return self


class CircleBoundary(BaseModel):
    """Circular geographic boundary defined by center and radius in kilometers."""

    type: Literal["circle"] = "circle"
    center_lat: float = Field(..., ge=-90.0, le=90.0)
    center_lon: float = Field(..., ge=-180.0, le=180.0)
    radius_km: float = Field(..., gt=0.0, le=2000.0)


class PolygonBoundary(BaseModel):
    """Custom coastal polygon boundary defined by [lat, lon] vertices."""

    type: Literal["polygon"] = "polygon"
    coordinates: list[tuple[float, float]] = Field(..., min_length=3, max_length=500)

    @field_validator("coordinates")
    @classmethod
    def validate_coordinates(
        cls, coords: list[tuple[float, float]]
    ) -> list[tuple[float, float]]:
        for lat, lon in coords:
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                raise ValueError(f"Invalid polygon coordinate: ({lat}, {lon})")
        return coords


AreaBoundary = Annotated[
    Union[BBoxBoundary, CircleBoundary, PolygonBoundary],
    Field(discriminator="type"),
]


class VesselReport(BaseModel):
    """Latest validated real-time AIS report for a single unique vessel (MMSI)."""

    mmsi: str
    ship_name: Optional[str] = None
    latitude: float
    longitude: float
    sog: Optional[float] = None
    cog: Optional[float] = None
    true_heading: Optional[int] = None
    nav_status: Optional[int] = None
    ship_type: Optional[int] = None
    destination: Optional[str] = None
    message_type: str
    last_position_utc: datetime
    updated_at: datetime


class StreamStatus(BaseModel):
    """Current connection health of the upstream live AIS provider."""

    state: Literal["live", "connecting", "reconnecting", "unavailable"]
    available: bool
    provider: str = "AISstream.io"
    message: str
    last_message_utc: Optional[datetime] = None
    watched_boxes_count: int = 0


class VesselQueryRequest(BaseModel):
    """Request payload for querying/subscribing to a coastal area boundary."""

    area_name: str = Field(default="Selected Coastal Area", max_length=200)
    boundary: AreaBoundary


class VesselQueryResponse(BaseModel):
    """Real-time boat count and vessel list within a geographic boundary."""

    area_name: str
    boundary: Optional[AreaBoundary] = None
    detected_count: int
    valid_position_reports_total: int
    vessels: list[VesselReport]
    stream_status: StreamStatus
    last_updated_utc: datetime
    data_source: str = "AISstream.io real-time AIS WebSocket feed"
    limitations: str = (
        "AIS-based tracking detects only vessels actively transmitting AIS signals "
        "within coverage of the AISstream receiver network. Smaller boats or fishing "
        "craft without AIS transponders are not detected."
    )
