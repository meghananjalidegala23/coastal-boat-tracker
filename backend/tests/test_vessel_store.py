"""Tests for VesselStore MMSI deduplication, TTL expiration, and SQLite persistence."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.app.database import VesselDatabase
from backend.app.models import BBoxBoundary, VesselReport
from backend.app.vessel_store import VesselStore


def _make_report(mmsi: str, lat: float, lon: float, age_sec: int = 0, name: str | None = None):
    now = datetime.now(timezone.utc) - timedelta(seconds=age_sec)
    return VesselReport(
        mmsi=mmsi,
        ship_name=name,
        latitude=lat,
        longitude=lon,
        sog=8.5,
        cog=90.0,
        true_heading=90,
        message_type="PositionReport",
        last_position_utc=now,
        updated_at=now,
    )


def test_deduplicates_mmsi_and_persists_to_sqlite(tmp_path: Path):
    db_file = tmp_path / "test_vessels.db"
    db = VesselDatabase(sqlite_path=str(db_file))
    db.initialize()
    store = VesselStore(db=db, ttl_seconds=600)

    # Same MMSI sends two updates: should keep latest position and count as 1 vessel
    assert store.upsert_vessel(_make_report("419111111", 17.65, 83.25, age_sec=20, name="COASTAL STAR"))
    assert store.upsert_vessel(_make_report("419111111", 17.69, 83.28, age_sec=5))
    # Outside Vizag box (Chennai)
    assert store.upsert_vessel(_make_report("419222222", 13.08, 80.32, age_sec=5, name="CHENNAI TUG"))
    # Expired vessel
    assert store.upsert_vessel(_make_report("419333333", 17.70, 83.30, age_sec=1200))

    vizag_box = BBoxBoundary(south=17.5, west=83.1, north=17.9, east=83.5)
    matched, total_valid = store.query(vizag_box)
    assert len(matched) == 1
    assert matched[0].mmsi == "419111111"
    assert matched[0].ship_name == "COASTAL STAR"
    assert matched[0].latitude == 17.69
    assert total_valid == 2

    # Flush to SQLite and hydrate into a fresh store
    saved = store.flush_to_db()
    assert saved >= 2
    db.close()

    db2 = VesselDatabase(sqlite_path=str(db_file))
    db2.initialize()
    store2 = VesselStore(db=db2, ttl_seconds=600)
    loaded = store2.load_from_db()
    assert loaded == 2
    matched2, _ = store2.query(vizag_box)
    assert len(matched2) == 1
    assert matched2[0].mmsi == "419111111"
    db2.close()
