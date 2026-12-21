// 上層模組 cloud-download 的子模組：下載佇列。
// 佇列存伺服器（/api/download-queue），重開網頁讀回來繼續；
// 本檔只管佇列面板渲染與依序觸發下載、等完成再接下一個。
// 依賴全域：apiFetch、escapeHtml、shouldRender、cachedFiles、
//     selectedCloudFiles、renderFilesList、fetchFiles（files-list.js）。
let cachedQueue = [];
let queueProcessing = false;
let queuePollTimer = null;

// --- 下載佇列：存伺服器，重開網頁讀回來繼續 ---
async function fetchDownloadQueue() {
  try {
    const res = await apiFetch("/api/download-queue");
    if (!res.ok) return;
    cachedQueue = await res.json();
    if (shouldRender("downloadQueue", cachedQueue)) renderDownloadQueue();
  } catch (e) {}
}

function queueStatusText(item) {
  const map = { waiting: "等待中", downloading: "下載中", done: "已完成",
                failed: "失敗", paused: "已暫停" };
  const pct = item.percent ? ` ${item.percent}%` : "";
  return (map[item.status] || item.status) + pct;
}

function renderDownloadQueue() {
  const panel = document.getElementById("downloadQueuePanel");
  const box = document.getElementById("downloadQueueList");
  if (!cachedQueue.length) { panel.style.display = "none"; return; }
  panel.style.display = "block";
  box.innerHTML = cachedQueue.map(item => {
    const enc = encodeURIComponent(item.filename);
    return `
      <div class="task" style="align-items:center;">
        <div class="task-body">
          <div class="task-top"><span class="task-title">${escapeHtml(item.filename)}</span></div>
          <div class="task-meta"><span>${queueStatusText(item)}</span></div>
        </div>
        <div style="display:flex; gap:6px; flex-shrink:0;">
          ${item.status === "paused"
            ? `<button class="btn-secondary btn-sm" onclick="queueAction('resume','${enc}')">繼續</button>`
            : item.status === "waiting"
            ? `<button class="btn-secondary btn-sm" onclick="queueAction('pause','${enc}')">暫停</button>` : ""}
          <button class="btn-danger btn-sm" onclick="queueAction('remove','${enc}')">移除</button>
        </div>
      </div>`;
  }).join("");
}

async function queueAction(action, enc) {
  const res = await apiFetch(`/api/download-queue/${action}`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename: decodeURIComponent(enc) }),
  });
  if (res.ok) { cachedQueue = await res.json(); renderDownloadQueue(); }
}

async function clearDoneQueue() {
  const res = await apiFetch("/api/download-queue/clear-done", { method: "POST" });
  if (res.ok) { cachedQueue = await res.json(); renderDownloadQueue(); }
}

async function addSelectedToQueue() {
  if (!selectedCloudFiles.size) return alert("先勾選要下載的檔案（或按全選未下載）");
  const res = await apiFetch("/api/download-queue", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filenames: [...selectedCloudFiles] }),
  });
  if (!res.ok) return alert("加入佇列失敗");
  cachedQueue = await res.json();
  selectedCloudFiles.clear();
  document.getElementById("cloudSelectedCount").textContent = "";
  renderFilesList(); renderDownloadQueue();
  processDownloadQueue();
}

async function processDownloadQueue() {
  if (queueProcessing) return;
  queueProcessing = true;
  try {
    while (true) {
      await fetchDownloadQueue();
      const next = cachedQueue.find(i => i.status === "waiting");
      if (!next) break;
      const enc = encodeURIComponent(next.filename);
      const linkRes = await apiFetch(`/api/files/download-link/${enc}`);
      const link = await linkRes.json().catch(() => ({}));
      if (!linkRes.ok || !link.url) break;
      const a = document.createElement("a");
      a.href = link.url; a.download = next.filename;
      document.body.appendChild(a); a.click(); a.remove();
      // 等伺服器確認這個檔案全部送完（已下載標示），再接下一個
      const done = await waitQueueItemDone(next.filename);
      if (!done) break; // 被暫停/移除/中斷：停在這裡，佇列還在伺服器
    }
  } finally {
    queueProcessing = false;
    fetchFiles(); fetchDownloadQueue();
  }
}

function waitQueueItemDone(filename) {
  return new Promise(resolve => {
    let ticks = 0;
    const timer = setInterval(async () => {
      ticks++;
      await fetchFiles(); await fetchDownloadQueue();
      const item = cachedQueue.find(i => i.filename === filename);
      const file = cachedFiles.find(f => f.name === filename);
      if ((item && item.status === "done") ||
          (file && file.download_status === "downloaded")) {
        clearInterval(timer); resolve(true);
      } else if (!item || item.status === "paused") {
        clearInterval(timer); resolve(false);
      } else if (ticks > 1800) { // 最多等 1 小時，逾時停下不消失
        clearInterval(timer); resolve(false);
      }
    }, 2000);
  });
}
