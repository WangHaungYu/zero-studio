"""模組化驗收：模組存在、階層、邊界（改模組只能改該模組）、
載入順序、sw 預快取、Dockerfile 有複製模組包。
跑法：python3 tests/test_modules.py
"""
import os
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


# 後端上層模組與子模組各一檔
for rel in [
    "cloud_download/__init__.py",
    "cloud_download/resumable.py",
    "cloud_download/queue_store.py",
    "cloud_download/tracker.py",
    "cloud_download/routes.py",
    "cloud_download/filename.py",
    "static/js/polling-guard.js",
    "static/js/dom-list.js",
    "static/js/task-lists.js",
    "static/js/cloud-download/files-list.js",
    "static/js/cloud-download/download-queue.js",
]:
    check(f"模組存在 {rel}", os.path.isfile(os.path.join(ROOT, rel)))

# 舊的散檔已移除，不留兩份
check("舊散檔 resumable_download.py 已移除",
      not os.path.exists(os.path.join(ROOT, "resumable_download.py")))
check("舊散檔 download_queue.py 已移除",
      not os.path.exists(os.path.join(ROOT, "download_queue.py")))

# 邊界：main.py 只註冊，不寫下載邏輯
main = read("main.py")
check("main.py 只註冊 cloud_download router",
      "create_cloud_download_router" in main and "include_router" in main)
for kw in ['"/api/files/download', '"/api/download-queue', "parse_range",
           "RangeCoverage", "sign_download_token"]:
    check(f"main.py 不含下載邏輯 {kw}", kw not in main)

# 邊界：index.html 只載入，不寫雲端下載邏輯
index = read("static/index.html")
for kw in ["function renderFilesList", "function processDownloadQueue",
           "function shouldRender", "cachedQueue", "function fetchTasks"]:
    check(f"index.html 不含雲端邏輯 {kw}", kw not in index)

# 載入順序：polling-guard -> files-list -> download-queue -> 核心 inline
order = [index.index("/js/polling-guard.js"),
         index.index("/js/dom-list.js"),
         index.index("/js/cloud-download/files-list.js"),
         index.index("/js/cloud-download/download-queue.js"),
         index.index("/js/task-lists.js"),
         index.index("let authMode")]
check("前端模組載入順序正確", order == sorted(order))

# sw.js 預快取含全部前端模組
sw = read("static/sw.js")
for rel in ["/js/polling-guard.js", "/js/dom-list.js", "/js/task-lists.js", "/js/cloud-download/files-list.js",
            "/js/cloud-download/download-queue.js"]:
    check(f"sw.js 預快取 {rel}", rel in sw)

# Dockerfile 有複製後端模組包
check("Dockerfile COPY cloud_download", "COPY cloud_download" in read("Dockerfile"))

# 子模組職責不串：resumable 不碰 DB、queue_store 不解析 Range
check("resumable.py 不碰 sqlite", "sqlite" not in read("cloud_download/resumable.py"))
check("queue_store.py 不解析 Range",
      "parse_range" not in read("cloud_download/queue_store.py"))

print(f"\n{'全部通過' if not fails else '失敗: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
