// 上層模組 cloud-download 的子模組：雲端檔案清單。
// 管：清單渲染、已下載標示、勾選、篩選、續傳連結複製、手動標記、
//     清單讀取/上傳/刪除。佇列在同層 download-queue.js。
// 依賴全域：apiFetch、escapeHtml、formatBytes（index.html 核心腳本）、
//     updateKeyedList（js/dom-list.js）、fetchDownloadQueue（download-queue.js）。
let cachedFiles = [];
let cloudFilter = "all";
const selectedCloudFiles = new Set();
let cloudRenderLimit = 100;  // 一次只畫 100 列，上萬檔全畫會轉圈圈
let fetchFilesInFlight = false;

function setCloudFilter(f) { cloudFilter = f; cloudRenderLimit = 100; renderFilesList(); }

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
    selectedCloudFiles.size ? `已選 ${formatCount(selectedCloudFiles.size)} 個` : "";
}

function selectUndownloaded() {
  cachedFiles.filter(f => f.download_status !== "downloaded")
    .forEach(f => selectedCloudFiles.add(f.name));
  renderFilesList();
  document.getElementById("cloudSelectedCount").textContent =
    selectedCloudFiles.size ? `已選 ${formatCount(selectedCloudFiles.size)} 個` : "";
}

function createFileRow(f) {
  const enc = encodeURIComponent(f.name);
  const el = document.createElement("div");
  el.className = "task";
  el.style.alignItems = "center";
  el.innerHTML = `
    <input type="checkbox" data-role="check" style="flex-shrink:0;" />
    <div class="task-body">
      <div class="task-top">
        <span class="task-title">${escapeHtml(f.name)}</span>
        <span data-role="size" style="font-size:0.8rem; color:var(--muted); white-space:nowrap;"></span>
      </div>
      <div class="task-meta"><span data-role="time"></span> <span data-role="badge"></span></div>
    </div>
    <div style="display:flex; gap:6px; flex-shrink:0; flex-wrap:wrap;">
      <a href="/api/files/download/${enc}" download style="text-decoration:none;">
        <button class="btn-primary btn-sm" type="button">下載</button>
      </a>
      <button class="btn-secondary btn-sm" type="button" data-role="link">複製續傳連結</button>
      <button class="btn-secondary btn-sm" type="button" data-role="mark"></button>
      <button class="btn-danger btn-sm" type="button" data-role="del">刪除</button>
    </div>`;
  el.querySelector('[data-role="check"]').addEventListener("change", e =>
    toggleCloudSelect(f.name, e.target.checked));
  el.querySelector('[data-role="link"]').addEventListener("click", () => copyResumeLink(enc));
  el.querySelector('[data-role="del"]').addEventListener("click", () => deleteFile(enc, f.name));
  return el;
}

function updateFileRow(el, f) {
  // 只更新固定點：大小、時間、已下載標示、勾選、標記按鈕文字
  el.querySelector('[data-role="size"]').textContent = formatBytes(f.size);
  el.querySelector('[data-role="time"]').textContent = `更新時間: ${f.time}`;
  el.querySelector('[data-role="badge"]').innerHTML = downloadStatusBadge(f);
  el.querySelector('[data-role="check"]').checked = selectedCloudFiles.has(f.name);
  const mark = el.querySelector('[data-role="mark"]');
  const enc = encodeURIComponent(f.name);
  if (f.download_status === "downloaded") {
    mark.textContent = "清除已下載標示";
    mark.onclick = () => resetDownloadMark(enc);
  } else {
    mark.textContent = "標記已下載";
    mark.onclick = () => markDownloaded(enc);
  }
}

function renderFilesList() {
  const q = (document.getElementById("cloudSearch")?.value || "").trim().toLowerCase();
  let filtered = q ? cachedFiles.filter(f => f.name.toLowerCase().includes(q)) : cachedFiles;
  if (cloudFilter === "downloaded")
    filtered = filtered.filter(f => f.download_status === "downloaded");
  if (cloudFilter === "not_downloaded")
    filtered = filtered.filter(f => f.download_status !== "downloaded");
  const total = filtered.length;
  const visible = filtered.slice(0, cloudRenderLimit);
  const more = document.getElementById("cloudMoreRow");
  if (more) {
    more.style.display = total > visible.length ? "flex" : "none";
    const label = document.getElementById("cloudMoreLabel");
    if (label) label.textContent = `顯示 ${formatCount(visible.length)} / ${formatCount(total)} 筆`;
  }
  // 固定點更新：列只建一次，之後只改有變的那列的標示/百分比
  updateKeyedList(document.getElementById("filesList"), visible, {
    key: f => f.name,
    create: createFileRow,
    update: updateFileRow,
    signature: f => JSON.stringify([f.size, f.time, f.download_status,
      f.download_percent, f.downloaded_at, selectedCloudFiles.has(f.name)]),
    emptyHtml: `<p style="color:var(--muted); font-size:0.9rem;">${q || cloudFilter !== "all" ? "沒有符合的檔案" : "目前沒有檔案"}</p>`,
  });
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

function showMoreCloudFiles() {
  cloudRenderLimit += 200;
  renderFilesList();
}

async function fetchFiles() {
  if (fetchFilesInFlight) return;  // 上一輪還沒回來不疊加請求
  fetchFilesInFlight = true;
  try {
    const res = await apiFetch("/api/files");
    if (!res.ok) return;
    const data = await res.json();
    cachedFiles = data;
    const totalSize = data.reduce((sum, f) => sum + (f.size || 0), 0);
    document.getElementById("fileCount").textContent = `(${formatCount(data.length)} 筆)`;
    const badge = document.getElementById("navFileBadge");
    if (badge) badge.textContent = `(${formatCount(data.length)})`;
    const usage = document.getElementById("cloudUsage");
    if (usage) usage.textContent = `已使用：${formatBytes(totalSize)}`;
    const kf = document.getElementById("kpiFiles"); if (kf) kf.textContent = formatCount(data.length);
    const ku = document.getElementById("kpiUsage"); if (ku) ku.textContent = formatBytes(totalSize);
    renderFilesList();
    fetchDownloadQueue();
  } catch (e) {} finally {
    fetchFilesInFlight = false;
  }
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
