from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH

# 并发写靠 sqlite 的保留锁串行化：停主舱与改 sidecar 绝不会交错成双结局。
BUSY_TIMEOUT_MS = 10000


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(
        DB_PATH,
        check_same_thread=False,
        timeout=BUSY_TIMEOUT_MS / 1000,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def write_tx():
    """立即写事务（BEGIN IMMEDIATE）。

    停主舱、改 sidecar 等多语句写入全部走这里：
      - BEGIN IMMEDIATE 在事务一开始就拿写锁，后来的写者排队等待，
        读到的一定是前者提交后的状态，天然串行化，不会双结局；
      - 任一步抛错则整票 ROLLBACK，半截失败不留脏状态、也不留启停单。
    """
    conn = connect()
    conn.isolation_level = None  # 显式事务控制
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def _ensure_column(conn: sqlite3.Connection, table: str, name: str, ddl: str) -> None:
    """给既有库补列，新库执行时为空操作。"""
    if name not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS images (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          tag TEXT NOT NULL,
          pull_state TEXT NOT NULL,
          layers_done INTEGER NOT NULL DEFAULT 0,
          layers_total INTEGER NOT NULL DEFAULT 4,
          ready_at TEXT
        );
        CREATE TABLE IF NOT EXISTS pods (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          image_id INTEGER,
          run_state TEXT NOT NULL,
          sidecar TEXT,
          sidecar_state TEXT NOT NULL DEFAULT '无',
          cpu_quota REAL NOT NULL DEFAULT 1.0,
          mem_quota_mb INTEGER NOT NULL DEFAULT 512,
          rev INTEGER NOT NULL DEFAULT 0,
          FOREIGN KEY(image_id) REFERENCES images(id)
        );
        CREATE TABLE IF NOT EXISTS start_orders (
          id INTEGER PRIMARY KEY,
          pod_id INTEGER NOT NULL,
          action TEXT NOT NULL,
          target_image_id INTEGER,
          status TEXT NOT NULL,
          note TEXT,
          sidecar_fate TEXT,
          created_at TEXT NOT NULL,
          FOREIGN KEY(pod_id) REFERENCES pods(id)
        );
        CREATE TABLE IF NOT EXISTS probes (
          id INTEGER PRIMARY KEY,
          pod_id INTEGER NOT NULL UNIQUE,
          color TEXT NOT NULL,
          fail_streak INTEGER NOT NULL DEFAULT 0,
          updated_at TEXT,
          FOREIGN KEY(pod_id) REFERENCES pods(id)
        );
        CREATE TABLE IF NOT EXISTS quotas (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          cpu_used REAL NOT NULL,
          cpu_limit REAL NOT NULL,
          mem_used_mb INTEGER NOT NULL,
          mem_limit_mb INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS restart_policy (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          mode TEXT NOT NULL,
          backoff_sec INTEGER NOT NULL DEFAULT 5
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY,
          kind TEXT NOT NULL,
          ref TEXT,
          detail TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        """
    )
    # 兼容旧库：补齐 sidecar 生命周期与并发版本列。
    _ensure_column(conn, "pods", "sidecar_state", "sidecar_state TEXT NOT NULL DEFAULT '无'")
    _ensure_column(conn, "pods", "rev", "rev INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "start_orders", "sidecar_fate", "sidecar_fate TEXT")

    # 清除旧版假灯层（sidecar_mask/side25）遗留的表面设置：
    # 这些键只服务于「事务外涂色/回挂」，与架构 A 的同命运可核互斥，
    # 升级旧库时一并抹掉，防止历史假灯状态残留影响对读。
    conn.execute(
        """
        DELETE FROM settings
        WHERE key LIKE '%side25%'
           OR key LIKE 'mask_%'
           OR key IN ('surface_ok', 'surface_last', 'ledger_tag')
        """
    )
