"""zero-studio 雲端空間「可續傳下載」模組（獨立模組，不塞回 main.py）。

為什麼之前說可以續傳、實際不行：
舊版下載端點只回 FileResponse，前端是一般 <a download> 連結。
瀏覽器（尤其 iOS Safari / PWA、區網 HTTP）中斷後常常不送 Range
請求重新接續，而是整檔重下；外部下載器（IDM / ADM / Documents）
又沒有登入 cookie，貼連結也下不了。

這個模組把續傳需要的每一塊都明寫出來，不靠框架預設行為猜：
1. 明確解析 Range: bytes=start-end / start- / -suffix，回 206 +
   Content-Range + Accept-Ranges: bytes + 精確 Content-Length。
2. 強 ETag + Last-Modified，支援 If-Range：檔案沒變才續傳，
   檔案已換掉就回 200 整檔，避免接出壞檔。
3. Range 超出檔案大小回 416 + Content-Range: bytes */size。
4. HEAD 支援：下載器先探檔案大小/是否支援續傳不用下載內容。
5. Content-Disposition 用 RFC 5987 filename*=UTF-8''，中文檔名
   在下載器裡不會變亂碼（續傳比對檔名才對得起來）。
6. 簽名續傳連結：登入後產生限時 HMAC 連結，貼到外部下載器
   不需 cookie 也能下、能多線程、能真的續傳。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from email.utils import formatdate
from urllib.parse import quote


class RangeNotSatisfiable(Exception):
    """Range 起點超出檔案大小 -> HTTP 416。"""


def parse_range(range_header: str | None, size: int) -> tuple[int, int] | None:
    """解析單一 Range。回 (start, end) 含頭含尾；None = 整檔下載。

    多段 range（bytes=0-99,200-299）刻意不支援：回 None 整檔，
    這是 RFC 7233 允許的行為，下載器會改用單段續傳。
    """
    if not range_header:
        return None
    value = range_header.strip()
    if not value.lower().startswith("bytes="):
        return None
    spec = value[6:].strip()
    if "," in spec:  # 多段 -> 整檔，不假裝支援
        return None
    if "-" not in spec:
        return None
    start_s, _, end_s = spec.partition("-")
    start_s, end_s = start_s.strip(), end_s.strip()
    if size == 0:
        raise RangeNotSatisfiable
    if start_s == "":  # suffix: bytes=-N 取最後 N bytes
        if not end_s.isdigit():
            return None
        length = int(end_s)
        if length <= 0:
            raise RangeNotSatisfiable
        return (max(0, size - length), size - 1)
    if not start_s.isdigit():
        return None
    start = int(start_s)
    if start >= size:
        raise RangeNotSatisfiable
    if end_s == "":
        end = size - 1
    elif end_s.isdigit():
        end = min(int(end_s), size - 1)
    else:
        return None
    if end < start:
        raise RangeNotSatisfiable
    return (start, end)


def make_etag(stat: os.stat_result) -> str:
    """強 ETag：大小 + 修改時間(ns) + inode，檔案一換就不同。"""
    raw = f"{stat.st_size:x}-{stat.st_mtime_ns:x}-{stat.st_ino:x}"
    return f'"{raw}"'


def content_disposition(filename: str) -> str:
    """attachment + ASCII fallback + RFC 5987 UTF-8 檔名。"""
    fallback = filename.encode("ascii", "ignore").decode("ascii").strip()
    fallback = fallback.replace('"', "").replace("\\", "") or "download"
    encoded = quote(filename, safe="")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


def download_headers(
    filename: str,
    stat: os.stat_result,
    byte_range: tuple[int, int] | None,
) -> dict[str, str]:
    size = stat.st_size
    if byte_range is None:
        length = size
        headers: dict[str, str] = {}
    else:
        start, end = byte_range
        length = end - start + 1
        headers = {"Content-Range": f"bytes {start}-{end}/{size}"}
    headers.update(
        {
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
            "Content-Type": "application/octet-stream",
            "Content-Disposition": content_disposition(filename),
            "ETag": make_etag(stat),
            "Last-Modified": formatdate(stat.st_mtime, usegmt=True),
            # private: 只有本人瀏覽器可快取；no-transform: 中間設備
            # 不准改內容，否則 Range 位移會對不起來。
            "Cache-Control": "private, no-transform",
        }
    )
    return headers


def if_range_allows(if_range: str | None, stat: os.stat_result) -> bool:
    """If-Range 帶 ETag 或日期；對不上就不能續傳，改回整檔。"""
    if not if_range:
        return True
    value = if_range.strip()
    if value.startswith('"') or value.startswith('W/"'):
        return value == make_etag(stat)
    # 日期形式：與 Last-Modified 字串相同才允許
    return value == formatdate(stat.st_mtime, usegmt=True)


def iter_file_range(path: str, start: int, end: int, chunk_size: int = 1024 * 256):
    """只讀 [start, end] 這一段，seek 過去，不整檔載入記憶體。"""
    remaining = end - start + 1
    with open(path, "rb") as f:
        f.seek(start)
        while remaining > 0:
            chunk = f.read(min(chunk_size, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


# --- 簽名續傳連結（給外部下載器用，不需登入 cookie） ---

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def sign_download_token(
    secret: str, username: str, filename: str, ttl_seconds: int = 7 * 86400
) -> str:
    expires = int(time.time()) + ttl_seconds
    payload = f"{username}\n{filename}\n{expires}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    return f"{_b64(payload)}.{_b64(sig)}"


def verify_download_token(
    secret: str, token: str
) -> tuple[str, str] | None:
    """驗證成功回 (username, filename)，失敗/過期回 None。"""
    try:
        payload_b64, sig_b64 = token.split(".", 1)
        payload = _unb64(payload_b64)
        sig = _unb64(sig_b64)
    except Exception:
        return None
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        username, filename, expires_s = payload.decode("utf-8").split("\n", 2)
        if int(expires_s) < int(time.time()):
            return None
    except Exception:
        return None
    return username, filename


# --- 下載進度追蹤：伺服器記每個檔案送出過哪些位元組區間 ---
# 用途：雲端空間清單標示 未下載／下載中 x%／已下載（完成時間），
# 佇列只排未下載的，不用靠記憶猜下過哪些。
# 判定方式：Range 請求送出的區間全部併起來覆蓋整個檔案 = 已下載。
# 多線程下載器同時抓多段也算得出來；中斷只下到一半不會誤標完成。

class RangeCoverage:
    """合併已送出的 [start, end] 區間，算覆蓋率。"""

    def __init__(self, size: int, intervals: list[tuple[int, int]] | None = None):
        self.size = size
        self.intervals: list[tuple[int, int]] = []
        for s, e in intervals or []:
            self.add(s, e)

    def add(self, start: int, end: int) -> None:
        if self.size <= 0:
            return
        start = max(0, start)
        end = min(end, self.size - 1)
        if end < start:
            return
        merged = []
        placed = False
        for s, e in self.intervals:
            if e + 1 < start:
                merged.append((s, e))
            elif end + 1 < s:
                if not placed:
                    merged.append((start, end))
                    placed = True
                merged.append((s, e))
            else:
                start = min(start, s)
                end = max(end, e)
        if not placed:
            merged.append((start, end))
        self.intervals = merged

    @property
    def covered_bytes(self) -> int:
        return sum(e - s + 1 for s, e in self.intervals)

    @property
    def percent(self) -> float:
        if self.size <= 0:
            return 100.0
        return round(self.covered_bytes * 100.0 / self.size, 1)

    @property
    def complete(self) -> bool:
        return self.size > 0 and self.covered_bytes >= self.size

    def status(self) -> str:
        if self.complete:
            return "downloaded"
        if self.covered_bytes > 0:
            return "partial"
        return "not_downloaded"
