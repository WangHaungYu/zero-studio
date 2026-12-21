import asyncio
import csv
import hashlib
import hmac
import io
import os
import re
import secrets
import sqlite3
import time
import traceback
import uuid
import importlib
import subprocess
import sys
from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
import resumable_download as rd
from download_queue import DownloadQueue, DownloadTracker
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import yt_dlp
from yt_dlp.postprocessor.metadataparser import MetadataParserPP

app = FastAPI(title="yt-dlp LAN Studio")

BASE_DOWNLOAD_DIR = "/downloads"
USERS_ROOT_DIR = os.path.join(BASE_DOWNLOAD_DIR, "users")
DB_PATH = os.path.join(BASE_DOWNLOAD_DIR, "users.db")
SESSION_COOKIE_NAME = "ytdlp_session"
SESSION_TTL_SECONDS = 30 * 86400  # 30 天免重複登入
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "1"))
SKIP_FILES = {"cookies.txt", "archive.txt"}
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_-]{3,32}$")
ADMIN_USER = os.getenv("ADMIN_USER", "admin")
ADMIN_PASS = os.getenv("ADMIN_PASS", "admin1234")
# 續傳連結簽名密鑰：未設定時退用管理員密碼；正式使用建議在 .env 設定隨機長字串
DOWNLOAD_TOKEN_SECRET = os.getenv("DOWNLOAD_TOKEN_SECRET") or ADMIN_PASS
# 下載佇列與已下載狀態存伺服器 DB（downloads 掛載目錄），重開網頁不消失
download_queue = DownloadQueue(DB_PATH)
download_tracker = DownloadTracker(DB_PATH)

# --- 多使用者（依會員帳號完全隔離）狀態 ---
sessions = {}  # username -> {"tasks", "task_opts", "error_logs", "success_logs", "is_paused"}
queue = asyncio.Queue()

ytdlp_update_status = {
    "updating": False,
    "last_checked": "",
    "last_result": "尚未檢查",
    "current_version": getattr(yt_dlp.version, "__version__", "unknown"),
}

# --- SQLite 會員與 Session 管理 ---
def get_db():
    os.makedirs(BASE_DOWNLOAD_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            pw_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            created_at REAL NOT NULL
        )
    """)
    # 相容舊版 DB：補上 role 欄位
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "role" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
    # 確保預設管理員帳號存在
    admin_row = conn.execute("SELECT id FROM users WHERE username = ?", (ADMIN_USER,)).fetchone()
    if not admin_row:
        conn.execute(
            "INSERT INTO users (username, pw_hash, role, created_at) VALUES (?, ?, 'admin', ?)",
            (ADMIN_USER, hash_password(ADMIN_PASS), time.time()),
        )
        get_user_dir(ADMIN_USER)
    else:
        conn.execute("UPDATE users SET role = 'admin' WHERE username = ?", (ADMIN_USER,))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_sessions (
            token TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            expires_at REAL NOT NULL
        )
    """)
    conn.commit()
    conn.close()

def hash_password(password: str, salt: bytes | None = None) -> str:
    if salt is None:
        salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return salt.hex() + "$" + dk.hex()

def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, dk_hex = stored.split("$", 1)
        calc = hash_password(password, bytes.fromhex(salt_hex)).split("$", 1)[1]
        return hmac.compare_digest(calc, dk_hex)
    except Exception:
        return False

def create_session_token(username: str) -> str:
    token = secrets.token_urlsafe(32)
    expires_at = time.time() + SESSION_TTL_SECONDS
    conn = get_db()
    conn.execute(
        "INSERT INTO user_sessions (token, username, expires_at) VALUES (?, ?, ?)",
        (token, username, expires_at),
    )
    conn.commit()
    conn.close()
    return token

def delete_session_token(token: str):
    if not token:
        return
    conn = get_db()
    conn.execute("DELETE FROM user_sessions WHERE token = ?", (token,))
    conn.commit()
    conn.close()

def get_current_user_info(request: Request) -> dict:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="請先登入")
    conn = get_db()
    row = conn.execute(
        """SELECT s.username, s.expires_at, COALESCE(u.role, 'user') AS role
           FROM user_sessions s
           LEFT JOIN users u ON u.username = s.username
           WHERE s.token = ?""",
        (token,),
    ).fetchone()
    conn.close()
    if not row or row["expires_at"] < time.time():
        if row:
            delete_session_token(token)
        raise HTTPException(status_code=401, detail="登入已逾期，請重新登入")
    return {"username": row["username"], "role": row["role"]}

def get_current_user(request: Request) -> str:
    return get_current_user_info(request)["username"]

def require_admin(request: Request) -> str:
    info = get_current_user_info(request)
    if info["role"] != "admin":
        raise HTTPException(status_code=403, detail="僅限管理員操作")
    return info["username"]

