# yt-dlp LAN Studio v29 (管理員後台與關閉自由註冊版)

## 預設管理員帳號
- 帳號：`admin`（可透過環境變數 `ADMIN_USER` 修改）
- 密碼：`admin1234`（可透過環境變數 `ADMIN_PASS` 修改）

## 更新方式
```bash
unzip -o ytdlp-lan-studio-v29.zip -x "ytdlp-lan-studio/docker-compose.yml"
cd ytdlp-lan-studio
docker compose build && docker compose up -d --force-recreate
```

## v29 更新內容
- **關閉自由註冊**：登入畫面移除「註冊新帳號」分頁，後端 `/api/auth/register` 直接回傳 `403`。
- **新增預設管理員帳號**：啟動時自動在 SQLite 建立管理員帳號（支援 `ADMIN_USER` / `ADMIN_PASS` 環境變數，舊版資料庫會自動補上 `role` 欄位）。
- **管理員後台分頁**：管理員登入後頂部會出現 **「管理員後台」** 分頁，可檢視所有會員的檔案數量與已用空間、**新增會員帳號**及**刪除一般會員帳號**。
- 保留 v28 所有功能（Metadata 解析預覽與欄位勾選、雲端＋下載雙重視覺圖示、深色玻璃擬態、RWD PWA、雙分頁切換、yt-dlp GitHub 自動更新）。
