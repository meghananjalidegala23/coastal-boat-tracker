"""Integration tests for FastAPI endpoints and WebSocket real-time streaming."""

from datetime import datetime, timezone
from fastapi.testclient import TestClient

from backend.app.ais_client import parse_aisstream_envelope
from backend.app.main import app, store
from backend.app.models import StreamStatus


def test_health_and_public_config_do_not_leak_secrets():
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["status"] == "ok"
        assert "stream_status" in hdata

        cfg = client.get("/api/config")
        assert cfg.status_code == 200
        cdata = cfg.json()
        assert "aisstream_api_key" not in cdata
        assert "database_url" not in cdata
        assert "defaultArea" in cdata

        index = client.get("/")
        assert index.status_code == 200
        assert "Coastal Boat Tracker" in index.text
        assert client.get("/config.js").status_code == 200
        assert client.get("/styles.css").status_code == 200
        assert client.get("/app.js").status_code == 200


def test_query_endpoint_and_websocket_subscribe():
    with TestClient(app) as client:
        store.set_stream_status(
            StreamStatus(
                state="unavailable",
                available=False,
                message="Live vessel data unavailable: test mode without AIS key.",
            )
        )
        res = client.post(
            "/api/vessels/query",
            json={
                "area_name": "Kakinada",
                "boundary": {
                    "type": "circle",
                    "center_lat": 16.9891,
                    "center_lon": 82.2475,
                    "radius_km": 25.0,
                },
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["area_name"] == "Kakinada"
        assert body["detected_count"] == 0
        assert body["stream_status"]["available"] is False

        with client.websocket_connect("/ws/vessels") as ws:
            ws.send_json(
                {
                    "type": "subscribe",
                    "area_name": "Bheemili",
                    "boundary": {
                        "type": "bbox",
                        "south": 17.8,
                        "west": 83.35,
                        "north": 18.0,
                        "east": 83.6,
                    },
                }
            )
            msg = ws.receive_json()
            assert msg["type"] == "snapshot"
            assert msg["payload"]["area_name"] == "Bheemili"
            assert msg["payload"]["detected_count"] == 0


def test_boat_count_from_parsed_ais_positions():
    with TestClient(app) as client:
        now = datetime.now(timezone.utc)
        # Simulate two valid AIS PositionReports inside Visakhapatnam (one updated twice)
        # and one outside in Chennai
        envelopes = [
            {
                "MessageType": "PositionReport",
                "MetaData": {"MMSI": 419100001, "ShipName": "VIZAG PILOT", "time_utc": now.isoformat()},
                "Message": {"PositionReport": {"UserID": 419100001, "Latitude": 17.68, "Longitude": 83.30, "Sog": 6.2}},
            },
            {
                "MessageType": "PositionReport",
                "MetaData": {"MMSI": 419100001, "ShipName": "VIZAG PILOT", "time_utc": now.isoformat()},
                "Message": {"PositionReport": {"UserID": 419100001, "Latitude": 17.69, "Longitude": 83.31, "Sog": 7.0}},
            },
            {
                "MessageType": "StandardClassBPositionReport",
                "MetaData": {"MMSI": 419100002, "ShipName": "BHEEMILI BOAT", "time_utc": now.isoformat()},
                "Message": {"StandardClassBPositionReport": {"UserID": 419100002, "Latitude": 17.88, "Longitude": 83.46, "Sog": 4.1}},
            },
            {
                "MessageType": "PositionReport",
                "MetaData": {"MMSI": 419100003, "ShipName": "CHENNAI VESSEL", "time_utc": now.isoformat()},
                "Message": {"PositionReport": {"UserID": 419100003, "Latitude": 13.09, "Longitude": 80.31, "Sog": 10.5}},
            },
        ]
        for env in envelopes:
            report, _, _ = parse_aisstream_envelope(env, now=now)
            assert report is not None
            store.upsert_vessel(report)

        res = client.post(
            "/api/vessels/query",
            json={
                "area_name": "Visakhapatnam Coast",
                "boundary": {
                    "type": "bbox",
                    "south": 17.50,
                    "west": 83.10,
                    "north": 17.95,
                    "east": 83.60,
                },
            },
        )
        assert res.status_code == 200
        payload = res.json()
        assert payload["detected_count"] == 2
        assert payload["valid_position_reports_total"] >= 3
        mmsis = {v["mmsi"] for v in payload["vessels"]}
        assert mmsis == {"419100001", "419100002"}
