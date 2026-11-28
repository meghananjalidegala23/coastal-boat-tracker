"""Tests for AISstream JSON envelope parsing and sentinel sanitization."""

from datetime import datetime, timezone
from backend.app.ais_client import parse_ais_timestamp, parse_aisstream_envelope


def test_parse_ais_timestamp_nanoseconds():
    dt = parse_ais_timestamp("2026-11-28 09:21:31.781972101 +0000 UTC")
    assert dt == datetime(2026, 11, 28, 9, 21, 31, 781972, tzinfo=timezone.utc)


def test_parse_position_report_valid():
    envelope = {
        "MessageType": "PositionReport",
        "MetaData": {
            "MMSI": 419001234,
            "MMSI_String": "419001234",
            "ShipName": "SAGAR KANYA@@@@@",
            "latitude": 17.685,
            "longitude": 83.312,
            "time_utc": "2026-11-28 10:00:00.123456 +0000 UTC",
        },
        "Message": {
            "PositionReport": {
                "UserID": 419001234,
                "Latitude": 17.6852,
                "Longitude": 83.3125,
                "Sog": 11.4,
                "Cog": 145.2,
                "TrueHeading": 146,
                "NavigationalStatus": 0,
            }
        },
    }
    report, static, err = parse_aisstream_envelope(envelope)
    assert err is None
    assert static is None
    assert report is not None
    assert report.mmsi == "419001234"
    assert report.ship_name == "SAGAR KANYA"
    assert report.latitude == 17.6852
    assert report.longitude == 83.3125
    assert report.sog == 11.4
    assert report.cog == 145.2
    assert report.true_heading == 146


def test_parse_class_b_sanitizes_unavailable_sentinels():
    envelope = {
        "MessageType": "StandardClassBPositionReport",
        "MetaData": {
            "MMSI": 419555111,
            "ShipName": "@@@@",
            "time_utc": "2026-11-28 10:05:00 +0000 UTC",
        },
        "Message": {
            "StandardClassBPositionReport": {
                "UserID": 419555111,
                "Latitude": 13.0827,
                "Longitude": 80.3207,
                "Sog": 102.3,  # AIS sentinel: not available
                "Cog": 360.0,  # AIS sentinel: not available
                "TrueHeading": 511,  # AIS sentinel: not available
            }
        },
    }
    report, _, err = parse_aisstream_envelope(envelope)
    assert err is None
    assert report is not None
    assert report.ship_name is None
    assert report.sog is None
    assert report.cog is None
    assert report.true_heading is None


def test_parse_rejects_invalid_ais_coordinates():
    envelope = {
        "MessageType": "PositionReport",
        "MetaData": {"MMSI": 419000999},
        "Message": {
            "PositionReport": {
                "UserID": 419000999,
                "Latitude": 91.0,
                "Longitude": 181.0,
            }
        },
    }
    report, _, err = parse_aisstream_envelope(envelope)
    assert report is None
    assert err is None


def test_parse_error_frame():
    report, static, err = parse_aisstream_envelope({"error": "ApiKey is not valid"})
    assert report is None
    assert static is None
    assert err == "ApiKey is not valid"
