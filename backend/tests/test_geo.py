"""Tests for geographic validation, containment, and bounding box conversions."""

import math
from backend.app.geo import (
    boundary_to_ais_bbox,
    haversine_km,
    is_valid_coordinate,
    point_in_boundary,
)
from backend.app.models import BBoxBoundary, CircleBoundary, PolygonBoundary


def test_coordinate_validation():
    assert is_valid_coordinate(17.6868, 83.2185) is True
    assert is_valid_coordinate(91.0, 83.2185) is False  # AIS lat unavailable
    assert is_valid_coordinate(17.6868, 181.0) is False  # AIS lon unavailable
    assert is_valid_coordinate(0.0, 0.0) is False  # Uninitialized null island
    assert is_valid_coordinate(float("nan"), 80.0) is False
    assert is_valid_coordinate(None, 80.0) is False


def test_bbox_containment_standard_and_antimeridian():
    vizag_box = BBoxBoundary(south=17.5, west=83.1, north=17.9, east=83.5)
    assert point_in_boundary(17.7, 83.3, vizag_box) is True
    assert point_in_boundary(18.0, 83.3, vizag_box) is False

    # Antimeridian wrap around Fiji / 180 deg
    pacific_box = BBoxBoundary(south=-20.0, west=175.0, north=-15.0, east=-175.0)
    assert point_in_boundary(-17.0, 179.0, pacific_box) is True
    assert point_in_boundary(-17.0, -178.0, pacific_box) is True
    assert point_in_boundary(-17.0, 170.0, pacific_box) is False


def test_circle_containment():
    circle = CircleBoundary(center_lat=17.6868, center_lon=83.2185, radius_km=15.0)
    # Near Visakhapatnam harbor (~4 km away)
    assert point_in_boundary(17.68, 83.25, circle) is True
    # Kakinada (~130 km away)
    assert point_in_boundary(16.9891, 82.2475, circle) is False
    dist = haversine_km(17.6868, 83.2185, 16.9891, 82.2475)
    assert math.isclose(dist, 129.0, abs_tol=3.0)


def test_polygon_containment_and_ais_bbox():
    poly = PolygonBoundary(
        coordinates=[
            (17.6, 83.2),
            (17.6, 83.4),
            (17.8, 83.4),
            (17.8, 83.2),
        ]
    )
    assert point_in_boundary(17.7, 83.3, poly) is True
    assert point_in_boundary(17.9, 83.3, poly) is False
    assert boundary_to_ais_bbox(poly) == [[17.6, 83.2], [17.8, 83.4]]
