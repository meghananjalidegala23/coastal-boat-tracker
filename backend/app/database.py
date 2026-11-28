"""Database persistence layer supporting PostgreSQL and SQLite fallback."""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from .models import VesselReport

logger = logging.getLogger(__name__)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class VesselDatabase:
    """Persists latest valid vessel positions in PostgreSQL or SQLite."""

    def __init__(self, database_url: str = "", sqlite_path: str = "coastal_boats.db") -> None:
        raw_url = database_url.strip()
        if raw_url.startswith("postgres://"):
            raw_url = "postgresql://" + raw_url[len("postgres://") :]
        self._database_url = raw_url
        self._sqlite_path = sqlite_path
        self._is_postgres = self._database_url.startswith("postgresql://")
        self._lock = threading.Lock()
        self._pg_conn = None
        self._sqlite_conn: Optional[sqlite3.Connection] = None

    @property
    def backend_name(self) -> str:
        return "PostgreSQL" if self._is_postgres else "SQLite"

    def _connect_pg(self):
        import psycopg

        return psycopg.connect(self._database_url, autocommit=True)

    def _ensure_pg_conn(self) -> None:
        if self._pg_conn is None or self._pg_conn.closed:
            self._pg_conn = self._connect_pg()

    def _run_pg(self, fn):
        import psycopg

        self._ensure_pg_conn()
        try:
            return fn(self._pg_conn)
        except psycopg.OperationalError:
            try:
                if self._pg_conn is not None:
                    self._pg_conn.close()
            except Exception:
                pass
            self._pg_conn = self._connect_pg()
            return fn(self._pg_conn)

    def initialize(self) -> None:
        """Open connection and create schema if needed."""
        with self._lock:
            if self._is_postgres:
                self._pg_conn = self._connect_pg()
                with self._pg_conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS vessels (
                            mmsi VARCHAR(16) PRIMARY KEY,
                            ship_name TEXT,
                            latitude DOUBLE PRECISION NOT NULL,
                            longitude DOUBLE PRECISION NOT NULL,
                            sog DOUBLE PRECISION,
                            cog DOUBLE PRECISION,
                            true_heading INTEGER,
                            nav_status INTEGER,
                            ship_type INTEGER,
                            destination TEXT,
                            message_type TEXT NOT NULL,
                            last_position_utc TIMESTAMPTZ NOT NULL,
                            updated_at TIMESTAMPTZ NOT NULL
                        )
                        """
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS idx_vessels_updated_at ON vessels (updated_at)"
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS idx_vessels_coords ON vessels (latitude, longitude)"
                    )
                logger.info("Initialized PostgreSQL vessel storage")
            else:
                db_file = Path(self._sqlite_path)
                db_file.parent.mkdir(parents=True, exist_ok=True)
                self._sqlite_conn = sqlite3.connect(
                    str(db_file), check_same_thread=False
                )
                self._sqlite_conn.row_factory = sqlite3.Row
                with self._sqlite_conn:
                    self._sqlite_conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS vessels (
                            mmsi TEXT PRIMARY KEY,
                            ship_name TEXT,
                            latitude REAL NOT NULL,
                            longitude REAL NOT NULL,
                            sog REAL,
                            cog REAL,
                            true_heading INTEGER,
                            nav_status INTEGER,
                            ship_type INTEGER,
                            destination TEXT,
                            message_type TEXT NOT NULL,
                            last_position_utc TEXT NOT NULL,
                            updated_at TEXT NOT NULL
                        )
                        """
                    )
                    self._sqlite_conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_vessels_updated_at ON vessels (updated_at)"
                    )
                    self._sqlite_conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_vessels_coords ON vessels (latitude, longitude)"
                    )
                logger.info("Initialized SQLite vessel storage at %s", db_file)

    def upsert_many(self, vessels: Iterable[VesselReport]) -> int:
        """Insert or update a batch of vessel reports keyed by unique MMSI."""
        items = list(vessels)
        if not items:
            return 0

        with self._lock:
            if self._is_postgres:
                sql = """
                    INSERT INTO vessels (
                        mmsi, ship_name, latitude, longitude, sog, cog, true_heading,
                        nav_status, ship_type, destination, message_type,
                        last_position_utc, updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    ON CONFLICT (mmsi) DO UPDATE SET
                        ship_name = COALESCE(EXCLUDED.ship_name, vessels.ship_name),
                        latitude = EXCLUDED.latitude,
                        longitude = EXCLUDED.longitude,
                        sog = EXCLUDED.sog,
                        cog = EXCLUDED.cog,
                        true_heading = EXCLUDED.true_heading,
                        nav_status = EXCLUDED.nav_status,
                        ship_type = COALESCE(EXCLUDED.ship_type, vessels.ship_type),
                        destination = COALESCE(EXCLUDED.destination, vessels.destination),
                        message_type = EXCLUDED.message_type,
                        last_position_utc = EXCLUDED.last_position_utc,
                        updated_at = EXCLUDED.updated_at
                """
                rows = [
                    (
                        v.mmsi,
                        v.ship_name,
                        v.latitude,
                        v.longitude,
                        v.sog,
                        v.cog,
                        v.true_heading,
                        v.nav_status,
                        v.ship_type,
                        v.destination,
                        v.message_type,
                        _ensure_utc(v.last_position_utc),
                        _ensure_utc(v.updated_at),
                    )
                    for v in items
                ]

                def _exec(conn):
                    with conn.cursor() as cur:
                        cur.executemany(sql, rows)
                    return len(rows)

                return self._run_pg(_exec)

            if self._sqlite_conn is not None:
                sql = """
                    INSERT INTO vessels (
                        mmsi, ship_name, latitude, longitude, sog, cog, true_heading,
                        nav_status, ship_type, destination, message_type,
                        last_position_utc, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (mmsi) DO UPDATE SET
                        ship_name = COALESCE(excluded.ship_name, vessels.ship_name),
                        latitude = excluded.latitude,
                        longitude = excluded.longitude,
                        sog = excluded.sog,
                        cog = excluded.cog,
                        true_heading = excluded.true_heading,
                        nav_status = excluded.nav_status,
                        ship_type = COALESCE(excluded.ship_type, vessels.ship_type),
                        destination = COALESCE(excluded.destination, vessels.destination),
                        message_type = excluded.message_type,
                        last_position_utc = excluded.last_position_utc,
                        updated_at = excluded.updated_at
                """
                rows = [
                    (
                        v.mmsi,
                        v.ship_name,
                        v.latitude,
                        v.longitude,
                        v.sog,
                        v.cog,
                        v.true_heading,
                        v.nav_status,
                        v.ship_type,
                        v.destination,
                        v.message_type,
                        _ensure_utc(v.last_position_utc).isoformat(),
                        _ensure_utc(v.updated_at).isoformat(),
                    )
                    for v in items
                ]
                with self._sqlite_conn:
                    self._sqlite_conn.executemany(sql, rows)
                return len(rows)

        return 0

    def load_recent(self, cutoff_utc: datetime) -> list[VesselReport]:
        """Load vessels whose updated_at >= cutoff_utc."""
        cutoff = _ensure_utc(cutoff_utc)
        results: list[VesselReport] = []

        with self._lock:
            if self._is_postgres:
                def _query(conn):
                    out = []
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            SELECT mmsi, ship_name, latitude, longitude, sog, cog,
                                   true_heading, nav_status, ship_type, destination,
                                   message_type, last_position_utc, updated_at
                            FROM vessels
                            WHERE updated_at >= %s
                            """,
                            (cutoff,),
                        )
                        for row in cur.fetchall():
                            out.append(
                                VesselReport(
                                    mmsi=row[0],
                                    ship_name=row[1],
                                    latitude=row[2],
                                    longitude=row[3],
                                    sog=row[4],
                                    cog=row[5],
                                    true_heading=row[6],
                                    nav_status=row[7],
                                    ship_type=row[8],
                                    destination=row[9],
                                    message_type=row[10],
                                    last_position_utc=_ensure_utc(row[11]),
                                    updated_at=_ensure_utc(row[12]),
                                )
                            )
                    return out

                results.extend(self._run_pg(_query))
            elif self._sqlite_conn is not None:
                cur = self._sqlite_conn.execute(
                    """
                    SELECT mmsi, ship_name, latitude, longitude, sog, cog,
                           true_heading, nav_status, ship_type, destination,
                           message_type, last_position_utc, updated_at
                    FROM vessels
                    WHERE updated_at >= ?
                    """,
                    (cutoff.isoformat(),),
                )
                for row in cur.fetchall():
                    results.append(
                        VesselReport(
                            mmsi=row["mmsi"],
                            ship_name=row["ship_name"],
                            latitude=row["latitude"],
                            longitude=row["longitude"],
                            sog=row["sog"],
                            cog=row["cog"],
                            true_heading=row["true_heading"],
                            nav_status=row["nav_status"],
                            ship_type=row["ship_type"],
                            destination=row["destination"],
                            message_type=row["message_type"],
                            last_position_utc=_ensure_utc(
                                datetime.fromisoformat(row["last_position_utc"])
                            ),
                            updated_at=_ensure_utc(
                                datetime.fromisoformat(row["updated_at"])
                            ),
                        )
                    )

        return results

    def prune_stale(self, cutoff_utc: datetime) -> int:
        """Delete vessel rows older than cutoff_utc."""
        cutoff = _ensure_utc(cutoff_utc)
        with self._lock:
            if self._is_postgres:
                def _prune(conn):
                    with conn.cursor() as cur:
                        cur.execute("DELETE FROM vessels WHERE updated_at < %s", (cutoff,))
                        return cur.rowcount or 0

                return self._run_pg(_prune)
            if self._sqlite_conn is not None:
                with self._sqlite_conn:
                    cur = self._sqlite_conn.execute(
                        "DELETE FROM vessels WHERE updated_at < ?",
                        (cutoff.isoformat(),),
                    )
                    return cur.rowcount or 0
        return 0

    def close(self) -> None:
        with self._lock:
            if self._pg_conn is not None:
                self._pg_conn.close()
                self._pg_conn = None
            if self._sqlite_conn is not None:
                self._sqlite_conn.close()
                self._sqlite_conn = None
