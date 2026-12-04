"""AstrBot 插件：HaulMP 查询机器人（HMP查询）

数据层与渲染层随插件自带（haulmp/api.py、haulmp/render.py），
卡片使用 HaulMP 官方视觉：官方字标页眉、青蓝配色、深海军蓝底。

指令（群里免 @，大小写不限）：
  查询h / h / hmp / 菜单              指令表
  服务器H / 查询h在线 / 查询h状态      服务器状态（三服、协议、客户端、司机快照）
  注册人数                             全站注册 + 中国注册
  版本H                                HaulMP 客户端 + 欧卡/美卡版本
  查询H 名字/编号                      玩家详情（档案 + 车队 + 最近运输）
  路况H                                全平台事故 / 施工 / 交警 / 障碍物 / 检查站
"""
import asyncio
import base64
import json
import io
import os
import re
import shutil
import sys
import time
import traceback

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

VERSION = "2.4.4"
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from haulmp.api import HaulMPAPI  # noqa: E402
from haulmp.rank import RankCache  # noqa: E402
from haulmp import render as R  # noqa: E402


def _resolve_data_dir():
    """数据目录：优先 AstrBot 的 data/plugin_data/astrbot_plugin_hmp，不写插件目录。"""
    env_dir = (os.environ.get("HMP_DATA_DIR") or "").strip()
    if env_dir:
        return os.path.abspath(env_dir)
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path

        root = get_astrbot_data_path()
        if root:
            return os.path.join(root, "plugin_data", "astrbot_plugin_hmp")
    except Exception:
        pass
    return os.path.join(HERE, "data")


DATA_DIR = _resolve_data_dir()


def _data_candidates():
    """可能残留旧数据的目录：插件目录 data/ 与插件区里的 .bak 备份目录。"""
    out = []
    legacy = os.path.join(HERE, "data")
    if os.path.isdir(legacy):
        out.append(legacy)
    try:
        plug_root = os.path.dirname(HERE)
        for name in os.listdir(plug_root):
            if not name.startswith("astrbot_plugin_hmp"):
                continue
            sub = os.path.join(plug_root, name, "data")
            if os.path.isdir(sub) and os.path.abspath(sub) != os.path.abspath(DATA_DIR):
                out.append(sub)
    except Exception:
        pass
    return out


def _fix_avatar_nesting():
    """早期迁移把 avatars 套了一层 avatars/，这里把内层文件提上来。"""
    outer = os.path.join(DATA_DIR, "avatars")
    inner = os.path.join(outer, "avatars")
    if not os.path.isdir(inner):
        return
    try:
        for n in os.listdir(inner):
            src = os.path.join(inner, n)
            dst = os.path.join(outer, n)
            if os.path.exists(dst):
                continue
            shutil.move(src, dst)
        shutil.rmtree(inner, ignore_errors=True)
        logger.info("[HMP] 已修正 avatars 目录嵌套")
    except Exception:
        pass


def _migrate():
    """升级覆盖插件目录后，把绑定/缓存/头像从旧位置捞回 plugin_data。"""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
    except Exception:
        logger.warning("[HMP] 数据目录不可写：%s" % DATA_DIR)
        return
    _fix_avatar_nesting()
    cands = _data_candidates()
    for name in ("qq_bindings.json", "rank_cache.json", "bindings.json",
                 "player_map.json", "player_index.json", "ranks.json"):
        dst = os.path.join(DATA_DIR, name)
        if os.path.exists(dst):
            continue
        best, best_t = None, -1.0
        for c in cands:
            f = os.path.join(c, name)
            if os.path.isfile(f):
                t = os.path.getmtime(f)
                if t > best_t:
                    best, best_t = f, t
        if best:
            try:
                shutil.copy2(best, dst)
                logger.info("[HMP] 已恢复 %s（来自 %s）" % (name, best))
            except Exception:
                logger.warning("[HMP] 恢复 %s 失败" % name)
    src = os.path.join(HERE, "data", "avatars")
    dst = os.path.join(DATA_DIR, "avatars")
    if os.path.isdir(src) and not os.path.isdir(dst):
        try:
            shutil.copytree(src, dst)
        except Exception:
            pass
    # 内置编号索引：全新安装的机器没有 player_map，用包里的种子兜底
    dst_map = os.path.join(DATA_DIR, "player_map.json")
    seed = os.path.join(HERE, "assets", "player_map.seed.json.gz")
    _have = 0
    if os.path.exists(dst_map):
        try:
            with open(dst_map, "r", encoding="utf-8") as f:
                _have = len(json.load(f) or {})
        except Exception:
            _have = 0
    if _have < 1000 and os.path.isfile(seed):
        try:
            import gzip
            raw = gzip.decompress(open(seed, "rb").read())
            with open(dst_map, "wb") as f:
                f.write(raw)
            logger.info("[HMP] 已释放内置编号索引 %d 条" % len(json.loads(raw.decode("utf-8"))))
        except Exception:
            logger.warning("[HMP] 内置编号索引释放失败")

    # 旧版截图模板与临时图本插件不用，清掉，避免每次升级整目录备份拖时间
    for junk in ("temp", "t2i_templates"):
        jp = os.path.join(HERE, "data", junk)
        if os.path.isdir(jp):
            shutil.rmtree(jp, ignore_errors=True)
            logger.info("[HMP] 已清理旧缓存 %s" % junk)


