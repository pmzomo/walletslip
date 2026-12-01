"""A small SQLite cache for public data: finalized transactions and price history.

It never holds names, labels or statements."""
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, path: str = ':memory:'):
        if path != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute('CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT NOT NULL, '
                         'expires REAL NOT NULL)')
        self._db.commit()

    def get(self, key: str) -> Any | None:
        with self._lock:
            row = self._db.execute('SELECT value, expires FROM cache WHERE key = ?', (key,)).fetchone()
        if row is None or row[1] <= time.time():
            return None
        return json.loads(row[0])

    def put(self, key: str, value: Any, seconds: float) -> None:
        with self._lock:
            self._db.execute('INSERT OR REPLACE INTO cache (key, value, expires) VALUES (?, ?, ?)',
                             (key, json.dumps(value, separators=(',', ':')), time.time() + seconds))
            self._db.commit()

    def prune(self) -> int:
        with self._lock:
            count = self._db.execute('DELETE FROM cache WHERE expires <= ?', (time.time(),)).rowcount
            self._db.commit()
        return count
