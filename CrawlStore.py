import os
import sqlite3
import threading
from urllib.parse import urlparse
from typing import Any, Dict, List, Optional

from CrawlFramework import get_crawl_dir

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    script TEXT NOT NULL,
    spider TEXT,
    status TEXT NOT NULL,
    trigger TEXT DEFAULT 'manual',
    params TEXT,
    started_at TEXT,
    finished_at TEXT,
    request_count INTEGER DEFAULT 0,
    result_count INTEGER DEFAULT 0,
    error TEXT,
    log_file TEXT
);
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    script TEXT NOT NULL,
    url TEXT,
    data TEXT,
    kind TEXT DEFAULT 'data',
    created_at TEXT,
    UNIQUE(task_id, url, data)
);
CREATE TABLE IF NOT EXISTS cookies (
    domain TEXT NOT NULL,
    name TEXT NOT NULL,
    value TEXT,
    path TEXT DEFAULT '/',
    expires TEXT,
    updated_at TEXT,
    PRIMARY KEY (domain, name, path)
);
CREATE TABLE IF NOT EXISTS schedules (
    script TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    interval_secs INTEGER DEFAULT 0,
    time_of_day TEXT DEFAULT '03:00',
    weekdays TEXT DEFAULT '1,2,3,4,5,6,7',
    cron TEXT DEFAULT '',
    params TEXT,
    enabled INTEGER DEFAULT 1,
    next_run TEXT,
    last_run TEXT
);
CREATE TABLE IF NOT EXISTS saved_params (
    script TEXT PRIMARY KEY,
    params TEXT
);
"""


class CrawlStore:
    _lock = threading.Lock()

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or os.path.join(get_crawl_dir(), "crawl.db")
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self) -> None:
        with CrawlStore._lock:
            con = self._conn()
            try:
                con.executescript(_SCHEMA)
                con.commit()
            finally:
                con.close()

    def create_task(self, script: str, spider: str, trigger: str = "manual",
                    params: Optional[Dict[str, Any]] = None, log_file: str = "") -> int:
        import json
        from datetime import datetime
        with CrawlStore._lock:
            con = self._conn()
            try:
                cur = con.execute(
                    "INSERT INTO tasks(script, spider, status, trigger, params, started_at, log_file) VALUES(?,?,?,?,?,?,?)",
                    (script, spider, "running", trigger, json.dumps(params or {}, ensure_ascii=False),
                     datetime.now().isoformat(timespec="seconds"), log_file))
                con.commit()
                return int(cur.lastrowid)
            finally:
                con.close()

    def update_task(self, task_id: int, **fields) -> None:
        if not fields:
            return
        keys = ",".join(f"{k}=?" for k in fields)
        with CrawlStore._lock:
            con = self._conn()
            try:
                con.execute(f"UPDATE tasks SET {keys} WHERE id=?", (*fields.values(), task_id))
                con.commit()
            finally:
                con.close()

    def get_tasks(self, script: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        con = self._conn()
        try:
            if script:
                rows = con.execute("SELECT * FROM tasks WHERE script=? ORDER BY id DESC LIMIT ?", (script, limit)).fetchall()
            else:
                rows = con.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()

    def add_results(self, task_id: int, script: str, items: List[Dict[str, Any]], kind: str = "data") -> int:
        import json
        from datetime import datetime
        added = 0
        now = datetime.now().isoformat(timespec="seconds")
        with CrawlStore._lock:
            con = self._conn()
            try:
                for item in items:
                    url = item.get("url", "") if isinstance(item, dict) else ""
                    data = json.dumps(item, ensure_ascii=False, default=str)
                    cur = con.execute(
                        "INSERT OR IGNORE INTO results(task_id, script, url, data, kind, created_at) VALUES(?,?,?,?,?,?)",
                        (task_id, script, url, data, kind, now))
                    added += cur.rowcount if cur.rowcount > 0 else 0
                con.commit()
            finally:
                con.close()
        return added

    def get_results(self, task_id: int, kind: Optional[str] = None) -> List[Dict[str, Any]]:
        import json
        con = self._conn()
        try:
            if kind:
                rows = con.execute("SELECT * FROM results WHERE task_id=? AND kind=? ORDER BY id", (task_id, kind)).fetchall()
            else:
                rows = con.execute("SELECT * FROM results WHERE task_id=? ORDER BY id", (task_id,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    d["data"] = json.loads(d["data"])
                except Exception:
                    pass
                out.append(d)
            return out
        finally:
            con.close()

    def get_cookies(self, url: str) -> Dict[str, str]:
        host = urlparse(url).hostname or ""
        if not host:
            return {}
        labels = host.split(".")
        candidates = {".".join(labels[i:]) for i in range(len(labels))}
        placeholders = ",".join("?" for _ in candidates)
        con = self._conn()
        try:
            rows = con.execute(
                f"SELECT name, value FROM cookies WHERE domain IN ({placeholders}) ORDER BY updated_at",
                tuple(candidates)).fetchall()
            return {r["name"]: r["value"] for r in rows}
        finally:
            con.close()

    def save_cookies(self, url: str, cookies: Dict[str, str]) -> None:
        import time
        from datetime import datetime
        domain = urlparse(url).hostname or ""
        if not domain or not cookies:
            return
        now = datetime.now().isoformat(timespec="seconds")
        expires = str(int(time.time()) + 30 * 86400)
        with CrawlStore._lock:
            con = self._conn()
            try:
                for k, v in cookies.items():
                    con.execute(
                        "INSERT INTO cookies(domain, name, value, path, expires, updated_at) VALUES(?,?,?,?,?,?) "
                        "ON CONFLICT(domain, name, path) DO UPDATE SET value=excluded.value, expires=excluded.expires, updated_at=excluded.updated_at",
                        (domain, k, v, "/", expires, now))
                con.commit()
            finally:
                con.close()

    def export_cookies(self) -> List[Dict[str, Any]]:
        con = self._conn()
        try:
            rows = con.execute("SELECT domain, name, value, path, expires FROM cookies ORDER BY domain, name").fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()

    def import_cookies(self, items: List[Dict[str, Any]]) -> int:
        from datetime import datetime
        now = datetime.now().isoformat(timespec="seconds")
        added = 0
        with CrawlStore._lock:
            con = self._conn()
            try:
                for c in items or []:
                    domain = c.get("domain") or ""
                    name = c.get("name") or ""
                    if not domain or not name:
                        continue
                    con.execute(
                        "INSERT INTO cookies(domain, name, value, path, expires, updated_at) VALUES(?,?,?,?,?,?) "
                        "ON CONFLICT(domain, name, path) DO UPDATE SET value=excluded.value, expires=excluded.expires, updated_at=excluded.updated_at",
                        (domain, name, c.get("value", ""), c.get("path", "/"), str(c.get("expires", "")), now))
                    added += 1
                con.commit()
            finally:
                con.close()
        return added

    def clear_cookies(self) -> None:
        with CrawlStore._lock:
            con = self._conn()
            try:
                con.execute("DELETE FROM cookies")
                con.commit()
            finally:
                con.close()

    def clear_tasks(self) -> None:
        with CrawlStore._lock:
            con = self._conn()
            try:
                con.execute("DELETE FROM results")
                con.execute("DELETE FROM tasks")
                con.commit()
            finally:
                con.close()

    def get_schedules(self) -> List[Dict[str, Any]]:
        import json
        con = self._conn()
        try:
            rows = con.execute("SELECT * FROM schedules ORDER BY script").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    d["params"] = json.loads(d.get("params") or "{}")
                except Exception:
                    d["params"] = {}
                out.append(d)
            return out
        finally:
            con.close()

    def get_schedule(self, script: str) -> Optional[Dict[str, Any]]:
        import json
        con = self._conn()
        try:
            r = con.execute("SELECT * FROM schedules WHERE script=?", (script,)).fetchone()
            if not r:
                return None
            d = dict(r)
            try:
                d["params"] = json.loads(d.get("params") or "{}")
            except Exception:
                d["params"] = {}
            return d
        finally:
            con.close()

    def save_schedule(self, script: str, kind: str, interval_secs: int = 0, time_of_day: str = "03:00",
                      weekdays: str = "1,2,3,4,5,6,7", cron: str = "", params: Optional[Dict[str, Any]] = None,
                      enabled: bool = True, next_run: Optional[str] = None) -> None:
        import json
        with CrawlStore._lock:
            con = self._conn()
            try:
                con.execute(
                    "INSERT INTO schedules(script, kind, interval_secs, time_of_day, weekdays, cron, params, enabled, next_run) "
                    "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(script) DO UPDATE SET kind=excluded.kind, "
                    "interval_secs=excluded.interval_secs, time_of_day=excluded.time_of_day, weekdays=excluded.weekdays, "
                    "cron=excluded.cron, params=excluded.params, enabled=excluded.enabled, next_run=excluded.next_run",
                    (script, kind, interval_secs, time_of_day, weekdays, cron,
                     json.dumps(params or {}, ensure_ascii=False), 1 if enabled else 0, next_run))
                con.commit()
            finally:
                con.close()

    def delete_schedule(self, script: str) -> None:
        with CrawlStore._lock:
            con = self._conn()
            try:
                con.execute("DELETE FROM schedules WHERE script=?", (script,))
                con.commit()
            finally:
                con.close()

    def set_schedule_state(self, script: str, enabled: bool) -> None:
        with CrawlStore._lock:
            con = self._conn()
            try:
                con.execute("UPDATE schedules SET enabled=? WHERE script=?", (1 if enabled else 0, script))
                con.commit()
            finally:
                con.close()

    def get_saved_params(self, script: str) -> Dict[str, Any]:
        import json
        con = self._conn()
        try:
            r = con.execute("SELECT params FROM saved_params WHERE script=?", (script,)).fetchone()
            return json.loads(r["params"]) if r else {}
        except Exception:
            return {}
        finally:
            con.close()

    def save_params(self, script: str, params: Dict[str, Any]) -> None:
        import json
        with CrawlStore._lock:
            con = self._conn()
            try:
                con.execute(
                    "INSERT INTO saved_params(script, params) VALUES(?,?) "
                    "ON CONFLICT(script) DO UPDATE SET params=excluded.params",
                    (script, json.dumps(params, ensure_ascii=False)))
                con.commit()
            finally:
                con.close()

    def get_enabled_scripts(self) -> Dict[str, bool]:
        con = self._conn()
        try:
            try:
                rows = con.execute("SELECT script, enabled FROM schedules").fetchall()
            except Exception:
                return {}
            return {r["script"]: bool(r["enabled"]) for r in rows}
        finally:
            con.close()