# ---------- 发送：直接走 AstrBot 的 aiocqhttp 连接 ----------
_LIVE = {"bot": None}


def _set_bot(event=None):
    try:
        bot = getattr(event, "bot", None)
        if bot is not None and hasattr(bot, "call_action"):
            _LIVE["bot"] = bot
    except Exception:
        pass
    return _LIVE.get("bot")


def _enhance(png):
    """2x LANCZOS + 轻锐化，手机上看字更实。"""
    try:
        import io as _io
        from PIL import Image, ImageFilter

        im = Image.open(_io.BytesIO(png)).convert("RGB")
        if im.width >= 1500:
            return png
        im = im.resize((im.width * 2, im.height * 2), Image.LANCZOS)
        im = im.filter(ImageFilter.UnsharpMask(radius=2, percent=85, threshold=2))
        buf = _io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        out = buf.getvalue()
        return out if len(out) < 9 * 1024 * 1024 else png
    except Exception:
        return png


async def _send_card(event, png):
    if not png:
        return False
    png = _enhance(png)
    seg = [{"type": "image", "data": {"file": "base64://" + base64.b64encode(png).decode()}}]
    bot = _set_bot(event)
    try:
        gid = event.get_group_id()
        uid = event.get_sender_id()
    except Exception:
        gid, uid = None, None
    if bot is None:
        logger.error("[HMP] 没有可用的发送通道")
        return False
    try:
        if gid:
            await bot.call_action("send_group_msg", group_id=int(gid), message=seg)
        else:
            await bot.call_action("send_private_msg", user_id=int(uid), message=seg)
        return True
    except Exception:
        logger.error("[HMP] 图片发送失败\n" + traceback.format_exc(limit=3))
        return False

PREFIX_HEAD = re.compile(r"^(?:查询)?(?:hmp|h)(?![a-zA-Z])\s*", re.I)
PREFIX_TAIL = re.compile(r"\s*[hH]\s*$")


