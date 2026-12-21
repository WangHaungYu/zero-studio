# zero-studio v30 (雲端空間續傳下載＋下載佇列＋已下載標示)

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

## v30 更新內容
- **雲端空間可續傳下載**：下載端點明確支援 Range（206）/If-Range/HEAD/416，中斷從斷點接續；獨立模組 `resumable_download.py`。
- **複製續傳連結**：限時 7 天簽名連結，貼到 IDM/ADM/Documents 免登入即可續傳；密鑰見 `.env.example` 的 `DOWNLOAD_TOKEN_SECRET`。
- **下載佇列**：勾選多檔（可全選未下載）加入佇列依序下載；佇列存伺服器 SQLite，重開網頁/換裝置不消失，中斷自動回等待保留百分比。獨立模組 `download_queue.py`。
- **已下載標示**：清單標未下載/下載中%/已下載+完成時間，可篩選；伺服器以送出區間覆蓋率判定，檔案換版自動重置，可手動標記/清除。
- 驗證：`tests/test_resume.py` 以 curl 中斷續傳實測 sha256 一致。

## v29 更新內容
- **關閉自由註冊**：登入畫面移除「註冊新帳號」分頁，後端 `/api/auth/register` 直接回傳 `403`。
- **新增預設管理員帳號**：啟動時自動在 SQLite 建立管理員帳號（支援 `ADMIN_USER` / `ADMIN_PASS` 環境變數，舊版資料庫會自動補上 `role` 欄位）。
- **管理員後台分頁**：管理員登入後頂部會出現 **「管理員後台」** 分頁，可檢視所有會員的檔案數量與已用空間、**新增會員帳號**及**刪除一般會員帳號**。
- 保留 v28 所有功能（Metadata 解析預覽與欄位勾選、雲端＋下載雙重視覺圖示、深色玻璃擬態、RWD PWA、雙分頁切換、yt-dlp GitHub 自動更新）。
