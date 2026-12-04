"""HaulMP 平台接口封装（带内存缓存、重试、超时）。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any, Optional

import aiohttp

log = logging.getLogger("hmp.api")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)

FORUM = "https://forum.haulmp.com"
API = FORUM + "/api/forum"
STATUS_URL = "https://haulmp.com/api/status"
LIVE_URL = "https://map.haulmp.com/api/live"
SERVERS_URL = "https://map.haulmp.com/api/servers"
VTC_URL = "https://vtc.haulmp.com/api/public/company/{slug}"
PLACES_URL = "https://map.haulmp.com/places.json?v=160-nordic-1"
VTC_API = "https://vtc.haulmp.com/api"
STORE_API = "https://store.cdn.queniuqe.com/api/appdetails"
STORE_PAGE = "https://store.cdn.queniuqe.com"
TMP_VERSION = "https://api.truckersmp.com/v2/version"


NO_LOOKUP_TIMEOUT = "__timeout__"


class HaulMPAPI:
    def __init__(self, avatar_cache_dir: Optional[str] = None):
        self.session: Optional[aiohttp.ClientSession] = None
        self._memo: dict[str, tuple[float, Any]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self.avatar_dir = avatar_cache_dir
        self._avatar_memo: dict[str, bytes] = {}
        self._avatar_skip: dict[str, float] = {}
        self._no_locks: dict[str, asyncio.Lock] = {}
        self._page_lists: dict[int, list] = {}
        self._map: Optional[dict] = None
        self._map_lock = asyncio.Lock()

    async def start(self):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=25),
                headers={"User-Agent": UA, "Accept": "application/json"},
            )

    async def close(self):
        if self.session and not self.session.closed:
            await self.session.close()

    async def _raw(self, url: str, binary: bool = False, retries: int = 3, headers: Optional[dict] = None) -> Any:
        await self.start()
        assert self.session is not None
        hdr = headers
        if hdr is None and "api.truckersmp.com" in url:
            hdr = {"User-Agent": "HMPQueryBot/1.0", "Accept": "application/json"}
        last: Optional[Exception] = None
        for i in range(retries):
            try:
                async with self.session.get(url, headers=hdr) as r:
                    if r.status == 429:
                        wait = 4 + i * 4
                        last = RuntimeError(f"HTTP 429 限流 {url}")
                        await asyncio.sleep(wait)
                        continue
                    if r.status != 200:
                        raise RuntimeError(f"HTTP {r.status} {url}")
                    if binary:
                        return await r.read()
                    text = await r.text()
                    return json.loads(text)
            except Exception as e:  # noqa: BLE001
                last = e
                await asyncio.sleep(0.5 + i * 0.7)
        raise RuntimeError(f"请求失败: {url} ({last})")

    async def get_json(self, url: str, ttl: float = 0, retries: int = 3) -> Any:
        now = time.time()
        hit = self._memo.get(url)
        if ttl and hit and now - hit[0] < ttl:
            return hit[1]
        lock = self._locks.setdefault(url, asyncio.Lock())
        async with lock:
            hit = self._memo.get(url)
            if ttl and hit and time.time() - hit[0] < ttl:
                return hit[1]
            data = await self._raw(url, retries=retries)
            self._memo[url] = (time.time(), data)
            return data

    # ---------------- 平台数据 ----------------
    async def status(self) -> dict:
        return await self.get_json(STATUS_URL, ttl=45)

    async def servers(self) -> list:
        """三台服务器（Europe 1 / Traffic 1 / Events）实时在线人数。"""
        try:
            d = await self.get_json(SERVERS_URL, ttl=30)
        except Exception:  # noqa: BLE001
            return []
        if isinstance(d, list):
            return [x for x in d if isinstance(x, dict)]
        if isinstance(d, dict):
            for k in ("servers", "data", "items"):
                v = d.get(k)
                if isinstance(v, list):
                    return [x for x in v if isinstance(x, dict)]
        return []

    async def live(self) -> dict:
        return await self.get_json(LIVE_URL, ttl=25)

    async def places(self) -> dict:
        return await self.get_json(PLACES_URL, ttl=12 * 3600)

    async def members_page(self, page: int, ttl: float = 0) -> dict:
        return await self.get_json(f"{API}/members?page={page}", ttl=ttl)

    async def members_total(self) -> int:
        d = await self.members_page(1, ttl=600)
        return int(d.get("total") or 0)

    async def company_vtc(self, slug: str) -> dict:
        """VTC 公司公开页：含 roster（职位/入职/历史里程/最后驾驶）。"""
        if not slug:
            return {}
        try:
            d = await asyncio.wait_for(self.get_json(VTC_URL.format(slug=slug), ttl=180), timeout=1.6)
        except Exception:  # noqa: BLE001
            return {}
        return d if isinstance(d, dict) else {}

    async def profile(self, key: str) -> Optional[dict]:
        d = await self.profile_full(key)
        m = d.get("member") if isinstance(d, dict) else None
        return m if isinstance(m, dict) else None

    async def profile_full(self, key: str) -> dict:
        """成员详情整包：member + deliveries + recent + memberRoles。"""
        try:
            d = await asyncio.wait_for(self.get_json(f"{API}/u/{key}", ttl=300), timeout=4.0)
        except Exception:  # noqa: BLE001
            return {}
        return d if isinstance(d, dict) else {}

    # ---------- HMP 玩家编号 → 论坛 ID ----------
    def _index_path(self) -> Optional[str]:
        if not self.avatar_dir:
            return None
        try:
            return os.path.join(os.path.dirname(self.avatar_dir), "player_index.json")
        except Exception:  # noqa: BLE001
            return None

    def _load_index(self) -> dict:
        path = self._index_path()
        data = {"no2h": {}, "samples": {}}
        if path and os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict):
                    data["no2h"] = d.get("no2h") or {}
                    data["samples"] = d.get("samples") or {}
            except Exception:  # noqa: BLE001
                pass
        return data

    def _save_index(self, idx: dict) -> None:
        path = self._index_path()
        if not path:
            return
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(idx, f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001
            pass

    async def resolve_player_no(self, no: int) -> Optional[str]:
        """按 HMP 玩家编号反查论坛 ID（按注册时间单调，二分 + 本地缓存）。"""
        if not no or no <= 0:
            return None
        key = str(no)
        lock = self._no_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._no_locks[key] = lock
        async with lock:
            try:
                return await asyncio.wait_for(self._resolve_no_locked(no), timeout=14)
            except asyncio.TimeoutError:
                return NO_LOOKUP_TIMEOUT

    def _remember(self, no: int, handle: str) -> None:
        try:
            m = self.load_map()
            m[str(no)] = handle
            m[handle] = int(no)
        except Exception:  # noqa: BLE001
            pass

    def map_coverage(self) -> int:
        m = self.load_map()
        return sum(1 for k, v in m.items() if isinstance(v, str) and k.isdigit())

    async def _resolve_no_locked(self, no: int) -> Optional[str]:
        """编号 → 论坛 ID：只查本地索引（秒回），未覆盖时不联网硬搜。"""
        m = self.load_map()
        hit = m.get(str(no))
        if isinstance(hit, str) and hit:
            return hit
        idx = self._load_index()
        hit = idx["no2h"].get(str(no))
        if hit:
            m[str(no)] = hit
            m[hit] = int(no)
            return hit
        return None

    # ---------- 后台编号索引（逐步把 论坛ID↔编号 补齐，查过的秒回） ----------
    def _map_path(self) -> Optional[str]:
        if not self.avatar_dir:
            return None
        return os.path.join(os.path.dirname(self.avatar_dir), "player_map.json")

    def load_map(self) -> dict:
        if self._map is not None:
            return self._map
        path = self._map_path()
        data: dict = {}
        if path and os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict):
                    data = d
            except Exception:  # noqa: BLE001
                data = {}
        self._map = data
        return data

    def save_map(self) -> None:
        path = self._map_path()
        if not path or self._map is None:
            return
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._map, f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001
            pass

    async def index_crawler(self, concurrency: int = 4, pause: float = 0.35) -> None:
        """后台慢速抓全站成员 → 建立 编号↔论坛ID 映射，用于秒回编号查询。"""
        try:
            first = await self.get_json(f"{API}/members?page=1&sort=joined", ttl=300)
        except Exception:  # noqa: BLE001
            return
        total = int(first.get("total") or 0)
        pages = int(first.get("pages") or 0)
        if total <= 0 or pages <= 0:
            return
        data = self.load_map()
        done = data.get("__pages__") or []
        done_set = set(int(x) for x in done)
        head, tail = 1, pages            # 两端同时推进：新号和老号都能覆盖
        sem = asyncio.Semaphore(max(1, concurrency))
        while head <= tail:
            cands = [p for p in (tail, head) if p not in done_set]
            head += 1
            tail -= 1
            if not cands:
                continue
            for page in cands:
                try:
                    d = await self.get_json(f"{API}/members?page={page}&sort=joined", ttl=300)
                except Exception:  # noqa: BLE001
                    continue
                ms = [x for x in (d.get("members") or []) if isinstance(x, dict)]

                async def one(m):
                    h = str(m.get("handle") or "")
                    if not h or h in data:
                        return
                    async with sem:
                        try:
                            mem = await self.profile(h)
                        except Exception:  # noqa: BLE001
                            return
                    no = (mem or {}).get("playerNo")
                    if no:
                        data[h] = int(no)
                        data[str(no)] = h

                await asyncio.gather(*[one(m) for m in ms])
                done_set.add(page)
                done.append(page)
                if len(done) % 20 == 0:
                    data["__pages__"] = done
                    self.save_map()
                    log.info("编号索引已覆盖 %s/%s 页", len(done), pages)
                await asyncio.sleep(pause)
        data["__pages__"] = done
        self.save_map()

    async def resolve_handle(self, arg: str) -> Optional[str]:
        """输入可能是论坛 ID，也可能是 HMP 玩家编号（纯数字 / HMP16156 / #16156）。"""
        a = (arg or "").strip()
        a = re.sub(r"^(?:hmp|HMP)\s*", "", a).lstrip("#").strip()
        if re.fullmatch(r"\d{1,7}", a):
            return await self.resolve_player_no(int(a))
        return arg or None

    async def tmp_versions(self) -> dict:
        try:
            return await self.get_json(TMP_VERSION, ttl=600)
        except Exception:  # noqa: BLE001
            return {}

    # ---------------- Steam ----------------
    async def appdetails(self, appids: list[int | str], ttl: float = 6 * 3600) -> dict:
        """镜像站只支持单个 appid，这里并发分批请求后合并。"""
        ids = [str(x) for x in appids]
        sem = asyncio.Semaphore(6)

        async def one(aid: str):
            url = f"{STORE_API}?appids={aid}&cc=cn&l=schinese"
            async with sem:
                try:
                    return await asyncio.wait_for(self.get_json(url, ttl=ttl, retries=1), timeout=9)
                except Exception:  # noqa: BLE001
                    return {}

        parts = await asyncio.gather(*[one(a) for a in ids])
        out: dict = {}
        for p in parts:
            if isinstance(p, dict):
                out.update(p)
        return out

    async def bundle_page(self, appid: int, ttl: float = 6 * 3600) -> str:
        url = f"{STORE_PAGE}/bundlelist/{appid}/?cc=CN&l=schinese"
        await self.start()
        assert self.session is not None
        async with self.session.get(url) as r:
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status}")
            text = await r.text()
        return text

    async def _fetch_image(self, url: str) -> Optional[bytes]:
        """静态图专用：单次请求、不重试、不睡眠退避。"""
        await self.start()
        assert self.session is not None
        hdr = {"User-Agent": "Mozilla/5.0 HMPQueryBot", "Accept": "image/*,*/*"}
        async with self.session.get(url, headers=hdr) as r:
            if r.status != 200:
                return None
            return await r.read()

    def _avatar_file(self, url: str) -> Optional[str]:
        if not self.avatar_dir:
            return None
        try:
            import hashlib
            d = os.path.join(self.avatar_dir, "avatars")
            os.makedirs(d, exist_ok=True)
            return os.path.join(d, hashlib.sha1(url.encode("utf-8")).hexdigest() + ".img")
        except Exception:  # noqa: BLE001
            return None

    async def _avatar_warm(self, url: str, fp: Optional[str]) -> None:
        """后台补拉：这次没赶上的图，悄悄拉好存盘，下次直接命中。"""
        try:
            data = await asyncio.wait_for(self._fetch_image(url), timeout=6.0)
        except Exception:  # noqa: BLE001
            return
        if not data or len(data) > 6 * 1024 * 1024:
            return
        self._avatar_memo[url] = data
        self._avatar_skip.pop(url, None)
        if fp:
            try:
                with open(fp, "wb") as f:
                    f.write(data)
            except Exception:  # noqa: BLE001
                pass

    async def avatar(self, url_path: str, timeout: float = 1.0) -> Optional[bytes]:
        """头像、封面等论坛静态图：内存 + 磁盘缓存，1 秒硬超时，未命中转后台补拉。"""
        if not url_path:
            return None
        url = url_path if url_path.startswith("http") else FORUM + url_path
        if url in self._avatar_memo:
            return self._avatar_memo[url]
        fp = self._avatar_file(url)
        if fp and os.path.exists(fp):
            try:
                with open(fp, "rb") as f:
                    data = f.read()
                if data:
                    self._avatar_memo[url] = data
                    return data
            except Exception:  # noqa: BLE001
                pass
        skip_at = self._avatar_skip.get(url)
        if skip_at and time.time() - skip_at < 600:
            return None
        data = None
        try:
            data = await asyncio.wait_for(self._fetch_image(url), timeout=timeout)
        except Exception:  # noqa: BLE001
            data = None
        if not data or len(data) > 6 * 1024 * 1024:
            self._avatar_skip[url] = time.time()
            try:
                asyncio.create_task(self._avatar_warm(url, fp))
            except Exception:  # noqa: BLE001
                pass
            return None
        self._avatar_memo[url] = data
        if fp:
            try:
                with open(fp, "wb") as f:
                    f.write(data)
            except Exception:  # noqa: BLE001
                pass
        return data

    async def cover(self, member: dict) -> Optional[bytes]:
        """玩家主页背景图（member.cover）。"""
        path = member.get("cover") or ""
        if not path:
            return None
        return await self.avatar(str(path))


def parse_jsonp_bundles(raw: str) -> list[dict]:
    """从 Steam 捆绑包列表页里抽取 bundle 名称/价格/折扣。"""
    s = raw.replace('\\"', '"')
    found: dict[str, dict] = {}
    for m in re.finditer(r'"bundleid":(\d+),', s):
        win = s[m.start(): m.start() + 900]
        name = re.search(r'"purchase_option_name":"(.*?)"', win)
        fin = re.search(r'"formatted_final_price":"(.*?)"', win)
        orig = re.search(r'"formatted_original_price":"(.*?)"', win)
        pct = re.search(r'"discount_pct":(\d+)', win)
        if not name or not fin:
            continue
        found[m.group(1)] = {
            "bid": m.group(1),
            "name": re.sub(r"^Euro Truck Simulator 2:\s*", "", name.group(1)),
            "fin": fin.group(1),
            "orig": orig.group(1) if orig else "",
            "pct": int(pct.group(1)) if pct else 0,
        }
    return sorted(found.values(), key=lambda x: -x["pct"])
