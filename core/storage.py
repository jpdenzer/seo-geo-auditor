"""SQLite storage: audit history, raw provider responses, and a response cache."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import zlib
from pathlib import Path
from typing import Any

from core.config import ROOT, redact
from core.net import Response

SCHEMA = """
CREATE TABLE IF NOT EXISTS audits (
    id INTEGER PRIMARY KEY, host TEXT NOT NULL, url TEXT NOT NULL,
    created_at TEXT NOT NULL, overall REAL, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS audits_host ON audits (host, created_at);
CREATE TABLE IF NOT EXISTS provider_responses (
    id INTEGER PRIMARY KEY, audit_id INTEGER NOT NULL REFERENCES audits (id) ON DELETE CASCADE,
    kind TEXT NOT NULL, provider TEXT NOT NULL, model TEXT, query TEXT NOT NULL,
    requested_at TEXT NOT NULL, source_urls TEXT NOT NULL, raw TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, expires REAL NOT NULL, value BLOB NOT NULL);
"""


class Storage:
    def __init__(self, config: dict, path: str | Path | None = None):
        self.path = Path(path) if path else ROOT / config["storage"]["database"]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(SCHEMA)
            db.execute("DELETE FROM cache WHERE expires < ?", (time.time(),))

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15)
        db.execute("PRAGMA foreign_keys = ON")
        db.row_factory = sqlite3.Row
        return db

    def save_audit(self, audit: dict[str, Any], raw_responses: list[dict]) -> int:
        audit = redact(audit)
        db = self._connect()
        try:
            with db:
                cursor = db.execute(
                    "INSERT INTO audits (host, url, created_at, overall, payload) VALUES (?,?,?,?,?)",
                    (audit["host"], audit["url"], audit["created_at"],
                     audit["scores"]["overall"], json.dumps(audit)))
                for item in redact(raw_responses):
                    db.execute(
                        "INSERT INTO provider_responses (audit_id, kind, provider, model, query,"
                        " requested_at, source_urls, raw) VALUES (?,?,?,?,?,?,?,?)",
                        (cursor.lastrowid, item["kind"], item["provider"], item.get("model"),
                         item["query"], item["requested_at"], json.dumps(item["source_urls"]),
                         json.dumps(item["raw"])))
            return cursor.lastrowid
        finally:
            db.close()

    def _query(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        db = self._connect()
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def list_audits(self, host: str | None = None) -> list[dict]:
        where, args = ("WHERE host = ?", (host,)) if host else ("", ())
        rows = self._query(
            f"SELECT id, host, url, created_at, overall FROM audits {where} ORDER BY id DESC", args)
        return [dict(row) for row in rows]

    def load_audit(self, audit_id: int) -> dict | None:
        rows = self._query("SELECT payload FROM audits WHERE id = ?", (audit_id,))
        return {**json.loads(rows[0]["payload"]), "id": audit_id} if rows else None

    def raw_responses(self, audit_id: int) -> list[dict]:
        rows = self._query("SELECT * FROM provider_responses WHERE audit_id = ? ORDER BY id", (audit_id,))
        return [{**dict(r), "source_urls": json.loads(r["source_urls"]), "raw": json.loads(r["raw"])}
                for r in rows]


class Cache:
    """Short-lived cache for crawled pages and API responses."""

    def __init__(self, storage: Storage, ttl: float, read: bool = True):
        self.storage, self.ttl, self.read = storage, ttl, read

    @staticmethod
    def _hash(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()

    def get(self, key: str) -> Any:
        if not self.read:
            return None
        rows = self.storage._query("SELECT value FROM cache WHERE key = ? AND expires > ?",
                                   (self._hash(key), time.time()))
        return json.loads(zlib.decompress(rows[0]["value"])) if rows else None

    def put(self, key: str, value: Any) -> None:
        blob = zlib.compress(json.dumps(value).encode())
        db = self.storage._connect()
        try:
            with db:
                db.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?)",
                           (self._hash(key), time.time() + self.ttl, blob))
        finally:
            db.close()

    def get_response(self, key: str) -> Response | None:
        data = self.get("http " + key)
        if not data:
            return None
        data["body"] = data["body"].encode("latin-1")
        data["chain"] = [tuple(hop) for hop in data["chain"]]
        return Response(**{**data, "from_cache": True})

    def put_response(self, key: str, response: Response) -> None:
        if response.status >= 500 or response.status == 429:
            return  # probably temporary
        self.put("http " + key, {**vars(response), "body": response.body.decode("latin-1")})
