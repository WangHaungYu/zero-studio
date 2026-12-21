// 子模組：固定點更新的清單渲染。
// 清單列只建立一次（依 key 對應），之後只更新有變的那一列裡的
// 固定點（狀態文字、百分比、進度條寬度），不整份 innerHTML 重建。
// 好處：選取文字、勾選、捲動位置都不會被輪詢洗掉。
// 用法：updateKeyedList(container, items, {
//   key: item => item.id,
//   create: item => element,          // 第一次出現才建立整列
//   update: (el, item) => { ... },    // 只改固定點文字/樣式
//   signature: item => JSON.stringify(item),  // 沒變就連 update 都跳過
//   emptyHtml: "...",                 // 清單為空時顯示
// })
const _keyedListState = new WeakMap();

// 顯示數字上限 999,999：超過顯示 999,999+，版面不會被長數字撐爆
function formatCount(n) {
  return n > 999999 ? "999,999+" : Number(n).toLocaleString("en-US");
}

function updateKeyedList(container, items, opts) {
  let state = _keyedListState.get(container);
  if (!state) {
    state = { rows: new Map(), emptyEl: null };
    _keyedListState.set(container, state);
  }
  if (!items.length) {
    for (const el of state.rows.values()) el.remove();
    state.rows.clear();
    if (!state.emptyEl) {
      state.emptyEl = document.createElement("div");
      state.emptyEl.innerHTML = opts.emptyHtml || "";
      container.appendChild(state.emptyEl);
    }
    return;
  }
  if (state.emptyEl) {
    state.emptyEl.remove();
    state.emptyEl = null;
  }
  const seen = new Set();
  let prev = null;
  for (const item of items) {
    const key = String(opts.key(item));
    seen.add(key);
    let el = state.rows.get(key);
    if (!el) {
      el = opts.create(item);
      el.dataset.key = key;
      state.rows.set(key, el);
      el._sig = null;
    }
    const sig = opts.signature ? opts.signature(item) : null;
    if (sig === null || sig !== el._sig) {
      opts.update(el, item);
      el._sig = sig;
    }
    // 順序對齊：只在位置不對時才移動節點，不重建
    const expectedNext = prev ? prev.nextSibling : container.firstChild;
    if (expectedNext !== el) {
      container.insertBefore(el, expectedNext);
    }
    prev = el;
  }
  for (const [key, el] of state.rows) {
    if (!seen.has(key)) {
      el.remove();
      state.rows.delete(key);
    }
  }
}
