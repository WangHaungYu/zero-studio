// 上層模組 cloud-download 的子模組：雲端檔案清單。
// 管：清單渲染、已下載標示、勾選、篩選、續傳連結複製、手動標記、
//     清單讀取/上傳/刪除。佇列在同層 download-queue.js。
// 依賴全域：apiFetch、escapeHtml、formatBytes（index.html 核心腳本）、
//     shouldRender（js/polling-guard.js）、fetchDownloadQueue（download-queue.js）。
let cachedFiles = [];
let cloudFilter = "all";
const selectedCloudFiles = new Set();

function setCloudFilter(f) { cloudFilter = f; renderFilesList(); }

function downloadStatusBadge(f) {
  if (f.download_status === "downloaded")
    return `<span style="color:#2ecc71; font-size:0.8rem;">已下載${f.downloaded_at ? " " + escapeHtml(f.downloaded_at) : ""}</span>`;
  if (f.download_status === "partial")
    return `<span style="color:#f39c12; font-size:0.8rem;">下載中 ${f.download_percent}%（可續傳）</span>`;
  return `<span style="color:var(--muted); font-size:0.8rem;">未下載</span>`;
}

function toggleCloudSelect(name, checked) {
  if (checked) selectedCloudFiles.add(name); else selectedCloudFiles.delete(name);
  document.getElementById("cloudSelectedCount").textContent =
    selectedCloudFiles.size ? `已選 ${selectedCloudFiles.size} 個` : "";
}

function selectUndownloaded() {
  cachedFiles.filter(f => f.download_status !== "downloaded")
    .forEach(f => selectedCloudFiles.add(f.name));
  renderFilesList();
  document.getElementById("cloudSelectedCount").textContent =
    selectedCloudFiles.size ? `已選 ${selectedCloudFiles.size} 個` : "";
}

function renderFilesList() {
  const q = (document.getElementById("cloudSearch")?.value || "").trim().toLowerCase();
  let filtered = q ? cachedFiles.filter(f => f.name.toLowerCase().includes(q)) : cachedFiles;
  if (cloudFilter === "downloaded")
    filtered = filtered.filter(f => f.download_status === "downloaded");
  if (cloudFilter === "not_downloaded")
    filtered = filtered.filter(f => f.download_status !== "downloaded");
  const box = document.getElementById("filesList");
  if (!filtered.length) {
    box.innerHTML = `<p style="color:var(--muted); font-size:0.9rem;">${q || cloudFilter !== "all" ? "沒有符合的檔案" : "目前沒有檔案"}</p>`;
    return;
  }
  box.innerHTML = filtered.map(f => {
    const enc = encodeURIComponent(f.name);
    const checked = selectedCloudFiles.has(f.name) ? "checked" : "";
    return `
      <div class="task" style="align-items:center;">
        <input type="checkbox" ${checked} onchange="toggleCloudSelect(decodeURIComponent('${enc}'), this.checked)" style="flex-shrink:0;" />
        <div class="task-body">
          <div class="task-top">
            <span class="task-title">${escapeHtml(f.name)}</span>
            <span style="font-size:0.8rem; color:var(--muted); white-space:nowrap;">${formatBytes(f.size)}</span>
          </div>
          <div class="task-meta"><span>更新時間: ${escapeHtml(f.time)}</span> ${downloadStatusBadge(f)}</div>
        </div>
        <div style="display:flex; gap:6px; flex-shrink:0; flex-wrap:wrap;">
          <a href="/api/files/download/${enc}" download style="text-decoration:none;">
            <button class="btn-primary btn-sm" type="button">下載</button>
          </a>
          <button class="btn-secondary btn-sm" type="button" onclick="copyResumeLink('${enc}')">複製續傳連結</button>
          ${f.download_status === "downloaded"
            ? `<button class="btn-secondary btn-sm" type="button" onclick="resetDownloadMark('${enc}')">清除已下載標示</button>`
            : `<button class="btn-secondary btn-sm" type="button" onclick="markDownloaded('${enc}')">標記已下載</button>`}
          <button class="btn-danger btn-sm" type="button" onclick="deleteFile('${enc}', '${escapeHtml(f.name).replace(/'/g, "\\'")}')">刪除</button>
        </div>
      </div>
    `;
  }).join("");
}

async function copyResumeLink(enc) {
  const res = await apiFetch(`/api/files/download-link/${enc}`);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.url) return alert(data.detail || "產生連結失敗");
  try {
    await navigator.clipboard.writeText(data.url);
    alert("續傳連結已複製（7 天有效），貼到下載器即可免登入續傳下載");
  } catch (e) {
    prompt("複製這個續傳連結（7 天有效）：", data.url);
  }
}

async function markDownloaded(enc) {
  await apiFetch(`/api/files/mark-downloaded/${enc}`, { method: "POST" });
  fetchFiles();
}

async function resetDownloadMark(enc) {
  await apiFetch(`/api/files/reset-download/${enc}`, { method: "POST" });
  fetchFiles(); fetchDownloadQueue();
}

async function fetchFiles() {
  try {
    const res = await apiFetch("/api/files");
    if (!res.ok) return;
    const data = await res.json();
    cachedFiles = data;
    const totalSize = data.reduce((sum, f) => sum + (f.size || 0), 0);
    document.getElementById("fileCount").textContent = `(${data.length} 筆)`;
    const badge = document.getElementById("navFileBadge");
    if (badge) badge.textContent = `(${data.length})`;
    const usage = document.getElementById("cloudUsage");
    if (usage) usage.textContent = `已使用：${formatBytes(totalSize)}`;
    const kf = document.getElementById("kpiFiles"); if (kf) kf.textContent = data.length;
    const ku = document.getElementById("kpiUsage"); if (ku) ku.textContent = formatBytes(totalSize);
    if (shouldRender("files", data)) renderFilesList();
    fetchDownloadQueue();
  } catch (e) {}
}

async function uploadToCloud() {
  const input = document.getElementById("cloudUploadFile");
  if (!input.files.length) return alert("請先選擇要上傳的檔案！");
  const form = new FormData();
  form.append("file", input.files[0]);
  const res = await apiFetch("/api/files/upload", { method: "POST", body: form });
  if (res.ok) {
    input.value = "";
    fetchFiles();
    alert("檔案上傳成功！");
  } else {
    const data = await res.json().catch(() => ({}));
    alert(data.detail || "上傳失敗");
  }
}

async function deleteFile(encodedName, displayName) {
  if (!confirm(`確定要刪除檔案「${displayName}」嗎？`)) return;
  const res = await apiFetch(`/api/files/delete/${encodedName}`, { method: "POST" });
  if (res.ok) fetchFiles();
}

async function stripIdSuffix() {
  const dry = await apiFetch("/api/files/strip-id-suffix?dry_run=true", { method: "POST" });
  const info = await dry.json().catch(() => ({}));
  if (!dry.ok) return alert(info.detail || "檢查失敗");
  if (!info.count) return alert("沒有檔名帶 [影片ID] 的檔案，不用清");
  const ex = (info.examples || []).map(e => `${e.from} -> ${e.to}`).join("\n");
  if (!confirm(`共 ${info.count} 個檔案會拿掉 [影片ID] 尾綴，例如：\n${ex}\n\n撞名會自動加 (2)，不會覆蓋。確定改名？`)) return;
  const res = await apiFetch("/api/files/strip-id-suffix", { method: "POST" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) return alert(data.detail || "改名失敗");
  alert(`已改名 ${data.renamed} 個檔案`);
  fetchFiles(); fetchDownloadQueue();
}
