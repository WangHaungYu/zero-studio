"""zero-studio 下載佇列（獨立模組）：佇列存伺服器資料庫，不存網頁記憶體。

重開網頁、換裝置、伺服器重啟，佇列都還在：
- 每個使用者的佇列存在 SQLite（跟 users.db 同一顆、同一掛載目錄，
  重建容器不會消失，因為 downloads 是 bind mount）。
- 狀態：waiting（等待）/ downloading（下載中）/ done（完成）/
  failed（失敗可重試）/ paused（暫停）。
- 下載中途關掉網頁：該項停在 downloading + 已下載百分比；
  重新打開網頁讀回佇列，逾時沒心跳的 downloading 自動回到
  waiting，續傳從已下載的段落接，不重下、不消失。
"""
from __future__ import annotations

import sqlite3
import time

STATUSES = ("waiting", "downloading", "done", "failed", "paused")
# downloading 超過這麼久沒更新進度，視為中斷，自動回 waiting 等續傳
STALE_SECONDS = 120


class DownloadQueue:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._init()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS download_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'waiting',
                    percent REAL NOT NULL DEFAULT 0,
                    sort_order INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(username, filename)
                )
                """
            )

    def add(self, username: str, filenames: list[str]) -> list[dict]:
        """加入佇列；已在佇列或已完成的不重複加（除非先移除）。"""
        now = time.time()
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) AS m FROM download_queue WHERE username=?",
                (username,),
            ).fetchone()
            order = row["m"]
            for name in filenames:
                order += 1
                conn.execute(
                    """
                    INSERT INTO download_queue
                        (username, filename, status, percent, sort_order, created_at, updated_at)
                    VALUES (?, ?, 'waiting', 0, ?, ?, ?)
                    ON CONFLICT(username, filename) DO UPDATE SET
                        status = CASE WHEN download_queue.status IN ('done', 'downloading')
                                      THEN download_queue.status ELSE 'waiting' END,
                        updated_at = excluded.updated_at
                    """,
                    (username, name, order, now, now),
                )
        return self.list(username)

    def list(self, username: str) -> list[dict]:
        self.recover_stale(username)
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM download_queue WHERE username=? ORDER BY sort_order, id",
                (username,),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_status(self, username: str, filename: str, status: str,
                   percent: float | None = None) -> None:
        assert status in STATUSES, status
        with self._conn() as conn:
            if percent is None:
                conn.execute(
                    "UPDATE download_queue SET status=?, updated_at=? "
                    "WHERE username=? AND filename=?",
                    (status, time.time(), username, filename),
                )
            else:
                conn.execute(
                    "UPDATE download_queue SET status=?, percent=?, updated_at=? "
                    "WHERE username=? AND filename=?",
                    (status, percent, time.time(), username, filename),
                )

    def remove(self, username: str, filename: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM download_queue WHERE username=? AND filename=?",
                (username, filename),
            )

    def clear_done(self, username: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM download_queue WHERE username=? AND status='done'",
                (username,),
            )

    def next_waiting(self, username: str) -> dict | None:
        """下一個要下載的；同時只跑一個，避免塞爆區網。"""
        items = self.list(username)
        if any(i["status"] == "downloading" for i in items):
            return None
        for i in items:
            if i["status"] == "waiting":
                return i
        return None

    def recover_stale(self, username: str) -> None:
        """關網頁/斷線後卡在 downloading 的，逾時自動回 waiting 續傳。"""
        cutoff = time.time() - STALE_SECONDS
        with self._conn() as conn:
            conn.execute(
                "UPDATE download_queue SET status='waiting', updated_at=? "
                "WHERE username=? AND status='downloading' AND updated_at < ?",
                (time.time(), username, cutoff),
            )

    def rename_file(self, username: str, old: str, new: str) -> None:
        """檔案改名時同步佇列紀錄，佇列不會指向不存在的舊檔名。"""
        with self._conn() as conn:
            conn.execute(
                "UPDATE download_queue SET filename=?, updated_at=? "
                "WHERE username=? AND filename=?",
                (new, time.time(), username, old),
            )