def _is_cmd(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    low = t.lower()
    if low in ("菜单", "帮助", "help", "menu", "指令", "功能", "插件", "插件列表"):
        return True
    if re.match(r"^(?:查询)?(?:hmp|h(?![a-z]))", low):
        return True
    # 绑定H / 解绑H / 我的H / 我的绑定H（H 夹在中间）
    if re.match(r"^(?:我的绑定|绑定|解绑|我的)\s*[hH](?![a-zA-Z])", t):
        return True
    # 老指令写法：服务器H / 版本H / 路况H / 查询H ...
    return bool(re.search(r"[\u4e00-\u9fa5]\s*[hH]$", t) and len(t) <= 16)


def _rest(text: str) -> str:
    t = (text or "").strip()
    if PREFIX_HEAD.match(t):
        t = PREFIX_HEAD.sub("", t, count=1).strip()
    m = re.match(r"^(我的绑定|绑定|解绑|我的)\s*[hH](?![a-zA-Z])\s*", t)
    if m:
        t = (m.group(1) + " " + t[m.end():]).strip()
    if len(t) > 1 and PREFIX_TAIL.search(t):
        t = PREFIX_TAIL.sub("", t).strip()
    return t



_HUB = [
    ("CNTIR 联运", "v1.4.9", R.BLUE, "国内联机平台 · 免前缀", [
        ("菜单", "CNTIR 全部功能"),
        ("车队 / 车队 2", "车队名录 · 翻页"),
        ("找队 关键词", "搜索车队"),
        ("车队详情 ID", "单支车队档案"),
        ("玩家 ID或名字", "司机档案"),
        ("在线 / 统计", "实时在线与平台数据"),
        ("活动 / 公告", "联运排期 · 平台公告"),
        ("绑定 / 我的绑定", "CNTIR 账号绑定"),
    ]),
    ("TruckersMP", "v1.9.5", R.AMBER, "指令末尾带 T · EDA 接口", [
        ("查询T 16156", "纯文本档案（21 行 emoji 字段）"),
        ("历史车队T 6370718", "历史车队 + 进出队日期"),
        ("车队在线T [车队ID]", "不给ID就按绑定账号自动查车队"),
        ("排行榜T [车队ID]", "车队在全站 VTC 榜的名次"),
        ("车队T 车队ID / 成员T", "车队资料 · 成员名单"),
        ("服务器T", "黑底卡片：人数/开关/进度条"),
        ("版本T / 封禁T", "版本 · 封禁记录"),
        ("绑定T · 我的T", "账号绑定与自助查询"),
    ]),
    ("HaulMP", "v2.4.4", R.GREEN, "名字和编号都能查", [
        ("查询H 名字或编号", "档案 + 头像 + 模糊背景"),
        ("我的H", "直接查绑定账号"),
        ("服务器H", "在线 / 容量 / 司机快照"),
        ("版本H / 注册人数", "客户端版本 · 全站统计"),
        ("里程排行榜H", "全站前十"),
        ("路况H", "事故 / 施工 / 交警"),
        ("绑定H 论坛ID或编号", "绑定账号"),
        ("我的绑定H / 解绑H", "查看 · 解绑"),
    ]),
    ("QQ群管", "v3.4.3", R.GOLD, "需机器人是群管理员", [
        ("群管帮助", "全部群管指令"),
        ("禁言 秒数 @某人 / 解禁 @某人", "单人禁言 · 解禁"),
        ("全禁 开/关", "全员禁言"),
        ("踢了 @某人 / 群拉黑 @某人", "踢人 · 拉黑"),
        ("上管 / 下管 @某人", "设/撤管理员"),
        ("改名 / 改头衔 / 设精", "群名片 · 头衔 · 精华"),
        ("撤回 / 群公告 / 设置群名", "撤回 · 公告 · 群资料"),
        ("刷屏禁言 / 禁词禁言 / 宵禁", "风控与夜间管理"),
    ]),
]


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=1)
    return buf.getvalue()


