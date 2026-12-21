# zero-studio v33 (雲端下載模組化＋續傳＋佇列＋已下載標示)

## 預設管理員帳號
- 帳號：`admin`（可透過環境變數 `ADMIN_USER` 修改）
- 密碼：`admin1234`（可透過環境變數 `ADMIN_PASS` 修改）

## 更新方式
```bash
cd ~/docker/zero-studio
git pull --no-rebase --no-edit
docker compose build && docker compose up -d --force-recreate
```
downloads 是 bind mount（./downloads:/downloads），重建容器不會清掉檔案與佇列/下載狀態。

## 模組階層（改哪裡只動哪個模組）
```
cloud_download/            上層：雲端空間檔案與下載（後端）
  resumable.py             子模組：Range 續傳規則、ETag、簽名連結
  queue_store.py           子模組：下載佇列保存（SQLite）
  tracker.py               子模組：已下載判定（送出區間覆蓋率）
  routes.py                子模組：HTTP 端點組裝
  filename.py              子模組：檔名清理（拿掉 [影片ID] 尾綴）
static/js/
  polling-guard.js         子模組：輪詢不重繪守衛（選取文字不被洗掉）
  dom-list.js              子模組：固定點清單更新（列只建一次，只改有變的點）
  task-lists.js            子模組：任務/成功/錯誤清單（固定點更新）
  cloud-download/          上層：雲端下載（前端）
    files-list.js          子模組：檔案清單、已下載標示、勾選篩選
    download-queue.js      子模組：佇列面板與依序下載
main.py / static/index.html 只做註冊與載入（載入順序寫在 index.html），
不寫下載邏輯。模組存在與邊界由 tests/test_modules.py 檢查。
```

## v33 更新內容
- **上萬檔案不轉圈圈**：檔案清單已下載狀態改一次查全部（原逐檔開 DB 連線），前端一次只畫 100 列、「顯示更多」再加，fetch 不疊加請求。

## v32 更新內容
- **只重新載入固定點**：檔案清單、下載佇列、任務、成功/錯誤清單的列只建立一次，輪詢只更新有變的那列的狀態文字、百分比、進度條，不整份重建；選取、勾選、捲動都不被洗掉。

## v31 更新內容
- **模組化**：雲端下載拆成上層模組 `cloud_download/`（後端）與 `static/js/cloud-download/`（前端），子模組各一檔，階層見上；main.py/index.html 只註冊與載入。
- **檔名不加 [影片ID]**：新下載範本改 `%(title)s.%(ext)s`；既有檔案可在雲端空間按「清除檔名 [ID]」批次改名（先預覽數量、撞名加 (2) 不覆蓋、同步佇列與已下載紀錄，不會自動改）。
- **輪詢不洗選取**：資料沒變不重繪、選取文字時不重繪，輪詢改 2 秒，文字可以正常選取複製。

## v30 更新內容
- **雲端空間可續傳下載**：下載端點明確支援 Range（206）/If-Range/HEAD/416，中斷從斷點接續；模組 `cloud_download/resumable.py`。
- **複製續傳連結**：限時 7 天簽名連結，貼到 IDM/ADM/Documents 免登入即可續傳；密鑰見 `.env.example` 的 `DOWNLOAD_TOKEN_SECRET`。
- **下載佇列**：勾選多檔（可全選未下載）加入佇列依序下載；佇列存伺服器 SQLite，重開網頁/換裝置不消失，中斷自動回等待保留百分比。模組 `cloud_download/queue_store.py`。
- **已下載標示**：清單標未下載/下載中%/已下載+完成時間，可篩選；伺服器以送出區間覆蓋率判定，檔案換版自動重置，可手動標記/清除。
- 驗證：`tests/test_resume.py` 以 curl 中斷續傳實測 sha256 一致。

## v29 更新內容
- **關閉自由註冊**：登入畫面移除「註冊新帳號」分頁，後端 `/api/auth/register` 直接回傳 `403`。
- **新增預設管理員帳號**：啟動時自動在 SQLite 建立管理員帳號（支援 `ADMIN_USER` / `ADMIN_PASS` 環境變數，舊版資料庫會自動補上 `role` 欄位）。
- **管理員後台分頁**：管理員登入後頂部會出現 **「管理員後台」** 分頁，可檢視所有會員的檔案數量與已用空間、**新增會員帳號**及**刪除一般會員帳號**。
- 保留 v28 所有功能（Metadata 解析預覽與欄位勾選、雲端＋下載雙重視覺圖示、深色玻璃擬態、RWD PWA、雙分頁切換、yt-dlp GitHub 自動更新）。
