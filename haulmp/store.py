"""绑定关系存储（openid -> 论坛账号列表）。"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Optional

MAX_BIND = 3


class BindStore:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self.data: dict[str, list[dict]] = {}
        self._load()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                self.data = {k: v for k, v in d.items() if isinstance(v, list)}
        except Exception:  # noqa: BLE001
            self.data = {}

    def _save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    @staticmethod
    def key(scene: str, uid: str) -> str:
        return f"{scene}:{uid}"

    def list(self, scene: str, uid: str) -> list[dict]:
        return self.data.get(self.key(scene, uid), [])

    def primary(self, scene: str, uid: str) -> Optional[dict]:
        items = self.list(scene, uid)
        for it in items:
            if it.get("primary"):
                return it
        return items[0] if items else None

    def add(self, scene: str, uid: str, handle: str, display_name: str) -> tuple[bool, str]:
        k = self.key(scene, uid)
        with self._lock:
            items = self.data.get(k, [])
            if any(str(x.get("handle", "")).lower() == handle.lower() for x in items):
                return False, "已绑定该账号"
            if len(items) >= MAX_BIND:
                return False, f"最多绑定 {MAX_BIND} 个账号，先用「解绑H」"
            items.append(
                {
                    "handle": handle,
                    "displayName": display_name or handle,
                    "primary": not items,
                    "at": int(time.time()),
                }
            )
            self.data[k] = items
            self._save()
            return True, ""

    def remove(self, scene: str, uid: str, target: str = "") -> tuple[bool, str]:
        k = self.key(scene, uid)
        with self._lock:
            items = self.data.get(k, [])
            if not items:
                return False, "还没有绑定账号"
            if target in ("全部", "all", "*"):
                self.data.pop(k, None)
                self._save()
                return True, "已清空全部绑定"
            if not target:
                if len(items) == 1:
                    self.data.pop(k, None)
                    self._save()
                    return True, f"已解绑 {items[0]['handle']}"
                return False, "有多个绑定，请回复序号或「解绑H 全部」"
            picked = None
            if target.isdigit():
                idx = int(target) - 1
                if 0 <= idx < len(items):
                    picked = items[idx]
            else:
                for it in items:
                    if str(it.get("handle", "")).lower() == target.lower():
                        picked = it
                        break
            if not picked:
                return False, "未找到该绑定"
            items.remove(picked)
            if items and not any(x.get("primary") for x in items):
                items[0]["primary"] = True
            if items:
                self.data[k] = items
            else:
                self.data.pop(k, None)
            self._save()
            return True, f"已解绑 {picked['handle']}"

    def set_primary(self, scene: str, uid: str, target: str) -> tuple[bool, str]:
        k = self.key(scene, uid)
        with self._lock:
            items = self.data.get(k, [])
            if not items:
                return False, "还没有绑定账号"
            picked = None
            for it in items:
                if str(it.get("handle", "")).lower() == target.lower() or (
                    target.isdigit() and items.index(it) == int(target) - 1
                ):
                    picked = it
                    break
            if not picked:
                return False, "未找到该绑定"
            for it in items:
                it["primary"] = it is picked
            self._save()
            return True, f"主账号已切换为 {picked['handle']}"
