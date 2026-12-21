// 子模組：輪詢重繪守衛。資料沒變不重繪 DOM，使用者選取文字時不重繪，
// 避免每 2 秒 innerHTML 重寫把選取洗掉、沒辦法複製。
const lastRenderSig = {};
function userSelectingText() {
  const sel = window.getSelection && window.getSelection();
  return Boolean(sel && !sel.isCollapsed && sel.toString().trim());
}
// 資料沒變就不重繪 DOM；使用者正在選取文字時也先不重繪，
// 不然每 2 秒 innerHTML 重寫，選到一半就被洗掉沒辦法複製。
function shouldRender(key, data) {
  const sig = JSON.stringify(data);
  if (sig === lastRenderSig[key]) return false;
  if (userSelectingText()) return false;
  lastRenderSig[key] = sig;
  return true;
}
const selectedIds = new Set();
let currentTaskIds = [];
let isQueuePaused = false;

const modeEl = document.getElementById("mode");
modeEl.addEventListener("change", () => {
  const m = modeEl.value;
  document.getElementById("wrap-quality").style.display = m === "video" ? "block" : "none";
  document.getElementById("wrap-container").style.display = m === "video" ? "block" : "none";
  document.getElementById("wrap-audio").style.display = m === "audio" ? "block" : "none";
  document.getElementById("wrap-audio-quality").style.display = m === "audio" ? "block" : "none";
});

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function switchAuthTab(mode) {
  authMode = mode;
  document.getElementById("authErr").textContent = "";
  const isLogin = mode === "login";
  document.getElementById("tabLogin").className = isLogin ? "btn-primary btn-sm" : "btn-secondary btn-sm";
  document.getElementById("tabRegister").className = !isLogin ? "btn-primary btn-sm" : "btn-secondary btn-sm";
  document.getElementById("authSubmitBtn").textContent = isLogin ? "登入" : "註冊並進入空間";
  document.getElementById("authPass").autocomplete = isLogin ? "current-password" : "new-password";
}
