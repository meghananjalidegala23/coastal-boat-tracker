"""Geographic validation, containment checks, and boundary conversions."""

import math
from typing import Optional, Sequence

from .models import AreaBoundary, BBoxBoundary, CircleBoundary, PolygonBoundary

EARTH_RADIUS_KM = 6371.0088


def is_valid_coordinate(lat: Optional[float], lon: Optional[float]) -> bool:
    """Validate that latitude and longitude represent a real Earth coordinate.

    Rejects None, NaN, Inf, out-of-range values, AIS 'not available' sentinel
    values (lat=91.0, lon=181.0), and (0.0, 0.0) uninitialized GPS coordinates.
    """
    if lat is None or lon is None:
        return False
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return False
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return False
    if abs(lat) < 1e-6 and abs(lon) < 1e-6:
        return False
    return True


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return EARTH_RADIUS_KM * c


def point_in_bbox(lat: float, lon: float, bbox: BBoxBoundary) -> bool:
    """Return True if (lat, lon) lies inside bbox (supports antimeridian crossing)."""
    if not (bbox.south <= lat <= bbox.north):
        return False
    if bbox.west <= bbox.east:
        return bbox.west <= lon <= bbox.east
    # Antimeridian wrap: [west, 180] U [-180, east]
    return lon >= bbox.west or lon <= bbox.east


def point_in_circle(lat: float, lon: float, circle: CircleBoundary) -> bool:
    """Return True if (lat, lon) lies within circle radius_km of center."""
    return haversine_km(lat, lon, circle.center_lat, circle.center_lon) <= circle.radius_km


def point_in_polygon(
    lat: float, lon: float, coordinates: Sequence[tuple[float, float]]
) -> bool:
    """Ray-casting point-in-polygon test using (lat, lon) vertices."""
    n = len(coordinates)
    if n < 3:
        return False

    inside = False
    j = n - 1
    for i in range(n):
        yi, xi = coordinates[i]
        yj, xj = coordinates[j]

        # Check exact vertex match
        if abs(lat - yi) < 1e-9 and abs(lon - xi) < 1e-9:
            return True

        intersects = ((yi > lat) != (yj > lat)) and (
            lon < (xj - xi) * (lat - yi) / ((yj - yi) if (yj - yi) != 0 else 1e-15) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def point_in_boundary(lat: float, lon: float, boundary: AreaBoundary) -> bool:
    """Check whether a valid coordinate falls inside any supported AreaBoundary."""
    if isinstance(boundary, BBoxBoundary):
        return point_in_bbox(lat, lon, boundary)
    if isinstance(boundary, CircleBoundary):
        return point_in_circle(lat, lon, boundary)
    if isinstance(boundary, PolygonBoundary):
        return point_in_polygon(lat, lon, boundary.coordinates)
    return False


def boundary_to_ais_bbox(boundary: AreaBoundary) -> list[list[float]]:
    """Convert any boundary into an AISstream [[south, west], [north, east]] box."""
    if isinstance(boundary, BBoxBoundary):
        # If antimeridian-crossing, widen safely around coastal view or clamp
        if boundary.west > boundary.east:
            return [[boundary.south, -180.0], [boundary.north, 180.0]]
        return [[boundary.south, boundary.west], [boundary.north, boundary.east]]

    if isinstance(boundary, CircleBoundary):
        lat_delta = boundary.radius_km / 110.574
        cos_lat = max(math.cos(math.radians(boundary.center_lat)), 0.01)
        lon_delta = boundary.radius_km / (111.320 * cos_lat)
        south = max(-90.0, boundary.center_lat - lat_delta)
        north = min(90.0, boundary.center_lat + lat_delta)
        west = max(-180.0, boundary.center_lon - lon_delta)
        east = min(180.0, boundary.center_lon + lon_delta)
        return [[south, west], [north, east]]

    if isinstance(boundary, PolygonBoundary):
        lats = [pt[0] for pt in boundary.coordinates]
        lons = [pt[1] for pt in boundary.coordinates]
        return [[min(lats), min(lons)], [max(lats), max(lons)]]

    return [[-90.0, -180.0], [90.0, 180.0]]
