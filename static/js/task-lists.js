// 子模組：任務/成功/錯誤清單，固定點更新。
// 列只建一次，之後只改有變的那列：任務狀態文字、進度條寬度、速度/剩餘。
// 依賴全域：apiFetch、escapeHtml、updateKeyedList、selectedIds、
//     currentTaskIds、syncSelectAllCheckbox、toggleTask、retryTask。
async function clearSuccess() {
  const res = await apiFetch("/api/success/clear", { method: "POST" });
  if (res.ok) fetchSuccess();
}

async function fetchSuccess() {
  try {
    const res = await apiFetch("/api/success");
    if (!res.ok) return;
    const data = await res.json();
    document.getElementById("successCount").textContent = `(${formatCount(data.length)} 筆)`;
    const ko = document.getElementById("kpiOk"); if (ko) ko.textContent = formatCount(data.length);
    updateKeyedList(document.getElementById("successLogs"), data, {
      key: (s, i) => s.time + "|" + (s.title || s.url),
      create: s => {
        const el = document.createElement("div");
        el.className = "success-item";
        el.innerHTML = `<div class="error-top">
            <span class="success-title">${escapeHtml(s.title || s.url)}</span>
            <span class="error-time">${escapeHtml(s.time)}</span></div>
          <div class="success-msg">${escapeHtml(s.message)}</div>`;
        return el;
      },
      update: () => {},
      signature: s => JSON.stringify(s),
      emptyHtml: '<p style="color:var(--muted); font-size:0.9rem;">目前沒有完成紀錄</p>',
    });
  } catch (e) {}
}

async function clearErrors() {
  const res = await apiFetch("/api/errors/clear", { method: "POST" });
  if (res.ok) fetchErrors();
}

async function fetchErrors() {
  try {
    const res = await apiFetch("/api/errors");
    if (!res.ok) return;
    const data = await res.json();
    document.getElementById("errorCount").textContent = `(${formatCount(data.length)} 筆)`;
    const ke = document.getElementById("kpiErr"); if (ke) ke.textContent = formatCount(data.length);
    updateKeyedList(document.getElementById("errors"), data, {
      key: e => e.time + "|" + (e.title || e.url),
      create: e => {
        const el = document.createElement("div");
        el.className = "error-item";
        el.innerHTML = `<div class="error-top">
            <span class="error-title">${escapeHtml(e.title || e.url)}</span>
            <span class="error-time">${escapeHtml(e.time)}</span></div>
          <div class="error-msg">${escapeHtml(e.error)}</div>`;
        return el;
      },
      update: () => {},
      signature: e => JSON.stringify(e),
      emptyHtml: '<p style="color:var(--muted); font-size:0.9rem;">目前沒有錯誤紀錄</p>',
    });
  } catch (e) {}
}

function createTaskRow(t) {
  const el = document.createElement("div");
  el.className = "task";
  el.innerHTML = `
    <input type="checkbox" data-role="check" />
    <div class="task-body">
      <div class="task-top">
        <span class="task-title">${escapeHtml(t.title || t.url)}</span>
        <span data-role="status"></span>
      </div>
      <div class="bar"><div data-role="bar"></div></div>
      <div class="task-meta" data-role="meta"></div>
    </div>`;
  el.querySelector('[data-role="check"]').addEventListener("change", e =>
    toggleTask(t.id, e.target.checked));
  return el;
}

function updateTaskRow(el, t) {
  const pct = parseFloat(t.progress) || (t.status === "completed" ? 100 : 0);
  const statusMap = { queued: "排隊中", downloading: "下載中",
    processing: "後處理合併中", paused: "已暫停", completed: "已完成", error: "失敗" };
  const status = el.querySelector('[data-role="status"]');
  status.className = t.status === "completed" ? "status-completed"
    : (t.status === "error" ? "status-error" : (t.status === "paused" ? "status-paused" : ""));
  status.textContent = `${statusMap[t.status] || t.status} ${t.progress || ""}`;
  el.querySelector('[data-role="bar"]').style.width = `${Math.min(100, Math.max(0, pct))}%`;
  el.querySelector('[data-role="check"]').checked = selectedIds.has(t.id);
  el.querySelector('[data-role="meta"]').innerHTML =
    `${t.speed ? `<span>速度: ${escapeHtml(t.speed)}</span>` : ""}
     ${t.eta ? `<span>剩餘: ${escapeHtml(t.eta)}</span>` : ""}
     ${t.error ? `<span class="status-error">錯誤: ${escapeHtml(t.error)}</span>` : ""}
     ${t.status === "error" ? `<button class="btn-warn btn-sm" style="padding:2px 8px; font-size:0.75rem;" onclick="retryTask('${t.id}')">重試</button>` : ""}`;
}

async function fetchTasks() {
  try {
    const res = await apiFetch("/api/tasks");
    if (!res.ok) return;
    const data = await res.json();
    currentTaskIds = data.map(t => t.id);
    const kt = document.getElementById("kpiTasks"); if (kt) kt.textContent = formatCount(data.length);
    for (const id of Array.from(selectedIds)) {
      if (!currentTaskIds.includes(id)) selectedIds.delete(id);
    }
    updateKeyedList(document.getElementById("tasks"), data, {
      key: t => t.id,
      create: createTaskRow,
      update: updateTaskRow,
      signature: t => JSON.stringify([t.status, t.progress, t.speed, t.eta,
        t.error, selectedIds.has(t.id)]),
      emptyHtml: '<p style="color:var(--muted); font-size:0.9rem;">目前沒有任務</p>',
    });
    syncSelectAllCheckbox();
  } catch (e) {}
}
