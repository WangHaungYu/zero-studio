"""zero-studio 下載狀態追蹤子模組：已下載標示的判定與保存。

上層模組 cloud_download 的子模組，只管 download_tracking 資料表：
每個檔案送出過的區間、覆蓋率、完成時間。佇列本身在 queue_store.py，
Range 解析在 resumable.py，HTTP 路由在 routes.py。
"""
from __future__ import annotations

import json as _json
import sqlite3
import time

from .resumable import RangeCoverage

# --- 下載狀態追蹤：每個檔案送出過的區間、是否已下載完成 ---


class DownloadTracker:
    """存 SQLite：username+filename -> etag/size/已送區間/完成時間。
    檔案換版（etag 不同）自動重置，不拿舊紀錄誤標已下載。"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS download_tracking (
                    username TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    etag TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    intervals TEXT NOT NULL DEFAULT '[]',
                    completed_at REAL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (username, filename)
                )
                """
            )

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _load(self, conn, username, filename, etag, size) -> RangeCoverage:
        row = conn.execute(
            "SELECT * FROM download_tracking WHERE username=? AND filename=?",
            (username, filename),
        ).fetchone()
        if row is None or row["etag"] != etag or row["size"] != size:
            return RangeCoverage(size)
        return RangeCoverage(size, [tuple(x) for x in _json.loads(row["intervals"])])

    def record(self, username: str, filename: str, etag: str, size: int,
               start: int, end: int) -> dict:
        """記錄一段已送出的位元組，回傳最新狀態。"""
        now = time.time()
        with self._conn() as conn:
            cov = self._load(conn, username, filename, etag, size)
            cov.add(start, end)
            row = conn.execute(
                "SELECT completed_at FROM download_tracking WHERE username=? AND filename=?",
                (username, filename),
            ).fetchone()
            completed_at = row["completed_at"] if row else None
            if cov.complete and not completed_at:
                completed_at = now
            conn.execute(
                """
                INSERT INTO download_tracking
                    (username, filename, etag, size, intervals, completed_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(username, filename) DO UPDATE SET
                    etag=excluded.etag, size=excluded.size,
                    intervals=excluded.intervals,
                    completed_at=excluded.completed_at,
                    updated_at=excluded.updated_at
                """,
                (username, filename, etag, size,
                 _json.dumps(cov.intervals), completed_at, now),
            )
        return {"status": cov.status(), "percent": cov.percent,
                "completed_at": completed_at}

    def status_for(self, username: str, filename: str, etag: str, size: int) -> dict:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM download_tracking WHERE username=? AND filename=?",
                (username, filename),
            ).fetchone()
            cov = self._load(conn, username, filename, etag, size)
        completed_at = None
        if row is not None and row["etag"] == etag and row["size"] == size:
            completed_at = row["completed_at"]
        return {"status": cov.status(), "percent": cov.percent,
                "completed_at": completed_at}

    def mark_downloaded(self, username: str, filename: str, etag: str, size: int) -> dict:
        return self.record(username, filename, etag, size, 0, size - 1) if size else \
            {"status": "downloaded", "percent": 100.0, "completed_at": time.time()}

    def reset(self, username: str, filename: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM download_tracking WHERE username=? AND filename=?",
                (username, filename),
            )

    def rename_file(self, username: str, old: str, new: str) -> None:
        """檔案改名時同步已下載紀錄，標示不會消失。"""
        with self._conn() as conn:
            conn.execute(
                "UPDATE download_tracking SET filename=?, updated_at=? "
                "WHERE username=? AND filename=?",
                (new, time.time(), username, old),
            )

    def status_for_many(self, username: str, files: list[tuple[str, str, int]]) -> dict:
        """一次查全部檔案的已下載狀態（files=[(name, etag, size)]）。

        雲端空間有上萬檔時，逐檔開 DB 連線查詢會把伺服器拖到轉圈圈；
        這裡只開一次連線、查一次，記憶體裡對照。
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT filename, etag, size, intervals, completed_at "
                "FROM download_tracking WHERE username=?",
                (username,),
            ).fetchall()
        by_name = {r["filename"]: r for r in rows}
        result = {}
        for name, etag, size in files:
            row = by_name.get(name)
            if row is None or row["etag"] != etag or row["size"] != size:
                result[name] = {"status": "not_downloaded", "percent": 0.0,
                                "completed_at": None}
                continue
            cov = RangeCoverage(size, [tuple(x) for x in _json.loads(row["intervals"])])
            result[name] = {"status": cov.status(), "percent": cov.percent,
                            "completed_at": row["completed_at"]}
        return result
