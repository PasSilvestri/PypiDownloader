import time
import json
import sqlite3
import asyncio
import threading
import logging
import os
from typing import Optional
from platformdirs import user_cache_dir

logger = logging.getLogger("pydl")

class LocalMetadataCache:
    """Provides a thread-safe, semi-persistent local disk cache with SQLite WAL mode.
    
    Holds a persistent connection to avoid per-operation open/close overhead (#24).
    PRAGMAs are set once at init time (#13). Falls back to in-memory with a WARNING (#14).
    """
    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            try:
                cache_dir = user_cache_dir(appname="pydl")
                os.makedirs(cache_dir, exist_ok=True)
                db_path = os.path.join(cache_dir, "pydl_cache.db")
            except Exception as e:
                logger.warning(f"Failed to create standard cache directory, falling back to local file: {e}")
                db_path = ".pydl_cache.db"
        self.db_path = db_path
        self.lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None

        try:
            self._conn = sqlite3.connect(db_path, timeout=10.0, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS index_cache (
                    package_key TEXT PRIMARY KEY,
                    files_json TEXT,
                    timestamp REAL
                )
            """)
        except Exception as e:
            # Issue #14: Log WARNING instead of DEBUG so operators notice cold-cache causes
            logger.warning(f"Disk cache initialization failed, falling back to in-memory cache: {e}")
            self.db_path = ":memory:"
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS index_cache (
                    package_key TEXT PRIMARY KEY,
                    files_json TEXT,
                    timestamp REAL
                )
            """)

    def _sync_get(self, package_name: str, ttl: float) -> Optional[list]:
        with self.lock:
            try:
                cursor = self._conn.execute(
                    "SELECT files_json, timestamp FROM index_cache WHERE package_key = ?",
                    (package_name.lower(),)
                )
                row = cursor.fetchone()
                if row:
                    files_json, timestamp = row
                    if time.time() - timestamp < ttl:
                        return json.loads(files_json)
            except sqlite3.Error as e:
                logger.debug(f"Cache read error for {package_name}: {e}")
            return None

    def _sync_set(self, package_name: str, files_list: list):
        with self.lock:
            try:
                self._conn.execute(
                    "INSERT OR REPLACE INTO index_cache (package_key, files_json, timestamp) VALUES (?, ?, ?)",
                    (package_name.lower(), json.dumps(files_list), time.time())
                )
                self._conn.commit()
            except sqlite3.Error as e:
                logger.debug(f"Cache write error for {package_name}: {e}")

    async def get(self, package_name: str, ttl: float = 86400.0) -> Optional[list]:
        return await asyncio.to_thread(self._sync_get, package_name, ttl)

    async def set(self, package_name: str, files_list: list):
        await asyncio.to_thread(self._sync_set, package_name, files_list)

    def close(self):
        """Close the persistent connection."""
        if self._conn:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