@register("astrbot_plugin_hmp", "商洛", "HMP查询 · HaulMP 平台数据查询（图片卡片）", VERSION)
class HMPPlugin(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.cfg = config
        self.api = None
        self.ranks = None
        self._uid = ""

    async def initialize(self):
        _t0 = time.perf_counter()
        _migrate()
        os.makedirs(DATA_DIR, exist_ok=True)
        cache = os.path.join(DATA_DIR, "avatars")
        try:
            self.api = HaulMPAPI(cache)
            await self.api.start()
            self.ranks = RankCache(DATA_DIR)
            try:
                self.ranks.load()
            except Exception:
                pass
        except Exception:
            logger.error("[HMP] 初始化失败\n" + traceback.format_exc(limit=4))
        try:
            _n = len(json.load(io.open(os.path.join(DATA_DIR, "qq_bindings.json"),
                                      encoding="utf-8")))
        except Exception:
            _n = 0
        logger.info("[HMP] 查询姬就绪（v%s 官方视觉 · 绑定 %d · 初始化 %.0f ms）"
                    % (VERSION, _n, (time.perf_counter() - _t0) * 1000))

    def _c(self, k, d):
        try:
            return self.cfg.get(k, d)
        except Exception:
            return d

    def _allowed(self, gid):
        if self._c("allow_all_groups", True):
            return True
        wl = [str(x).strip() for x in (self._c("group_whitelist", []) or [])]
        return str(gid) in wl

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):
        text = (event.message_str or "").strip()
        if not _is_cmd(text):
            return
        gid = event.get_group_id()
        if gid and not self._allowed(gid):
            event.stop_event()
            return
        event.stop_event()
        asyncio.create_task(self._handle(event, text))

    async def _handle(self, event, text):
        gid, uid = event.get_group_id(), event.get_sender_id()
        self._uid = str(uid or "")
        try:
            png = await asyncio.wait_for(self._dispatch(text), timeout=40)
        except asyncio.TimeoutError:
            png = _png(R.error_card("查询超时", "HaulMP 接口较慢，稍后再试"))
        except Exception:
            logger.error("[HMP] 处理失败\n" + traceback.format_exc(limit=5))
            png = _png(R.error_card("查询失败", "接口异常，稍后再试"))
        if not png:
            return
        await _send_card(event, png)

    # ---------- 绑定（本地 JSON，按 QQ 号存） ----------
    def _bind_file(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        return os.path.join(DATA_DIR, "qq_bindings.json")

    def _bind_all(self):
        p = self._bind_file()
        for path in (p, p + ".bak"):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict):
                    return d
            except Exception:
                continue
        return {}

    def _bind_save(self, d):
        try:
            p = self._bind_file()
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            os.replace(tmp, p)
            try:
                shutil.copy2(p, p + ".bak")
            except Exception:
                pass
        except Exception:
            logger.error("[HMP] 绑定写入失败\n" + traceback.format_exc(limit=2))

    def _bind_get(self, uid):
        return self._bind_all().get(str(uid or ""))

    def _bind_set(self, uid, info):
        d = self._bind_all()
        rec = {"handle": info.get("handle"), "no": info.get("no"),
               "name": info.get("name") or info.get("handle"),
               "at": time.strftime("%Y-%m-%d %H:%M")}
        d[str(uid or "")] = rec
        self._bind_save(d)
        return rec

    def _bind_clear(self, uid):
        d = self._bind_all()
        d.pop(str(uid or ""), None)
        self._bind_save(d)

    async def _diag_text(self):
        """逐接口探测，返回多行文本，直接发成卡片。"""
        from haulmp import api as A

        if self.api is None:
            self.api = HaulMPAPI(os.path.join(DATA_DIR, "avatars"))
            await self.api.start()
        targets = [
            ("服务器状态", A.STATUS_URL),
            ("论坛玩家", A.API + "/u/shangluo"),
            ("论坛成员", A.API + "/members?page=1"),
            ("地图服务器", A.SERVERS_URL),
            ("实时路况", A.LIVE_URL),
            ("TMP 版本", A.TMP_VERSION),
        ]
        lines = []
        ok_n = 0
        for name, url in targets:
            t0 = time.perf_counter()
            try:
                async def _one():
                    async with self.api.session.get(url) as resp:
                        return resp.status, await resp.read()
                r_status, body = await asyncio.wait_for(_one(), 12)
                ms = (time.perf_counter() - t0) * 1000
                if r_status == 200:
                    ok_n += 1
                    lines.append("OK    %s   %d  %d B  %.0f ms" % (name, r_status, len(body), ms))
                else:
                    lines.append("FAIL  %s   HTTP %d  %.0f ms" % (name, r_status, ms))
            except Exception as e:
                ms = (time.perf_counter() - t0) * 1000
                lines.append("FAIL  %s   %s  %.0f ms" % (name, type(e).__name__, ms))
        lines.append("")
        lines.append("通过 %d / %d 项" % (ok_n, len(targets)))
        if ok_n == 0:
            lines.append("全部失败：这台机器连不上 HaulMP，检查代理/防火墙/出口 IP。")
        elif ok_n < len(targets):
            lines.append("部分失败：看上面 ✗ 那几行的状态码。")
        return "\n".join(lines)

    async def _resolve_bind_target(self, arg):
        """返回 (info, 失败原因)；失败原因："" / no_map / timeout / net / not_found。"""
        a = (arg or "").strip()
        m = re.fullmatch(r"(?:#|＃|hmp|HMP)?\s*(\d{1,7})", a)
        handle, no = None, None
        if m:
            no = int(m.group(1))
            try:
                handle = await self.api.resolve_player_no(no)
            except Exception:
                handle = None
            if not handle or handle == "__timeout__":
                return None, "no_map"
        else:
            try:
                handle = await self.api.resolve_handle(a) or a
            except Exception:
                handle = a
        try:
            full = await self.api.profile_full(handle)
        except Exception:
            return None, "net"
        mem = full.get("member") if isinstance(full.get("member"), dict) else None
        if not mem:
            err = getattr(self.api, "last_error", "") or ""
            return None, ("timeout" if err == "timeout" else
                          ("net" if err == "net" else "not_found"))
        if not no:
            raw_no = mem.get("no") or mem.get("playerNo") or mem.get("player_no")
            try:
                no = raw_no or self.api.load_map().get(str(mem.get("handle") or "").lower())
            except Exception:
                no = raw_no
        return {"handle": mem.get("handle") or handle, "no": no,
                "name": mem.get("displayName") or mem.get("handle")}, ""

    async def _dispatch(self, text):
        if self.api is None:
            self.api = HaulMPAPI(os.path.join(DATA_DIR, "avatars"))
            await self.api.start()
        rest = _rest(text)
        low = rest.lower()
        q = rest
        raw = (text or "").strip()
        hmp_head = bool(re.match(r"^(?:查询)?(?:hmp|h(?![a-zA-Z]))", raw, re.I))

        if not rest or low in ("帮助", "help", "菜单", "menu", "指令", "功能", "插件", "插件列表"):
            return _png(R.menu_card(""))

        if low.startswith(("诊断", "自检", "diag")):
            return _png(R.notice_card("HaulMP 接口自检",
                                      await self._diag_text(), R.CYAN, "DIAG"))

        if low.startswith(("我的绑定", "绑定查询")):
            rec = self._bind_get(self._uid)
            if not rec:
                return _png(R.notice_card("还没有绑定 HaulMP 账号",
                                          "发「绑定H 你的论坛ID 或 编号」，例如「绑定H shangluo」。",
                                          R.AMBER, "BIND"))
            return _png(R.notice_card("你绑定的 HaulMP 账号",
                                      "%s · 编号 #%s  ·  绑定时间 %s" % (
                                          rec.get("handle") or "—", rec.get("no") or "—", rec.get("at") or "—"),
                                      R.GREEN, "BIND"))

        if low.startswith(("绑定", "bind")):
            arg = re.sub(r"^(?:绑定|bind)\s*", "", rest, flags=re.I).strip()
            if not arg:
                return _png(R.notice_card("绑定用法",
                                          "「绑定H shangluo」或「绑定H 1972」，论坛名和编号都行。",
                                          R.AMBER, "BIND"))
            info, why = await self._resolve_bind_target(arg)
            if not info:
                if why == "no_map":
                    return _png(R.notice_card("编号 %s 不在本地索引" % arg,
                                              "先用论坛 ID 绑定，例如「绑定H shangluo」；"
                                              "编号索引由后台慢慢补齐。", R.AMBER, "BIND"))
                if why == "timeout":
                    return _png(R.notice_card("HaulMP 接口响应超时",
                                              "隔 10 秒再发一次「绑定H %s」即可。" % arg,
                                              R.AMBER, "BIND"))
                if why == "net":
                    return _png(R.notice_card("连不上 HaulMP 论坛",
                                              "检查这台机器的网络后重试「绑定H %s」。" % arg,
                                              R.RED, "BIND"))
                return _png(R.notice_card("找不到「%s」" % arg,
                                          "HaulMP 里没有这个论坛 ID，核对拼写后再试。",
                                          R.RED, "BIND"))
            self._bind_set(self._uid, info)
            return _png(R.notice_card("已绑定 HaulMP 账号",
                                      "%s · 编号 #%s  ·  以后发「我的H」直接出你的档案卡。" % (
                                          info.get("handle"), info.get("no") or "—"), R.GREEN, "BIND"))

        if low.startswith(("解绑", "unbind")):
            had = self._bind_get(self._uid)
            self._bind_clear(self._uid)
            return _png(R.notice_card("已解绑" if had else "本来没有绑定",
                                      ("已删除 %s 的本地绑定记录。" % had.get("handle")) if had
                                      else "本地没有你的绑定记录，发「绑定H 论坛ID」添加。",
                                      R.GREEN if had else R.GRAY, "BIND"))

        if low.startswith(("我的", "mine")):
            rec = self._bind_get(self._uid)
            if not rec:
                return _png(R.notice_card("还没有绑定",
                                          "发「绑定H 你的论坛ID 或 编号」后再发「我的H」。", R.AMBER, "BIND"))
            return await self._profile(str(rec.get("handle") or rec.get("no") or ""))

        if any(k in q for k in ("服务器", "在线", "状态")) or low in ("server", "online", "status"):
            st = await self.api.status()
            srv = await self.api.servers()
            total = None
            try:
                total = await self.api.members_total()
            except Exception:
                pass
            cn = None
            try:
                cn = self.ranks.cn_count()
            except Exception:
                pass
            return _png(await asyncio.to_thread(R.status_card, st, total, cn, srv))

        if "注册" in q or low in ("registry", "members"):
            total = None
            try:
                total = await self.api.members_total()
            except Exception:
                pass
            cn = None
            try:
                cn = self.ranks.cn_count()
            except Exception:
                pass
            return _png(await asyncio.to_thread(R.registry_card, total, cn))

        if "版本" in q or low in ("version", "ver"):
            st = await self.api.status()
            tmp = await self.api.tmp_versions()
            ets2 = str(tmp.get("supported_game_version") or "")
            ats = str(tmp.get("supported_ats_game_version") or "")
            return _png(await asyncio.to_thread(R.version_card, st.get("client") or {}, ets2, ats))

        if "路况" in q or low in ("traffic", "events"):
            live = await self.api.live()
            return _png(await asyncio.to_thread(R.traffic_card, (live.get("events") or [])[:12]))

        if "排行" in q or low in ("rank", "top"):
            rows = getattr(self.ranks, "list", None) if self.ranks else None
            if rows:
                return _png(await asyncio.to_thread(
                    R.rank_card, rows[:10], getattr(self.ranks, "total", 0) or len(rows),
                    getattr(self.ranks, "at", 0) or time.time(), None, ""))
            return _png(R.notice_card(
                "排行榜正在建索引",
                "全站 7.5 万人要扫上千页，跑完才出榜。先用「查询H 论坛ID」看资料。",
                R.AMBER, "RANK"))

        return await self._profile(q)

    async def _profile(self, q):
        """HMP 支持论坛名字，也支持 HMP 玩家编号（#1972 / 1972 / HMP1972）。"""
        raw = (q or "").strip()
        handle = None
        m = re.fullmatch(r"(?:#|＃|hmp|HMP)?\s*(\d{1,7})", raw)
        if m:
            no = int(m.group(1))
            try:
                handle = await self.api.resolve_player_no(no)
            except Exception:
                handle = None
            if not handle:
                handle = m.group(1)
        else:
            try:
                handle = await self.api.resolve_handle(raw) or raw
            except Exception:
                handle = raw

        full = await self.api.profile_full(handle)
        member = full.get("member") if isinstance(full.get("member"), dict) else None
        if not member:
            return _png(R.error_card(
                "没有找到「%s」" % q,
                "论坛 ID 要区分拼写，也可以直接用玩家编号，例如「查询H 16156」。"))

        comp = member.get("company") if isinstance(member.get("company"), dict) else {}
        slug = str((comp or {}).get("slug") or "")
        hkey = str(member.get("handle") or "").lower()

        async def _av():
            if not member.get("avatar"):
                return None
            data = await self.api.avatar(str(member.get("avatar")))
            return R.circle_avatar(data, 96) if data else None

        async def _cv():
            data = await self.api.cover(member)
            return R.prepare_cover(data, 760, 200) if data else None

        async def _vtc():
            if not slug:
                return None
            data = await self.api.company_vtc(slug)
            for row in (data.get("roster") or []):
                drv = row.get("driver") or {}
                if str(drv.get("handle") or "").lower() == hkey:
                    return row
            return None

        avatar, cover, vtc = await asyncio.gather(_av(), _cv(), _vtc())

        dels = full.get("deliveries") or []
        today_km = None
        try:
            import datetime as _dt
            today = _dt.datetime.now().date()
            total_km, seen = 0.0, False
            for d in dels:
                at = str(d.get("at") or "")
                if len(at) < 10:
                    continue
                dt = _dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
                if dt.tzinfo is not None:
                    dt = dt.astimezone()
                if dt.date() == today:
                    seen = True
                    if str(d.get("status") or "") == "delivered":
                        total_km += float(d.get("km") or 0)
            if seen:
                today_km = total_km
        except Exception:
            today_km = None

        img = await asyncio.to_thread(
            R.profile_card, member, avatar, cover,
            deliveries=dels, recent=full.get("recent") or [], vtc=vtc, today_km=today_km)
        return _png(img)

    async def terminate(self):
        try:
            if self.api:
                await self.api.close()
        except Exception:
            pass
        logger.info("[HMP] 已卸载")
