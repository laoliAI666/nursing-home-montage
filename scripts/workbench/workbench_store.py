"""SQLite (WAL) index & paginated query store for workbench tasks, works, publish logs and institution summaries.

Design principles:
- Zero external dependencies (Python stdlib sqlite3).
- Standard SQL-92 schema & B-Tree indexes so future migration to MySQL/PostgreSQL is straightforward.
- Keeps existing JSON files, media directories, project.json and secrets.json intact; auto-migrates on first start.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any


SCHEMA_VERSION = 5
ACTIVE_TASK_STATUSES = ("draft", "queued", "running", "stopping", "needs_input", "interrupted", "failed")
ACTIVE_PUBLISH_STATUSES = ("queued", "checking", "uploading", "validating", "submitting", "polling")


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS roles (
    id TEXT PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    rank INTEGER NOT NULL DEFAULT 10,
    is_system INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS role_permissions (
    role_id TEXT NOT NULL,
    perm_code TEXT NOT NULL,
    PRIMARY KEY (role_id, perm_code),
    FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    must_change_password INTEGER NOT NULL DEFAULT 0,
    last_login_at REAL,
    last_login_ip TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    FOREIGN KEY (role_id) REFERENCES roles(id)
);
CREATE INDEX IF NOT EXISTS idx_users_role_status ON users (role_id, status);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    ip TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    reauth_at REAL,
    created_at REAL NOT NULL DEFAULT 0,
    last_seen_at REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions (user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions (expires_at);

CREATE TABLE IF NOT EXISTS user_drafts (
    user_id TEXT PRIMARY KEY,
    draft_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    display_name TEXT NOT NULL DEFAULT '',
    role_code TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL DEFAULT '',
    resource_id TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    ip TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_user_created ON audit_logs (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action_created ON audit_logs (action, created_at DESC);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    institution_id TEXT NOT NULL DEFAULT '',
    institution_name TEXT NOT NULL DEFAULT '',
    person_id TEXT NOT NULL DEFAULT '',
    person_name TEXT NOT NULL DEFAULT '',
    person_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'draft',
    production_status TEXT NOT NULL DEFAULT '',
    review_status TEXT NOT NULL DEFAULT '',
    count INTEGER NOT NULL DEFAULT 1,
    completed_count INTEGER NOT NULL DEFAULT 0,
    phase INTEGER NOT NULL DEFAULT 0,
    progress INTEGER NOT NULL DEFAULT 0,
    workspace_missing INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT '',
    created_by_name TEXT NOT NULL DEFAULT '',
    accepted_by TEXT NOT NULL DEFAULT '',
    accepted_by_name TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    summary_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks (updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_status_updated ON tasks (status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_inst_updated ON tasks (institution_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_person_updated ON tasks (person_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS products (
    product_key TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    video_index INTEGER NOT NULL,
    version TEXT NOT NULL DEFAULT 'original',
    source TEXT NOT NULL DEFAULT 'task',
    title TEXT NOT NULL DEFAULT '',
    institution_id TEXT NOT NULL DEFAULT '',
    institution_name TEXT NOT NULL DEFAULT '',
    person_id TEXT NOT NULL DEFAULT '',
    person_name TEXT NOT NULL DEFAULT '',
    accepted INTEGER NOT NULL DEFAULT 0,
    deletion_pending INTEGER NOT NULL DEFAULT 0,
    publish_overall TEXT NOT NULL DEFAULT 'unpublished',
    publish_json TEXT NOT NULL DEFAULT '{}',
    cover_url TEXT NOT NULL DEFAULT '',
    video_url TEXT NOT NULL DEFAULT '',
    package_url TEXT NOT NULL DEFAULT '',
    preview_url TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    duration_seconds REAL,
    video_size_bytes INTEGER,
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_products_updated ON products (updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_products_pub_updated ON products (accepted, publish_overall, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_products_inst_updated ON products (institution_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_products_person_updated ON products (person_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_products_task ON products (task_id);

CREATE TABLE IF NOT EXISTS publish_batches (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL DEFAULT 'local',
    visibility TEXT NOT NULL DEFAULT 'private',
    ai_declaration INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'queued',
    total_count INTEGER NOT NULL DEFAULT 0,
    published_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    paused_count INTEGER NOT NULL DEFAULT 0,
    needs_verification_count INTEGER NOT NULL DEFAULT 0,
    active_count INTEGER NOT NULL DEFAULT 0,
    scheduled_count INTEGER NOT NULL DEFAULT 0,
    cancelled_count INTEGER NOT NULL DEFAULT 0,
    next_scheduled_at REAL,
    circuit_breakers_json TEXT NOT NULL DEFAULT '{}',
    platforms_csv TEXT NOT NULL DEFAULT '',
    person_ids_json TEXT NOT NULL DEFAULT '[]',
    search_text TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_by_name TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_pub_batches_created ON publish_batches (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_pub_batches_status_created ON publish_batches (status, created_at DESC);

CREATE TABLE IF NOT EXISTS publish_items (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    product_key TEXT NOT NULL,
    task_id TEXT NOT NULL,
    video_index INTEGER NOT NULL,
    version TEXT NOT NULL DEFAULT 'original',
    title TEXT NOT NULL DEFAULT '',
    institution_name TEXT NOT NULL DEFAULT '',
    person_id TEXT NOT NULL DEFAULT '',
    person_name TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL,
    platform_name TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT '',
    account_name TEXT NOT NULL DEFAULT '',
    visibility TEXT NOT NULL DEFAULT 'private',
    channel TEXT NOT NULL DEFAULT 'local',
    status TEXT NOT NULL DEFAULT 'queued',
    step TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    task_set_id TEXT NOT NULL DEFAULT '',
    publish_url TEXT NOT NULL DEFAULT '',
    next_poll_at REAL NOT NULL DEFAULT 0,
    scheduled_at REAL,
    published_at REAL,
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    item_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_pub_items_batch ON publish_items (batch_id);
CREATE INDEX IF NOT EXISTS idx_pub_items_batch_filter ON publish_items (batch_id, platform, status, person_id);
CREATE INDEX IF NOT EXISTS idx_pub_items_product_plat ON publish_items (product_key, platform, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_pub_items_active ON publish_items (status, next_poll_at);
CREATE INDEX IF NOT EXISTS idx_pub_items_scheduled ON publish_items (status, scheduled_at);

CREATE TABLE IF NOT EXISTS institutions_index (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    created_by_name TEXT NOT NULL DEFAULT '',
    updated_by_name TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0,
    summary_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_inst_updated ON institutions_index (updated_at DESC);
"""


def _opt_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        v = float(value)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def _opt_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        v = int(value)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def _dir_stamp(path: Path) -> int:
    try:
        st = path.stat()
        return int(st.st_mtime_ns)
    except OSError:
        return 0


def _clamp_pagination(page: Any, page_size: Any, *, default_size: int = 20, max_size: int = 100) -> tuple[int, int]:
    try:
        p = max(1, int(page))
    except (TypeError, ValueError):
        p = 1
    try:
        ps = max(1, min(max_size, int(page_size)))
    except (TypeError, ValueError):
        ps = default_size
    return p, ps


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like_contains(value: str) -> str:
    return f"%{_escape_like(value)}%"


def _search_tokens(q: str) -> list[str]:
    return [tok for tok in (q or "").strip().lower().split() if tok]


