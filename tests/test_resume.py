"""真的驗證續傳：起一個用 resumable_download 模組的 HTTP server，
用 curl 中斷後 -C - 續傳，比對 sha256，並檢查 server 收到 Range 回 206。
不是看文件宣稱，是實際跑。
"""
import hashlib
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from cloud_download import resumable as rd

WORK = "/tmp/zs-resume-test"
os.makedirs(WORK, exist_ok=True)
FILENAME = "測試影片 final.mp4"
FILEPATH = os.path.join(WORK, FILENAME)
# 5 MB 可辨識內容（每段不同，續傳接錯位置 sha 就對不上）
data = b"".join(hashlib.sha256(str(i).encode()).digest() * 32 for i in range(5120))
with open(FILEPATH, "wb") as f:
    f.write(data)
ORIG_SHA = hashlib.sha256(data).hexdigest()
SIZE = len(data)
SECRET = "test-secret"
seen = []  # (method, range_header, status)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _handle(self, head_only=False):
        parsed = urlparse(self.path)
        token = None
        from urllib.parse import parse_qs

        qs = parse_qs(parsed.query)
        if "token" in qs:
            token = qs["token"][0]
            verified = rd.verify_download_token(SECRET, token)
            if not verified or verified[1] != FILENAME:
                self.send_response(403)
                self.end_headers()
                seen.append((self.command, self.headers.get("Range"), 403))
                return
        stat = os.stat(FILEPATH)
        range_header = self.headers.get("Range")
        if range_header and not rd.if_range_allows(self.headers.get("If-Range"), stat):
            range_header = None
        try:
            byte_range = rd.parse_range(range_header, stat.st_size)
        except rd.RangeNotSatisfiable:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{stat.st_size}")
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            seen.append((self.command, range_header, 416))
            return
        status = 206 if byte_range else 200
        self.send_response(status)
        for k, v in rd.download_headers(FILENAME, stat, byte_range).items():
            self.send_header(k, v)
        self.end_headers()
        seen.append((self.command, range_header, status))
        if head_only:
            return
        start, end = byte_range if byte_range else (0, stat.st_size - 1)
        for chunk in rd.iter_file_range(FILEPATH, start, end):
            self.wfile.write(chunk)

    def do_GET(self):
        self._handle()

    def do_HEAD(self):
        self._handle(head_only=True)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{port}/api/files/download/x"
token = rd.sign_download_token(SECRET, "admin", FILENAME, ttl_seconds=3600)
url = f"{base}?token={token}"

def curl(*args):
    return subprocess.run(["curl", "-sS", *args], capture_output=True, text=True)

fails = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f" {extra}" if extra else ""))
    if not cond:
        fails.append(name)

# 1. HEAD 探測：要有 Accept-Ranges + 正確大小
r = curl("-I", url)
check("HEAD 200 + Accept-Ranges: bytes", "200" in r.stdout.splitlines()[0] and "Accept-Ranges: bytes" in r.stdout)
check("HEAD Content-Length 正確", f"Content-Length: {SIZE}" in r.stdout)
check("中文檔名 filename* UTF-8", "filename*=UTF-8''" in r.stdout)

# 2. 先下載前 40%（模擬中斷），再 curl -C - 續傳
part = os.path.join(WORK, "partial.bin")
cut = int(SIZE * 0.4)
r = curl("-r", f"0-{cut-1}", "-o", part, url)
check("第一段下載大小正確", os.path.getsize(part) == cut, f"got={os.path.getsize(part)} want={cut}")
seen.clear()
r = curl("-C", "-", "-o", part, url)
check("續傳後大小 = 原檔", os.path.getsize(part) == SIZE)
sha = hashlib.sha256(open(part, "rb").read()).hexdigest()
check("續傳後 sha256 與原檔相同", sha == ORIG_SHA)
check("續傳請求真的送 Range 且 server 回 206",
      any(s == 206 and rg == f"bytes={cut}-" for _, rg, s in seen), str(seen))

# 3. suffix / open-ended / 416 / If-Range 對不上回整檔
r = curl("-r", "-100", "-o", os.path.join(WORK, "tail.bin"), url)
check("suffix range bytes=-100", open(os.path.join(WORK, "tail.bin"), "rb").read() == data[-100:])
r = curl("-s", "-o", "/dev/null", "-w", "%{http_code}", "-r", f"{SIZE+1000}-", url)
check("超出大小回 416", r.stdout.strip() == "416", r.stdout)
r = curl("-s", "-o", "/dev/null", "-w", "%{http_code}", "-H", "Range: bytes=0-99",
         "-H", 'If-Range: "stale-etag"', url)
check("If-Range 對不上回 200 整檔（不接壞檔）", r.stdout.strip() == "200", r.stdout)

# 4. 簽名連結：錯 token 擋下、對 token 可下（外部下載器免 cookie）
r = curl("-s", "-o", "/dev/null", "-w", "%{http_code}", f"{base}?token=bad.token")
check("錯 token 回 403", r.stdout.strip() == "403", r.stdout)
check("token 驗證綁使用者+檔名", rd.verify_download_token(SECRET, token) == ("admin", FILENAME))
check("過期 token 失效", rd.verify_download_token(
    SECRET, rd.sign_download_token(SECRET, "admin", FILENAME, ttl_seconds=-1)) is None)

server.shutdown()
print(f"\n{'全部通過' if not fails else '失敗: ' + ', '.join(fails)}  (原檔 {SIZE} bytes, sha256 {ORIG_SHA[:16]}…)")
sys.exit(1 if fails else 0)
