from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from typing import Any, Dict, List, Optional

import numpy as np
import pymongo
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import GEOSPHERE

from backend.config import settings


class MongoDBManager:
    def __init__(self, sqlite_path: str = "data/citizen_reports_store.db"):
        self.client: Optional[AsyncIOMotorClient] = None
        self.db = None
        self.is_connected = False
        self.sqlite_path = sqlite_path
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(self.sqlite_path) or "data", exist_ok=True)
        self._init_sqlite()

    def _connect_sqlite(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.sqlite_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_sqlite(self) -> None:
        with self._lock, self._connect_sqlite() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS citizen_reports (
                    report_id TEXT PRIMARY KEY,
                    device_report_id TEXT UNIQUE,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    client_timestamp TEXT,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    async def connect(self) -> None:
        try:
            self.client = AsyncIOMotorClient(
                settings.MONGODB_URL,
                serverSelectionTimeoutMS=2000,
            )
            await self.client.admin.command("ping")
            self.db = self.client[settings.MONGODB_DB_NAME]
            self.is_connected = True
            collection = self.db[settings.CITIZEN_REPORTS_COLLECTION]
            await collection.create_index([("location", GEOSPHERE)])
            await collection.create_index([("device_report_id", pymongo.ASCENDING)], unique=True, sparse=True)
            await collection.create_index([("device_id", pymongo.ASCENDING), ("client_timestamp", pymongo.ASCENDING)])
            await collection.create_index([("client_timestamp", pymongo.ASCENDING)])
        except Exception:
            self.is_connected = False

    async def insert_citizen_report(self, report_doc: Dict[str, Any]) -> str:
        if "location" not in report_doc and "latitude" in report_doc and "longitude" in report_doc:
            report_doc["location"] = {
                "type": "Point",
                "coordinates": [float(report_doc["longitude"]), float(report_doc["latitude"])],
            }

        if self.is_connected and self.db is not None:
            res = await self.db[settings.CITIZEN_REPORTS_COLLECTION].insert_one(report_doc)
            return str(res.inserted_id)

        report_id = str(report_doc.get("_id") or uuid.uuid4())
        report_doc["_id"] = report_id
        lat = float(report_doc.get("latitude", report_doc.get("location", {}).get("coordinates", [0, 0])[1]))
        lon = float(report_doc.get("longitude", report_doc.get("location", {}).get("coordinates", [0, 0])[0]))
        device_report_id = report_doc.get("device_report_id")
        client_ts = str(report_doc.get("client_timestamp") or report_doc.get("timestamp") or "")
        with self._lock, self._connect_sqlite() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO citizen_reports(report_id, device_report_id, latitude, longitude, client_timestamp, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (report_id, device_report_id, lat, lon, client_ts, json.dumps(report_doc, default=str)),
            )
            conn.commit()
        return report_id

    async def query_nearby_reports(
        self,
        lat: float,
        lon: float,
        radius_km: float = 15.0,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        radius_meters = radius_km * 1000.0
        if self.is_connected and self.db is not None:
            query = {
                "location": {
                    "$near": {
                        "$geometry": {"type": "Point", "coordinates": [lon, lat]},
                        "$maxDistance": radius_meters,
                    }
                }
            }
            cursor = self.db[settings.CITIZEN_REPORTS_COLLECTION].find(query).limit(limit)
            reports = []
            async for doc in cursor:
                doc["_id"] = str(doc["_id"])
                reports.append(doc)
            return reports

        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute("SELECT payload_json FROM citizen_reports").fetchall()

        nearby: List[Dict[str, Any]] = []
        for row in rows:
            item = json.loads(row["payload_json"])
            coords = item.get("location", {}).get("coordinates", [item.get("longitude", 0), item.get("latitude", 0)])
            item_lon, item_lat = float(coords[0]), float(coords[1])
            dlat = np.radians(item_lat - lat)
            dlon = np.radians(item_lon - lon)
            a = np.sin(dlat / 2) ** 2 + np.cos(np.radians(lat)) * np.cos(np.radians(item_lat)) * np.sin(dlon / 2) ** 2
            dist = 6371.0 * (2 * np.arctan2(np.sqrt(a), np.sqrt(1 - a)))
            if dist <= radius_km:
                item["distance_km"] = round(float(dist), 2)
                nearby.append(item)

        nearby.sort(key=lambda x: x.get("distance_km", 0.0))
        return nearby[:limit]

    async def bulk_upsert_citizen_reports(self, reports: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not reports:
            return {
                "total_received": 0,
                "upserted_count": 0,
                "modified_count": 0,
                "matched_count": 0,
                "storage_backend": "MongoDB Cluster" if self.is_connected else "SQLite Persistent Store",
            }

        operations = []
        for r in reports:
            if "location" not in r and "latitude" in r and "longitude" in r:
                r["location"] = {
                    "type": "Point",
                    "coordinates": [float(r["longitude"]), float(r["latitude"])],
                }
            device_report_id = r.get("device_report_id")
            if not device_report_id:
                dev = r.get("device_id", "dev_unknown")
                ts = r.get("client_timestamp", "ts_unknown")
                device_report_id = f"{dev}_{ts}"
                r["device_report_id"] = device_report_id
            operations.append(pymongo.UpdateOne({"device_report_id": device_report_id}, {"$set": r}, upsert=True))

        if self.is_connected and self.db is not None:
            collection = self.db[settings.CITIZEN_REPORTS_COLLECTION]
            result = await collection.bulk_write(operations, ordered=False)
            return {
                "total_received": len(reports),
                "upserted_count": result.upserted_count,
                "modified_count": result.modified_count,
                "matched_count": result.matched_count,
                "storage_backend": "MongoDB Cluster (Bulk Write)",
            }

        upserted = 0
        modified = 0
        with self._lock, self._connect_sqlite() as conn:
            for r in reports:
                d_id = r["device_report_id"]
                existing = conn.execute(
                    "SELECT report_id FROM citizen_reports WHERE device_report_id = ?",
                    (d_id,),
                ).fetchone()
                rid = str(existing["report_id"]) if existing else str(r.get("_id") or uuid.uuid4())
                r["_id"] = rid
                lat = float(r.get("latitude", r.get("location", {}).get("coordinates", [0, 0])[1]))
                lon = float(r.get("longitude", r.get("location", {}).get("coordinates", [0, 0])[0]))
                ts = str(r.get("client_timestamp", ""))
                conn.execute(
                    """
                    INSERT OR REPLACE INTO citizen_reports(report_id, device_report_id, latitude, longitude, client_timestamp, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (rid, d_id, lat, lon, ts, json.dumps(r, default=str)),
                )
                if existing:
                    modified += 1
                else:
                    upserted += 1
            conn.commit()

        return {
            "total_received": len(reports),
            "upserted_count": upserted,
            "modified_count": modified,
            "matched_count": modified,
            "storage_backend": "SQLite Persistent Store",
        }

    async def get_chronological_reports(self, limit: int = 100) -> List[Dict[str, Any]]:
        if self.is_connected and self.db is not None:
            collection = self.db[settings.CITIZEN_REPORTS_COLLECTION]
            cursor = collection.find().sort("client_timestamp", pymongo.ASCENDING).limit(limit)
            reports = []
            async for doc in cursor:
                doc["_id"] = str(doc["_id"])
                reports.append(doc)
            return reports

        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM citizen_reports ORDER BY client_timestamp ASC LIMIT ?",
                (limit,),
            ).fetchall()
        return [json.loads(r["payload_json"]) for r in rows]


db_manager = MongoDBManager()


async def get_database() -> MongoDBManager:
    return db_manager