def get_user_dir(username: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", username)
    path = os.path.join(USERS_ROOT_DIR, safe)
    os.makedirs(path, exist_ok=True)
    return path

def get_user_cookie_path(username: str) -> str:
    return os.path.join(get_user_dir(username), "cookies.txt")

def get_user_state(username: str) -> dict:
    if username not in sessions:
        sessions[username] = {
            "tasks": {},
            "task_opts": {},
            "error_logs": [],
            "success_logs": [],
            "is_paused": False,
        }
    return sessions[username]

# --- yt-dlp GitHub 自動更新 ---
def run_ytdlp_github_update():
    global yt_dlp
    if ytdlp_update_status["updating"]:
        return {"ok": False, "message": "正在更新中，請稍候"}
    ytdlp_update_status["updating"] = True
    ytdlp_update_status["last_checked"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        proc = subprocess.run(
            [
                sys.executable, "-m", "pip", "install", "--upgrade", "--no-cache-dir",
                "https://github.com/yt-dlp/yt-dlp/archive/master.tar.gz",
            ],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode == 0:
            importlib.reload(yt_dlp.version)
            importlib.reload(yt_dlp)
            ver = getattr(yt_dlp.version, "__version__", "unknown")
            ytdlp_update_status["current_version"] = ver
            ytdlp_update_status["last_result"] = f"已更新至最新 GitHub 版本 ({ver})"
            return {"ok": True, "version": ver, "message": ytdlp_update_status["last_result"]}
        else:
            err = (proc.stderr or proc.stdout or "更新失敗").strip()[-300:]
            ytdlp_update_status["last_result"] = f"更新失敗：{err}"
            return {"ok": False, "message": ytdlp_update_status["last_result"]}
    except Exception as e:
        ytdlp_update_status["last_result"] = f"更新例外：{e}"
        return {"ok": False, "message": ytdlp_update_status["last_result"]}
    finally:
        ytdlp_update_status["updating"] = False

async def auto_update_loop():
    while True:
        await asyncio.to_thread(run_ytdlp_github_update)
        await asyncio.sleep(86400)

class PauseError(Exception):
    pass

class AuthRequest(BaseModel):
    username: str
    password: str

class BatchRequest(BaseModel):
    urls: list[str]
    mode: str = "video"          # video | audio | sub
    quality: str = "best"        # best | 2160 | 1080 | 720 | 480
    container: str = "mp4"       # mp4 | mkv | webm
    audio_format: str = "mp3"    # mp3 | m4a | flac | wav
    audio_quality: str = "192"   # 0(best) | 320 | 256 | 192 | 128
    embed_subs: bool = False
    auto_subs: bool = False
    embed_thumb: bool = True
    embed_meta: bool = True
    no_playlist: bool = False
    concurrent_fragments: int = 1
    use_cookies: bool = False
    custom_artist: str = ""
    custom_title: str = ""
    custom_album: str = ""
    meta_fields: list[str] = ["title", "artist", "album"]
    output_template: str = "%(title).120B [%(id)s].%(ext)s"

class DeleteTasksRequest(BaseModel):
    ids: list[str]

# --- 認證 API ---
@app.post("/api/auth/register")
async def register(req: AuthRequest, response: Response):
    raise HTTPException(status_code=403, detail="已關閉自由註冊，請由管理員新增帳號")

@app.post("/api/auth/login")
async def login(req: AuthRequest, response: Response):
    username = req.username.strip()
    conn = get_db()
    row = conn.execute(
        "SELECT username, pw_hash FROM users WHERE username = ?", (username,)
    ).fetchone()
    conn.close()
    if not row or not verify_password(req.password, row["pw_hash"]):
        raise HTTPException(status_code=401, detail="帳號或密碼錯誤")
    token = create_session_token(row["username"])
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
    )
    return {"ok": True, "username": row["username"]}

@app.post("/api/auth/logout")
async def logout(request: Request, response: Response):
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    delete_session_token(token)
    response.delete_cookie(SESSION_COOKIE_NAME)
    return {"ok": True}

@app.get("/api/auth/me")
async def auth_me(request: Request):
    return get_current_user_info(request)

# --- 紀錄輔助函式 ---
def add_success_log(username: str, task_id: str, title: str, url: str, message: str):
    sess = get_user_state(username)
    msg = str(message).strip()
    if not msg:
        return
    sess["success_logs"].insert(0, {
        "id": str(uuid.uuid4())[:8],
        "task_id": task_id,
        "title": title or url,
        "url": url,
        "message": msg,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    if len(sess["success_logs"]) > 200:
        del sess["success_logs"][200:]

def add_error_log(username: str, task_id: str, title: str, url: str, message: str):
    sess = get_user_state(username)
    msg = str(message).strip()
    if not msg:
        return
    sess["error_logs"].insert(0, {
        "id": str(uuid.uuid4())[:8],
        "task_id": task_id,
        "title": title or url,
        "url": url,
        "error": msg,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    if len(sess["error_logs"]) > 200:
        del sess["error_logs"][200:]

class YtdlpLogger:
    def __init__(self, username: str, task_id: str, url: str):
        self.username = username
        self.task_id = task_id
        self.url = url
        self.last_error = ""

    def debug(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        sess = get_user_state(self.username)
        if sess["is_paused"]:
            return
        clean = str(msg).strip()
        if clean:
            self.last_error = clean
            title = sess["tasks"].get(self.task_id, {}).get("title") or self.url
            add_error_log(self.username, self.task_id, title, self.url, clean)

def build_ydl_opts(username: str, task_id: str, opts: BatchRequest, logger: YtdlpLogger):
    sess = get_user_state(username)
    user_dir = get_user_dir(username)
    cookie_path = get_user_cookie_path(username)

    def progress_hook(d):
        if sess["is_paused"] or task_id not in sess["tasks"]:
            raise PauseError("PAUSED")
        t = sess["tasks"][task_id]
        if d["status"] == "downloading":
            t["status"] = "downloading"
            t["updated_at"] = time.time()
            t["progress"] = d.get("_percent_str", "0%").strip()
            t["speed"] = d.get("_speed_str", "").strip()
            t["eta"] = d.get("_eta_str", "").strip()
            if d.get("info_dict", {}).get("title"):
                t["title"] = d["info_dict"]["title"]
        elif d["status"] == "finished":
            t["status"] = "processing"
            t["updated_at"] = time.time()
            t["progress"] = "100%"
            t["speed"] = ""
            t["eta"] = ""

    ydl_opts = {
        "outtmpl": os.path.join(user_dir, opts.output_template),
        "trim_file_name": 180,
        "concurrent_fragment_downloads": opts.concurrent_fragments,
        "noplaylist": opts.no_playlist,
        "progress_hooks": [progress_hook],
        "logger": logger,
        "quiet": True,
        "no_warnings": True,
        "postprocessors": [],
        "ignoreerrors": False,
        "retries": 10,
        "fragment_retries": 10,
        "retry_sleep_functions": {
            "http": lambda n: min(30, 2 ** n),
            "fragment": lambda n: min(30, 2 ** n),
        },
        "sleep_interval": 2,
        "max_sleep_interval": 5,
        "sleep_interval_requests": 1,
        "download_archive": os.path.join(user_dir, "archive.txt"),
    }

    if opts.use_cookies and os.path.isfile(cookie_path) and os.path.getsize(cookie_path) > 0:
        ydl_opts["cookiefile"] = cookie_path

    if opts.mode == "audio":
        ydl_opts["format"] = "bestaudio/best"
        ydl_opts["postprocessors"].append({
            "key": "FFmpegExtractAudio",
            "preferredcodec": opts.audio_format,
            "preferredquality": opts.audio_quality,
        })
    elif opts.mode == "sub":
        ydl_opts["skip_download"] = True
        ydl_opts["writesubtitles"] = True
        ydl_opts["writeautomaticsub"] = opts.auto_subs
        ydl_opts["subtitleslangs"] = ["zh-Hant", "zh-TW", "zh", "en"]
    else:
        if opts.quality == "best":
            ydl_opts["format"] = "bestvideo+bestaudio/best"
        else:
            ydl_opts["format"] = f"bestvideo[height<={opts.quality}]+bestaudio/best[height<={opts.quality}]/bestvideo+bestaudio/best"
        ydl_opts["merge_output_format"] = opts.container
        if opts.embed_subs:
            ydl_opts["writesubtitles"] = True
            ydl_opts["writeautomaticsub"] = opts.auto_subs
            ydl_opts["subtitleslangs"] = ["zh-Hant", "zh-TW", "zh", "en"]
            ydl_opts["postprocessors"].append({"key": "FFmpegEmbedSubtitle"})

    if opts.embed_thumb and opts.mode in ("video", "audio"):
        ydl_opts["writethumbnail"] = True
        ydl_opts["postprocessors"].append({"key": "FFmpegThumbnailsConvertor", "format": "jpg"})
        ydl_opts["postprocessors"].append({"key": "EmbedThumbnail"})

    if opts.embed_meta and opts.mode in ("video", "audio"):
        actions = []
        if opts.custom_artist.strip():
            actions.append((MetadataParserPP.Actions.REPLACE, "artist", "^.+$", opts.custom_artist.strip()))
        if opts.custom_title.strip():
            actions.append((MetadataParserPP.Actions.REPLACE, "title", "^.+$", opts.custom_title.strip()))
        if opts.custom_album.strip():
            actions.append((MetadataParserPP.Actions.REPLACE, "album", "^.+$", opts.custom_album.strip()))
        # 若使用者未勾選特定欄位，清空該欄位以免寫入檔案
        allowed = set(opts.meta_fields or ["title", "artist", "album"])
        for f_name in ("title", "artist", "album"):
            if f_name not in allowed:
                actions.append((MetadataParserPP.Actions.REPLACE, f_name, "^.+$", ""))
        if actions:
            ydl_opts["postprocessors"].append({
                "key": "MetadataParser",
                "actions": actions,
                "when": "pre_process",
            })
        ydl_opts["postprocessors"].append({"key": "FFmpegMetadata"})

    return ydl_opts

def run_ytdlp(username: str, task_id: str, url: str, opts: BatchRequest):
    sess = get_user_state(username)
    tasks = sess["tasks"]
    if task_id not in tasks:
        return
    if sess["is_paused"]:
        tasks[task_id]["status"] = "paused"
        tasks[task_id]["speed"] = ""
        tasks[task_id]["eta"] = ""
        tasks[task_id]["updated_at"] = time.time()
        return

    logger = YtdlpLogger(username, task_id, url)
    ydl_opts = build_ydl_opts(username, task_id, opts, logger)
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if task_id in tasks and info and info.get("title"):
                tasks[task_id]["title"] = info["title"]
        if task_id in tasks:
            if sess["is_paused"]:
                tasks[task_id]["status"] = "paused"
                tasks[task_id]["speed"] = ""
                tasks[task_id]["eta"] = ""
                tasks[task_id]["updated_at"] = time.time()
            elif logger.last_error:
                tasks[task_id]["status"] = "error"
                tasks[task_id]["error"] = logger.last_error
                tasks[task_id]["updated_at"] = time.time()
            else:
                tasks[task_id]["status"] = "completed"
                tasks[task_id]["updated_at"] = time.time()
                tasks[task_id]["progress"] = "100%"
                title = tasks[task_id].get("title") or url
                add_success_log(username, task_id, title, url, "下載並後處理完成（100%）")
    except PauseError:
        if task_id in tasks:
            tasks[task_id]["status"] = "paused"
            tasks[task_id]["speed"] = ""
            tasks[task_id]["eta"] = ""
            tasks[task_id]["updated_at"] = time.time()
    except Exception as e:
        if sess["is_paused"]:
            if task_id in tasks:
                tasks[task_id]["status"] = "paused"
                tasks[task_id]["speed"] = ""
                tasks[task_id]["eta"] = ""
                tasks[task_id]["updated_at"] = time.time()
            return
        err_msg = str(e).strip() or logger.last_error or repr(e)
        tb = traceback.format_exc().strip()
        full_err = f"{err_msg}\n{tb}" if tb and tb != "NoneType: None" else err_msg
        if task_id in tasks:
            tasks[task_id]["status"] = "error"
            tasks[task_id]["error"] = err_msg
            tasks[task_id]["updated_at"] = time.time()
        if err_msg != logger.last_error:
            title = tasks.get(task_id, {}).get("title") or url
            add_error_log(username, task_id, title, url, full_err)

async def worker():
    while True:
        username, task_id, url, opts = await queue.get()
        sess = get_user_state(username)
        if task_id not in sess["tasks"]:
            queue.task_done()
            continue
        if sess["is_paused"]:
            t = sess["tasks"][task_id]
            t["status"] = "paused"
            t["speed"] = ""
            t["eta"] = ""
            t["updated_at"] = time.time()
            queue.task_done()
            continue
        await asyncio.to_thread(run_ytdlp, username, task_id, url, opts)
        queue.task_done()

@app.on_event("startup")
async def startup_event():
    os.makedirs(USERS_ROOT_DIR, exist_ok=True)
    init_db()
    for _ in range(MAX_WORKERS):
        asyncio.create_task(worker())
    asyncio.create_task(auto_update_loop())

# --- 全部暫停 / 繼續 API ---
@app.get("/api/queue/state")
async def get_queue_state(request: Request):
    sess = get_user_state(get_current_user(request))
    return {"paused": sess["is_paused"]}

@app.post("/api/queue/pause")
async def pause_all(request: Request):
    sess = get_user_state(get_current_user(request))
    sess["is_paused"] = True
    for t in sess["tasks"].values():
        if t["status"] in ("queued", "downloading", "processing"):
            t["status"] = "paused"
            t["speed"] = ""
            t["eta"] = ""
            t["updated_at"] = time.time()
    return {"paused": True}

@app.post("/api/queue/resume")
async def resume_all(request: Request):
    username = get_current_user(request)
    sess = get_user_state(username)
    sess["is_paused"] = False
    requeued = 0
    for tid, t in sess["tasks"].items():
        if t["status"] == "paused" and tid in sess["task_opts"]:
            t["status"] = "queued"
            t["error"] = ""
            t["updated_at"] = time.time()
            url, opts = sess["task_opts"][tid]
            await queue.put((username, tid, url, opts))
            requeued += 1
    return {"paused": False, "requeued": requeued}

# --- Cookies 管理 API ---
@app.get("/api/cookies")
async def cookie_status(request: Request):
    cookie_path = get_user_cookie_path(get_current_user(request))
    if os.path.isfile(cookie_path) and os.path.getsize(cookie_path) > 0:
        return {"exists": True, "size": os.path.getsize(cookie_path)}
    return {"exists": False, "size": 0}

@app.post("/api/cookies/upload")
async def upload_cookies(request: Request, file: UploadFile = File(...)):
    cookie_path = get_user_cookie_path(get_current_user(request))
    content = await file.read()
    with open(cookie_path, "wb") as f:
        f.write(content)
    return {"ok": True, "size": len(content)}

@app.post("/api/cookies/delete")
async def delete_cookies(request: Request):
    cookie_path = get_user_cookie_path(get_current_user(request))
    if os.path.isfile(cookie_path):
        os.remove(cookie_path)
    return {"ok": True}

# --- 任務與紀錄 API ---

class PreviewRequest(BaseModel):
    urls: list[str]
    no_playlist: bool = False
    use_cookies: bool = False

def extract_preview_sync(username: str, urls: list[str], no_playlist: bool, use_cookies: bool):
    cookie_path = get_user_cookie_path(username)
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "noplaylist": no_playlist,
        "ignoreerrors": True,
    }
    if use_cookies and os.path.isfile(cookie_path) and os.path.getsize(cookie_path) > 0:
        ydl_opts["cookiefile"] = cookie_path

    items = []
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        for raw_url in urls:
            url = raw_url.strip()
            if not url:
                continue
            info = ydl.extract_info(url, download=False)
            if not info:
                continue
            entries = info.get("entries") if "entries" in info else [info]
            for e in entries:
                if not e:
                    continue
                target_url = e.get("webpage_url") or e.get("url") or url
                items.append({
                    "id": e.get("id") or "",
                    "url": target_url,
                    "title": e.get("track") or e.get("title") or "",
                    "artist": e.get("artist") or e.get("creator") or e.get("uploader") or "",
                    "album": e.get("album") or "",
                    "year": str(e.get("release_year") or (e.get("upload_date") or "")[:4] or ""),
                    "duration": e.get("duration") or 0,
                    "thumbnail": e.get("thumbnail") or "",
                })
    return items


@app.post("/api/clear-archive")
async def clear_archive(request: Request):
    username = get_current_user(request)
    user_dir = get_user_dir(username)
    archive_path = os.path.join(user_dir, "archive.txt")
    if os.path.isfile(archive_path):
        os.replace(archive_path, archive_path + ".bak")
        return {"ok": True, "message": "已清除下載紀錄（舊紀錄已備份為 archive.txt.bak）"}
    return {"ok": True, "message": "目前沒有下載紀錄需要清除"}

@app.post("/api/preview")
async def preview_metadata(req: PreviewRequest, request: Request):
    username = get_current_user(request)
    if not req.urls:
        raise HTTPException(status_code=400, detail="請輸入網址")
    items = await asyncio.to_thread(
        extract_preview_sync, username, req.urls, req.no_playlist, req.use_cookies
    )
    return {"items": items, "count": len(items)}

@app.post("/api/batch")
async def add_batch(req: BatchRequest, request: Request):
    username = get_current_user(request)
    sess = get_user_state(username)
    added = []
    for raw_url in req.urls:
        url = raw_url.strip()
        if not url:
            continue
        task_id = str(uuid.uuid4())[:8]
        sess["tasks"][task_id] = {
            "id": task_id,
            "url": url,
            "title": req.custom_title.strip() or url,
            "status": "paused" if sess["is_paused"] else "queued",
            "progress": "0%",
            "speed": "",
            "eta": "",
            "error": "",
            "updated_at": time.time(),
        }
        sess["task_opts"][task_id] = (url, req)
        if not sess["is_paused"]:
            await queue.put((username, task_id, url, req))
        added.append(task_id)
    return {"added": added, "count": len(added), "user": username}

@app.post("/api/import-csv")
async def import_csv(
    request: Request,
    file: UploadFile = File(...),
    mode: str = Form("audio"),
    quality: str = Form("1080"),
    container: str = Form("mp4"),
    audio_format: str = Form("mp3"),
    audio_quality: str = Form("192"),
    concurrent_fragments: int = Form(1),
    embed_thumb: bool = Form(True),
    embed_meta: bool = Form(True),
    embed_subs: bool = Form(False),
    auto_subs: bool = Form(False),
    no_playlist: bool = Form(False),
    use_cookies: bool = Form(False),
):
    username = get_current_user(request)
    sess = get_user_state(username)
    content = await file.read()
    text = content.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    added = []

    for row in reader:
        norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        url = norm.get("url", "")
        if not url:
            continue
        artist = norm.get("artist", "")
        title = norm.get("title", "")
        album = norm.get("album", "")

        opts = BatchRequest(
            urls=[url],
            mode=mode,
            quality=quality,
            container=container,
            audio_format=audio_format,
            audio_quality=audio_quality,
            concurrent_fragments=concurrent_fragments,
            embed_thumb=embed_thumb,
            embed_meta=embed_meta,
            embed_subs=embed_subs,
            auto_subs=auto_subs,
            no_playlist=no_playlist,
            use_cookies=use_cookies,
            custom_artist=artist,
            custom_title=title,
            custom_album=album,
        )
        task_id = str(uuid.uuid4())[:8]
        display_title = title or url
        if artist and title:
            display_title = f"{artist} - {title}"
        sess["tasks"][task_id] = {
            "id": task_id,
            "url": url,
            "title": display_title,
            "status": "paused" if sess["is_paused"] else "queued",
            "progress": "0%",
            "speed": "",
            "eta": "",
            "error": "",
            "updated_at": time.time(),
        }
        sess["task_opts"][task_id] = (url, opts)
        if not sess["is_paused"]:
            await queue.put((username, task_id, url, opts))
        added.append(task_id)

    return {"added": added, "count": len(added), "user": username}

@app.get("/api/tasks")
async def list_tasks(request: Request):
    sess = get_user_state(get_current_user(request))
    return sorted(sess["tasks"].values(), key=lambda t: t.get("updated_at", 0), reverse=True)

@app.post("/api/tasks/delete")
async def delete_selected_tasks(req: DeleteTasksRequest, request: Request):
    sess = get_user_state(get_current_user(request))
    removed = 0
    for tid in req.ids:
        if tid in sess["tasks"]:
            del sess["tasks"][tid]
            removed += 1
        sess["task_opts"].pop(tid, None)
    return {"removed": removed}

@app.post("/api/tasks/retry")
async def retry_task(req: DeleteTasksRequest, request: Request):
    username = get_current_user(request)
    sess = get_user_state(username)
    requeued = 0
    for tid in req.ids:
        if tid in sess["tasks"] and tid in sess["task_opts"] and sess["tasks"][tid]["status"] == "error":
            t = sess["tasks"][tid]
            t["status"] = "paused" if sess["is_paused"] else "queued"
            t["progress"] = "0%"
            t["speed"] = ""
            t["eta"] = ""
            t["error"] = ""
            t["updated_at"] = time.time()
            if not sess["is_paused"]:
                url, opts = sess["task_opts"][tid]
                await queue.put((username, tid, url, opts))
            requeued += 1
    return {"requeued": requeued}

@app.post("/api/tasks/clear-completed")
async def clear_completed_tasks(request: Request):
    sess = get_user_state(get_current_user(request))
    to_remove = [tid for tid, t in sess["tasks"].items() if t["status"] == "completed"]
    for tid in to_remove:
        del sess["tasks"][tid]
        sess["task_opts"].pop(tid, None)
    return {"removed": len(to_remove)}

@app.post("/api/tasks/clear")
async def clear_all_tasks(request: Request):
    sess = get_user_state(get_current_user(request))
    removed = len(sess["tasks"])
    sess["tasks"].clear()
    sess["task_opts"].clear()
    return {"removed": removed}

@app.get("/api/errors")
async def list_errors(request: Request):
    return get_user_state(get_current_user(request))["error_logs"]

@app.post("/api/errors/clear")
async def clear_errors(request: Request):
    logs = get_user_state(get_current_user(request))["error_logs"]
    removed = len(logs)
    logs.clear()
    return {"removed": removed}

@app.get("/api/success")
async def list_success(request: Request):
    return get_user_state(get_current_user(request))["success_logs"]

@app.post("/api/success/clear")
async def clear_success(request: Request):
    logs = get_user_state(get_current_user(request))["success_logs"]
    removed = len(logs)
    logs.clear()
    return {"removed": removed}

@app.get("/api/ytdlp/status")
async def get_ytdlp_status(request: Request):
    return {
        **ytdlp_update_status,
        "current_user": get_current_user(request),
    }

@app.post("/api/ytdlp/update")
async def trigger_ytdlp_update(request: Request):
    get_current_user(request)
    return await asyncio.to_thread(run_ytdlp_github_update)

@app.post("/api/reset-all")
async def reset_all_session(request: Request):
    sess = get_user_state(get_current_user(request))
    sess["tasks"].clear()
    sess["task_opts"].clear()
    sess["error_logs"].clear()
    sess["success_logs"].clear()
    sess["is_paused"] = False
    return {"ok": True}

# --- 已下載檔案 API（依會員帳號隔離目錄） ---
@app.get("/api/files")
async def list_downloaded_files(request: Request):
    user_dir = get_user_dir(get_current_user(request))
    items = []
    for name in os.listdir(user_dir):
        if name in SKIP_FILES or name.endswith(".part") or name.endswith(".ytdl"):
            continue
        full_path = os.path.join(user_dir, name)
        if not os.path.isfile(full_path):
            continue
        stat = os.stat(full_path)
        track = download_tracker.status_for(
            get_current_user(request), name, rd.make_etag(stat), stat.st_size)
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


@app.post("/api/files/upload")
async def upload_cloud_file(request: Request, file: UploadFile = File(...)):
    user_dir = get_user_dir(get_current_user(request))
    safe_name = os.path.basename(file.filename or "")
    if not safe_name or safe_name in SKIP_FILES:
        raise HTTPException(status_code=400, detail="檔名無效或為保留檔名")
    full_path = os.path.join(user_dir, safe_name)
    content = await file.read()
    with open(full_path, "wb") as f:
        f.write(content)
    return {"ok": True, "name": safe_name, "size": len(content)}

@app.get("/api/files/summary")
async def cloud_storage_summary(request: Request):
    user_dir = get_user_dir(get_current_user(request))
    total_size = 0
    count = 0
    for name in os.listdir(user_dir):
        if name in SKIP_FILES or name.endswith(".part") or name.endswith(".ytdl"):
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
        verified = rd.verify_download_token(DOWNLOAD_TOKEN_SECRET, token)
        if verified and verified[1] == os.path.basename(filename):
            return verified[0]
        raise HTTPException(status_code=403, detail="續傳連結無效或已過期，請回雲端空間重新複製")
    return get_current_user(request)


@app.api_route("/api/files/download/{filename:path}", methods=["GET", "HEAD"])
async def download_file(filename: str, request: Request):
    """可續傳下載：明確支援 Range（206）/ If-Range / HEAD / 416，
    並記錄已送區間供「已下載」標示與佇列進度使用。"""
    username = _resolve_download_user(filename, request)
    user_dir = get_user_dir(username)
    safe_name = os.path.basename(filename)
    if not safe_name or safe_name in SKIP_FILES:
        raise HTTPException(status_code=404, detail="檔案不存在")
    full_path = os.path.join(user_dir, safe_name)
    if not os.path.isfile(full_path):
        raise HTTPException(status_code=404, detail="檔案不存在")
    stat = os.stat(full_path)
    etag = rd.make_etag(stat)
    range_header = request.headers.get("range")
    if range_header and not rd.if_range_allows(request.headers.get("if-range"), stat):
        range_header = None  # 檔案已換版：整檔重下，不接壞檔
    try:
        byte_range = rd.parse_range(range_header, stat.st_size)
    except rd.RangeNotSatisfiable:
        return Response(status_code=416, headers={
            "Content-Range": f"bytes */{stat.st_size}",
            "Accept-Ranges": "bytes",
        })
    start, end = byte_range if byte_range else (0, stat.st_size - 1)
    headers = rd.download_headers(safe_name, stat, byte_range)
    status_code = 206 if byte_range else 200
    if request.method == "HEAD" or stat.st_size == 0:
        return Response(status_code=status_code, headers=headers)

    def body():
        sent_end = start - 1
        try:
            for chunk in rd.iter_file_range(full_path, start, end):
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


@app.get("/api/files/download-link/{filename:path}")
async def download_link(filename: str, request: Request):
    """產生限時簽名續傳連結：貼到 IDM/ADM/Documents 免登入即可續傳。"""
    username = get_current_user(request)
    safe_name = os.path.basename(filename)
    full_path = os.path.join(get_user_dir(username), safe_name)
    if not safe_name or safe_name in SKIP_FILES or not os.path.isfile(full_path):
        raise HTTPException(status_code=404, detail="檔案不存在")
    from urllib.parse import quote as _quote
    token = rd.sign_download_token(DOWNLOAD_TOKEN_SECRET, username, safe_name)
    url = f"{str(request.base_url).rstrip('/')}/api/files/download/{_quote(safe_name)}?token={token}"
    return {"ok": True, "url": url, "expires_in_days": 7}


class DownloadQueueRequest(BaseModel):
    filenames: list[str] = []


class DownloadQueueItemRequest(BaseModel):
    filename: str


@app.get("/api/download-queue")
async def get_download_queue(request: Request):
    return download_queue.list(get_current_user(request))


@app.post("/api/download-queue")
async def add_download_queue(payload: DownloadQueueRequest, request: Request):
    username = get_current_user(request)
    user_dir = get_user_dir(username)
    names = []
    for name in payload.filenames:
        safe = os.path.basename(name)
        if safe and safe not in SKIP_FILES and os.path.isfile(os.path.join(user_dir, safe)):
            names.append(safe)
    return download_queue.add(username, names)


@app.post("/api/download-queue/remove")
async def remove_download_queue(payload: DownloadQueueItemRequest, request: Request):
    username = get_current_user(request)
    download_queue.remove(username, os.path.basename(payload.filename))
    return download_queue.list(username)


@app.post("/api/download-queue/pause")
async def pause_download_queue(payload: DownloadQueueItemRequest, request: Request):
    username = get_current_user(request)
    download_queue.set_status(username, os.path.basename(payload.filename), "paused")
    return download_queue.list(username)


@app.post("/api/download-queue/resume")
async def resume_download_queue(payload: DownloadQueueItemRequest, request: Request):
    username = get_current_user(request)
    download_queue.set_status(username, os.path.basename(payload.filename), "waiting")
    return download_queue.list(username)


@app.post("/api/download-queue/clear-done")
async def clear_done_download_queue(request: Request):
    username = get_current_user(request)
    download_queue.clear_done(username)
    return download_queue.list(username)


@app.post("/api/files/mark-downloaded/{filename:path}")
async def mark_downloaded(filename: str, request: Request):
    username = get_current_user(request)
    safe_name = os.path.basename(filename)
    full_path = os.path.join(get_user_dir(username), safe_name)
    if not os.path.isfile(full_path):
        raise HTTPException(status_code=404, detail="檔案不存在")
    stat = os.stat(full_path)
    download_tracker.mark_downloaded(username, safe_name, rd.make_etag(stat), stat.st_size)
    download_queue.set_status(username, safe_name, "done", 100)
    return {"ok": True}


@app.post("/api/files/reset-download/{filename:path}")
async def reset_download(filename: str, request: Request):
    username = get_current_user(request)
    safe_name = os.path.basename(filename)
    download_tracker.reset(username, safe_name)
    download_queue.remove(username, safe_name)
    return {"ok": True}

@app.post("/api/files/delete/{filename:path}")
async def delete_downloaded_file(filename: str, request: Request):
    user_dir = get_user_dir(get_current_user(request))
    safe_name = os.path.basename(filename)
    if not safe_name or safe_name in SKIP_FILES:
        raise HTTPException(status_code=404, detail="檔案不存在")
    full_path = os.path.join(user_dir, safe_name)
    if os.path.isfile(full_path):
        os.remove(full_path)
        return {"ok": True}
    raise HTTPException(status_code=404, detail="檔案不存在")


# --- 管理員 API ---
@app.get("/api/admin/users")
async def admin_list_users(request: Request):
    require_admin(request)
    conn = get_db()
    rows = conn.execute(
        "SELECT username, role, created_at FROM users ORDER BY id ASC"
    ).fetchall()
    conn.close()
    items = []
    for r in rows:
        udir = get_user_dir(r["username"])
        total_size = 0
        count = 0
        for name in os.listdir(udir):
            if name in SKIP_FILES or name.endswith(".part") or name.endswith(".ytdl"):
                continue
            fp = os.path.join(udir, name)
            if os.path.isfile(fp):
                total_size += os.path.getsize(fp)
                count += 1
        items.append({
            "username": r["username"],
            "role": r["role"],
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["created_at"])),
            "file_count": count,
            "total_size": total_size,
        })
    return {"users": items}

@app.post("/api/admin/users")
async def admin_create_user(req: AuthRequest, request: Request):
    require_admin(request)
    username = req.username.strip()
    if not USERNAME_RE.match(username):
        raise HTTPException(status_code=400, detail="帳號需為 3–32 位英文字母、數字、底線或連字號")
    if len(req.password) < 4:
        raise HTTPException(status_code=400, detail="密碼至少需要 4 個字元")
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO users (username, pw_hash, role, created_at) VALUES (?, ?, 'user', ?)",
            (username, hash_password(req.password), time.time()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=409, detail="此帳號已存在")
    conn.close()
    get_user_dir(username)
    return {"ok": True, "username": username}

@app.post("/api/admin/users/{target_username}/delete")
async def admin_delete_user(target_username: str, request: Request):
    admin_name = require_admin(request)
    if target_username == admin_name:
        raise HTTPException(status_code=400, detail="不能刪除目前登入的管理員帳號")
    conn = get_db()
    conn.execute("DELETE FROM user_sessions WHERE username = ?", (target_username,))
    cur = conn.execute("DELETE FROM users WHERE username = ? AND role != 'admin'", (target_username,))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="找不到該一般會員帳號")
    sessions.pop(target_username, None)
    return {"ok": True}

if os.path.isdir("static"):
    app.mount("/", StaticFiles(directory="static", html=True), name="static")