def _task_person_ids(task: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for key in ("videoSpecs", "videoPeople"):
        for item in task.get(key) or []:
            if isinstance(item, dict):
                pid = str(item.get("person") or "").strip()
                if pid and pid not in ids:
                    ids.append(pid)
    primary = str(task.get("person") or "").strip()
    if primary and primary not in ids:
        ids.insert(0, primary)
    return ids


def _trim_task_for_list(pub_task: dict[str, Any]) -> dict[str, Any]:
    """Keep everything taskRows() needs while dropping bulky full event logs."""
    out = dict(pub_task)
    events = out.get("events")
    if isinstance(events, list) and len(events) > 5:
        out["events"] = events[-5:]
    return out


class WorkbenchStore:
    def __init__(self, app, read_fn):
        self.app = app
        self.read = read_fn
        self.db_path = app.data / "workbench.db"
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._stamps: dict[str, int] = {}
        self._initialized = False
        self._init_schema()

    def _harden_db_permissions(self) -> None:
        if os.name != "posix":
            return
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.db_path) + suffix)
            if p.is_file():
                try:
                    os.chmod(p, 0o600)
                except OSError:
                    pass

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            self.app.ensure_dir(self.db_path.parent)
            if os.name == "posix" and not self.db_path.exists():
                try:
                    fd = os.open(self.db_path, os.O_CREAT | os.O_RDWR, 0o600)
                    os.close(fd)
                except OSError:
                    pass
            conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=10000")
            conn.execute("PRAGMA foreign_keys=ON")
            self._harden_db_permissions()
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _init_schema(self) -> None:
        with self._write_lock:
            conn = self._conn()
            conn.executescript(SCHEMA_SQL)
            # Idempotent additive migrations for existing v1 databases
            for col in ("created_by", "created_by_name", "accepted_by", "accepted_by_name"):
                self._ensure_column(conn, "tasks", col, "TEXT NOT NULL DEFAULT ''")
            for col in ("created_by", "created_by_name"):
                self._ensure_column(conn, "publish_batches", col, "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "publish_batches", "needs_verification_count", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "publish_batches", "paused_count", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "publish_batches", "scheduled_count", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "publish_batches", "cancelled_count", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "publish_batches", "next_scheduled_at", "REAL")
            self._ensure_column(conn, "publish_batches", "circuit_breakers_json", "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column(conn, "publish_items", "scheduled_at", "REAL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pub_items_scheduled ON publish_items (status, scheduled_at)")
            for col in ("created_by_name", "updated_by_name"):
                self._ensure_column(conn, "institutions_index", col, "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "products", "duration_seconds", "REAL")
            self._ensure_column(conn, "products", "video_size_bytes", "INTEGER")
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                ("schema_version", str(SCHEMA_VERSION)),
            )
            conn.commit()
            self._harden_db_permissions()

    def _current_fs_stamps(self) -> dict[str, int]:
        tasks_dir = self.app.data / "tasks"
        products_dir = self.app.data / "products"
        batches_dir = self.app.data / "publish" / "batches"
        library_dir = self.app.data / "library"
        queue_file = self.app.data / "queue.json"
        return {
            "tasks": _dir_stamp(tasks_dir),
            "products": _dir_stamp(products_dir),
            "batches": _dir_stamp(batches_dir),
            "library": _dir_stamp(library_dir),
            "queue": _dir_stamp(queue_file),
        }

    def _capture_stamps(self) -> None:
        self._stamps = self._current_fs_stamps()

    def ensure_synced(self, *, force: bool = False) -> None:
        if not force and self._initialized:
            cur = self._current_fs_stamps()
            if cur == self._stamps:
                return
        self.sync_all()

    # ---- Full sync & migration from existing JSON files ----
    def sync_all(self) -> None:
        with self._write_lock:
            conn = self._conn()
            # 1. Publish batches & items (needed first so product publish status is accurate)
            pub_batches = self.app.publish.batches()
            batch_ids = set()
            for b in pub_batches:
                batch_ids.add(b["id"])
                self._upsert_publish_batch_locked(conn, b, refresh_products=False)
            self._prune_missing_ids(conn, "publish_batches", batch_ids)
            if batch_ids:
                placeholders = ",".join("?" for _ in batch_ids)
                conn.execute(f"DELETE FROM publish_items WHERE batch_id NOT IN ({placeholders})", tuple(batch_ids))
            else:
                conn.execute("DELETE FROM publish_items")

            # Build publish status map directly from SQLite publish_items
            pub_status_map = self._aggregate_product_publish_statuses_locked(conn)

            # 2. Tasks & non-archived task products
            archives = self.app.archive.public()
            archived_ids = {a["id"] for a in archives}
            tasks_raw = self.app.tasks()
            task_ids = set()
            valid_product_keys: set[str] = set()

            for raw_t in tasks_raw:
                pub_t = self.app.public_task(raw_t)
                tid = pub_t["id"]
                task_ids.add(tid)
                self._upsert_task_locked(conn, raw_t, pub_t)
                if tid not in archived_ids:
                    for key in self._upsert_task_products_locked(conn, raw_t, pub_t, pub_status_map):
                        valid_product_keys.add(key)

            self._prune_missing_ids(conn, "tasks", task_ids)

            # 3. Archived products
            for arch in archives:
                for key in self._upsert_archive_products_locked(conn, arch, pub_status_map):
                    valid_product_keys.add(key)

            self._prune_missing_ids(conn, "products", valid_product_keys, col="product_key")

            # 4. Institutions index
            inst_records = self.app.library.records()
            inst_ids = set()
            for rec in inst_records:
                inst_ids.add(rec["id"])
                self._upsert_institution_locked(conn, rec)
            self._prune_missing_ids(conn, "institutions_index", inst_ids)

            conn.commit()
            self._initialized = True
            self._capture_stamps()

    def _prune_missing_ids(self, conn: sqlite3.Connection, table: str, keep_ids: set[str], *, col: str = "id") -> None:
        if not keep_ids:
            conn.execute(f"DELETE FROM {table}")
            return
        existing = {row[0] for row in conn.execute(f"SELECT {col} FROM {table}")}
        stale = existing - keep_ids
        if stale:
            conn.executemany(f"DELETE FROM {table} WHERE {col} = ?", [(x,) for x in stale])

    # ---- Incremental sync hooks (called on writes) ----
    def sync_task(self, task_id: str) -> None:
        with self._write_lock:
            conn = self._conn()
            raw_t = self.read(self.app.task_path(task_id), None)
            if not raw_t:
                conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
                conn.execute("DELETE FROM products WHERE task_id = ? AND source = 'task'", (task_id,))
                conn.commit()
                self._capture_stamps()
                return
            pub_t = self.app.public_task(raw_t)
            self._upsert_task_locked(conn, raw_t, pub_t)
            arch_exists = (self.app.archive.root / task_id / "manifest.json").is_file()
            if not arch_exists:
                pub_map = self._aggregate_product_publish_statuses_locked(conn, task_id=task_id)
                keep = self._upsert_task_products_locked(conn, raw_t, pub_t, pub_map)
                rows = [r[0] for r in conn.execute("SELECT product_key FROM products WHERE task_id = ? AND source = 'task'", (task_id,))]
                for old_key in rows:
                    if old_key not in keep:
                        conn.execute("DELETE FROM products WHERE product_key = ?", (old_key,))
            conn.commit()
            self._capture_stamps()

    def sync_archive(self, task_id: str) -> None:
        with self._write_lock:
            conn = self._conn()
            arch_list = [a for a in self.app.archive.public() if a["id"] == task_id]
            pub_map = self._aggregate_product_publish_statuses_locked(conn, task_id=task_id)
            conn.execute("DELETE FROM products WHERE task_id = ?", (task_id,))
            if arch_list:
                self._upsert_archive_products_locked(conn, arch_list[0], pub_map)
            else:
                raw_t = self.read(self.app.task_path(task_id), None)
                if raw_t:
                    pub_t = self.app.public_task(raw_t)
                    self._upsert_task_products_locked(conn, raw_t, pub_t, pub_map)
            conn.commit()
            self._capture_stamps()

    def sync_publish_batch(self, batch: dict[str, Any]) -> None:
        with self._write_lock:
            conn = self._conn()
            self._upsert_publish_batch_locked(conn, batch, refresh_products=True)
            conn.commit()
            self._capture_stamps()

    def delete_publish_batch(self, batch_id: str) -> None:
        with self._write_lock:
            conn = self._conn()
            affected_keys = [r[0] for r in conn.execute("SELECT DISTINCT product_key FROM publish_items WHERE batch_id = ?", (batch_id,))]
            conn.execute("DELETE FROM publish_items WHERE batch_id = ?", (batch_id,))
            conn.execute("DELETE FROM publish_batches WHERE id = ?", (batch_id,))
            if affected_keys:
                self._refresh_products_publish_state_locked(conn, affected_keys)
            conn.commit()
            self._capture_stamps()

    def sync_institution(self, inst_id: str) -> None:
        with self._write_lock:
            conn = self._conn()
            rec = self.read(self.app.library.path(inst_id), None)
            if not rec:
                conn.execute("DELETE FROM institutions_index WHERE id = ?", (inst_id,))
            else:
                self._upsert_institution_locked(conn, rec)
            conn.commit()
            self._capture_stamps()

    # ---- Low-level upsert helpers ----
    def _upsert_task_locked(self, conn: sqlite3.Connection, raw_t: dict[str, Any], pub_t: dict[str, Any]) -> None:
        pids = _task_person_ids(raw_t)
        trimmed = _trim_task_for_list(pub_t)
        conn.execute(
            """
            INSERT OR REPLACE INTO tasks (
                id, title, institution_id, institution_name, person_id, person_name, person_ids_json,
                status, production_status, review_status, count, completed_count, phase, progress,
                workspace_missing, created_by, created_by_name, accepted_by, accepted_by_name,
                created_at, updated_at, summary_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pub_t["id"],
                str(pub_t.get("title") or ""),
                str(pub_t.get("institutionId") or ""),
                str(pub_t.get("institutionName") or ""),
                pids[0] if pids else "",
                str(pub_t.get("personName") or ""),
                json.dumps(pids, ensure_ascii=False),
                str(pub_t.get("status") or "draft"),
                str(pub_t.get("productionStatus") or raw_t.get("status") or ""),
                str(pub_t.get("reviewStatus") or raw_t.get("reviewStatus") or ""),
                int(pub_t.get("count") or 1),
                int(pub_t.get("completedCount") or 0),
                int(pub_t.get("phase") or 0),
                int(pub_t.get("progress") or 0),
                1 if pub_t.get("workspaceMissing") else 0,
                str(raw_t.get("createdBy") or ""),
                str(raw_t.get("createdByName") or ""),
                str(raw_t.get("acceptedBy") or (raw_t.get("acceptance") or {}).get("acceptedBy") or ""),
                str(raw_t.get("acceptedByName") or (raw_t.get("acceptance") or {}).get("acceptedByName") or ""),
                float(pub_t.get("created") or 0),
                float(pub_t.get("updated") or 0),
                json.dumps(trimmed, ensure_ascii=False),
            ),
        )

    def _upsert_task_products_locked(
        self,
        conn: sqlite3.Connection,
        raw_t: dict[str, Any],
        pub_t: dict[str, Any],
        pub_map: dict[str, dict[str, Any]],
    ) -> list[str]:
        keys: list[str] = []
        tid = pub_t["id"]
        specs = raw_t.get("videoSpecs") or raw_t.get("videoPeople") or []
        for r in pub_t.get("results") or []:
            if not (r.get("video") or r.get("deletionPending")):
                continue
            idx = int(r.get("index", 0))
            ver = str(r.get("currentVersion") or r.get("version") or "original")
            pk = f"{tid}:{idx}:{ver}"
            keys.append(pk)
            spec = specs[idx] if 0 <= idx < len(specs) and isinstance(specs[idx], dict) else {}
            pid = str(spec.get("person") or raw_t.get("person") or "")
            pname = str(r.get("personName") or spec.get("personName") or pub_t.get("personName") or "")
            pstat = pub_map.get(pk) or self._fallback_pub_status(pub_map, tid, idx)
            overall = (pstat or {}).get("overall") or "unpublished"
            conn.execute(
                """
                INSERT OR REPLACE INTO products (
                    product_key, task_id, video_index, version, source, title,
                    institution_id, institution_name, person_id, person_name,
                    accepted, deletion_pending, publish_overall, publish_json,
                    cover_url, video_url, package_url, preview_url, label,
                    duration_seconds, video_size_bytes,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'task', ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pk,
                    tid,
                    idx,
                    ver,
                    str(r.get("title") or pub_t.get("title") or ""),
                    str(pub_t.get("institutionId") or ""),
                    str(pub_t.get("institutionName") or "未关联机构"),
                    pid,
                    pname,
                    1 if r.get("deletionPending") else 0,
                    overall,
                    json.dumps(pstat or {}, ensure_ascii=False),
                    str(r.get("cover") or ""),
                    str(r.get("video") or ""),
                    str(r.get("package") or ""),
                    f"#preview/{tid}/{idx}",
                    "成品",
                    _opt_float(r.get("duration")),
                    _opt_int(r.get("videoSizeBytes")),
                    float(pub_t.get("created") or 0),
                    float(pub_t.get("updated") or 0),
                ),
            )
        return keys

    def _upsert_archive_products_locked(
        self,
        conn: sqlite3.Connection,
        arch: dict[str, Any],
        pub_map: dict[str, dict[str, Any]],
    ) -> list[str]:
        keys: list[str] = []
        tid = arch["id"]
        cfg_people = self.app.pc.load().get("people") or {}
        name_to_id = {str(p.get("name") or ""): pid for pid, p in cfg_people.items()}
        for r in arch.get("results") or []:
            idx = int(r.get("index", 0))
            ver = str(r.get("version") or "original")
            pk = f"{tid}:{idx}:{ver}"
            keys.append(pk)
            pname = str(r.get("personName") or arch.get("personName") or "")
            pid = str(r.get("personId") or name_to_id.get(pname) or "")
            pstat = pub_map.get(pk) or self._fallback_pub_status(pub_map, tid, idx)
            overall = (pstat or {}).get("overall") or "unpublished"
            conn.execute(
                """
                INSERT OR REPLACE INTO products (
                    product_key, task_id, video_index, version, source, title,
                    institution_id, institution_name, person_id, person_name,
                    accepted, deletion_pending, publish_overall, publish_json,
                    cover_url, video_url, package_url, preview_url, label,
                    duration_seconds, video_size_bytes,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'archive', ?, ?, ?, ?, ?, 1, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pk,
                    tid,
                    idx,
                    ver,
                    str(r.get("title") or arch.get("title") or ""),
                    str(arch.get("institutionId") or ""),
                    str(arch.get("institutionName") or "未关联机构"),
                    pid,
                    pname,
                    overall,
                    json.dumps(pstat or {}, ensure_ascii=False),
                    str(r.get("cover") or ""),
                    str(r.get("video") or ""),
                    str(r.get("package") or ""),
                    f"#preview/archive/{tid}/{idx}/{ver}",
                    str(r.get("label") or "已归档"),
                    _opt_float(r.get("duration")),
                    _opt_int(r.get("videoSizeBytes")),
                    float(arch.get("created") or 0),
                    float(arch.get("updated") or 0),
                ),
            )
        return keys

    def _fallback_pub_status(self, pub_map: dict[str, dict[str, Any]], task_id: str, index: int) -> dict[str, Any] | None:
        prefix = f"{task_id}:{index}:"
        for k, v in pub_map.items():
            if k.startswith(prefix):
                return v
        return None

    def _upsert_publish_batch_locked(self, conn: sqlite3.Connection, batch: dict[str, Any], *, refresh_products: bool) -> None:
        pub = self.app.publish.public_batch(batch)
        summary = pub["summary"]
        items = pub.get("items") or []
        pc = getattr(self.app, "pc", None)
        cfg_people = (pc.load().get("people") or {}) if pc else {}
        name_to_id = {str(p.get("name") or ""): pid for pid, p in cfg_people.items() if p.get("name")}
        plats = sorted({str(i.get("platform") or "") for i in items if i.get("platform")})
        resolved_pids: list[str] = []
        search_parts = []
        for i in items:
            pname = str(i.get("personName") or "")
            pid = str(i.get("personId") or name_to_id.get(pname) or "")
            if pid:
                resolved_pids.append(pid)
            search_parts.extend([
                str(i.get("title") or ""),
                str(i.get("institutionName") or ""),
                pname,
                str(i.get("accountName") or ""),
                str(i.get("accountId") or ""),
                str(i.get("platformName") or ""),
                str(i.get("taskSetId") or ""),
            ])
        pids = sorted(set(resolved_pids))
        conn.execute(
            """
            INSERT OR REPLACE INTO publish_batches (
                id, channel, visibility, ai_declaration, status,
                total_count, published_count, failed_count, paused_count, needs_verification_count, active_count,
                scheduled_count, cancelled_count, next_scheduled_at,
                circuit_breakers_json, platforms_csv, person_ids_json, search_text,
                created_by, created_by_name, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pub["id"],
                str(pub.get("channel") or "local"),
                str(pub.get("visibility") or "private"),
                1 if pub.get("aiDeclaration", True) else 0,
                str(summary.get("status") or "queued"),
                int(summary.get("total") or 0),
                int(summary.get("published") or 0),
                int(summary.get("failed") or 0),
                int(summary.get("paused") or 0),
                int(summary.get("needsVerification") or 0),
                int(summary.get("active") or 0),
                int(summary.get("scheduled") or 0),
                int(summary.get("cancelled") or 0),
                _opt_float(summary.get("nextScheduledAt")),
                json.dumps(pub.get("platformCircuitBreakers") or batch.get("platformCircuitBreakers") or {}, ensure_ascii=False),
                "," + ",".join(plats) + "," if plats else "",
                json.dumps(pids, ensure_ascii=False),
                " ".join(search_parts).lower(),
                str(pub.get("createdBy") or batch.get("createdBy") or ""),
                str(pub.get("createdByName") or batch.get("createdByName") or ""),
                float(pub.get("created") or 0),
                float(pub.get("updated") or 0),
            ),
        )
        conn.execute("DELETE FROM publish_items WHERE batch_id = ?", (pub["id"],))
        affected_keys: set[str] = set()
        for item in items:
            pk = str(item.get("productKey") or "")
            if pk:
                affected_keys.add(pk)
            pname = str(item.get("personName") or "")
            pid = str(item.get("personId") or name_to_id.get(pname) or "")
            conn.execute(
                """
                INSERT OR REPLACE INTO publish_items (
                    id, batch_id, product_key, task_id, video_index, version,
                    title, institution_name, person_id, person_name,
                    platform, platform_name, account_id, account_name,
                    visibility, channel, status, step, message, task_set_id,
                    publish_url, next_poll_at, scheduled_at, published_at, created_at, updated_at, item_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["id"],
                    pub["id"],
                    pk,
                    str(item.get("taskId") or ""),
                    int(item.get("index", 0)),
                    str(item.get("version") or "original"),
                    str(item.get("title") or ""),
                    str(item.get("institutionName") or ""),
                    pid,
                    pname,
                    str(item.get("platform") or ""),
                    str(item.get("platformName") or ""),
                    str(item.get("accountId") or ""),
                    str(item.get("accountName") or ""),
                    str(item.get("visibility") or "private"),
                    str(item.get("channel") or "local"),
                    str(item.get("status") or "queued"),
                    str(item.get("step") or ""),
                    str(item.get("message") or ""),
                    str(item.get("taskSetId") or ""),
                    str(item.get("publishUrl") or ""),
                    float(item.get("nextPollAt") or 0),
                    _opt_float(item.get("scheduledAt")),
                    item.get("publishedAt"),
                    float(item.get("created") or 0),
                    float(item.get("updated") or 0),
                    json.dumps(item, ensure_ascii=False),
                ),
            )
        if refresh_products and affected_keys:
            self._refresh_products_publish_state_locked(conn, list(affected_keys))

    def _aggregate_product_publish_statuses_locked(
        self,
        conn: sqlite3.Connection,
        *,
        task_id: str = "",
        product_keys: list[str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if task_id:
            clauses.append("task_id = ?")
            params.append(task_id)
        if product_keys:
            placeholders = ",".join("?" for _ in product_keys)
            clauses.append(f"product_key IN ({placeholders})")
            params.extend(product_keys)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = conn.execute(
            f"""
            SELECT product_key, platform, platform_name, status, step, visibility,
                   account_name, scheduled_at, published_at, updated_at, batch_id, id, publish_url, message
            FROM publish_items
            {where}
            ORDER BY created_at DESC, updated_at DESC
            """,
            params,
        ).fetchall()

        by_product: dict[str, dict[str, dict[str, Any]]] = {}
        for r in rows:
            pk = r["product_key"]
            plat = r["platform"]
            bucket = by_product.setdefault(pk, {})
            prev = bucket.get(plat)
            entry = {
                "platform": plat,
                "platformName": r["platform_name"],
                "status": r["status"],
                "step": r["step"],
                "visibility": r["visibility"],
                "accountName": r["account_name"],
                "scheduledAt": r["scheduled_at"],
                "publishedAt": r["published_at"],
                "updated": r["updated_at"],
                "batchId": r["batch_id"],
                "itemId": r["id"],
                "publishUrl": r["publish_url"],
                "message": r["message"],
            }
            if prev is None:
                bucket[plat] = entry
            elif (
                prev["status"] != "published"
                and entry["status"] == "published"
                and prev["status"] not in ACTIVE_PUBLISH_STATUSES
                and prev["status"] not in ("needs_verification", "scheduled")
            ):
                bucket[plat] = entry
            elif prev["status"] == "cancelled" and entry["status"] != "cancelled":
                bucket[plat] = entry

        out: dict[str, dict[str, Any]] = {}
        for pk, plat_map in by_product.items():
            effective_map = {p: v for p, v in plat_map.items() if v["status"] != "cancelled"}
            vals = list(effective_map.values())
            published_n = sum(1 for v in vals if v["status"] == "published")
            active_n = sum(1 for v in vals if v["status"] in ACTIVE_PUBLISH_STATUSES)
            sched_times = [float(v["scheduledAt"]) for v in vals if v["status"] == "scheduled" and v.get("scheduledAt")]
            scheduled_n = sum(1 for v in vals if v["status"] == "scheduled")
            failed_n = sum(1 for v in vals if v["status"] == "failed")
            paused_n = sum(1 for v in vals if v["status"] == "paused")
            verify_n = sum(1 for v in vals if v["status"] == "needs_verification")
            if active_n:
                overall = "publishing"
            elif scheduled_n:
                overall = "scheduled"
            elif published_n and published_n == len(vals):
                overall = "published"
            elif verify_n:
                overall = "needs_verification"
            elif published_n:
                overall = "partial"
            elif failed_n or paused_n:
                overall = "failed"
            else:
                overall = "unpublished"
            out[pk] = {
                "overall": overall,
                "publishedCount": published_n,
                "activeCount": active_n,
                "scheduledCount": scheduled_n,
                "nextScheduledAt": min(sched_times) if sched_times else None,
                "failedCount": failed_n,
                "pausedCount": paused_n,
                "needsVerificationCount": verify_n,
                "totalPlatforms": len(vals),
                "platforms": effective_map,
            }
        return out

    def _refresh_products_publish_state_locked(self, conn: sqlite3.Connection, product_keys: list[str]) -> None:
        agg = self._aggregate_product_publish_statuses_locked(conn, product_keys=product_keys)
        for pk in product_keys:
            pstat = agg.get(pk)
            overall = (pstat or {}).get("overall") or "unpublished"
            conn.execute(
                "UPDATE products SET publish_overall = ?, publish_json = ? WHERE product_key = ?",
                (overall, json.dumps(pstat or {}, ensure_ascii=False), pk),
            )

    def _upsert_institution_locked(self, conn: sqlite3.Connection, rec: dict[str, Any]) -> None:
        summary = self.app.library.public(rec, False)
        conn.execute(
            """
            INSERT OR REPLACE INTO institutions_index (id, name, address, revision, created_by_name, updated_by_name, updated_at, summary_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec["id"],
                str(rec.get("name") or ""),
                str(rec.get("address") or ""),
                int(rec.get("revision") or 0),
                str(rec.get("createdByName") or ""),
                str(rec.get("updatedByName") or ""),
                float(rec.get("updated") or 0),
                json.dumps(summary, ensure_ascii=False),
            ),
        )

    # ---- Fast SQLite Paginated Queries ----
    def query_tasks(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        status: str = "all",
        institution_id: str = "",
        person_id: str = "",
        q: str = "",
    ) -> dict[str, Any]:
        self.ensure_synced()
        page, page_size = _clamp_pagination(page, page_size, default_size=20, max_size=100)
        clauses: list[str] = []
        params: list[Any] = []

        if status and status != "all":
            if status == "active":
                clauses.append("status IN ('running','queued','stopping')")
            elif status == "pending":
                clauses.append("status IN ('draft','interrupted','failed','needs_input')")
            elif status == "completed":
                clauses.append("status IN ('completed','partial','awaiting_acceptance','accepted')")
            elif status == "cancelled":
                clauses.append("status IN ('cancelled','timed_out')")
            else:
                clauses.append("status = ?")
                params.append(status)
        if institution_id:
            clauses.append("institution_id = ?")
            params.append(institution_id)
        if person_id:
            clauses.append("(person_id = ? OR person_ids_json LIKE ? ESCAPE '\\')")
            params.extend([person_id, _like_contains(f'"{person_id}"')])
        for tok in _search_tokens(q):
            like = _like_contains(tok)
            clauses.append(
                "(LOWER(title) LIKE ? ESCAPE '\\' "
                "OR LOWER(institution_name) LIKE ? ESCAPE '\\' "
                "OR LOWER(person_name) LIKE ? ESCAPE '\\' "
                "OR LOWER(id) LIKE ? ESCAPE '\\')"
            )
            params.extend([like, like, like, like])

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        conn = self._conn()
        total = int(conn.execute(f"SELECT COUNT(*) FROM tasks {where}", params).fetchone()[0])
        total_pages = max(1, (total + page_size - 1) // page_size)
        if page > total_pages:
            page = total_pages
        offset = (page - 1) * page_size
        rows = conn.execute(
            f"SELECT summary_json FROM tasks {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            [*params, page_size, offset],
        ).fetchall()
        items = [json.loads(r["summary_json"]) for r in rows]
        return {
            "items": items,
            "total": total,
            "page": page,
            "pageSize": page_size,
            "totalPages": total_pages,
        }

    def query_works(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        publish_status: str = "all",
        accepted: str = "",
        institution_id: str = "",
        person_id: str = "",
        q: str = "",
    ) -> dict[str, Any]:
        self.ensure_synced()
        page, page_size = _clamp_pagination(page, page_size, default_size=20, max_size=100)
        clauses: list[str] = []
        params: list[Any] = []

        if publish_status == "unpublished":
            clauses.append("publish_overall IN ('unpublished','failed')")
        elif publish_status == "scheduled":
            clauses.append("publish_overall = 'scheduled'")
        elif publish_status == "publishing":
            clauses.append("publish_overall = 'publishing'")
        elif publish_status == "published":
            clauses.append("publish_overall IN ('published','partial')")
        elif publish_status == "failed":
            clauses.append("publish_overall = 'failed'")

        if accepted in ("1", "true"):
            clauses.append("accepted = 1")
        elif accepted in ("0", "false"):
            clauses.append("accepted = 0")

        if institution_id:
            clauses.append("institution_id = ?")
            params.append(institution_id)
        if person_id:
            clauses.append("person_id = ?")
            params.append(person_id)
        for tok in _search_tokens(q):
            like = _like_contains(tok)
            clauses.append(
                "(LOWER(title) LIKE ? ESCAPE '\\' "
                "OR LOWER(institution_name) LIKE ? ESCAPE '\\' "
                "OR LOWER(person_name) LIKE ? ESCAPE '\\')"
            )
            params.extend([like, like, like])

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        conn = self._conn()
        total = int(conn.execute(f"SELECT COUNT(*) FROM products {where}", params).fetchone()[0])
        total_pages = max(1, (total + page_size - 1) // page_size)
        if page > total_pages:
            page = total_pages
        offset = (page - 1) * page_size
        rows = conn.execute(
            f"""
            SELECT product_key, task_id, video_index, version, source, title,
                   institution_id, institution_name, person_id, person_name,
                   accepted, deletion_pending, publish_overall, publish_json,
                   cover_url, video_url, package_url, preview_url, label,
                   duration_seconds, video_size_bytes,
                   created_at, updated_at
            FROM products
            {where}
            ORDER BY updated_at DESC, task_id DESC, video_index ASC
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, offset],
        ).fetchall()

        from media_variants import derive_cover_thumb_url, derive_video_preview_url
        items = []
        for r in rows:
            pub_obj = json.loads(r["publish_json"]) if r["publish_json"] else {}
            cover_url = r["cover_url"]
            video_url = r["video_url"]
            items.append({
                "key": r["product_key"],
                "taskId": r["task_id"],
                "index": r["video_index"],
                "version": r["version"],
                "source": r["source"],
                "title": r["title"],
                "institutionId": r["institution_id"],
                "institutionName": r["institution_name"],
                "personId": r["person_id"],
                "personName": r["person_name"],
                "accepted": bool(r["accepted"]),
                "deletionPending": bool(r["deletion_pending"]),
                "publishOverall": r["publish_overall"],
                "pubInfo": pub_obj if pub_obj else None,
                "cover": cover_url,
                "coverThumb": derive_cover_thumb_url(cover_url),
                "video": video_url,
                "videoPreview": derive_video_preview_url(video_url),
                "package": r["package_url"],
                "previewUrl": r["preview_url"],
                "label": r["label"],
                "duration": r["duration_seconds"],
                "videoSizeBytes": r["video_size_bytes"],
                "created": r["created_at"],
                "updated": r["updated_at"],
            })

        summary_row = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   COUNT(*) AS accepted_cnt,
                   SUM(CASE WHEN publish_overall IN ('unpublished','failed') THEN 1 ELSE 0 END) AS unpub_cnt,
                   SUM(CASE WHEN publish_overall = 'scheduled' THEN 1 ELSE 0 END) AS sched_cnt,
                   SUM(CASE WHEN publish_overall = 'publishing' THEN 1 ELSE 0 END) AS pubing_cnt,
                   SUM(CASE WHEN publish_overall IN ('published','partial') THEN 1 ELSE 0 END) AS pubed_cnt
            FROM products
            """
        ).fetchone()
        return {
            "items": items,
            "total": total,
            "page": page,
            "pageSize": page_size,
            "totalPages": total_pages,
            "summary": {
                "total": int(summary_row["total"] or 0),
                "accepted": int(summary_row["accepted_cnt"] or 0),
                "unpublished": int(summary_row["unpub_cnt"] or 0),
                "scheduled": int(summary_row["sched_cnt"] or 0),
                "publishing": int(summary_row["pubing_cnt"] or 0),
                "published": int(summary_row["pubed_cnt"] or 0),
            },
        }

    def query_publish_batches(
        self,
        *,
        page: int = 1,
        page_size: int = 15,
        status: str = "all",
        platform: str = "",
        person_id: str = "",
        channel: str = "",
        visibility: str = "",
        q: str = "",
        sort_by: str = "created",
        sort_order: str = "desc",
        include_items: bool = True,
    ) -> dict[str, Any]:
        self.ensure_synced()
        page, page_size = _clamp_pagination(page, page_size, default_size=15, max_size=100)
        status = (status or "all").strip()
        platform = (platform or "").strip()
        person_id = (person_id or "").strip()
        channel = (channel or "").strip()
        visibility = (visibility or "").strip()
        sort_by = (sort_by or "created").strip().lower()
        sort_order = "asc" if (sort_order or "desc").strip().lower() == "asc" else "desc"
        tokens = _search_tokens(q)

        batch_clauses: list[str] = []
        batch_params: list[Any] = []
        item_clauses: list[str] = []
        item_params: list[Any] = []

        if channel in ("cloud", "local"):
            batch_clauses.append("pb.channel = ?")
            batch_params.append(channel)
        if visibility in ("public", "private"):
            batch_clauses.append("pb.visibility = ?")
            batch_params.append(visibility)

        if status == "active":
            active_placeholders = ",".join("?" for _ in ACTIVE_PUBLISH_STATUSES)
            item_clauses.append(f"pi.status IN ({active_placeholders})")
            item_params.extend(ACTIVE_PUBLISH_STATUSES)
        elif status == "scheduled":
            item_clauses.append("pi.status = 'scheduled'")
        elif status == "published":
            batch_clauses.append("pb.status = 'published'")
            item_clauses.append("pi.status = 'published'")
        elif status == "partial":
            batch_clauses.append("pb.status = 'partial'")
        elif status in ("failed", "attention"):
            item_clauses.append("pi.status IN ('failed', 'needs_verification', 'paused')")
        elif status and status != "all":
            item_clauses.append("pi.status = ?")
            item_params.append(status)

        if platform:
            item_clauses.append("pi.platform = ?")
            item_params.append(platform)
        if person_id:
            item_clauses.append("pi.person_id = ?")
            item_params.append(person_id)
        for tok in tokens:
            like = _like_contains(tok)
            tok_id = tok.lstrip("#")
            like_id = _like_contains(tok_id) if tok_id else like
            item_clauses.append(
                "(LOWER(pi.title) LIKE ? ESCAPE '\\' "
                "OR LOWER(pi.institution_name) LIKE ? ESCAPE '\\' "
                "OR LOWER(pi.person_name) LIKE ? ESCAPE '\\' "
                "OR LOWER(pi.account_name) LIKE ? ESCAPE '\\' "
                "OR LOWER(pi.account_id) LIKE ? ESCAPE '\\' "
                "OR LOWER(pi.platform_name) LIKE ? ESCAPE '\\' "
                "OR LOWER(pi.task_set_id) LIKE ? ESCAPE '\\' "
                "OR LOWER(pb.id) LIKE ? ESCAPE '\\' "
                "OR LOWER(pb.created_by_name) LIKE ? ESCAPE '\\')"
            )
            item_params.extend([like, like, like, like, like, like, like, like_id, like])

        item_filtered = bool(item_clauses)
        filtered = bool(item_clauses or batch_clauses)
        item_filter_sql = " AND ".join(item_clauses)
        if item_filtered:
            batch_clauses.append(
                f"EXISTS (SELECT 1 FROM publish_items pi WHERE pi.batch_id = pb.id AND {item_filter_sql})"
            )
            batch_params.extend(item_params)

        batch_where = ("WHERE " + " AND ".join(batch_clauses)) if batch_clauses else ""

        dir_sql = "ASC" if sort_order == "asc" else "DESC"
        if sort_by == "updated":
            order_sql = f"pb.updated_at {dir_sql}, pb.created_at DESC"
        elif sort_by == "progress":
            order_sql = (
                f"(CASE WHEN pb.total_count > 0 THEN CAST(pb.published_count AS REAL) / pb.total_count ELSE 0.0 END) {dir_sql}, "
                f"pb.published_count {dir_sql}, pb.created_at DESC"
            )
        elif sort_by == "works":
            order_sql = f"COALESCE(ba.work_count, 0) {dir_sql}, pb.total_count {dir_sql}, pb.created_at DESC"
        elif sort_by == "total":
            order_sql = f"pb.total_count {dir_sql}, pb.created_at DESC"
        elif sort_by in ("issues", "failed"):
            order_sql = f"(pb.failed_count + pb.needs_verification_count + pb.paused_count) {dir_sql}, pb.failed_count {dir_sql}, pb.created_at DESC"
        else:
            order_sql = f"pb.created_at {dir_sql}, pb.id DESC"

        conn = self._conn()
        total = int(conn.execute(f"SELECT COUNT(*) FROM publish_batches pb {batch_where}", batch_params).fetchone()[0])

        # Compute matched item count across all matching batches
        match_join_clauses: list[str] = []
        match_join_params: list[Any] = []
        if channel in ("cloud", "local"):
            match_join_clauses.append("pb.channel = ?")
            match_join_params.append(channel)
        if visibility in ("public", "private"):
            match_join_clauses.append("pb.visibility = ?")
            match_join_params.append(visibility)
        if status == "published":
            match_join_clauses.append("pb.status = 'published'")
        elif status == "partial":
            match_join_clauses.append("pb.status = 'partial'")
        if item_filtered:
            match_join_clauses.extend(item_clauses)
            match_join_params.extend(item_params)
        if match_join_clauses:
            matched_items_total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM publish_items pi JOIN publish_batches pb ON pb.id = pi.batch_id "
                    f"WHERE {' AND '.join(match_join_clauses)}",
                    match_join_params,
                ).fetchone()[0]
            )
        else:
            matched_items_total = int(conn.execute("SELECT COUNT(*) FROM publish_items").fetchone()[0])

        total_pages = max(1, (total + page_size - 1) // page_size)
        if page > total_pages:
            page = total_pages
        offset = (page - 1) * page_size
        batch_rows = conn.execute(
            f"""
            SELECT pb.id, pb.channel, pb.visibility, pb.ai_declaration, pb.status,
                   pb.total_count, pb.published_count, pb.failed_count, pb.paused_count,
                   pb.needs_verification_count, pb.active_count,
                   pb.scheduled_count, pb.cancelled_count, pb.next_scheduled_at,
                   pb.circuit_breakers_json,
                   pb.created_by, pb.created_by_name, pb.created_at, pb.updated_at,
                   COALESCE(ba.work_count, 0) AS work_count
            FROM publish_batches pb
            LEFT JOIN (
                SELECT batch_id, COUNT(DISTINCT product_key) AS work_count
                FROM publish_items
                GROUP BY batch_id
            ) ba ON ba.batch_id = pb.id
            {batch_where}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*batch_params, page_size, offset],
        ).fetchall()

        batch_ids = [r["id"] for r in batch_rows]
        items_by_batch: dict[str, list[dict[str, Any]]] = {bid: [] for bid in batch_ids}
        matched_count_by_batch: dict[str, int] = {bid: 0 for bid in batch_ids}
        matched_works_by_batch: dict[str, set[str]] = {bid: set() for bid in batch_ids}
        meta_by_batch: dict[str, dict[str, Any]] = {}

        platform_order = {"xiaohongshu": 0, "douyin": 1, "channels": 2, "kuaishou": 3}

        if batch_ids:
            from publish_service import collect_item_task_set_ids
            placeholders = ",".join("?" for _ in batch_ids)
            # Load lightweight metadata for all items in the current page's batches
            meta_rows = conn.execute(
                f"""
                SELECT batch_id, product_key, title, institution_name, person_name,
                       platform, platform_name, status, task_set_id, item_json
                FROM publish_items
                WHERE batch_id IN ({placeholders})
                ORDER BY created_at ASC, rowid ASC
                """,
                batch_ids,
            ).fetchall()
            for mr in meta_rows:
                bid = mr["batch_id"]
                bm = meta_by_batch.setdefault(
                    bid,
                    {
                        "institutions": [],
                        "people": [],
                        "firstTitle": "",
                        "refreshableCount": 0,
                        "platforms": {},
                        "workKeys": set(),
                    },
                )
                if mr["product_key"]:
                    bm["workKeys"].add(mr["product_key"])
                if not bm["firstTitle"] and mr["title"]:
                    bm["firstTitle"] = mr["title"]
                inst = (mr["institution_name"] or "").strip()
                if inst and inst not in bm["institutions"]:
                    bm["institutions"].append(inst)
                pname = (mr["person_name"] or "").strip()
                if pname and pname not in bm["people"]:
                    bm["people"].append(pname)
                has_tid = bool((mr["task_set_id"] or "").strip())
                if not has_tid and mr["status"] != "published" and mr["item_json"]:
                    try:
                        has_tid = bool(collect_item_task_set_ids(json.loads(mr["item_json"])))
                    except Exception:
                        has_tid = False
                if has_tid and mr["status"] != "published":
                    bm["refreshableCount"] += 1
                pkey = mr["platform"] or ""
                if pkey:
                    ps = bm["platforms"].setdefault(
                        pkey,
                        {
                            "platform": pkey,
                            "platformName": mr["platform_name"] or pkey,
                            "total": 0,
                            "published": 0,
                            "failed": 0,
                            "paused": 0,
                            "needsVerification": 0,
                            "active": 0,
                            "scheduled": 0,
                            "cancelled": 0,
                        },
                    )
                    ps["total"] += 1
                    st_val = mr["status"] or ""
                    if st_val == "published":
                        ps["published"] += 1
                    elif st_val == "failed":
                        ps["failed"] += 1
                    elif st_val == "paused":
                        ps["paused"] += 1
                    elif st_val == "needs_verification":
                        ps["needsVerification"] += 1
                    elif st_val == "scheduled":
                        ps["scheduled"] += 1
                    elif st_val == "cancelled":
                        ps["cancelled"] += 1
                    elif st_val in ACTIVE_PUBLISH_STATUSES:
                        ps["active"] += 1

            # Load matched items (or matched counts when include_items is False)
            if item_filtered:
                if include_items:
                    item_rows = conn.execute(
                        f"""
                        SELECT pi.batch_id, pi.product_key, pi.item_json
                        FROM publish_items pi
                        JOIN publish_batches pb ON pb.id = pi.batch_id
                        WHERE pi.batch_id IN ({placeholders}) AND {item_filter_sql}
                        ORDER BY pi.created_at ASC, pi.rowid ASC
                        """,
                        [*batch_ids, *item_params],
                    ).fetchall()
                    for ir in item_rows:
                        bid = ir["batch_id"]
                        items_by_batch[bid].append(json.loads(ir["item_json"]))
                        matched_count_by_batch[bid] += 1
                        if ir["product_key"]:
                            matched_works_by_batch[bid].add(ir["product_key"])
                else:
                    cnt_rows = conn.execute(
                        f"""
                        SELECT pi.batch_id, COUNT(*) AS cnt, COUNT(DISTINCT pi.product_key) AS wcnt
                        FROM publish_items pi
                        JOIN publish_batches pb ON pb.id = pi.batch_id
                        WHERE pi.batch_id IN ({placeholders}) AND {item_filter_sql}
                        GROUP BY pi.batch_id
                        """,
                        [*batch_ids, *item_params],
                    ).fetchall()
                    for cr in cnt_rows:
                        matched_count_by_batch[cr["batch_id"]] = int(cr["cnt"] or 0)
                        matched_works_by_batch[cr["batch_id"]] = set(range(int(cr["wcnt"] or 0)))
            else:
                if include_items:
                    item_rows = conn.execute(
                        f"""
                        SELECT pi.batch_id, pi.product_key, pi.item_json
                        FROM publish_items pi
                        WHERE pi.batch_id IN ({placeholders})
                        ORDER BY pi.created_at ASC, pi.rowid ASC
                        """,
                        batch_ids,
                    ).fetchall()
                    for ir in item_rows:
                        bid = ir["batch_id"]
                        items_by_batch[bid].append(json.loads(ir["item_json"]))
                        matched_count_by_batch[bid] += 1
                        if ir["product_key"]:
                            matched_works_by_batch[bid].add(ir["product_key"])
                else:
                    for r in batch_rows:
                        bid = r["id"]
                        matched_count_by_batch[bid] = int(r["total_count"] or 0)
                        matched_works_by_batch[bid] = set(range(int(r["work_count"] or 0)))

        batches_out = []
        for r in batch_rows:
            bid = r["id"]
            bm = meta_by_batch.get(bid) or {}
            total_c = int(r["total_count"] or 0)
            pub_c = int(r["published_count"] or 0)
            fail_c = int(r["failed_count"] or 0)
            paused_c = int(r["paused_count"] or 0)
            verify_c = int(r["needs_verification_count"] or 0)
            active_c = int(r["active_count"] or 0)
            sched_c = int(r["scheduled_count"] or 0)
            cancel_c = int(r["cancelled_count"] or 0)
            next_sched = r["next_scheduled_at"]
            work_c = int(r["work_count"] or len(bm.get("workKeys") or ()))
            try:
                breakers = json.loads(r["circuit_breakers_json"] or "{}")
                if not isinstance(breakers, dict):
                    breakers = {}
            except Exception:
                breakers = {}
            tripped_plats = sorted(k for k, v in breakers.items() if isinstance(v, dict) and v.get("tripped"))
            plats_sorted = sorted(
                (bm.get("platforms") or {}).values(),
                key=lambda x: (platform_order.get(x["platform"], 99), x["platformName"]),
            )
            batches_out.append({
                "id": bid,
                "created": r["created_at"],
                "updated": r["updated_at"],
                "channel": r["channel"],
                "visibility": r["visibility"],
                "aiDeclaration": bool(r["ai_declaration"]),
                "createdBy": r["created_by"] or "",
                "createdByName": r["created_by_name"] or "",
                "workCount": work_c,
                "matchedWorkCount": len(matched_works_by_batch.get(bid) or ()),
                "progressPercent": round(pub_c * 100 / total_c) if total_c > 0 else 0,
                "refreshableCount": int(bm.get("refreshableCount") or 0),
                "institutions": bm.get("institutions") or [],
                "people": bm.get("people") or [],
                "firstTitle": bm.get("firstTitle") or "",
                "platforms": plats_sorted,
                "platformCircuitBreakers": breakers,
                "summary": {
                    "total": total_c,
                    "published": pub_c,
                    "failed": fail_c,
                    "paused": paused_c,
                    "needsVerification": verify_c,
                    "active": active_c,
                    "scheduled": sched_c,
                    "cancelled": cancel_c,
                    "nextScheduledAt": next_sched,
                    "trippedPlatforms": tripped_plats,
                    "status": r["status"],
                },
                "matchedCount": matched_count_by_batch.get(bid, 0),
                "items": items_by_batch.get(bid, []) if include_items else [],
            })

        agg = conn.execute(
            """
            SELECT COALESCE(SUM(total_count), 0) AS total_items,
                   COALESCE(SUM(active_count), 0) AS active_items,
                   COALESCE(SUM(scheduled_count), 0) AS scheduled_items,
                   COALESCE(SUM(cancelled_count), 0) AS cancelled_items,
                   MIN(CASE WHEN scheduled_count > 0 THEN next_scheduled_at END) AS next_scheduled_at,
                   COALESCE(SUM(published_count), 0) AS published_items,
                   COALESCE(SUM(failed_count), 0) AS failed_items,
                   COALESCE(SUM(paused_count), 0) AS paused_items,
                   COALESCE(SUM(needs_verification_count), 0) AS needs_verification_items,
                   COUNT(*) AS total_batches,
                   COALESCE(SUM(CASE WHEN active_count > 0 THEN 1 ELSE 0 END), 0) AS active_batches,
                   COALESCE(SUM(CASE WHEN scheduled_count > 0 THEN 1 ELSE 0 END), 0) AS scheduled_batches,
                   COALESCE(SUM(CASE WHEN status = 'published' THEN 1 ELSE 0 END), 0) AS published_batches,
                   COALESCE(SUM(CASE WHEN status = 'partial' THEN 1 ELSE 0 END), 0) AS partial_batches,
                   COALESCE(SUM(CASE WHEN failed_count > 0 OR needs_verification_count > 0 OR paused_count > 0 THEN 1 ELSE 0 END), 0) AS failed_batches
            FROM publish_batches
            """
        ).fetchone()
        return {
            "items": batches_out,
            "total": total,
            "matchedItems": matched_items_total,
            "filtered": filtered,
            "page": page,
            "pageSize": page_size,
            "totalPages": total_pages,
            "sortBy": sort_by,
            "sortOrder": sort_order,
            "tabCounts": {
                "all": int(agg["total_batches"] or 0),
                "scheduled": int(agg["scheduled_batches"] or 0),
                "active": int(agg["active_batches"] or 0),
                "published": int(agg["published_batches"] or 0),
                "partial": int(agg["partial_batches"] or 0),
                "failed": int(agg["failed_batches"] or 0),
            },
            "summary": {
                "totalItems": int(agg["total_items"] or 0),
                "activeItems": int(agg["active_items"] or 0),
                "scheduledItems": int(agg["scheduled_items"] or 0),
                "cancelledItems": int(agg["cancelled_items"] or 0),
                "nextScheduledAt": agg["next_scheduled_at"],
                "publishedItems": int(agg["published_items"] or 0),
                "failedItems": int(agg["failed_items"] or 0),
                "pausedItems": int(agg["paused_items"] or 0),
                "needsVerificationItems": int(agg["needs_verification_items"] or 0),
                "totalBatches": int(agg["total_batches"] or 0),
                "activeBatches": int(agg["active_batches"] or 0),
                "scheduledBatches": int(agg["scheduled_batches"] or 0),
                "scheduledOfflineAccounts": self.app.publish.scheduled_offline_accounts(),
            },
        }

    def query_publish_batch_detail(
        self,
        batch_id: str,
        *,
        mode: str = "works",
        page: int = 1,
        page_size: int = 10,
        status: str = "all",
        platform: str = "",
        person_id: str = "",
        q: str = "",
        sort_by: str = "order",
        sort_order: str = "asc",
    ) -> dict[str, Any]:
        """Paginated, sortable, filterable query for a single publish batch (works-grouped or flat platform items)."""
        self.ensure_synced()
        mode = "items" if (mode or "works").strip().lower() == "items" else "works"
        page, page_size = _clamp_pagination(page, page_size, default_size=10, max_size=100)
        status = (status or "all").strip()
        platform = (platform or "").strip()
        person_id = (person_id or "").strip()
        sort_by = (sort_by or "order").strip().lower()
        sort_order = "desc" if (sort_order or "asc").strip().lower() == "desc" else "asc"
        tokens = _search_tokens(q)

        conn = self._conn()
        brow = conn.execute(
            """
            SELECT id, channel, visibility, ai_declaration, status,
                   total_count, published_count, failed_count, paused_count,
                   needs_verification_count, active_count,
                   scheduled_count, cancelled_count, next_scheduled_at,
                   circuit_breakers_json,
                   created_by, created_by_name, created_at, updated_at
            FROM publish_batches
            WHERE id = ?
            """,
            (batch_id,),
        ).fetchone()
        if not brow:
            raise ValueError("发布批次不存在。")

        from publish_service import collect_item_task_set_ids, enrich_item_error_meta
        raw_item_rows = conn.execute(
            """
            SELECT id, product_key, person_id, item_json
            FROM publish_items
            WHERE batch_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (batch_id,),
        ).fetchall()

        all_items: list[dict[str, Any]] = []
        work_order_map: dict[str, int] = {}
        for r in raw_item_rows:
            obj = enrich_item_error_meta(json.loads(r["item_json"]))
            pk = str(obj.get("productKey") or r["product_key"] or "")
            if pk and pk not in work_order_map:
                work_order_map[pk] = len(work_order_map) + 1
            obj["productKey"] = pk
            obj["order"] = work_order_map.get(pk, len(all_items) + 1)
            if not obj.get("personId") and r["person_id"]:
                obj["personId"] = r["person_id"]
            all_items.append(obj)

        # Enrich with live product media URLs & duration from products table when available
        pkeys = list(work_order_map.keys())
        product_media: dict[str, dict[str, Any]] = {}
        if pkeys:
            from media_variants import derive_cover_thumb_url, derive_video_preview_url
            placeholders = ",".join("?" for _ in pkeys)
            prows = conn.execute(
                f"""
                SELECT product_key, cover_url, video_url, package_url, duration_seconds, video_size_bytes
                FROM products
                WHERE product_key IN ({placeholders})
                """,
                pkeys,
            ).fetchall()
            for pr in prows:
                cov = pr["cover_url"] or ""
                vid = pr["video_url"] or ""
                product_media[pr["product_key"]] = {
                    "cover": cov,
                    "coverThumb": derive_cover_thumb_url(cov),
                    "video": vid,
                    "videoPreview": derive_video_preview_url(vid),
                    "package": pr["package_url"] or "",
                    "duration": pr["duration_seconds"],
                    "videoSizeBytes": pr["video_size_bytes"],
                }

        platform_order = {"xiaohongshu": 0, "douyin": 1, "channels": 2, "kuaishou": 3}
        institutions: list[str] = []
        people_list: list[dict[str, str]] = []
        seen_people: set[str] = set()
        platforms_map: dict[str, dict[str, Any]] = {}
        refreshable_count = 0

        for it in all_items:
            pm = product_media.get(it["productKey"])
            if pm:
                it["video"] = pm["video"]
                it["videoPreview"] = pm["videoPreview"]
                it["package"] = pm["package"]
                it["duration"] = pm["duration"]
                it["videoSizeBytes"] = pm["videoSizeBytes"]
                if pm["cover"]:
                    it["cover"] = pm["cover"]
                if pm["coverThumb"]:
                    it["coverThumb"] = pm["coverThumb"]
            inst = (it.get("institutionName") or "").strip()
            if inst and inst not in institutions:
                institutions.append(inst)
            pid = str(it.get("personId") or "")
            pname = (it.get("personName") or "").strip()
            pkey_person = pid or pname
            if pkey_person and pkey_person not in seen_people:
                seen_people.add(pkey_person)
                people_list.append({"id": pid, "name": pname or pid})
            if collect_item_task_set_ids(it) and it.get("status") != "published":
                refreshable_count += 1
            pl = it.get("platform") or ""
            if pl:
                ps = platforms_map.setdefault(
                    pl,
                    {
                        "platform": pl,
                        "platformName": it.get("platformName") or pl,
                        "total": 0,
                        "published": 0,
                        "failed": 0,
                        "paused": 0,
                        "needsVerification": 0,
                        "active": 0,
                        "scheduled": 0,
                        "cancelled": 0,
                    },
                )
                ps["total"] += 1
                st_val = it.get("status") or ""
                if st_val == "published":
                    ps["published"] += 1
                elif st_val == "failed":
                    ps["failed"] += 1
                elif st_val == "paused":
                    ps["paused"] += 1
                elif st_val == "needs_verification":
                    ps["needsVerification"] += 1
                elif st_val == "scheduled":
                    ps["scheduled"] += 1
                elif st_val == "cancelled":
                    ps["cancelled"] += 1
                elif st_val in ACTIVE_PUBLISH_STATUSES:
                    ps["active"] += 1

        total_c = int(brow["total_count"] or len(all_items))
        pub_c = int(brow["published_count"] or 0)
        fail_c = int(brow["failed_count"] or 0)
        paused_c = int(brow["paused_count"] or 0)
        verify_c = int(brow["needs_verification_count"] or 0)
        active_c = int(brow["active_count"] or 0)
        sched_c = int(brow["scheduled_count"] or 0)
        cancel_c = int(brow["cancelled_count"] or 0)
        next_sched = brow["next_scheduled_at"]
        try:
            breakers = json.loads(brow["circuit_breakers_json"] or "{}")
            if not isinstance(breakers, dict):
                breakers = {}
        except Exception:
            breakers = {}
        tripped_plats = sorted(k for k, v in breakers.items() if isinstance(v, dict) and v.get("tripped"))
        plats_sorted = sorted(
            platforms_map.values(),
            key=lambda x: (platform_order.get(x["platform"], 99), x["platformName"]),
        )
        batch_header = {
            "id": brow["id"],
            "created": brow["created_at"],
            "updated": brow["updated_at"],
            "channel": brow["channel"],
            "visibility": brow["visibility"],
            "aiDeclaration": bool(brow["ai_declaration"]),
            "createdBy": brow["created_by"] or "",
            "createdByName": brow["created_by_name"] or "",
            "institutions": institutions,
            "people": people_list,
            "platforms": plats_sorted,
            "platformCircuitBreakers": breakers,
            "summary": {
                "total": total_c,
                "published": pub_c,
                "failed": fail_c,
                "paused": paused_c,
                "needsVerification": verify_c,
                "active": active_c,
                "scheduled": sched_c,
                "cancelled": cancel_c,
                "nextScheduledAt": next_sched,
                "trippedPlatforms": tripped_plats,
                "status": brow["status"],
                "workCount": len(work_order_map),
                "refreshableCount": refreshable_count,
                "progressPercent": round(pub_c * 100 / total_c) if total_c > 0 else 0,
            },
        }

        status_rank = {
            "needs_verification": 1,
            "failed": 2,
            "paused": 2.5,
            "uploading": 3,
            "validating": 4,
            "submitting": 5,
            "polling": 6,
            "checking": 7,
            "queued": 8,
            "scheduled": 8.2,
            "running": 5,
            "partial": 4,
            "published": 9,
            "cancelled": 10,
        }
        reverse = sort_order == "desc"

        if mode == "works":
            works_map: dict[str, dict[str, Any]] = {}
            for it in all_items:
                pk = it["productKey"]
                g = works_map.get(pk)
                if g is None:
                    g = {
                        "productKey": pk,
                        "order": it["order"],
                        "taskId": it.get("taskId") or "",
                        "index": int(it.get("index", 0)),
                        "version": it.get("version") or "original",
                        "title": it.get("title") or "",
                        "description": it.get("description") or "",
                        "institutionName": it.get("institutionName") or "",
                        "personId": it.get("personId") or "",
                        "personName": it.get("personName") or "",
                        "coverUrl": it.get("coverUrl") or "",
                        "cover": it.get("cover") or it.get("coverUrl") or "",
                        "coverThumb": it.get("coverThumb") or it.get("coverUrl") or "",
                        "video": it.get("video") or "",
                        "videoPreview": it.get("videoPreview") or "",
                        "package": it.get("package") or "",
                        "duration": it.get("duration"),
                        "videoSizeBytes": it.get("videoSizeBytes"),
                        "items": [],
                    }
                    works_map[pk] = g
                g["items"].append(it)

            all_works: list[dict[str, Any]] = []
            for g in works_map.values():
                sub = sorted(g["items"], key=lambda x: (platform_order.get(x.get("platform") or "", 99), x.get("platformName") or ""))
                g["items"] = sub
                tot = len(sub)
                pub = sum(1 for x in sub if x.get("status") == "published")
                fail = sum(1 for x in sub if x.get("status") == "failed")
                paused_n = sum(1 for x in sub if x.get("status") == "paused")
                ver = sum(1 for x in sub if x.get("status") == "needs_verification")
                act = sum(1 for x in sub if x.get("status") in ACTIVE_PUBLISH_STATUSES)
                sched_n = sum(1 for x in sub if x.get("status") == "scheduled")
                cancel_n = sum(1 for x in sub if x.get("status") == "cancelled")
                missed_n = sum(1 for x in sub if x.get("status") == "failed" and x.get("errorCategory") == "schedule_missed")
                sched_times = [float(x["scheduledAt"]) for x in sub if x.get("status") == "scheduled" and x.get("scheduledAt")]
                ref = sum(1 for x in sub if collect_item_task_set_ids(x) and x.get("status") != "published")
                if act:
                    overall = "running"
                elif sched_n:
                    overall = "scheduled"
                elif tot and pub == tot:
                    overall = "published"
                elif ver:
                    overall = "needs_verification"
                elif paused_n:
                    overall = "paused"
                elif pub and fail:
                    overall = "partial"
                elif fail:
                    overall = "failed"
                elif tot and cancel_n == tot:
                    overall = "cancelled"
                elif pub:
                    overall = "partial"
                else:
                    overall = "published"
                latest = max(sub, key=lambda x: float(x.get("updated") or 0))
                pub_times = [float(x["publishedAt"]) for x in sub if x.get("publishedAt")]
                focus_item = (
                    next((x for x in sub if x.get("status") == "needs_verification"), None)
                    or next((x for x in sub if x.get("status") == "failed"), None)
                    or next((x for x in sub if x.get("status") == "paused"), None)
                    or next((x for x in sub if x.get("status") in ACTIVE_PUBLISH_STATUSES), None)
                    or next((x for x in sub if x.get("status") == "scheduled"), None)
                    or latest
                )
                g.update({
                    "total": tot,
                    "published": pub,
                    "failed": fail,
                    "paused": paused_n,
                    "needsVerification": ver,
                    "active": act,
                    "scheduled": sched_n,
                    "cancelled": cancel_n,
                    "missed": missed_n,
                    "nextScheduledAt": min(sched_times) if sched_times else None,
                    "refreshableCount": ref,
                    "overall": overall,
                    "updated": float(latest.get("updated") or brow["created_at"] or 0),
                    "publishedAt": max(pub_times) if pub_times else None,
                    "highlightMessage": str(focus_item.get("message") or ""),
                    "highlightStatus": str(focus_item.get("status") or overall),
                    "highlightErrorCategory": str(focus_item.get("errorCategory") or ""),
                    "highlightErrorLabel": str(focus_item.get("errorLabel") or ""),
                })
                all_works.append(g)

            tab_counts = {
                "all": len(all_works),
                "scheduled": sum(1 for w in all_works if w["scheduled"] > 0),
                "active": sum(1 for w in all_works if w["active"] > 0),
                "published": sum(1 for w in all_works if w["overall"] == "published"),
                "failed": sum(1 for w in all_works if w["failed"] > 0 or w["paused"] > 0),
                "paused": sum(1 for w in all_works if w["paused"] > 0),
                "needs_verification": sum(1 for w in all_works if w["needsVerification"] > 0),
                "cancelled": sum(1 for w in all_works if w["cancelled"] > 0),
            }

            filtered_works = []
            for w in all_works:
                if status == "scheduled" and w["scheduled"] == 0:
                    continue
                if status == "active" and w["active"] == 0:
                    continue
                if status == "published" and w["overall"] != "published":
                    continue
                if status == "failed" and (w["failed"] + w["paused"]) == 0:
                    continue
                if status == "paused" and w["paused"] == 0:
                    continue
                if status == "needs_verification" and w["needsVerification"] == 0:
                    continue
                if status == "cancelled" and w["cancelled"] == 0:
                    continue
                if status == "attention" and (w["failed"] + w["needsVerification"] + w["paused"]) == 0:
                    continue
                if platform and not any(x.get("platform") == platform for x in w["items"]):
                    continue
                if person_id and w["personId"] != person_id:
                    continue
                if tokens:
                    hay = " ".join([
                        w["title"],
                        w["institutionName"],
                        w["personName"],
                        *(
                            f"{x.get('platformName', '')} {x.get('accountName', '')} {x.get('accountId', '')} "
                            f"{x.get('taskSetId', '')} {x.get('message', '')}"
                            for x in w["items"]
                        ),
                    ]).lower()
                    if not all(tok in hay for tok in tokens):
                        continue
                filtered_works.append(w)

            if sort_by == "updated":
                filtered_works.sort(key=lambda w: (w["updated"], -w["order"]), reverse=reverse)
            elif sort_by == "published":
                filtered_works.sort(key=lambda w: (float(w["publishedAt"] or 0), w["updated"]), reverse=reverse)
            elif sort_by == "status":
                filtered_works.sort(key=lambda w: (status_rank.get(w["overall"], 9), w["order"]), reverse=reverse)
            elif sort_by == "title":
                filtered_works.sort(key=lambda w: (w["title"].lower(), w["order"]), reverse=reverse)
            else:
                filtered_works.sort(key=lambda w: w["order"], reverse=reverse)

            total = len(filtered_works)
            total_pages = max(1, (total + page_size - 1) // page_size)
            if page > total_pages:
                page = total_pages
            offset = (page - 1) * page_size
            return {
                "batch": batch_header,
                "mode": "works",
                "items": filtered_works[offset : offset + page_size],
                "total": total,
                "page": page,
                "pageSize": page_size,
                "totalPages": total_pages,
                "sortBy": sort_by,
                "sortOrder": sort_order,
                "tabCounts": tab_counts,
            }

        # mode == "items" (flat platform items)
        tab_counts = {
            "all": len(all_items),
            "scheduled": sum(1 for x in all_items if x.get("status") == "scheduled"),
            "active": sum(1 for x in all_items if x.get("status") in ACTIVE_PUBLISH_STATUSES),
            "published": sum(1 for x in all_items if x.get("status") == "published"),
            "failed": sum(1 for x in all_items if x.get("status") in ("failed", "paused")),
            "paused": sum(1 for x in all_items if x.get("status") == "paused"),
            "needs_verification": sum(1 for x in all_items if x.get("status") == "needs_verification"),
            "cancelled": sum(1 for x in all_items if x.get("status") == "cancelled"),
        }

        filtered_items = []
        for it in all_items:
            st_val = it.get("status") or ""
            if status == "scheduled" and st_val != "scheduled":
                continue
            if status == "active" and st_val not in ACTIVE_PUBLISH_STATUSES:
                continue
            if status == "published" and st_val != "published":
                continue
            if status == "failed" and st_val not in ("failed", "paused"):
                continue
            if status == "paused" and st_val != "paused":
                continue
            if status == "needs_verification" and st_val != "needs_verification":
                continue
            if status == "cancelled" and st_val != "cancelled":
                continue
            if status == "attention" and st_val not in ("failed", "needs_verification", "paused"):
                continue
            if platform and it.get("platform") != platform:
                continue
            if person_id and (it.get("personId") or "") != person_id:
                continue
            if tokens:
                hay = " ".join([
                    str(it.get("title") or ""),
                    str(it.get("institutionName") or ""),
                    str(it.get("personName") or ""),
                    str(it.get("platformName") or ""),
                    str(it.get("accountName") or ""),
                    str(it.get("accountId") or ""),
                    str(it.get("taskSetId") or ""),
                    str(it.get("message") or ""),
                ]).lower()
                if not all(tok in hay for tok in tokens):
                    continue
            filtered_items.append(it)

        if sort_by == "updated":
            filtered_items.sort(key=lambda x: (float(x.get("updated") or 0), -x["order"]), reverse=reverse)
        elif sort_by == "published":
            filtered_items.sort(key=lambda x: (float(x.get("publishedAt") or 0), float(x.get("updated") or 0)), reverse=reverse)
        elif sort_by == "status":
            filtered_items.sort(key=lambda x: (status_rank.get(x.get("status") or "", 9), x["order"]), reverse=reverse)
        elif sort_by == "title":
            filtered_items.sort(key=lambda x: (str(x.get("title") or "").lower(), x["order"]), reverse=reverse)
        elif sort_by == "platform":
            filtered_items.sort(key=lambda x: (platform_order.get(x.get("platform") or "", 99), x["order"]), reverse=reverse)
        else:
            filtered_items.sort(key=lambda x: (x["order"], platform_order.get(x.get("platform") or "", 99)), reverse=reverse)

        total = len(filtered_items)
        total_pages = max(1, (total + page_size - 1) // page_size)
        if page > total_pages:
            page = total_pages
        offset = (page - 1) * page_size
        return {
            "batch": batch_header,
            "mode": "items",
            "items": filtered_items[offset : offset + page_size],
            "total": total,
            "page": page,
            "pageSize": page_size,
            "totalPages": total_pages,
            "sortBy": sort_by,
            "sortOrder": sort_order,
            "tabCounts": tab_counts,
        }

    def list_institutions_fast(self) -> list[dict[str, Any]]:
        self.ensure_synced()
        rows = self._conn().execute(
            "SELECT summary_json FROM institutions_index ORDER BY updated_at DESC"
        ).fetchall()
        return [json.loads(r["summary_json"]) for r in rows]

    def nav_counts(self) -> dict[str, int]:
        self.ensure_synced()
        conn = self._conn()
        active_tasks = int(
            conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE status NOT IN ('completed','partial','accepted','awaiting_acceptance','cancelled','timed_out')"
            ).fetchone()[0]
        )
        total_tasks = int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
        total_works = int(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0])
        active_publish = int(
            conn.execute("SELECT COALESCE(SUM(active_count), 0) FROM publish_batches").fetchone()[0]
        )
        scheduled_publish = int(
            conn.execute("SELECT COALESCE(SUM(scheduled_count), 0) FROM publish_batches").fetchone()[0]
        )
        return {
            "activeTasks": active_tasks,
            "totalTasks": total_tasks,
            "totalWorks": total_works,
            "activePublish": active_publish,
            "scheduledPublish": scheduled_publish,
        }

    def active_or_recent_tasks(self, limit: int = 30) -> list[dict[str, Any]]:
        """Bounded task snapshot for /api/state (live executing tasks + most recent historical tasks)."""
        self.ensure_synced()
        rows = self._conn().execute(
            """
            SELECT summary_json FROM tasks
            WHERE status IN ('queued','running','stopping','needs_input')
            UNION
            SELECT summary_json FROM (
                SELECT summary_json, created_at FROM tasks ORDER BY created_at DESC LIMIT ?
            )
            """,
            (limit,),
        ).fetchall()
        items = [json.loads(r["summary_json"]) for r in rows]
        items.sort(key=lambda x: x.get("created", 0), reverse=True)
        return items

    def publish_overview_for_state(self, limit: int = 15) -> dict[str, Any]:
        """Lightweight publish state for /api/state backed by SQLite."""
        self.ensure_synced()
        page_data = self.query_publish_batches(page=1, page_size=limit)
        conn = self._conn()
        prod_rows = conn.execute(
            "SELECT product_key, publish_json FROM products WHERE publish_overall != 'unpublished'"
        ).fetchall()
        statuses = {}
        for r in prod_rows:
            try:
                val = json.loads(r["publish_json"])
                if val:
                    statuses[r["product_key"]] = val
            except json.JSONDecodeError:
                pass
        return {
            "settings": self.app.publish.public_settings(),
            "accounts": self.app.publish.cached_accounts(),
            "batches": page_data["items"],
            "summary": page_data["summary"],
            "productStatuses": statuses,
            "activeCount": page_data["summary"]["activeItems"],
            "scheduledCount": page_data["summary"].get("scheduledItems", 0),
            "scheduledOfflineAccounts": page_data["summary"].get("scheduledOfflineAccounts", []),
        }

    def due_scheduled_publish_items(self, now: float) -> list[tuple[str, str]]:
        """Fast SQL lookup for scheduled publish items whose scheduled_at has arrived."""
        self.ensure_synced()
        rows = self._conn().execute(
            """
            SELECT batch_id, id FROM publish_items
            WHERE status = 'scheduled' AND scheduled_at IS NOT NULL AND scheduled_at <= ?
            ORDER BY scheduled_at ASC, created_at ASC
            """,
            (float(now),),
        ).fetchall()
        return [(str(r["batch_id"]), str(r["id"])) for r in rows]

    def pending_publish_work(self, now: float) -> list[tuple[str, str, str]]:
        """Fast SQL lookup for publish_service.tick() instead of scanning batches directory."""
        return [(bid, iid, mode) for bid, iid, mode, _ in self.pending_publish_work_detailed(now)]

    def pending_publish_work_detailed(self, now: float) -> list[tuple[str, str, str, str]]:
        """Fast SQL lookup including platform for per-platform pacing in publish_service.tick()."""
        self.ensure_synced()
        rows = self._conn().execute(
            """
            SELECT batch_id, id, status, platform FROM publish_items
            WHERE status = 'queued' OR (status = 'polling' AND next_poll_at <= ?)
            ORDER BY CASE WHEN status = 'polling' THEN 0 ELSE 1 END, created_at ASC
            """,
            (now,),
        ).fetchall()
        return [(r["batch_id"], r["id"], "execute" if r["status"] == "queued" else "poll", str(r["platform"] or "")) for r in rows]

    def reconcilable_failed_publish_items(
        self,
        now: float,
        *,
        window_seconds: float = 48 * 3600.0,
        limit: int = 50,
    ) -> list[tuple[str, str, str, str, float]]:
        """Fast SQL lookup for recent failed/needs_verification items eligible for background Yixiaoer reconciliation."""
        self.ensure_synced()
        cutoff = float(now) - float(window_seconds)
        rows = self._conn().execute(
            """
            SELECT batch_id, id, product_key, platform, updated_at FROM publish_items
            WHERE status IN ('failed', 'needs_verification')
              AND updated_at >= ?
              AND (task_set_id != '' OR item_json LIKE '%taskSetId%')
              AND NOT EXISTS (
                  SELECT 1 FROM publish_items p2
                  WHERE p2.product_key = publish_items.product_key
                    AND p2.platform = publish_items.platform
                    AND p2.status IN ('published', 'scheduled', 'queued', 'checking', 'uploading', 'validating', 'submitting', 'polling')
              )
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (cutoff, int(limit)),
        ).fetchall()
        return [
            (
                str(r["batch_id"]),
                str(r["id"]),
                str(r["product_key"] or ""),
                str(r["platform"] or ""),
                float(r["updated_at"] or 0.0),
            )
            for r in rows
        ]
