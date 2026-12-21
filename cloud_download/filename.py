"""cloud_download 子模組：檔名清理。

yt-dlp 舊範本把影片 ID 寫進檔名：`Messy [QVTIWWNhaYE].m4a`。
新範本已不加 [id]；本模組負責把既有檔案的 ` [11碼ID]` 尾綴拿掉。
只認副檔名前、空白 + [11 碼英數_-] 的形狀，標題本身合法的
[Live]、[Official Video] 這類不會被誤刪。
"""
from __future__ import annotations

import os
import re

_ID_SUFFIX_RE = re.compile(r" \[[A-Za-z0-9_-]{11}\](\.[^.]+)$")


def strip_id_suffix(filename: str) -> str:
    """`Messy [QVTIWWNhaYE].m4a` -> `Messy.m4a`；不符合形狀原樣回傳。"""
    return _ID_SUFFIX_RE.sub(r"\1", filename)


def plan_renames(names: list[str], existing: set[str]) -> list[tuple[str, str]]:
    """規劃改名清單，處理撞名：新名已存在就加 (2)、(3)…，不覆蓋任何檔案。"""
    taken = set(existing)
    plan: list[tuple[str, str]] = []
    for name in names:
        new = strip_id_suffix(name)
        if new == name:
            continue
        if new in taken:
            stem, ext = os.path.splitext(new)
            n = 2
            while f"{stem} ({n}){ext}" in taken:
                n += 1
            new = f"{stem} ({n}){ext}"
        taken.discard(name)
        taken.add(new)
        plan.append((name, new))
    return plan
