"""zero-studio 雲端空間下載：上層模組 cloud_download 的 HTTP 路由子模組。

階層：
  cloud_download/            上層：雲端空間檔案與下載
    resumable.py             子模組：Range 續傳解析、ETag、簽名連結
    queue_store.py           子模組：下載佇列保存（SQLite）
    tracker.py               子模組：已下載狀態追蹤（送出區間覆蓋率）
    routes.py                子模組：本檔，HTTP 端點組裝
main.py 只負責註冊 router 並注入登入/目錄函式，不寫下載邏輯。
改續傳規則只動 resumable.py，改佇列只動 queue_store.py，
改已下載判定只動 tracker.py，改端點只動本檔。
"""
from __future__ import annotations

import os
import time

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import filename as filename_mod
from . import resumable
from .queue_store import DownloadQueue
from .tracker import DownloadTracker


class DownloadQueueRequest(BaseModel):
    filenames: list[str] = []


class DownloadQueueItemRequest(BaseModel):
    filename: str


def create_router(*, db_path, get_current_user, get_user_dir, secret, skip_files):
    """組裝雲端下載 router；回傳 (router, queue, tracker)。"""
    router = APIRouter()
    download_queue = DownloadQueue(db_path)
    download_tracker = DownloadTracker(db_path)

    # --- 已下載檔案 API（依會員帳號隔離目錄） ---
    @router.get("/api/files")
    async def list_downloaded_files(request: Request):
        username = get_current_user(request)
        user_dir = get_user_dir(username)
        entries = []
        with os.scandir(user_dir) as it:
            for entry in it:
                name = entry.name
                if name in skip_files or name.endswith(".part") or name.endswith(".ytdl"):
                    continue
                if not entry.is_file():
                    continue
                entries.append((name, entry.stat()))
        # 已下載狀態一次查全部，不逐檔開 DB（上萬檔會拖到轉圈圈）
        tracks = download_tracker.status_for_many(
            username,
            [(name, resumable.make_etag(stat), stat.st_size) for name, stat in entries],
        )
        items = []
        for name, stat in entries:
            track = tracks[name]
            items.append({
                "name": name,
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
                "download_status": track["status"],
                "download_percent": track["percent"],
                "downloaded_at": (time.strftime("%Y-%m-%d %H:%M", time.localtime(track["completed_at"]))
                                  if track["completed_at"] else None),
            })
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return items

    @router.post("/api/files/upload")
    async def upload_cloud_file(request: Request, file: UploadFile = File(...)):
        user_dir = get_user_dir(get_current_user(request))
        safe_name = os.path.basename(file.filename or "")
        if not safe_name or safe_name in skip_files:
            raise HTTPException(status_code=400, detail="檔名無效或為保留檔名")
        full_path = os.path.join(user_dir, safe_name)
        content = await file.read()
        with open(full_path, "wb") as f:
            f.write(content)
        return {"ok": True, "name": safe_name, "size": len(content)}

    @router.get("/api/files/summary")
    async def cloud_storage_summary(request: Request):
        user_dir = get_user_dir(get_current_user(request))
        total_size = 0
        count = 0
        for name in os.listdir(user_dir):
            if name in skip_files or name.endswith(".part") or name.endswith(".ytdl"):
                continue
            full_path = os.path.join(user_dir, name)
            if os.path.isfile(full_path):
                total_size += os.path.getsize(full_path)
                count += 1
        return {"count": count, "total_size": total_size}

    def _resolve_download_user(filename: str, request: Request) -> str:
        """下載身分：登入 cookie，或限時簽名連結 token（給外部下載器免登入續傳）。"""
        token = request.query_params.get("token")
        if token:
            verified = resumable.verify_download_token(secret, token)
            if verified and verified[1] == os.path.basename(filename):
                return verified[0]
            raise HTTPException(status_code=403, detail="續傳連結無效或已過期，請回雲端空間重新複製")
        return get_current_user(request)


    @router.api_route("/api/files/download/{filename:path}", methods=["GET", "HEAD"])
    async def download_file(filename: str, request: Request):
        """可續傳下載：明確支援 Range（206）/ If-Range / HEAD / 416，
        並記錄已送區間供「已下載」標示與佇列進度使用。"""
        username = _resolve_download_user(filename, request)
        user_dir = get_user_dir(username)
        safe_name = os.path.basename(filename)
        if not safe_name or safe_name in skip_files:
            raise HTTPException(status_code=404, detail="檔案不存在")
        full_path = os.path.join(user_dir, safe_name)
        if not os.path.isfile(full_path):
            raise HTTPException(status_code=404, detail="檔案不存在")
        stat = os.stat(full_path)
        etag = resumable.make_etag(stat)
        range_header = request.headers.get("range")
        if range_header and not resumable.if_range_allows(request.headers.get("if-range"), stat):
            range_header = None  # 檔案已換版：整檔重下，不接壞檔
        try:
            byte_range = resumable.parse_range(range_header, stat.st_size)
        except resumable.RangeNotSatisfiable:
            return Response(status_code=416, headers={
                "Content-Range": f"bytes */{stat.st_size}",
                "Accept-Ranges": "bytes",
            })
        start, end = byte_range if byte_range else (0, stat.st_size - 1)
        headers = resumable.download_headers(safe_name, stat, byte_range)
        status_code = 206 if byte_range else 200
        if request.method == "HEAD" or stat.st_size == 0:
            return Response(status_code=status_code, headers=headers)

        def body():
            sent_end = start - 1
            try:
                for chunk in resumable.iter_file_range(full_path, start, end):
                    sent_end += len(chunk)
                    yield chunk
            finally:
                # 只記錄真的送出去的段落；中斷就停在實際百分比
                if sent_end >= start:
                    track = download_tracker.record(
                        username, safe_name, etag, stat.st_size, start, sent_end)
                    if track["status"] == "downloaded":
                        download_queue.set_status(username, safe_name, "done", 100)
                    else:
                        download_queue.set_status(
                            username, safe_name, "waiting", track["percent"])

        download_queue.set_status(username, safe_name, "downloading")
        return StreamingResponse(body(), status_code=status_code, headers=headers)


    @router.get("/api/files/download-link/{filename:path}")
    async def download_link(filename: str, request: Request):
        """產生限時簽名續傳連結：貼到 IDM/ADM/Documents 免登入即可續傳。"""
        username = get_current_user(request)
        safe_name = os.path.basename(filename)
        full_path = os.path.join(get_user_dir(username), safe_name)
        if not safe_name or safe_name in skip_files or not os.path.isfile(full_path):
            raise HTTPException(status_code=404, detail="檔案不存在")
        from urllib.parse import quote as _quote
        token = resumable.sign_download_token(secret, username, safe_name)
        url = f"{str(request.base_url).rstrip('/')}/api/files/download/{_quote(safe_name)}?token={token}"
        return {"ok": True, "url": url, "expires_in_days": 7}


    class DownloadQueueRequest(BaseModel):
        filenames: list[str] = []


    class DownloadQueueItemRequest(BaseModel):
        filename: str


    @router.get("/api/download-queue")
    async def get_download_queue(request: Request):
        return download_queue.list(get_current_user(request))


    @router.post("/api/download-queue")
    async def add_download_queue(payload: DownloadQueueRequest, request: Request):
        username = get_current_user(request)
        user_dir = get_user_dir(username)
        names = []
        for name in payload.filenames:
            safe = os.path.basename(name)
            if safe and safe not in skip_files and os.path.isfile(os.path.join(user_dir, safe)):
                names.append(safe)
        return download_queue.add(username, names)


    @router.post("/api/download-queue/remove")
    async def remove_download_queue(payload: DownloadQueueItemRequest, request: Request):
        username = get_current_user(request)
        download_queue.remove(username, os.path.basename(payload.filename))
        return download_queue.list(username)


    @router.post("/api/download-queue/pause")
    async def pause_download_queue(payload: DownloadQueueItemRequest, request: Request):
        username = get_current_user(request)
        download_queue.set_status(username, os.path.basename(payload.filename), "paused")
        return download_queue.list(username)


    @router.post("/api/download-queue/resume")
    async def resume_download_queue(payload: DownloadQueueItemRequest, request: Request):
        username = get_current_user(request)
        download_queue.set_status(username, os.path.basename(payload.filename), "waiting")
        return download_queue.list(username)


    @router.post("/api/download-queue/clear-done")
    async def clear_done_download_queue(request: Request):
        username = get_current_user(request)
        download_queue.clear_done(username)
        return download_queue.list(username)


    @router.post("/api/files/mark-downloaded/{filename:path}")
    async def mark_downloaded(filename: str, request: Request):
        username = get_current_user(request)
        safe_name = os.path.basename(filename)
        full_path = os.path.join(get_user_dir(username), safe_name)
        if not os.path.isfile(full_path):
            raise HTTPException(status_code=404, detail="檔案不存在")
        stat = os.stat(full_path)
        download_tracker.mark_downloaded(username, safe_name, resumable.make_etag(stat), stat.st_size)
        download_queue.set_status(username, safe_name, "done", 100)
        return {"ok": True}


    @router.post("/api/files/reset-download/{filename:path}")
    async def reset_download(filename: str, request: Request):
        username = get_current_user(request)
        safe_name = os.path.basename(filename)
        download_tracker.reset(username, safe_name)
        download_queue.remove(username, safe_name)
        return {"ok": True}

    @router.post("/api/files/delete/{filename:path}")
    async def delete_downloaded_file(filename: str, request: Request):
        user_dir = get_user_dir(get_current_user(request))
        safe_name = os.path.basename(filename)
        if not safe_name or safe_name in skip_files:
            raise HTTPException(status_code=404, detail="檔案不存在")
        full_path = os.path.join(user_dir, safe_name)
        if os.path.isfile(full_path):
            os.remove(full_path)
            return {"ok": True}
        raise HTTPException(status_code=404, detail="檔案不存在")
    @router.post("/api/files/strip-id-suffix")
    async def strip_id_suffix(request: Request, dry_run: bool = False):
        """清除既有檔名的 [影片ID] 尾綴。dry_run 只回數量與範例不動檔案；
        真的改名時同步佇列與已下載紀錄，撞名加 (2) 不覆蓋。"""
        username = get_current_user(request)
        user_dir = get_user_dir(username)
        names = [n for n in os.listdir(user_dir)
                 if n not in skip_files
                 and os.path.isfile(os.path.join(user_dir, n))]
        plan = filename_mod.plan_renames(names, set(names))
        if dry_run:
            return {"ok": True, "dry_run": True, "count": len(plan),
                    "examples": [{"from": a, "to": b} for a, b in plan[:5]]}
        renamed = 0
        for old, new in plan:
            os.rename(os.path.join(user_dir, old), os.path.join(user_dir, new))
            download_queue.rename_file(username, old, new)
            download_tracker.rename_file(username, old, new)
            renamed += 1
        return {"ok": True, "renamed": renamed}

    return router, download_queue, download_tracker
