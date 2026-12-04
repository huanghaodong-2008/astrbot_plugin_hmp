"""全站里程排行缓存：分页扫描全体成员，算里程名次与中国注册人数。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Optional

log = logging.getLogger("hmp.rank")

TTL = 12 * 3600
MAX_PAGES = 3000
WORKERS = 4
PACE = 0.12          # 每次分页请求的最小间隔（秒）


class RankCache:
    def __init__(self, data_dir: str):
        self.dir = data_dir
        self.file = os.path.join(data_dir, "ranks.json")
        self.partial = os.path.join(data_dir, "cache", "ranks_partial.json")
        self.at: float = 0
        self.total: int = 0
        self.cn: Optional[int] = None
        self.list: list[list] = []            # [handle, km, displayName]
        self._km: dict[str, float] = {}
        self._rank: dict[str, int] = {}
        self.progress = {"running": False, "done": 0, "pages": 0}
        self._task: Optional[asyncio.Task] = None
        self.load()

    # ---------- 持久化 ----------
    def load(self):
        try:
            with open(self.file, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("list"), list):
                self._apply(d)
        except Exception:  # noqa: BLE001
            pass

    def _apply(self, d: dict):
        self.at = float(d.get("at") or 0)
        self.total = max(int(d.get("total") or 0), len(d.get("list") or []))
        self.cn = d.get("cn") if d.get("cn") is not None else None
        self.list = [list(x) for x in d.get("list") or []]
        self.list.sort(key=lambda x: -float(x[1] or 0))
        self._km = {}
        self._rank = {}
        for i, x in enumerate(self.list, 1):
            k = str(x[0]).lower()
            self._km[k] = float(x[1] or 0)
            self._rank[k] = i

    def stale(self) -> bool:
        return not self.list or time.time() - self.at > TTL

    # ---------- 查询 ----------
    def top(self, n: int = 10) -> list[list]:
        return self.list[:n]

    def mine(self, handle: str) -> Optional[dict]:
        k = (handle or "").lower()
        if not k or k not in self._rank:
            return None
        return {"rank": self._rank[k], "km": self._km[k], "total": self.total}

    def cn_count(self) -> Optional[int]:
        return self.cn

    # ---------- 构建 ----------
    def ensure_build(self, api):
        if self._task and not self._task.done():
            return
        if not self.stale():
            return
        self._task = asyncio.create_task(self.build(api))

    async def build(self, api):
        if self.progress.get("running"):
            return
        self.progress = {"running": True, "done": 0, "pages": 0}
        seen: dict[str, list] = {}
        scanned: dict[int, int] = {}      # page -> 1
        cn = 0
        try:
            try:
                with open(self.partial, "r", encoding="utf-8") as f:
                    p = json.load(f)
                for x in p.get("list") or []:
                    seen[str(x[0]).lower()] = [x[0], float(x[1] or 0), x[2] or x[0], x[3]]
                for pg in p.get("pages") or []:
                    scanned[int(pg)] = 1
                cn = int(p.get("cn") or 0)
                log.info("排行续传：已扫 %d 页 / %d 人", len(scanned), len(seen))
            except Exception:  # noqa: BLE001
                pass

            first = await api.members_page(1)
            total = int(first.get("total") or 0)
            pages = min(int(first.get("pages") or 1), MAX_PAGES)
            self.progress["pages"] = pages
            self.progress["done"] = len(scanned)
            self.total = total

            def ingest(d: dict):
                nonlocal cn
                for m in d.get("members") or []:
                    if not m or not m.get("handle"):
                        continue
                    k = str(m["handle"]).lower()
                    if k in seen:
                        continue
                    country = str(m.get("country") or "").upper()
                    if country == "CN":
                        cn += 1
                    seen[k] = [m["handle"], float(m.get("km") or 0), m.get("displayName") or m["handle"], country]

            if 1 not in scanned:
                ingest(first)
                scanned[1] = 1
            lock = asyncio.Lock()
            next_page = [1]
            last_req = [0.0]
            done = len(scanned)

            async def worker():
                nonlocal done
                while True:
                    async with lock:
                        page = next_page[0]
                        next_page[0] += 1
                    if page > pages:
                        return
                    if page in scanned:
                        continue
                    # 全局限速
                    async with lock:
                        gap = time.monotonic() - last_req[0]
                        if gap < PACE:
                            await asyncio.sleep(PACE - gap)
                        last_req[0] = time.monotonic()
                    d = await api.members_page(page, ttl=0)
                    async with lock:
                        ingest(d)
                        scanned[page] = 1
                        done += 1
                        self.progress["done"] = done
                        if done % 50 == 0:
                            log.info("排行进度 %d/%d", done, pages)
                            self._save_partial(seen, cn, scanned)

            await asyncio.gather(*[worker() for _ in range(min(WORKERS, max(pages - 1, 1)))])

            lst = [[v[0], v[1], v[2]] for v in seen.values()]
            lst.sort(key=lambda x: -float(x[1] or 0))
            payload = {"at": time.time(), "total": total or len(lst), "cn": cn, "list": lst}
            with open(self.file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            try:
                os.remove(self.partial)
            except Exception:  # noqa: BLE001
                pass
            self._apply(payload)
            log.info("排行构建完成：%d 人，中国注册 %d", len(lst), cn)
        except Exception as e:  # noqa: BLE001
            log.warning("排行构建失败：%s（下次自动续传）", e)
            self._save_partial(seen, cn, scanned)
        finally:
            self.progress["running"] = False

    def _save_partial(self, seen: dict, cn: int, scanned: dict | None = None):
        try:
            os.makedirs(os.path.dirname(self.partial), exist_ok=True)
            tmp = self.partial + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({
                    "list": list(seen.values()),
                    "cn": cn,
                    "total": self.total,
                    "pages": sorted(scanned or {}),
                }, f, ensure_ascii=False)
            os.replace(tmp, self.partial)
        except Exception:  # noqa: BLE001
            pass
