"""指令路由：所有回复统一渲染为图片。"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import time
from typing import Optional

from PIL import Image, ImageFilter

from . import geo, maps, render
from .api import HaulMPAPI, parse_jsonp_bundles
from .qqbot import event_user
from .rank import RankCache
from .store import BindStore
from .tracker import FootTracker, day_start, summarize

log = logging.getLogger("hmp.cmd")

KIND_META = {
    "accident": ("事故", (239, 106, 106)),
    "roadworks": ("施工", (245, 166, 35)),
    "police": ("交警", (217, 217, 92)),
    "debris": ("障碍物", (154, 164, 173)),
    "checkpoint": ("检查站", (92, 157, 245)),
}


def normalize(content: str) -> str:
    s = content or ""
    s = re.sub(r"<@!?\d+>", " ", s)          # 频道 @
    s = re.sub(r"@[^\s]+", " ", s)           # 群 @ / 文本 @
    s = s.replace("\u3000", " ").replace("\u00a0", " ")
    s = s.strip().lstrip("/").strip()
    return s


def split_arg(s: str, command_patterns: list[str]) -> tuple[Optional[str], str]:
    """匹配指令词，返回 (命中的规范指令, 余下参数)。"""
    for pat in command_patterns:
        m = re.match(pat, s, re.I)
        if m:
            return m.group(1).lower().replace("h", "") if m.lastindex else pat, s[m.end():].strip()
    return None, ""


class BotService:
    def __init__(
        self,
        cfg: dict,
        api: HaulMPAPI,
        ranks: RankCache,
        binds: BindStore,
        tracker: FootTracker,
        mapr: maps.MapRenderer,
        out_dir: str,
    ):
        self.cfg = cfg
        self.api = api
        self.ranks = ranks
        self.binds = binds
        self.tracker = tracker
        self.mapr = mapr
        self.out = out_dir
        os.makedirs(out_dir, exist_ok=True)
        data_dir = os.path.dirname(os.path.abspath(out_dir))
        # ETS2 游戏地图瓦片（与游戏世界坐标一一对应，定位/足迹/路况共用）
        self.ets = maps.EtsMapRenderer(os.path.join(data_dir, "ets_tiles"))
        self._sem = asyncio.Semaphore(3)
        self._cache: dict = {}
        self._hint_ts: dict = {}

    async def close(self):
        await self.ets.close()

    # ---------------- 入口 ----------------
    async def handle(self, bot, scene: str, t: str, d: dict):
        uid, nick = event_user(scene, d)
        text = normalize(d.get("content") or "")
        full = bool(d.get("_full"))
        author = d.get("author") or {}
        if author.get("bot"):
            return
        log.info("[%s%s] %s(%s): %s", scene, "·全量" if full else "", nick, uid[-6:], text[:60])
        # 全量模式下裸发「查询H」：出图片卡（已绑定直接看自己，未绑定给查询指引）；裸发「查询」仍不抢话
        s_now = text.strip()
        if full and re.fullmatch(r"(?:查询|profile)\s*h", s_now, re.I):
            now = time.time()
            if now - self._hint_ts.get((scene, uid), 0) > 60:
                self._hint_ts[(scene, uid)] = now
                async with self._sem:
                    try:
                        p = await self.cmd_profile(scene, uid, "")
                    except Exception as e:  # noqa: BLE001
                        p = self._save(render.error_card("查询失败，请稍后重试", str(e)[:120]))
                try:
                    await bot.send_image(scene, d, p)
                except Exception as e:  # noqa: BLE001
                    log.warning("发送图片失败：%s", e)
            return
        async with self._sem:
            t0 = time.time()
            try:
                paths = await self.route(text, scene, uid, nick, fallback=not full)
            except Exception as e:  # noqa: BLE001
                log.exception("指令执行失败: %s", e)
                paths = [self._save(render.error_card("查询失败，请稍后重试", str(e)[:120]) )]
            log.info("处理完成 %.2fs → %s", time.time() - t0, (text or "（空）")[:40])
        for p in paths:
            try:
                await bot.send_image(scene, d, p)
            except Exception as e:  # noqa: BLE001
                log.warning("发送图片失败：%s", e)
                try:
                    await bot.send_text(scene, d, "图片发送失败，请稍后重试")
                except Exception:  # noqa: BLE001
                    pass

    # ---------------- 路由 ----------------
    async def route(self, text: str, scene: str, uid: str, nick: str,
                    fallback: bool = True) -> list[str]:
        s = text or ""
        low = s.lower()

        # 完全匹配类
        if re.fullmatch(r"(菜单|帮助|指令|功能|help|menu|/)", low):
            return [self._save(render.menu_card())]
        if not s:
            return [self._save(render.menu_card())] if fallback else []
        if re.fullmatch(r"(关于|about|版本信息|介绍)", low):
            return [self._save(render.about_card())]
        if re.fullmatch(r"服务器h?", low):
            return [await self.cmd_status()]
        if re.fullmatch(r"(注册人数|人数h?|中国注册人数)", low):
            return [await self.cmd_registry()]
        if re.fullmatch(r"版本h?", low):
            return [await self.cmd_version()]
        if re.fullmatch(r"(里程排行榜|排行榜|rank)h?", low):
            return [await self.cmd_rank(scene, uid, "")]
        if re.fullmatch(r"(我的里程|我的排名|myrank)h?", low):
            return [await self.cmd_my_mile(scene, uid)]
        if re.fullmatch(r"(路况|traffic)h?", low):
            return await self.cmd_traffic()
        if re.fullmatch(r"(捆绑包|捆绑|bundle)", low):
            return [await self.cmd_bundle()]
        if re.fullmatch(r"(dlc|dlch|dlc价格|价格表)", low):
            return await self.cmd_dlc()
        if re.fullmatch(r"(我的绑定|绑定列表)h?", low):
            return [await self.cmd_my_binds(scene, uid)]

        # 带参数类
        m = re.match(r"(?:查询h?|查询|profile)\s*(.*)", s, re.I)
        if m:
            arg = m.group(1).strip()
            if not arg and not fallback:
                return []
            return [await self.cmd_profile(scene, uid, arg)]
        m = re.match(r"(?:定位h?|locate)\s*(.*)", s, re.I)
        if m:
            return [await self.cmd_locate(m.group(1).strip())]
        m = re.match(r"(?:今日里程h?|今日行驶h?|today)\s*(.*)", s, re.I)
        if m:
            return [await self.cmd_today(scene, uid, m.group(1).strip())]
        m = re.match(r"(?:足迹h?|轨迹h?|footprint)\s*(.*)", s, re.I)
        if m:
            return [await self.cmd_footprint(m.group(1).strip())]
        m = re.match(r"(?:里程排行榜h?|排行榜h?)\s+(.+)", s, re.I)
        if m:
            return [await self.cmd_rank(scene, uid, m.group(1).strip())]
        m = re.match(r"(?:绑定h?|bind)\s*(.*)", s, re.I)
        if m:
            return [await self.cmd_bind(scene, uid, m.group(1).strip())]
        m = re.match(r"(?:解绑h?|解除绑定h?|unbind)\s*(.*)", s, re.I)
        if m:
            return [await self.cmd_unbind(scene, uid, m.group(1).strip())]
        m = re.match(r"(?:主账号h?|更换主账号h?)\s*(.*)", s, re.I)
        if m:
            return [await self.cmd_primary(scene, uid, m.group(1).strip())]
        m = re.match(r"(?:车队信息h?|车队h?|车队排行h?|vtc)\s*(.*)", s, re.I)
        if m:
            return [await self.cmd_company(m.group(1).strip())]

        # 兜底：给菜单，不猜（群全量模式下不抢话）
        return [self._save(render.menu_card())] if fallback else []

    # ---------------- 基础查询 ----------------
    async def cmd_status(self) -> str:
        st = await self.api.status()
        srv = await self.api.servers()
        total = None
        try:
            total = await self.api.members_total()
        except Exception:  # noqa: BLE001
            pass
        return self._save(render.status_card(st, total, self.ranks.cn_count(), srv))

    async def cmd_registry(self) -> str:
        total = None
        try:
            total = await self.api.members_total()
        except Exception:  # noqa: BLE001
            pass
        if self.ranks.cn_count() is None:
            self.ranks.ensure_build(self.api)
        return self._save(render.registry_card(total, self.ranks.cn_count()))

    async def cmd_version(self) -> str:
        st = await self.api.status()
        tmp = await self.api.tmp_versions()
        ets2 = str(tmp.get("supported_game_version") or "")
        ats = str(tmp.get("supported_ats_game_version") or "")
        return self._save(render.version_card(st.get("client") or {}, ets2, ats))

    # ---------------- 排行 ----------------
    async def cmd_rank(self, scene: str, uid: str, arg: str) -> str:
        if not self.ranks.list:
            if self.ranks.stale():
                self.ranks.ensure_build(self.api)
            p = self.ranks.progress
            msg = "，".join(x for x in [
                f"已扫描 {p['done']}/{p['pages']} 页" if p.get("pages") else "",
                f"已收录 {len(self.ranks.list)} 人" if self.ranks.list else "",
            ] if x)
            return self._save(render.render_status_placeholder(
                "正在构建全站里程排行（约需 1-3 分钟）。\n" + (msg or "首次启动需要扫全量成员") +
                "\n稍后再发送「里程排行榜H」即可。"))
        if self.ranks.stale():
            self.ranks.ensure_build(self.api)
        b = self.binds.primary(scene, uid)
        handle = arg or (b["handle"] if b else "")
        if arg and not b:
            member = await self.api.profile(arg)
            handle = str(member.get("handle")) if member else arg
        mine = self.ranks.mine(handle) if handle else None
        return self._save(
            render.rank_card(self.ranks.top(10), self.ranks.total, self.ranks.at, mine, handle)
        )

    async def cmd_my_mile(self, scene: str = "group", uid: str = "") -> str:
        if scene:
            b = self.binds.primary(scene, uid)
            if b:
                if not self.ranks.list:
                    self.ranks.ensure_build(self.api)
                    return self._save(render.render_status_placeholder("排行榜构建中，稍后再试。"))
                mine = self.ranks.mine(b["handle"])
                return self._save(render.my_mile_card(b["handle"], mine, self.ranks.total, self.ranks.at))
        return self._save(render.notice_card(
            "还没有绑定账号", "发送「绑定H 你的论坛ID」后即可查看自己的精确名次。", render.GOLD, "ACCOUNT"))

    # ---------------- 资料 ----------------
    async def cmd_profile(self, scene: str, uid: str, arg: str) -> str:
        target = arg
        if not target:
            b = self.binds.primary(scene, uid)
            if not b:
                cov = 0
                try:
                    cov = self.api.map_coverage()
                except Exception:  # noqa: BLE001
                    pass
                extra = "编号库已收录 {0} 位，未收录的会提示暂未入库。".format(cov) if cov else ""
                return self._save(render.notice_card(
                    "查询谁？",
                    "发送「查询H 16156」或「查询H 论坛ID」。先「绑定H 论坛ID」，之后裸发查询H 就能直接看自己。" + extra,
                    render.BLUE, "PROFILE"))
            target = b["handle"]
        raw_target = target
        handle, no = await self._target(target)
        if no is not None:
            if not handle:
                cov = 0
                try:
                    cov = self.api.map_coverage()
                except Exception:  # noqa: BLE001
                    pass
                return self._save(render.notice_card(
                    f"编号 #{no} 暂未入库",
                    "编号库正在后台建（已收录 {0} 位）。可以先用「查询H 论坛ID」直接查，稍后编号即可秒回。".format(cov),
                    render.AMBER, "INDEX"))
            log.info("编号 %s 解析为论坛 ID %s", no, handle)
            target = handle
        elif handle:
            target = handle
        full = await self.api.profile_full(target)
        member = full.get("member") if isinstance(full.get("member"), dict) else None
        if not member:
            return self._save(render.error_card(
                f"没有找到「{raw_target}」",
                "论坛 ID 要区分拼写；也可以直接用玩家编号，例如「查询H 16156」。"))
        # 头像 / 封面 / 车队任职 三路并发，省掉串行等待
        comp = member.get("company") if isinstance(member.get("company"), dict) else {}
        slug = str((comp or {}).get("slug") or "")
        hkey = str(member.get("handle") or "").lower()

        async def _av():
            if not member.get("avatar"):
                return None
            data = await self.api.avatar(str(member.get("avatar")))
            return render.circle_avatar(data, 96) if data else None

        async def _cv():
            data = await self.api.cover(member)
            return render.prepare_cover(data, 760, 200) if data else None

        async def _vtc():
            if not slug:
                return None
            data = await self.api.company_vtc(slug)
            for row in (data.get("roster") or []):
                drv = row.get("driver") or {}
                if str(drv.get("handle") or "").lower() == hkey:
                    return row
            return None

        avatar, cover, vtc = await asyncio.gather(_av(), _cv(), _vtc(), return_exceptions=False)
        dels = full.get("deliveries") or []
        today_km = None
        try:
            import datetime as _dt
            today = _dt.datetime.now().date()
            total = 0.0
            seen_today = False
            for d in dels:
                at = str(d.get("at") or "")
                if len(at) < 10:
                    continue
                dt = _dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
                if dt.tzinfo is not None:
                    dt = dt.astimezone()
                if dt.date() == today:
                    seen_today = True
                    if str(d.get("status") or "") == "delivered":
                        total += float(d.get("km") or 0)
            if seen_today:
                today_km = total
        except Exception:  # noqa: BLE001
            today_km = None
        ck = "profile:" + str(target).lower()
        hit = self._cache.get(ck)
        if hit and time.time() - hit[1] < 240 and os.path.exists(hit[0]):
            log.info("资料卡命中缓存：%s", target)
            return hit[0]
        path = self._save(render.profile_card(
            member, avatar, cover,
            deliveries=dels,
            recent=full.get("recent") or [],
            vtc=vtc,
            today_km=today_km,
        ))
        self._cache[ck] = (path, time.time())
        return path

    # ---------------- 定位 ----------------
    async def _ets_map(self, cx: float, cz: float, zoom: int, w: float, h: float, layer: str | None = None):
        """ETS2 游戏地图底图：透明瓦片铺到深色底，返回 (RGB 图, 世界坐标投影函数)。"""
        w, h = int(w), int(h)
        tiles, project = await self.ets.render(cx, cz, zoom, w, h, layer)
        if layer is None:
            hist = tiles.getchannel("A").histogram()
            covered = (sum(hist[8:]) / float(w * h))
            # 该区域原版地图没覆盖（多为 ProMods 扩展区），换 ProMods 层再试
            if covered < 0.02:
                tiles, project = await self.ets.render(cx, cz, zoom, w, h, "promods_yellow")
        # 线条加粗 + 柔光，黑底金路观感更接近游戏地图
        alpha = tiles.getchannel("A").filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(1))
        tiles.putalpha(alpha)
        glow = tiles.filter(ImageFilter.GaussianBlur(5))
        base = Image.new("RGB", (w, h), maps.ETS_BG)
        base.paste(glow, (0, 0), glow)
        base.paste(tiles, (0, 0), tiles)
        return base, project

    async def cmd_locate(self, arg: str) -> list[str] | str:
        if not arg:
            return self._save(render.notice_card(
                "定位谁？", "发送「定位H 玩家名」，名字需与游戏内昵称一致。", render.GREEN, "LIVE"))
        live = await self.api.live()
        players = live.get("players") or []
        key = arg.lower()
        hit = None
        for p in players:
            if str(p.get("name") or "").lower() == key:
                hit = p
                break
        if hit is None:
            cands = [p for p in players if key in str(p.get("name") or "").lower()]
            if cands:
                hit = cands[0]
        if hit is None:
            return self._save(render.error_card(f"没有找到在线玩家「{arg}」", "确认昵称或稍后重试；离线玩家无法定位"))

        lon, lat = geo.game_to_lnglat(float(hit.get("x") or 0), float(hit.get("z") or 0))
        cities = geo.load_cities(await self.api.places())
        city, dist = geo.nearest_city(cities, lon, lat)
        bearing, heading = geo.heading_bearing(hit)
        nearby = []
        for p in players:
            if p is hit:
                continue
            dx = float(p.get("x") or 0) - float(hit.get("x") or 0)
            dz = float(p.get("z") or 0) - float(hit.get("z") or 0)
            d = (dx * dx + dz * dz) ** 0.5
            if d <= 5000:
                nearby.append({"name": str(p.get("name")), "dist": d, "dx": dx, "dz": dz})
        nearby.sort(key=lambda x: x["dist"])

        img, project = await self._ets_map(float(hit.get("x") or 0), float(hit.get("z") or 0),
                                         7, 760 * render.S, 380 * render.S)
        px, py = project(float(hit.get("x") or 0), float(hit.get("z") or 0))
        img = maps.draw_glow_dot(img, (px, py), render.GREEN, 9, str(hit.get("name") or "")[:24])
        for n in nearby[:8]:
            nx, ny = project(float(hit.get("x") or 0) + n["dx"], float(hit.get("z") or 0) + n["dz"])
            img = maps.draw_glow_dot(img, (nx, ny), (156, 198, 240), 4, "")
        return self._save(render.locate_map_card(img, {
            "name": str(hit.get("name")),
            "city": geo.city_zh(city),
            "dist_km": dist,
            "speed": float(hit.get("speed") or 0),
            "heading": heading,
            "bearing": bearing,
            "x": float(hit.get("x") or 0),
            "z": float(hit.get("z") or 0),
        }, nearby), jpeg=True)

    # ---------------- 足迹 ----------------
    async def cmd_today(self, scene: str, uid: str, arg: str) -> str:
        name = arg
        if not name:
            b = self.binds.primary(scene, uid)
            name = b["handle"] if b else ""
        if not name:
            return self._save(render.notice_card(
                "查谁？", "发送「今日里程H 玩家名」或先「绑定H 你的论坛ID」。", render.GREEN, "TODAY"))
        name = self.tracker.resolve(name) or name
        now = time.time()
        pts = self.tracker.points(name, int(day_start(now, 0)), int(now))
        stats = summarize(pts)
        return self._save(render.today_mile_card(name, stats, "今天"))

    async def cmd_footprint(self, arg: str) -> str:
        period = "今天"
        name_arg = arg
        for kw, label in (("昨天", "昨天"), ("三天", "近三天"), ("3天", "近三天"), ("本周", "本周"),
                          ("本月", "本月"), ("三月", "近三月"), ("3月", "近三月"), ("今天", "今天")):
            if kw in arg:
                period = label
                name_arg = arg.replace(kw, "").strip()
        if not name_arg:
            return self._save(render.notice_card(
                "足迹查谁？", "发送「足迹H 玩家名 [今天/昨天/三天/本周/本月]」。", render.GREEN, "FOOTPRINT"))
        name = self.tracker.resolve(name_arg) or name_arg
        now = time.time()
        if period == "昨天":
            since, until, label = day_start(now, -1), day_start(now, 0), "昨天"
        elif period == "近三天":
            since, until, label = day_start(now, -2), now, "近三天"
        elif period == "本周":
            lt = time.localtime(now)
            since = day_start(now, -lt.tm_wday)
            until, label = now, "本周"
        elif period == "本月":
            lt = time.localtime(now)
            since = int(time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1)))
            until, label = now, "本月"
        elif period == "近三月":
            since, until, label = int(now - 90 * 86400), now, "近三月"
        else:
            since, until, label = day_start(now, 0), now, "今天"
        pts = self.tracker.points(name, int(since), int(until))
        if len(pts) < 3:
            return self._save(render.notice_card(
                "轨迹数据不足",
                f"{name} 在{label}只有 {len(pts)} 个采样点。\n机器人需保持运行并持续采样，跑一段路后再查。",
                render.GREEN, "FOOTPRINT"))
        stats = summarize(pts)
        xs = [p["x"] for p in pts]
        zs = [p["z"] for p in pts]
        cx, cz, z = self.ets.choose_zoom(xs, zs, 760 * render.S, 440 * render.S, 0.16)
        img, project = await self._ets_map(cx, cz, z, 760 * render.S, 440 * render.S)
        line = [project(p["x"], p["z"]) for p in pts]
        img = maps.draw_track(img, line, render.GREEN, 3 * render.S)
        return self._save(render.footprint_card(img, name, label, stats), jpeg=True)

    # ---------------- 路况 ----------------
    async def cmd_traffic(self) -> list[str]:
        live = await self.api.live()
        evs = live.get("events") or []
        cities = geo.load_cities(await self.api.places())
        now = time.time()
        items = []
        mappts = []
        for e in evs:
            if e.get("x") is None or e.get("z") is None:
                continue
            if e.get("endsAt") and float(e["endsAt"]) <= now * 1000:
                continue
            lon, lat = geo.game_to_lnglat(float(e["x"]), float(e["z"]))
            city, _ = geo.nearest_city(cities, lon, lat)
            remain = None
            if e.get("endsAt"):
                remain = max(1, int((float(e["endsAt"]) - now * 1000) / 60000))
            items.append({
                "kind": e.get("kind") or "other",
                "city": geo.city_zh(city),
                "remain_text": f"剩 {remain} 分" if remain else "",
                "soon": bool(remain and remain <= 3),
            })
            mappts.append((float(e.get("x") or 0), float(e.get("z") or 0), e.get("kind") or "other"))
        if not items:
            return [self._save(render.notice_card("当前没有实时路况", "稍后再发送「路况H」查看。", render.RED, "TRAFFIC"))]
        # 欧洲概览（ETS2 游戏地图）
        cx, cz, z = self.ets.choose_zoom([p[0] for p in mappts], [p[1] for p in mappts],
                                         760 * render.S, 460 * render.S, 0.14, 8, 3)
        img, project = await self._ets_map(cx, cz, z, 760 * render.S, 460 * render.S)
        for x, zz, kind in mappts:
            px, py = project(x, zz)
            if 0 <= px < img.width and 0 <= py < img.height:
                color = KIND_META.get(kind, ("其他", render.GRAY))[1]
                img = maps.draw_glow_dot(img, (px, py), color, 4, "")
        return [
            self._save(render.traffic_map_card(img, items), jpeg=True),
            self._save(render.traffic_card(items)),
        ]

    # ---------------- Steam ----------------
    async def cmd_bundle(self) -> str:
        async def one(appid: int):
            try:
                page = await self.api.bundle_page(appid)
                return parse_jsonp_bundles(page)
            except Exception as e:  # noqa: BLE001
                log.warning("捆绑包查询失败 %s: %s", appid, e)
                return []

        ets, ats = await asyncio.gather(one(227300), one(270880))
        if not ets and not ats:
            return self._save(render.error_card("捆绑包查询失败", "Steam 商店接口暂时不可用"))
        return self._save(render.bundle_card([("欧洲卡车模拟 2", ets), ("美国卡车模拟", ats)]))

    async def cmd_dlc(self) -> list[str]:
        out = []
        for appid, title, sub in (
            (227300, "欧卡 2 · DLC 价格", "Euro Truck Simulator 2"),
            (270880, "美卡 · DLC 价格", "American Truck Simulator"),
        ):
            try:
                base = await self.api.appdetails([appid])
                data = (base.get(str(appid)) or {}).get("data") or {}
                ids = [int(x) for x in (data.get("dlc") or [])]
                if not ids:
                    continue
                prices = await self.api.appdetails(ids)
                items = []
                for i in ids:
                    d = (prices.get(str(i)) or {}).get("data") or {}
                    if not d:
                        continue
                    po = d.get("price_overview") or {}
                    name = re.sub(r"^(Euro Truck Simulator 2|American Truck Simulator)\s*[-–:]?\s*", "",
                                  str(d.get("name") or ""))
                    items.append({
                        "name": name,
                        "pct": int(po.get("discount_percent") or 0),
                        "fin": po.get("final_formatted") or ("免费" if d.get("is_free") else "—"),
                        "orig": po.get("initial_formatted") or "",
                    })
                items.sort(key=lambda x: (-x["pct"], x["name"]))
                if items:
                    chunks = [items[i:i + 45] for i in range(0, len(items), 45)]
                    for pi, chunk in enumerate(chunks, 1):
                        t = title if len(chunks) == 1 else f"{title}（{pi}/{len(chunks)}）"
                        out.append(self._save(render.price_card(t, sub + " · 国区现价", chunk, render.BLUE)))
            except Exception as e:  # noqa: BLE001
                log.warning("DLC 查询失败 %s: %s", appid, e)
        if not out:
            out.append(self._save(render.error_card("DLC 价格查询失败", "Steam 商店接口暂时不可用")))
        return out

    # ---------------- 车队 ----------------
    async def cmd_company(self, arg: str) -> str:
        if not arg:
            return self._save(render.notice_card(
                "查哪个车队？", "发送「车队信息H 车队ID」，例如「车队信息H JXM」。", render.GOLD, "VTC"))
        slug = arg.rstrip("/").split("/")[-1]
        if "?" in slug:
            slug = slug.split("?")[0]
        try:
            d = await self.api.get_json(f"https://vtc.haulmp.com/api/public/company/{slug}", ttl=600)
        except Exception:  # noqa: BLE001
            return self._save(render.error_card(f"没有找到车队「{slug}」", "车队 ID 可在车队主页链接里找到"))
        comp = d.get("company") or {}
        roster = sorted(d.get("roster") or [], key=lambda m: -float(m.get("kmTotal") or 0))
        return self._save(render.company_card(comp, roster))

    # ---------------- 绑定 ----------------
    async def _target(self, arg: str):
        """统一解析输入：编号(16156 / H16156 / HMP16156 / #16156) → 论坛ID；返回 (handle, 编号或None)。"""
        a = (arg or "").strip()
        a = re.sub(r"^(?:hmp|HMP)\s*", "", a).strip()
        m = re.fullmatch(r"#?\s*H?\s*(\d{1,7})", a, re.I)
        if m:
            no = int(m.group(1))
            h = await self.api.resolve_player_no(no)
            return (h, no) if h else (None, no)
        h = a.lstrip("#/").strip()
        return (h or None, None)

    async def cmd_bind(self, scene: str, uid: str, arg: str) -> str:
        if not arg:
            return self._save(render.notice_card(
                "绑定论坛账号",
                "发送「绑定H 论坛ID」或「绑定H 编号」，例如「绑定H westor」「绑定H 16156」。",
                render.BLUE, "ACCOUNT"))
        handle, no = await self._target(arg)
        if handle is None:
            cov = 0
            try:
                cov = self.api.map_coverage()
            except Exception:  # noqa: BLE001
                pass
            return self._save(render.notice_card(
                f"编号 #{no} 暂未入库",
                "编号库正在后台建（已收录 {0} 位），暂时查不到这个号。可以直接用论坛ID绑定：绑定H 论坛ID。".format(cov),
                render.AMBER, "INDEX"))
        member = await self.api.profile(handle)
        if not member:
            return self._save(render.error_card(
                f"没有找到「{handle}」",
                "论坛 ID 要区分拼写，去 forum.haulmp.com 个人主页确认一下；也可以直接用玩家编号绑定。"))
        name = str(member.get("displayName") or member.get("handle") or "")
        pno = member.get("playerNo")
        role = str(member.get("roleName") or member.get("role") or "")
        comp = (member.get("company") or {}).get("name") or ""
        extra = " · ".join([x for x in [f"#{pno}" if pno else "", role, comp] if x])
        ok, msg = self.binds.add(scene, uid, str(member.get("handle")), name)
        if not ok:
            return self._save(render.notice_card("绑定失败", msg, render.RED, "ACCOUNT"))
        return self._save(render.notice_card(
            "绑定成功",
            f"{name}（@{member.get('handle')}）" + (f"\n{extra}" if extra else "") +
            "\n现在发「查询H」直接看自己，发「我的里程H」看精确名次。",
            render.GREEN, "ACCOUNT"))

    async def cmd_my_binds(self, scene: str, uid: str) -> str:
        items = self.binds.list(scene, uid)
        return self._save(render.bind_list_card("我的绑定", items, f"最多 3 个 · 当前 {len(items)} 个 · 「解绑H 序号」可移除"))

    async def cmd_unbind(self, scene: str, uid: str, arg: str) -> str:
        a = (arg or "").strip()
        if not a:
            items = self.binds.list(scene, uid)
            if not items:
                return self._save(render.notice_card("还没有绑定账号", "发送「绑定H 论坛ID」添加，例如「绑定H westor」。", render.BLUE, "ACCOUNT"))
            if len(items) > 1:
                return self._save(render.bind_list_card(
                    "解绑哪个？", items,
                    "发送「解绑H 序号」或「解绑H 论坛ID」；全部清空用「解绑H 全部」"))
        if a and not re.fullmatch(r"[1-9]", a):
            h, _ = await self._target(a)
            if h:
                a = h
        ok, msg = self.binds.remove(scene, uid, a)
        return self._save(render.notice_card("解绑结果", msg, render.GREEN if ok else render.RED, "ACCOUNT"))

    async def cmd_primary(self, scene: str, uid: str, arg: str) -> str:
        a = (arg or "").strip()
        if a:
            h, _ = await self._target(a)
            if h:
                a = h
        if not a:
            items = self.binds.list(scene, uid)
            if len(items) <= 1:
                return self._save(render.notice_card("主账号", "只有一个绑定，无需切换。", render.BLUE, "ACCOUNT"))
            a = items[1]["handle"]
        ok, msg = self.binds.set_primary(scene, uid, a)
        return self._save(render.notice_card("主账号", msg, render.GREEN if ok else render.RED, "ACCOUNT"))

    # ---------------- 工具 ----------------
    def _save(self, img, jpeg: bool = False, name: str = "") -> str:
        ts = time.strftime("%Y%m%d_%H%M%S")
        rnd = random.randint(1000, 9999)
        ext = ".jpg" if jpeg else ".png"
        path = os.path.join(self.out, f"{ts}_{rnd}_{name or 'card'}{ext}")
        if jpeg:
            img.save(path, "JPEG", quality=90, optimize=True)
        else:
            img.save(path, "PNG", optimize=True)
        # 清理旧图
        try:
            files = sorted(os.listdir(self.out), key=lambda f: os.path.getmtime(os.path.join(self.out, f)))
            if len(files) > 400:
                for f in files[:len(files) - 400]:
                    os.remove(os.path.join(self.out, f))
        except Exception:  # noqa: BLE001
            pass
        return path
