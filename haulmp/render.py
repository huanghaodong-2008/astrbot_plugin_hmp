"""图片卡片渲染（Pillow，2 倍超采样保证文字与圆角清晰）。"""
from __future__ import annotations

import io
import math
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

S = 2  # 超采样倍数

BG_TOP = (19, 24, 30)
BG_BOT = (7, 9, 12)
PANEL = (30, 34, 41)
PANEL_2 = (24, 28, 34)
LINE = (255, 255, 255, 26)
WHITE = (240, 246, 252)
GRAY = (143, 149, 156)
DIM = (101, 106, 113)
GREEN = (53, 192, 138)
GOLD = (232, 185, 106)
BLUE = (56, 189, 248)
RED = (239, 106, 106)
AMBER = (245, 166, 35)
CYAN = (34, 211, 238)
BRAND = (41, 171, 226)

_ASSET_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
_BRAND_CACHE: dict = {}
_WORDMARK_CACHE: dict = {}


def _wordmark(height_px: int):
    """官方 HaulMP 字标（白色，透明底）。"""
    if height_px in _WORDMARK_CACHE:
        return _WORDMARK_CACHE[height_px]
    im = None
    try:
        src = Image.open(os.path.join(_ASSET_DIR, "haulmp-wordmark.png")).convert("RGBA")
        w = int(src.width * (height_px / src.height))
        im = src.resize((int(w * S), int(height_px * S)), Image.LANCZOS)
    except Exception:  # noqa: BLE001
        im = None
    _WORDMARK_CACHE[height_px] = im
    return im


def _brand_icon(size_px: int):
    """官方 HaulMP 应用图标（圆角）。"""
    if size_px in _BRAND_CACHE:
        return _BRAND_CACHE[size_px]
    im = None
    try:
        im = Image.open(os.path.join(_ASSET_DIR, "haulmp-icon.png")).convert("RGBA")
        im = im.resize((int(size_px * S), int(size_px * S)), Image.LANCZOS)
        mask = Image.new("L", im.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, im.size[0] - 1, im.size[1] - 1], radius=int(size_px * S * 0.26), fill=255)
        im.putalpha(mask)
    except Exception:  # noqa: BLE001
        im = None
    _BRAND_CACHE[size_px] = im
    return im

_FONT_CACHE: dict[tuple, ImageFont.FreeTypeFont] = {}


def _solid(color: tuple, alpha: int = 255, base: tuple = (30, 34, 41)) -> tuple:
    """把 RGBA 颜色按 alpha 混到基色上，得到 RGB（PIL 在 RGB 画布上不会自动透明混合）。"""
    if len(color) == 4:
        alpha = color[3]
        color = color[:3]
    a = max(0, min(255, alpha)) / 255.0
    return tuple(int(base[i] * (1 - a) + color[i] * a) for i in range(3))
_FONT_CANDIDATES_BOLD = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]
_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    path = None
    for p in (_FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES):
        if os.path.exists(p):
            path = p
            break
    if path:
        f = None
        # ttc 含多套字形（Noto: 0=JP 1=KR 2=SC；微软雅黑只有 0/1），逐个试
        for idx in ((2, 0, 1) if str(path).lower().endswith(".ttc") else (0,)):
            try:
                f = ImageFont.truetype(path, size * S, index=idx)
                break
            except Exception:  # noqa: BLE001
                continue
        if f is None:
            try:
                f = ImageFont.truetype(path, size * S)
            except Exception:  # noqa: BLE001
                f = ImageFont.load_default()
    else:
        f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def fmt_num(n: Any) -> str:
    try:
        return f"{int(float(n)):,}"
    except Exception:  # noqa: BLE001
        return str(n)


_SMALL_CAPS = {
    "ᴀ": "a", "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e", "ꜰ": "f", "ɢ": "g", "ʜ": "h",
    "ɪ": "i", "ᴊ": "j", "ᴋ": "k", "ʟ": "l", "ᴍ": "m", "ɴ": "n", "ᴏ": "o", "ᴘ": "p",
    "ǫ": "q", "ʀ": "r", "ꜱ": "s", "ᴛ": "t", "ᴜ": "u", "ᴠ": "v", "ᴡ": "w", "x": "x",
    "ʏ": "y", "ᴢ": "z", "ꞯ": "q", "ᵫ": "ue",
}


def sanitize(s: Any) -> str:
    """把装饰性小体大写字母转成普通字母，去掉字体缺失的怪字符。"""
    t = str(s or "")
    t = "".join(_SMALL_CAPS.get(ch, ch) for ch in t)
    t = unicodedata.normalize("NFKC", t)
    out = []
    for ch in t:
        o = ord(ch)
        if ch in "\n\t " or o < 128:
            out.append(ch)
        elif 0x00A0 <= o <= 0x017F:      # 西欧/中欧扩展拉丁（ü ł ş ı ą ő）
            out.append(ch)
        elif o == 0x20AC:                # €
            out.append(ch)
        elif 0x0370 <= o <= 0x052F:      # 希腊/西里尔
            out.append(ch)
        elif 0x3040 <= o <= 0x30FF:      # 日文假名
            out.append(ch)
        elif 0x4E00 <= o <= 0x9FFF or 0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFF65:
            out.append(ch)
        elif 0xAC00 <= o <= 0xD7AF:      # 韩文
            out.append(ch)
        elif 0x2000 <= o <= 0x206F or 0x2190 <= o <= 0x27BF:
            out.append(ch)
    return "".join(out)


def fmt_time(ts: Any, with_sec: bool = False) -> str:
    fmt = "%m-%d %H:%M" + (":%S" if with_sec else "")
    try:
        if isinstance(ts, str) and not ts.replace(".", "").isdigit():
            s = ts.strip().replace("Z", "+00:00")
            dt: Optional[datetime] = None
            try:
                dt = datetime.fromisoformat(s)
            except Exception:  # noqa: BLE001
                for f in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                    try:
                        dt = datetime.strptime(ts.strip(), f)
                        break
                    except Exception:  # noqa: BLE001
                        continue
            if dt is None:
                return "—"
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone(timedelta(hours=8))).strftime(fmt)
        t = float(ts)
        if t > 1e12:
            t /= 1000.0
        return time.strftime(fmt, time.localtime(t))
    except Exception:  # noqa: BLE001
        return "—"


def fmt_bytes(n: Any) -> str:
    try:
        v = float(n)
    except Exception:  # noqa: BLE001
        return "—"
    if not v:
        return "—"
    if v < 1024:
        return f"{int(v)} B"
    if v < 1024 * 1024:
        return f"{v / 1024:.1f} KB"
    return f"{v / 1024 / 1024:.1f} MB"


class Canvas:
    def __init__(self, width: int, height: int, accent: tuple = GREEN, accent2: tuple = BLUE):
        self.w = width
        self.h = height
        self.accent = accent
        self.accent2 = accent2
        self.img = Image.new("RGB", (width * S, height * S), BG_BOT)
        self.d = ImageDraw.Draw(self.img)
        self._background()

    # ---------- 基础绘制 ----------
    def _background(self):
        w, h = self.w * S, self.h * S
        top, bot = (11, 19, 30), (4, 7, 12)
        grad = Image.new("RGB", (1, h))
        for y in range(h):
            t = (y / max(1, h - 1)) ** 0.9
            grad.putpixel((0, y), tuple(int(top[i] * (1 - t) + bot[i] * t) for i in range(3)))
        base = grad.resize((w, h)).convert("RGBA")
        glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.ellipse([int(-w * 0.10), -int(h * 0.45), int(w * 0.62), int(h * 0.22)],
                   fill=self.accent + (34,))
        gd.ellipse([int(w * 0.48), int(h * 0.58), int(w * 1.20), int(h * 1.30)],
                   fill=self.accent2 + (24,))
        glow = glow.filter(ImageFilter.GaussianBlur(int(110 * S)))
        self.img = Image.alpha_composite(base, glow).convert("RGB")
        self.d = ImageDraw.Draw(self.img)

    def text(
        self,
        x: float,
        y: float,
        s: Any,
        size: int = 14,
        color: tuple = WHITE,
        bold: bool = False,
        anchor: str = "la",
        max_w: Optional[float] = None,
        spacing: int = 4,
    ):
        s = str(s)
        f = _font(size, bold)
        if max_w:
            # 自适应：先缩字号，缩到 9 仍放不下才省略
            lim = max_w * S
            while size > 9 and f.getlength(s) > lim:
                size -= 1
                f = _font(size, bold)
            if f.getlength(s) > lim:
                s = ellipsize(s, f, lim)
        self.d.text((x * S, y * S), s, font=f, fill=color, anchor=anchor, spacing=spacing * S)

    def text_w(self, s: str, size: int, bold: bool = False) -> float:
        return _font(size, bold).getlength(s) / S

    def wrap(self, x: float, y: float, s: str, size: int, color: tuple, max_w: float, line_h: int) -> float:
        f = _font(size, False)
        lines = wrap_text(s, f, max_w * S)
        for i, line in enumerate(lines):
            self.text(x, y + i * line_h, line, size, color)
        return y + len(lines) * line_h

    def panel(self, x: float, y: float, w: float, h: float, r: int = 14, fill: tuple = PANEL,
              outline: Optional[tuple] = None, width: int = 1):
        self.d.rounded_rectangle(
            [x * S, y * S, (x + w) * S, (y + h) * S],
            radius=r * S,
            fill=fill,
            outline=_solid(outline or LINE, base=fill),
            width=width * S,
        )

    def divider(self, x: float, y: float, w: float, color: tuple = LINE):
        self.d.line([x * S, y * S, (x + w) * S, y * S], fill=_solid(color), width=1 * S)

    def shadow_text(self, x: float, y: float, s: Any, size: int = 24, color: tuple = WHITE,
                    bold: bool = True, anchor: str = "la", max_w: Optional[float] = None):
        """带投影的文字，用于压在背景图上的标题。"""
        s = str(s)
        f = _font(size, bold)
        if max_w:
            s = ellipsize(s, f, max_w * S)
        for dx, dy in ((0, 2), (1, 2), (2, 3), (-1, 3), (0, 3)):
            self.d.text(((x + dx) * S, (y + dy) * S), s, font=f, fill=(0, 0, 0), anchor=anchor)
        self.d.text((x * S, y * S), s, font=f, fill=color, anchor=anchor)

    def paste_rounded(self, im: Image.Image, x: float, y: float, w: float, h: float, radius: int = 16):
        im2 = im.resize((int(w * S), int(h * S), ), Image.LANCZOS)
        mask = Image.new("L", (int(w * S), int(h * S)), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, int(w * S) - 1, int(h * S) - 1],
                                              radius=radius * S, fill=255)
        self.img.paste(im2, (int(x * S), int(y * S)), mask)

    def accent_bar(self, x: float, y: float, h: float, w: int = 4, color: Optional[tuple] = None):
        self.d.rounded_rectangle(
            [x * S, y * S, (x + w) * S, (y + h) * S], radius=2 * S, fill=color or self.accent
        )

    def chip(self, x: float, y: float, s: str, color: tuple = GRAY, bg: Optional[tuple] = None,
             size: int = 12, pad: int = 10, h: int = 24) -> float:
        tw = self.text_w(s, size)
        w = tw + pad * 2
        fill = bg if (bg and len(bg) == 3) else (44, 49, 58)
        self.d.rounded_rectangle(
            [x * S, y * S, (x + w) * S, (y + h) * S],
            radius=(h / 2) * S,
            fill=fill,
            outline=_solid(color, 90),
            width=1 * S,
        )
        self.text(x + pad, y + h / 2, s, size, color, anchor="lm")
        return w

    def bar(self, x: float, y: float, w: float, h: float, ratio: float, color: Optional[tuple] = None):
        ratio = max(0.0, min(1.0, ratio))
        self.d.rounded_rectangle(
            [x * S, y * S, (x + w) * S, (y + h) * S], radius=(h / 2) * S, fill=_solid((255, 255, 255, 40), base=(24, 28, 34))
        )
        if ratio > 0:
            self.d.rounded_rectangle(
                [x * S, y * S, (x + max(h, w * ratio)) * S, (y + h) * S],
                radius=(h / 2) * S,
                fill=color or self.accent,
            )

    def header(self, title: str, brand: str, sub: str = "") -> int:
        x = 20
        wm = _wordmark(24)
        t = str(title)
        for pre in ("HaulMP ", "HaulMP", "HMP查询机器人", "HMP"):
            if t.startswith(pre):
                t = t[len(pre):].strip()
                break
        if wm is not None:
            self.img.paste(wm, (int(x * S), int(19 * S)), wm)
            x += wm.width / S + 13
        self.text(x, 20, t or "查询", 21, WHITE, bold=True)
        bf = _font(11, True)
        bw = self.d.textlength(brand, font=bf) / S
        bx = self.w - 20 - bw - 24
        self.d.rounded_rectangle([bx * S, 22 * S, (self.w - 20) * S, 46 * S], radius=12 * S,
                                 fill=_solid(self.accent, 18, base=(12, 19, 29)),
                                 outline=_solid(self.accent, 80, base=(12, 19, 29)), width=S)
        self.d.ellipse([(bx + 10) * S, 30 * S, (bx + 16) * S, 36 * S], fill=self.accent)
        self.text(bx + 21, 27, brand, 11, self.accent, bold=True)
        if sub:
            self.text(20, 54, sub, 12.5, GRAY)
            return 82
        return 64

    def footer(self, left: str = "鹿途商洛研发 · 接口实时数据") -> int:
        y = self.h - 36
        self.divider(20, y, self.w - 40, (255, 255, 255, 22))
        self.text(22, y + 12, "%s · %s" % (left, time.strftime("%m-%d %H:%M")), 11, DIM)
        self.text(self.w - 22, y + 12, "作者 商洛", 11, DIM, anchor="ra")
        return y

    def save(self, path: str, quality: int = 92) -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if path.lower().endswith((".jpg", ".jpeg")):
            self.img.save(path, "JPEG", quality=quality, optimize=True)
        else:
            self.img.save(path, "PNG", optimize=True)
        return path


def ellipsize(s: str, font: ImageFont.FreeTypeFont, max_w: float) -> str:
    if font.getlength(s) <= max_w:
        return s
    while s and font.getlength(s + "…") > max_w:
        s = s[:-1]
    return s + "…"


def wrap_text(s: str, font: ImageFont.FreeTypeFont, max_w: float) -> list[str]:
    lines, cur = [], ""
    for ch in s:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if font.getlength(cur + ch) > max_w and cur:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines or [""]


def circle_avatar(data: bytes, size: int) -> Optional[Image.Image]:
    try:
        im = Image.open(io.BytesIO(data)).convert("RGB")
        im = im.resize((size * S, size * S), Image.LANCZOS)
        mask = Image.new("L", (size * S, size * S), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, size * S, size * S], fill=255)
        out = Image.new("RGBA", (size * S, size * S), (0, 0, 0, 0))
        out.paste(im, (0, 0), mask)
        return out
    except Exception:  # noqa: BLE001
        return None


# ---------------- 卡片 ----------------
def menu_card(prefix: str = "") -> Image.Image:
    items = [
        ("服务器H", "在线 / 容量 / 协议 / 司机快照"),
        ("查询H 名字或编号", "论坛 ID 或 HMP 编号均可"),
        ("我的H", "直接查你绑定的账号档案"),
        ("注册人数", "全站注册 + 中国注册统计"),
        ("版本H", "HaulMP 客户端 + 欧卡/美卡版本"),
        ("里程排行榜H", "全站前十名"),
        ("路况H", "全平台事故 / 施工 / 交警"),
        ("绑定H 论坛ID或编号", "绑定你的 HaulMP 账号"),
        ("我的绑定H", "查看当前绑定"),
        ("解绑H", "删除本地绑定记录"),
    ]
    cols = 2
    rows = math.ceil(len(items) / cols)
    item_h, gap = 76, 10
    head = 96
    c = Canvas(760, head + rows * item_h + 54, CYAN, BRAND)
    c.header("HaulMP 查询机器人", "COMMANDS", "全部功能均为图片输出 · 指令末尾 H 可省略")
    for i, (cmd, desc) in enumerate(items):
        col, row = i % cols, i // cols
        x = 20 + col * 362
        y = head + row * item_h
        c.d.rounded_rectangle([x * S, y * S, (x + 358) * S, (y + item_h - gap) * S],
                              radius=14 * S,
                              fill=_solid((255, 255, 255, 10), base=(13, 20, 31)),
                              outline=_solid((255, 255, 255, 22), base=(13, 20, 31)),
                              width=1 * S)
        c.d.ellipse([(x + 326) * S, (y + 19) * S, (x + 342) * S, (y + 35) * S],
                    fill=_solid(c.accent2, 26, base=(13, 20, 31)))
        label = prefix + cmd
        tx = x + 17
        if label.endswith("H"):
            head_txt = label[:-1]
            c.text(tx, y + 13, head_txt, 15.5, WHITE, bold=True, max_w=270)
            hx = tx + c.text_w(head_txt, 15.5, True)
            c.text(hx, y + 13, "H", 15.5, c.accent, bold=True)
        else:
            c.text(tx, y + 13, label, 15.5, WHITE, bold=True, max_w=300)
        c.text(tx, y + 39, desc, 11.5, GRAY, max_w=290)
        c.text(x + 334, y + 17, "›", 17, _solid(c.accent2, 255, base=(13, 20, 31)), anchor="ma")
    c.footer("直接发送指令 · 例：服务器H")
    return c.img


def status_card(st: dict, total: Optional[int], cn: Optional[int],
                servers: Optional[list] = None) -> Image.Image:
    """HaulMP 服务器状态（黑底 · 分块 · 绿色进度条，与 TMP 服务器卡同一套视觉）。"""
    players = int(st.get("players") or 0)
    max_p = int(st.get("maxPlayers") or 0)
    srv = [s for s in (servers or []) if isinstance(s, dict)]
    p_total = sum(int(s.get("players") or 0) for s in srv) if srv else players
    cap = max(max_p, players)
    online = bool(st.get("online"))
    client = st.get("client") or {}
    drivers = st.get("drivers") or []
    event = (st.get("event") or {}) if isinstance(st.get("event"), dict) else {}

    notes = sanitize(str(client.get("notes") or ""))
    notes = re.sub(r"HaulMP\s+[\d.]+,?\s*", "", notes).strip()
    n_lines = wrap_text(notes, _font(11.5, False), 556 * S)[:6] if notes else []

    n_srv = max(1, min(len(srv), 4))
    shown = min(len(drivers), 12)
    d_rows = math.ceil(shown / 2) if shown else 1
    client_h = 92 + len(n_lines) * 16
    h = 196 + n_srv * 86 + 66 + client_h + 12 + 86 + 84 + d_rows * 26 + 30

    c = Canvas(760, h, GREEN, BLUE)

    # ---------- 头部 ----------
    n_on = len([x for x in srv if x.get("online")]) if srv else (1 if online else 0)
    c.header("HaulMP 服务器状态", "ONLINE %d" % n_on if n_on else "OFFLINE")

    ratio = p_total / cap if cap else 0
    c.text(20, 54, "共 %d 台 · 总在线 %s / %s（%d%%）· 更新 %s" % (
        len(srv) or 1, fmt_num(p_total), fmt_num(cap), int(round(ratio * 100)),
        time.strftime("%m-%d %H:%M")), 12, GRAY, max_w=690)

    # ---------- 汇总块 ----------
    c.panel(20, 84, 720, 96, 14, PANEL_2)
    pnum = fmt_num(p_total)
    c.text(38, 96, pnum, 40, WHITE, bold=True, max_w=300)
    c.text(42 + c.text_w(pnum, 40, True), 124, "/ %s" % fmt_num(cap), 14, GRAY, bold=True)
    c.bar(38, 150, 684, 8, ratio, GREEN if ratio < 0.85 else AMBER)
    c.text(38, 164, "三服合计在线 · 主服容量 %s · 占用 %.1f%%" % (fmt_num(max_p), ratio * 100), 11, DIM)
    c.chip(612, 100, "● 在线" if online else "● 离线", GREEN if online else RED, (0, 0, 0, 0), 11.5, 11, 24)
    c.chip(612, 130, "%d 台服务器" % (len(srv) or 1), BLUE, (0, 0, 0, 0), 11.5, 11, 24)

    # ---------- 服务器分块 ----------
    y = 196
    for s in (srv[:4] or [{"name": "HaulMP", "players": players, "online": online}]):
        c.panel(20, y, 720, 76, 12, PANEL)
        on = bool(s.get("online"))
        c.d.ellipse([36 * S, (y + 17) * S, 43 * S, (y + 24) * S], fill=GREEN if on else RED)
        c.text(52, y + 12, sanitize(str(s.get("name") or "—"))[:22], 15, WHITE, bold=True, max_w=360)
        sp = int(s.get("players") or 0)
        cap_s = max_p if str(s.get("id")) == "europe1" else max(cap, sp)
        c.text(712, y + 10, "%s / %s" % (fmt_num(sp), fmt_num(cap_s)), 14, GREEN, bold=True, anchor="ra")
        c.text(712, y + 34, "%s" % ("%d%%" % int(round((sp / cap_s) * 100)) if cap_s else "—"), 11, GRAY, anchor="ra")
        sub = "主服 · 容量 %s" % fmt_num(cap_s) if str(s.get("id")) == "europe1" else "副服"
        c.text(52, y + 36, "%s · %s" % (sub, "在线" if on else "离线"), 11, DIM)
        c.bar(52, y + 58, 676, 7, (sp / cap_s) if cap_s else 0, GREEN if on else RED)
        y += 86

    # ---------- 关键配置 ----------
    conf = [("协议版本", "v%s" % st.get("protocol", "—")),
            ("附近玩家上限", "%s 人" % fmt_num(st.get("nearbyLimit"))),
            ("客户端通道", "#%s" % client.get("version", "—"))]
    for i2, (k, v) in enumerate(conf):
        x = 20 + i2 * 244
        c.panel(x, y, 232, 56, 12, PANEL_2)
        c.text(x + 14, y + 9, k, 10.5, GRAY)
        c.text(x + 14, y + 28, v, 15, WHITE, bold=True, max_w=204)
    y += 66

    # ---------- 客户端 ----------
    m = re.search(r"HaulMP\s+([\d.]+)", str(client.get("notes") or ""), re.I)
    ver = m.group(1).rstrip(".") if m else str(client.get("version") or "—")
    c.panel(20, y, 720, client_h, 14, PANEL_2)
    c.text(36, y + 12, "客户端版本", 10.5, GRAY)
    c.text(36, y + 28, "HaulMP %s" % ver, 22, WHITE, bold=True, max_w=400)
    c.text(726, y + 12, "包体 %s" % fmt_bytes(client.get("bytes")), 10.5, GRAY, anchor="ra")
    c.text(726, y + 30, "发布 %s" % fmt_time(client.get("publishedAt")), 10.5, GRAY, anchor="ra")
    yy = y + 70
    if n_lines:
        c.text(36, yy, "更新说明", 10.5, DIM)
        for k2, ln in enumerate(n_lines):
            c.text(96, yy + k2 * 16, ln, 11.5, (168, 176, 186))
    y += client_h + 12

    # ---------- 注册规模 ----------
    tiles = [("全站注册用户", "%s 人" % fmt_num(total) if total else "—", BLUE),
             ("中国区注册", "%s 人" % fmt_num(cn) if cn else "统计中", GREEN if cn else DIM)]
    for i3, (k, v, col) in enumerate(tiles):
        x = 20 + i3 * 364
        c.panel(x, y, 356, 76, 12, PANEL_2)
        c.text(x + 16, y + 12, k, 10.5, GRAY)
        c.text(x + 16, y + 34, v, 22, col, bold=True, max_w=320)
    y += 86

    # ---------- 司机快照 ----------
    c.panel(20, y - 6, 720, 44 + d_rows * 26, 12, PANEL_2)
    c.text(34, y + 4, "在线司机快照", 12, WHITE, bold=True)
    c.text(712, y + 4, "共 %d 名" % len(drivers), 11, DIM, anchor="ra")
    y += 30
    col_w = 356
    for i4, dr in enumerate(drivers[:shown]):
        col, row = divmod(i4, d_rows)
        x = 20 + col * (col_w + 8)
        yy2 = y + row * 26
        c.text(x + 8, yy2, sanitize(str(dr.get("name") or "—"))[:22], 11.5, WHITE, max_w=210)
        c.text(x + col_w - 14, yy2, sanitize(str(dr.get("model") or "—"))[:18], 10.5, DIM, anchor="ra", max_w=134)

    # ---------- 页脚 ----------
    fb = h - 46
    c.divider(20, fb, 720, (255, 255, 255, 26))
    c.text(22, fb + 12, "鹿途商洛研发 · 接口实时数据 %s" % time.strftime("%m-%d %H:%M"), 11, DIM)
    c.text(738, fb + 12, "作者 商洛", 11, DIM, anchor="ra")
    return c.img


def registry_card(total: Optional[int], cn: Optional[int]) -> Image.Image:
    c = Canvas(680, 330, BLUE, GREEN)
    c.header("HaulMP 注册统计", "REGISTRY")
    c.text(30, 84, "TOTAL", 11, DIM, bold=True)
    c.text(30, 102, fmt_num(total) if total else "—", 54, WHITE, bold=True)
    c.text(30 + c.text_w(fmt_num(total), 54, True) + 10, 140, "人", 14, GRAY)
    c.divider(30, 186, 620, (255, 255, 255, 20))
    c.text(30, 200, "中国注册人数（资料国家 = CN）", 12.5, GRAY)
    c.text(30, 224, fmt_num(cn) if cn is not None else "统计中", 32, GREEN, bold=True)
    c.text(30, 268, "全量精确统计，每天随排行榜缓存更新", 11.5, DIM)
    c.footer()
    return c.img


def version_card(client: dict, ets2: str, ats: str) -> Image.Image:
    c = Canvas(700, 400, BLUE, GREEN)
    c.header("版本信息", "VERSION")
    notes = str(client.get("notes") or "")
    m = None
    import re
    mm = re.search(r"HaulMP\s+([\d.]+)", notes, re.I)
    if mm:
        m = mm.group(1).rstrip(".")
    big = m or (f"v{client.get('version')}" if client.get("version") is not None else "—")
    c.text(350, 96, "HAULMP 客户端", 11.5, (127, 184, 208), anchor="ma")
    c.text(350, 116, big, 54, WHITE, bold=True, anchor="ma")
    sub = " · ".join(
        x for x in [
            f"build v{client.get('version')}" if client.get("version") is not None else "",
            fmt_bytes(client.get("bytes")) if client.get("bytes") else "",
            f"发布 {fmt_time(client.get('publishedAt'))}" if client.get("publishedAt") else "",
        ] if x
    )
    c.text(350, 186, sub or "—", 12.5, GRAY, anchor="ma")
    for i, (label, val) in enumerate([("欧洲卡车模拟 2", ets2 or "—"), ("美国卡车模拟", ats or "—")]):
        x = 24 + i * 336
        c.panel(x, 226, 320, 88, 14, PANEL_2, (255, 255, 255, 18))
        c.text(x + 160, 244, label, 12.5, GRAY, anchor="ma")
        c.text(x + 160, 264, val, 26, WHITE, bold=True, anchor="ma")
    c.text(350, 330, "游戏版本实时同步 · 更新游戏后请同步升级客户端", 11.5, DIM, anchor="ma")
    c.footer()
    return c.img


def rank_card(top: list, total: int, at: float, mine: Optional[dict], bound_name: str = "") -> Image.Image:
    rows = top[3:10]
    board_h = len(rows) * 36 + 8
    h = 118 + 142 + 22 + board_h + 22 + 72 + 78
    c = Canvas(760, h, GOLD, AMBER)
    total = max(int(total or 0), 0)
    c.header("HaulMP 里程排行榜", "TOP 10", f"全站 {fmt_num(total)} 名司机 · 更新 {fmt_time(at)}")
    base_y = 118
    order = [(1, 0), (0, 1), (2, 2)]  # (榜单下标, 视觉位置)：左二、中一、右三
    heights = {0: 142, 1: 104, 2: 86}
    colors = {0: GOLD, 1: (205, 214, 224), 2: (201, 141, 94)}
    labels = {0: "NO.1", 1: "NO.2", 2: "NO.3"}
    for idx, pos in order:
        if idx >= len(top):
            continue
        hh = heights[idx]
        x = 40 + pos * 232
        w = 216
        top_y = base_y + 142 - hh
        km = fmt_num(top[idx][1])
        name = top[idx][2] or top[idx][0]
        tag = " · 你" if bound_name and str(top[idx][0]).lower() == bound_name.lower() else ""
        name = ellipsize(sanitize(name) + tag, _font(14.5, True), 192 * S)
        c.d.rounded_rectangle(
            [x * S, top_y * S, (x + w) * S, (base_y + 142) * S],
            radius=12 * S,
            fill=_solid(colors[idx], 46 if idx == 0 else 20, base=(24, 26, 30)),
            outline=_solid(colors[idx], 150 if idx == 0 else 70, base=(24, 26, 30)),
            width=S,
        )
        c.text(x + w / 2, base_y - 16, labels[idx], 10.5, colors[idx], bold=True, anchor="ma")
        c.text(x + w / 2, top_y + 16, name, 14.5, WHITE, bold=True, anchor="ma")
        c.text(x + w / 2, top_y + 38, "@" + ellipsize(str(top[idx][0]), _font(11.5), 176 * S),
               11.5, (156, 198, 240), anchor="ma")
        c.text(x + w / 2, top_y + 62, km + " km", 13.5, colors[idx], bold=True, anchor="ma")

    board_y = base_y + 142 + 22
    c.panel(20, board_y, 720, board_h, 12, PANEL_2, (255, 255, 255, 14))
    for i, item in enumerate(rows):
        y = board_y + 4 + i * 36
        if i:
            c.divider(30, y, 700, (255, 255, 255, 10))
        c.text(46, y + 18, str(i + 4), 13.5, (138, 122, 92), bold=True, anchor="lm")
        c.text(76, y + 18, sanitize(item[2] or item[0]), 14, WHITE, bold=True, anchor="lm",
               max_w=440)
        c.text(700, y + 18, fmt_num(item[1]) + " km", 14, GOLD, bold=True, anchor="rm")

    mine_y = board_y + board_h + 22
    c.panel(20, mine_y, 720, 72, 12, (34, 30, 24), (232, 185, 106, 120))
    if mine:
        c.text(44, mine_y + 20, str(mine.get("rank") or "—"), 20, GOLD, bold=True)
        c.text(92, mine_y + 12, ellipsize(sanitize(bound_name) or "我", _font(15, True), 380 * S),
               15, WHITE, bold=True, max_w=380)
        c.text(92, mine_y + 38, f"共 {fmt_num(mine.get('total'))} 人 · 精确名次", 11.5, DIM)
        c.text(716, mine_y + 22, fmt_num(mine.get("km")) + " km", 18, GOLD, bold=True, anchor="ra")
    elif bound_name:
        c.text(44, mine_y + 14, "未收录", 18, GOLD, bold=True)
        c.text(44, mine_y + 40, f"{bound_name} · 全站 {fmt_num(total)} 人", 11.5, GRAY)
    else:
        c.text(44, mine_y + 14, "未绑定论坛账号", 18, GOLD, bold=True)
        c.text(44, mine_y + 40, "发送「绑定H 你的论坛ID」后显示你的精确名次", 11.5, GRAY)
    c.footer("HaulMP Forums · forum.haulmp.com")
    return c.img


def default_cover(member: dict, w: int, h: int) -> Image.Image:
    """玩家没上传主页背景时的兜底横幅：按 handle 取色的渐变 + 斜光 + 大字水印。"""
    handle = str(member.get("handle") or "haulmp")
    seed = sum(ord(ch) for ch in handle) or 1
    palettes = [
        ((13, 24, 26), (26, 46, 52)),   # 墨绿→青灰
        ((18, 20, 34), (34, 32, 58)),   # 深夜蓝→紫灰
        ((20, 26, 20), (34, 48, 32)),   # 苔绿→林绿
        ((26, 20, 22), (46, 30, 34)),   # 炭黑→砖红
    ]
    c0, c1 = palettes[seed % len(palettes)]
    tw, th = int(w * S), int(h * S)
    img = Image.new("RGB", (tw, th))
    d = ImageDraw.Draw(img)
    for y in range(th):
        t = y / max(1, th - 1)
        d.line([(0, y), (tw, y)],
               fill=tuple(int(c0[i] + (c1[i] - c0[i]) * (t ** 0.9)) for i in range(3)))
    # 斜向光带
    ov = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    step = int(28 * S)
    for x in range(-th, tw, step):
        od.line([(x, th), (x + th, 0)], fill=(255, 255, 255, 8), width=max(1, int(3 * S)))
    for x in range(-th + step // 2, tw, step):
        od.line([(x, th), (x + th, 0)], fill=(0, 0, 0, 10), width=max(1, int(2 * S)))
    img = Image.alpha_composite(img.convert("RGBA"), ov)
    # 右侧大字水印
    try:
        f = _font(int(64 * S), bold=True)
    except Exception:  # noqa: BLE001
        f = None
    wm = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    wd = ImageDraw.Draw(wm)
    txt = handle.upper()[:14]
    if f:
        bb = wd.textbbox((0, 0), txt, font=f)
        twt = bb[2] - bb[0]
        wd.text((tw - twt - int(26 * S), int(th * 0.42)), txt, font=f, fill=(255, 255, 255, 26))
    img = Image.alpha_composite(img, wm)
    # 底部压暗，保证后续压字清晰
    shade = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for y in range(int(th * 0.34), th):
        t = (y - th * 0.34) / max(1, th * 0.66)
        sd.line([(0, y), (tw, y)], fill=(4, 7, 11, int(70 + 160 * (t ** 1.15))))
    return Image.alpha_composite(img, shade).convert("RGB")


def prepare_cover(data: Optional[bytes], w: int, h: int) -> Optional[Image.Image]:
    """把玩家主页的 cover 裁成横幅比例，并压出由浅到深的暗角，保证压字清晰。"""
    if not data:
        return None
    try:
        im = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:  # noqa: BLE001
        return None
    tw, th = int(w * S), int(h * S)
    ratio = max(tw / im.width, th / im.height)
    im = im.resize((max(tw, int(im.width * ratio)), max(th, int(im.height * ratio))), Image.LANCZOS)
    left = (im.width - tw) // 2
    top = max(0, int((im.height - th) * 0.32))
    im = im.crop((left, top, left + tw, top + th)).filter(ImageFilter.GaussianBlur(3)).convert("RGBA")
    # 整体轻微压暗 + 顶部/底部压黑，压住封面自带水印
    shade = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for y in range(0, int(th * 0.34)):
        t = 1 - y / max(1, th * 0.34)
        sd.line([(0, y), (tw, y)], fill=(4, 7, 11, int(62 + 168 * (t ** 1.35))))
    g0 = int(th * 0.30)
    for y in range(g0, th):
        t = (y - g0) / max(1, th - g0)
        sd.line([(0, y), (tw, y)], fill=(4, 7, 11, int(70 + 190 * (t ** 1.15))))
    return Image.alpha_composite(im, shade).convert("RGB")


def _member_badges(member: dict) -> list[tuple[str, tuple]]:
    """根据成员数据推导成就徽章（对标论坛主页的徽章墙）。"""
    b: list[tuple[str, tuple]] = []
    km = int(member.get("km") or 0)
    dl = int(member.get("deliveries") or 0)
    posts = int(member.get("posts") or 0)
    if member.get("beta"):
        b.append(("测试者", GOLD))
    if member.get("earlyAdopter"):
        b.append(("早期玩家", GOLD))
    if int(member.get("supporter") or 0) > 0:
        b.append((f"支持者 {member.get('supporter')}", GOLD))
    if dl >= 1:
        b.append(("首次货运", GREEN))
    if km >= 500:
        b.append(("千里之行", GREEN))
    if km >= 5000:
        b.append(("万里长征", GREEN))
    if km >= 100000:
        b.append(("十万里公里", GREEN))
    if dl >= 100:
        b.append(("百单司机", GREEN))
    if int(member.get("longestKm") or 0) >= 1000:
        b.append(("长途司机", GREEN))
    if int(member.get("nightDeliveries") or 0) > 0:
        b.append(("夜班司机", GREEN))
    if int(member.get("cleanDeliveries") or 0) > 0:
        b.append(("无损货运", GREEN))
    if posts >= 1:
        b.append(("首次发帖", BLUE))
    if posts >= 100:
        b.append(("百帖写手", BLUE))
    if int(member.get("threads") or 0) > 0:
        b.append(("话题发起者", BLUE))
    if int(member.get("solutions") or 0) > 0:
        b.append(("有帮助", BLUE))
    if int(member.get("activeDays") or 0) >= 30:
        b.append(("常客", BLUE))
    if member.get("vtcMember"):
        b.append(("车队成员", (150, 200, 255)))
    if member.get("owner"):
        b.append(("公司老板", GOLD))
    if member.get("steam"):
        b.append(("Steam 绑定", (120, 170, 220)))
    if member.get("discord"):
        b.append(("Discord 绑定", (150, 150, 210)))
    for code in (member.get("awarded") or [])[:3]:
        label = {"bug_hunter": "捕虫者", "bug_slayer": "屠虫者"}.get(str(code), str(code))
        b.append((label, (200, 160, 255)))
    return b



ROLE_ZH = {
    "company director": "公司董事", "company manager": "公司经理", "director": "董事",
    "manager": "经理", "driver": "司机", "dispatcher": "调度", "recruiter": "招募",
    "member": "成员", "owner": "车主", "founder": "创始人", "staff": "职员",
}
CARGO_ZH = {
    "cement": "水泥", "corks": "软木", "medical equipment": "医疗设备", "live animals": "活体动物",
    "white phosphorus": "白磷", "halloween treats": "万圣节糖果", "potatoes": "土豆", "apples": "苹果",
    "logs": "原木", "wood": "木材", "steel": "钢材", "coal": "煤炭", "gravel": "砾石", "sand": "沙子",
    "fuel": "燃油", "diesel": "柴油", "petrol": "汽油", "chemicals": "化学品", "explosives": "炸药",
    "machinery": "机械", "cars": "汽车", "trucks": "卡车", "glass": "玻璃", "paper": "纸张",
    "bricks": "砖块", "tiles": "瓷砖", "furniture": "家具", "electronics": "电子产品",
    "clothing": "服装", "food": "食品", "milk": "牛奶", "meat": "肉类", "fish": "鱼类",
    "grain": "谷物", "wheat": "小麦", "barley": "大麦", "sugar": "糖", "salt": "盐",
    "fertilizer": "化肥", "pipes": "管道", "cables": "电缆", "containers": "集装箱",
    "pallets": "托盘", "beverages": "饮料", "beer": "啤酒", "wine": "葡萄酒", "toys": "玩具",
    "books": "书籍", "tyres": "轮胎", "tires": "轮胎", "plastic": "塑料", "concrete": "混凝土",
    "asphalt": "沥青", "cotton": "棉花", "wool": "羊毛", "seafood": "海鲜", "fruit": "水果",
}


def zh_role(v: Any) -> str:
    s = str(v or "").strip()
    return ROLE_ZH.get(s.lower(), s)


def zh_cargo(v: Any) -> str:
    s = str(v or "").strip()
    return CARGO_ZH.get(s.lower(), s)

def profile_card(member: dict, avatar: Optional[Image.Image],
                 cover: Optional[Image.Image] = None,
                 deliveries: Optional[list] = None,
                 recent: Optional[list] = None,
                 vtc: Optional[dict] = None,
                 today_km: Optional[float] = None) -> Image.Image:
    """玩家详情：论坛主页式长卡，重点在字号层级与留白。"""
    name = sanitize(member.get("displayName") or member.get("handle") or "—")
    role = str(member.get("roleName") or "")
    country = str(member.get("country") or "").upper()
    company = member.get("company")
    comp_name = comp_tag = ""
    if isinstance(company, dict):
        comp_name = sanitize(str(company.get("name") or ""))
        comp_tag = str(company.get("tag") or "")
    elif company:
        comp_name = sanitize(str(company))

    M = 24                      # 左右安全边距
    W = 760
    CW = W - M * 2              # 内容宽

    # ---------- 徽章换行预排版 ----------
    badges = _member_badges(member)
    fb = _font(12, False)
    rows_b: list[list[tuple[str, tuple]]] = [[]]
    used = 0.0
    shown = 0
    for label, color in badges:
        w = fb.getlength(label) / S + 22
        if used + w + 7 > CW and rows_b[-1]:
            if len(rows_b) >= 4:
                rows_b[-1].append((f"+{len(badges) - shown}", GRAY))
                break
            rows_b.append([])
            used = 0.0
        rows_b[-1].append((label, color))
        used += w + 7
        shown += 1
    n_brow = len([r for r in rows_b if r])
    badge_h = n_brow * 33

    dels = [d for d in (deliveries or [])][:5]
    posts = [p for p in (recent or [])][:3]

    # ---------- 版面 ----------
    bh = 200
    y_badge = bh + 100
    y_stats = y_badge + badge_h + 22
    stats_h = 96
    y_info_t = y_stats + stats_h + 34
    info_h = 8 * 34 + 18
    y_info = y_info_t + 28
    y_vtc = y_info + info_h + 16
    vtc_h = 118 if vtc else 92
    y_del_t = y_vtc + vtc_h + 34
    y_del = y_del_t + 28
    del_h = (len(dels) * 66) if dels else 30
    y_post_t = y_del + del_h + 32
    y_post = y_post_t + 28
    post_h = (len(posts) * 48) if posts else 30
    h = y_post + post_h + 46

    c = Canvas(W, h, GREEN, BLUE)

    # ---------- 封面 ----------
    if cover is not None:
        c.paste_rounded(cover, 0, 0, W, bh, 18)
    else:
        try:
            c.paste_rounded(default_cover(member, W, bh), 0, 0, W, bh, 18)
        except Exception:  # noqa: BLE001
            c.panel(0, 0, W, bh, 18, (26, 32, 39), (255, 255, 255, 22))
    # 底部渐隐进页面
    for i in range(0, 108):
        t = i / 107
        c.d.line([(0, (bh - 108 + i) * S), (W * S, (bh - 108 + i) * S)],
                 fill=(12, 16, 21, int(246 * (t ** 1.7))))
    # 左上角标签
    lab = "HAULMP 玩家详情"
    lw = c.text_w(lab, 11, True) + 24
    c.d.rounded_rectangle([M * S, 16 * S, (M + lw) * S, 44 * S], radius=10 * S, fill=(6, 9, 13, 170))
    c.text(M + 12, 24, lab, 11, (168, 208, 190), bold=True)
    # 右上角状态
    right = W - M
    if member.get("suspended"):
        right -= 74 + 8
        c.chip(right, 18, "已封禁", RED, (10, 14, 18, 215), 11.5, 12, 26)
    if country:
        c.chip(right - 58, 18, country, BLUE, (10, 14, 18, 215), 11.5, 12, 26)

    # ---------- 头像 + 姓名 ----------
    ad = 96
    ax, ay = M, bh - 52
    c.d.ellipse([(ax - 3) * S, (ay - 3) * S, (ax + ad + 3) * S, (ay + ad + 3) * S], fill=(14, 18, 23))
    c.d.ellipse([ax * S, ay * S, (ax + ad) * S, (ay + ad) * S], fill=(32, 38, 46))
    if avatar:
        c.img.paste(avatar, (ax * S, ay * S), avatar)

    nx = ax + ad + 22
    c.text(nx, bh + 22, name, 30, WHITE, bold=True, max_w=520)
    handle = "@" + str(member.get("handle") or "")
    c.text(nx, bh + 60, handle, 13.5, (150, 192, 234), max_w=260)
    x_role = nx + c.text_w(handle, 13.5) + 12
    if role:
        label = role if len(role) <= 26 else role[:25] + "…"
        x_role += c.chip(x_role, bh + 56, label, GOLD, (16, 20, 27, 220), 11.5, 11, 24) + 8
    on = bool(member.get("online"))
    c.chip(x_role, bh + 56, "● 在线" if on else "● 离线", GREEN if on else GRAY,
           (10, 14, 18, 200), 11.5, 11, 24)

    # ---------- 徽章 ----------
    y = y_badge
    for row in rows_b:
        if not row:
            continue
        x = M
        for label, color in row:
            w = c.chip(x, y, label, color, (255, 255, 255, 18), 12, 11, 26)
            x += w + 7
        y += 33

    # ---------- 四格数据 ----------
    stats = [
        ("历史里程", fmt_num(member.get("km")), "km", GREEN),
        ("累计时长", f"{(member.get('driving') or {}).get('hours') or 0:.1f}", "小时", WHITE),
        ("完成运输", fmt_num(member.get("deliveries")), "单", WHITE),
        ("最长单程", fmt_num(member.get("longestKm")), "km", AMBER),
    ]
    gap = 12
    tw = (CW - gap * 3) // 4
    for i, (k, v, unit, color) in enumerate(stats):
        x = M + i * (tw + gap)
        c.panel(x, y_stats, tw, stats_h, 14, PANEL_2, (255, 255, 255, 18))
        c.text(x + 16, y_stats + 14, k, 11.5, DIM)
        sz = 30 if len(v) <= 9 else 20
        c.text(x + 16, y_stats + 40, v, sz, color, bold=True, max_w=tw - 26)
        c.text(x + 16 + c.text_w(v, sz, True) + 5, y_stats + 62, unit, 11, GRAY)

    # ---------- 资料 ----------
    _section(c, M, y_info_t, "资料", BLUE, "共 16 项")
    colw = (CW - 12) // 2
    rows_l = [
        ("玩家编号", f"#{member.get('playerNo')}" if member.get("playerNo") else "—"),
        ("论坛编号", (str(member.get("id") or "")[:8] + "…") if member.get("id") else "—"),
        ("平台状态", " + ".join(s for s, ok in (("Steam", member.get("steam")), ("Discord", member.get("discord"))) if ok) or "未绑定"),
        ("所属分组", role or "成员"),
        ("注册时间", f"{fmt_time(member.get('memberSince'))} · {_days_since(member.get('memberSince'))} 天"),
        ("所属国家", country or "—"),
        ("今日里程", f"{fmt_num(today_km)} km" if today_km is not None else "—"),
        ("上次在线", fmt_time(member.get("lastSeen"))),
    ]
    rows_r = [
        ("赞助状态", "是" if int(member.get("supporter") or 0) > 0 else "否"),
        ("论坛贡献", f"{fmt_num(member.get('posts'))}帖 · {fmt_num(member.get('threads'))}主题 · {fmt_num(member.get('reputation'))}声望"),
        ("最长单程", f"{fmt_num(member.get('longestKm'))} km"),
        ("白班运输", f"{fmt_num(member.get('deliveries'))} 单"),
        ("夜班运输", f"{fmt_num(member.get('nightDeliveries'))} 单"),
        ("无损运输", f"{fmt_num(member.get('cleanDeliveries'))} 单"),
        ("官网状态", "在线" if member.get("online") else "离线"),
        ("封禁", "是" if member.get("suspended") else "否"),
    ]
    for col, rows in ((0, rows_l), (1, rows_r)):
        px = M + col * (colw + 12)
        c.panel(px, y_info, colw, info_h, 14, PANEL_2, (255, 255, 255, 16))
        for i, (k, v) in enumerate(rows):
            yy = y_info + 9 + i * 34
            c.text(px + 18, yy, k, 12.5, DIM)
            c.text(px + colw - 18, yy, sanitize(str(v)), 14, WHITE, bold=True, anchor="ra", max_w=colw - 130)
            if i < len(rows) - 1:
                c.d.line([(px + 18) * S, (yy + 30) * S, (px + colw - 18) * S, (yy + 30) * S],
                         fill=(32, 38, 45))

    # ---------- VTC ----------
    c.panel(M, y_vtc, CW, vtc_h, 14, PANEL_2, (255, 255, 255, 16))
    c.chip(M + 18, y_vtc + 14, "VTC 车队", GREEN, (0, 0, 0, 0), 11.5, 11, 24)
    c.text(M + 18, y_vtc + 44, comp_name or "未加入车队", 20, WHITE, bold=True, max_w=380)
    if comp_tag:
        c.text(W - M - 18, y_vtc + 20, comp_tag, 13, BLUE, anchor="ra")
    if vtc:
        role_v = sanitize(zh_role(vtc.get("role"))) or "成员"
        joined = fmt_time(vtc.get("joinedAt"))
        hist = f"{fmt_num(vtc.get('kmTotal'))} km · {fmt_num(vtc.get('deliveriesTotal'))} 单"
        last = fmt_time(vtc.get("lastDrive"))
        c.text(M + 18, y_vtc + 74, f"职位  {role_v}", 12.5, (206, 214, 224), bold=True, max_w=300)
        c.text(W - M - 18, y_vtc + 74, f"入职  {joined}", 12, GRAY, anchor="ra")
        c.text(M + 18, y_vtc + 94, f"历史  {hist}", 12, GRAY)
        c.text(W - M - 18, y_vtc + 94, f"最后驾驶  {last}", 12, GRAY, anchor="ra")
    else:
        c.text(W - M - 18, y_vtc + 50, f"{fmt_num(member.get('km'))} km · {fmt_num(member.get('deliveries'))} 单",
               12, GRAY, anchor="ra")

    # ---------- 最近运输 ----------
    _section(c, M, y_del_t, "最近运输", AMBER, f"最近 {len(dels)} 单" if dels else "")
    if not dels:
        c.text(M, y_del, "暂无运输记录", 12.5, DIM)
    for i, d in enumerate(dels):
        yy = y_del + i * 66
        c.panel(M, yy, CW, 60, 12, PANEL_2, (255, 255, 255, 16))
        route = f"{sanitize(str(d.get('origin') or '—'))} → {sanitize(str(d.get('destination') or '—'))}"
        c.text(M + 18, yy + 10, route, 15, WHITE, bold=True, max_w=380)
        cargo = sanitize(zh_cargo(d.get("cargo")))
        c.text(M + 18, yy + 34, f"{cargo} · €{fmt_num(d.get('revenue'))}", 11.5, GRAY, max_w=380)
        ok = str(d.get("status")) == "delivered"
        dmg = float(d.get("damage") or 0) * 100
        c.text(W - M - 18, yy + 10, f"{fmt_num(d.get('km'))} 公里 · 货损 {dmg:.0f}%", 12, GRAY, anchor="ra")
        pill_w, pill_h = 62, 24
        pill_x, pill_y = W - M - 18 - pill_w, yy + 30
        c.d.rounded_rectangle([pill_x * S, pill_y * S, (pill_x + pill_w) * S, (pill_y + pill_h) * S],
                              radius=8 * S, fill=(18, 52, 42) if ok else (58, 24, 26))
        c.text(pill_x + pill_w / 2, pill_y + 6, "已完成" if ok else "已取消", 11,
               GREEN if ok else RED, True, anchor="ma")
        c.text(pill_x - 10, yy + 34, fmt_time(d.get("at")), 11.5, DIM, anchor="ra")

    # ---------- 最近发帖 ----------
    _section(c, M, y_post_t, "最近发帖", BLUE, f"最近 {len(posts)} 条" if posts else "")
    if not posts:
        c.text(M, y_post, "暂无发帖记录", 12.5, DIM)
    for i, p in enumerate(posts):
        yy = y_post + i * 48
        c.panel(M, yy, CW, 42, 11, PANEL_2, (255, 255, 255, 14))
        c.text(M + 16, yy + 12, sanitize(str(p.get("title") or "—")), 13.5, WHITE, max_w=440)
        t = fmt_time(p.get("createdAt"))
        dw = c.text_w(t, 11)
        c.text(W - M - 16, yy + 13, t, 11, DIM, anchor="ra")
        cat = sanitize(str(p.get("categoryName") or ""))
        if c.text_w(cat, 11) > 190:
            while cat and c.text_w(cat + "…", 11) > 190:
                cat = cat[:-1]
            cat += "…"
        c.text(W - M - 16 - dw - 12, yy + 13, cat, 11, DIM, anchor="ra")

    c.footer("HaulMP Forums · forum.haulmp.com")
    return c.img


def _section(c: "Canvas", x: int, y: int, title: str, color: tuple, hint: str = "") -> None:
    """统一的小节标题：竖色条 + 标题 + 右侧说明。"""
    c.d.rounded_rectangle([x * S, (y + 2) * S, (x + 4) * S, (y + 17) * S], radius=2 * S, fill=color)
    c.text(x + 14, y, title, 15, WHITE, bold=True)
    if hint:
        c.text(760 - 24, y + 3, hint, 11, DIM, anchor="ra")


def _days_since(iso: Any) -> int:
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return max(0, (datetime.now(timezone.utc) - dt).days)
    except Exception:  # noqa: BLE001
        return 0


def traffic_card(items: list[dict]) -> Image.Image:
    kinds = {
        "accident": ("事故", RED),
        "roadworks": ("施工", AMBER),
        "police": ("交警", (217, 217, 92)),
        "debris": ("障碍物", (154, 164, 173)),
        "checkpoint": ("检查站", (92, 157, 245)),
    }
    counts = {}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
    shown = items[:24]
    h = 128 + math.ceil(len(shown) / 2) * 38 + 48
    c = Canvas(760, h, RED, AMBER)
    c.header("HaulMP 实时路况", "TRAFFIC", f"全平台共 {len(items)} 处")
    x = 20
    for k in ["accident", "roadworks", "police", "debris", "checkpoint"]:
        if counts.get(k):
            label, color = kinds[k]
            x += c.chip(x, 84, f"{label} {counts[k]}", color, (0, 0, 0, 0), 11.5, 10, 24) + 6
    y0 = 120
    for i, it in enumerate(shown):
        col, row = i % 2, i // 2
        x, y = 20 + col * 366, y0 + row * 38
        label, color = kinds.get(it["kind"], ("其他", GRAY))
        c.panel(x, y, 352, 32, 10, PANEL_2, (255, 255, 255, 12))
        c.d.ellipse([x * S + 12 * S, y * S + 13 * S, x * S + 19 * S, y * S + 20 * S], fill=color)
        c.text(x + 26, y + 16, label, 12, color, bold=True, anchor="lm")
        c.text(x + 78, y + 16, it.get("city") or "未知区域", 12, WHITE, anchor="lm", max_w=170)
        c.text(x + 336, y + 16, it.get("remain_text") or "", 11, AMBER if (it.get("soon")) else DIM, anchor="rm")
    c.footer("数据实时更新 · 事故 / 施工 / 交警 / 障碍 / 检查站")
    return c.img


def locate_card(
    name: str,
    city: str,
    dist_km: Optional[float],
    speed: Optional[float],
    heading: str,
    bearing: Optional[float],
    x: float,
    z: float,
    nearby: list[dict],
) -> Image.Image:
    h = 620 + min(len(nearby), 6) * 34
    c = Canvas(740, h, GREEN, BLUE)
    c.header("HaulMP 实时定位", "LIVE", f"{name} · {city}")
    # 雷达
    cx, cy, r = 190, 300, 132
    c.d.ellipse([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], outline=(255, 255, 255, 30), width=1 * S)
    for k in (0.66, 0.33):
        c.d.ellipse([(cx - r * k) * S, (cy - r * k) * S, (cx + r * k) * S, (cy + r * k) * S],
                    outline=(255, 255, 255, 22), width=1 * S)
    c.d.line([(cx - r) * S, cy * S, (cx + r) * S, cy * S], fill=(255, 255, 255, 20), width=1 * S)
    c.d.line([cx * S, (cy - r) * S, cx * S, (cy + r) * S], fill=(255, 255, 255, 20), width=1 * S)
    c.d.ellipse([(cx - 5) * S, (cy - 5) * S, (cx + 5) * S, (cy + 5) * S], fill=GREEN)
    maxd = max([n["dist"] for n in nearby] + [1.0])
    for n in nearby[:8]:
        ang = math.atan2(n["dz"], n["dx"])
        rr = min(r * 0.92, (n["dist"] / maxd) * r * 0.9)
        px, py = cx + math.cos(ang) * rr, cy + math.sin(ang) * rr
        c.d.ellipse([(px - 4) * S, (py - 4) * S, (px + 4) * S, (py + 4) * S], fill=(156, 198, 240))
    c.text(cx, cy + r + 14, "玩家中心视角 · 蓝点为附近司机", 11, DIM, anchor="ma")
    # 数据块
    tiles = [
        ("速度", f"{speed:.0f} km/h" if speed is not None else "—"),
        ("朝向", f"{heading}" + (f" · {bearing:.0f}°" if bearing is not None else "")),
        ("坐标", f"X {x:.0f} · Z {z:.0f}"),
        ("距最近城市", f"{dist_km:.1f} km" if dist_km is not None else "—"),
    ]
    for i, (k, v) in enumerate(tiles):
        col, row = i % 2, i // 2
        xx, yy = 360 + col * 182, 118 + row * 76
        c.panel(xx, yy, 172, 66, 12, PANEL_2, (255, 255, 255, 16))
        c.text(xx + 12, yy + 10, k, 11, GRAY)
        c.text(xx + 12, yy + 30, v, 14, WHITE, bold=True, max_w=150)
    # 附近
    c.text(360, 280, "附近玩家", 13, GRAY, bold=True)
    if not nearby:
        c.text(360, 306, "附近 5 km 内没有其他玩家", 12, DIM)
    for i, n in enumerate(nearby[:6]):
        y = 304 + i * 34
        c.panel(360, y, 356, 28, 9, PANEL_2, (255, 255, 255, 12))
        c.text(372, y + 14, n["name"], 11.5, WHITE, anchor="lm", max_w=220)
        c.text(704, y + 14, f"{n['dist'] / 1000:.2f} km", 11.5, (156, 198, 240), anchor="rm")
    c.footer("位置来自 HaulMP 实时地图")
    return c.img


def price_card(title: str, subtitle: str, items: list[dict], accent: tuple = BLUE) -> Image.Image:
    h = 118 + len(items) * 40 + 56
    c = Canvas(760, h, accent, GREEN)
    c.header(title, "STEAM", subtitle)
    for i, it in enumerate(items):
        y = 108 + i * 40
        c.panel(20, y, 720, 34, 9, PANEL_2, (255, 255, 255, 12))
        nm = sanitize(str(it.get("name") or ""))
        has_pct = bool(it.get("pct"))
        c.text(34, y + 17, nm, 12.5, (220, 228, 236), anchor="lm", max_w=470 if has_pct else 590)
        if has_pct:
            c.chip(516, y + 6, f"-{it['pct']}%", GREEN, (0, 0, 0, 0), 10.5, 6, 20)
        price = str(it.get("fin") or "—")
        c.text(726, y + 17, price, 12.5, GOLD, bold=True, anchor="rm")
    c.footer("价格来自 Steam 国区 · 以商店页面为准")
    return c.img


def bundle_card(groups: list[tuple[str, list[dict]]]) -> Image.Image:
    total = sum(min(len(g[1]), 8) for g in groups)
    h = 120 + total * 52 + len(groups) * 40 + 40
    c = Canvas(760, h, GOLD, AMBER)
    c.header("Steam 捆绑包价格", "BUNDLES", "国区现价 · 折扣实时同步")
    y = 96
    for label, items in groups:
        c.text(22, y, label, 13.5, WHITE, bold=True)
        y += 26
        if not items:
            c.text(24, y, "暂无捆绑包数据", 12, DIM)
            y += 32
            continue
        for it in items[:8]:
            c.panel(20, y, 720, 46, 10, PANEL_2, (255, 255, 255, 12))
            c.text(34, y + 14, it["name"], 13, WHITE, bold=True, max_w=520)
            sub = " · ".join(x for x in [
                str(it.get("count") and f"含 {it['count']} 项") if it.get("count") else "",
                f"原价 {it['orig']}" if it.get("orig") else "",
            ] if x)
            c.text(34, y + 32, sub or "捆绑包", 11, DIM)
            if it.get("pct"):
                c.chip(600, y + 12, f"-{it['pct']}%", GREEN, (0, 0, 0, 0), 10.5, 7, 22)
            c.text(724, y + 22, it["fin"], 14, GOLD, bold=True, anchor="rm")
            y += 52
        y += 12
    c.footer("Steam 国区 · 价格以商店为准")
    return c.img


def notice_card(title: str, message: str, accent: tuple = GOLD, brand: str = "NOTICE") -> Image.Image:
    lines = max(1, len(wrap_text(message, _font(13, False), 600 * S)))
    h = 128 + lines * 24 + 46
    c = Canvas(660, h, accent, accent)
    c.header(title, brand)
    y = c.wrap(28, 82, message, 13, GRAY, 600, 24)
    c.footer()
    return c.img


def error_card(message: str, hint: str = "") -> Image.Image:
    body = message + ("\n" + hint if hint else "")
    lines = max(1, len(wrap_text(body, _font(13, False), 600 * S)))
    h = 136 + lines * 24 + 40
    c = Canvas(660, h, RED, RED)
    c.header("查询失败", "ERROR")
    c.wrap(28, 88, body, 13, (220, 180, 180), 600, 24)
    c.footer("换个指令或稍后重试")
    return c.img


def render_status_placeholder(message: str) -> Image.Image:
    return notice_card("数据构建中", message, BLUE, "BUILDING")


# ---------------- 地图卡片 ----------------
def _paste_map(c: Canvas, im: Image.Image, x: float, y: float, w: float, h: float, radius: int = 16):
    im2 = im.resize((w * S, h * S), Image.LANCZOS)
    mask = Image.new("L", (w * S, h * S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w * S, h * S], radius=radius * S, fill=255)
    c.img.paste(im2, (x * S, y * S), mask)
    c.d.rounded_rectangle(
        [x * S, y * S, (x + w) * S, (y + h) * S],
        radius=radius * S,
        outline=(255, 255, 255, 46),
        width=1 * S,
    )


def locate_map_card(map_img: Image.Image, info: dict, nearby: list[dict]) -> Image.Image:
    rows = min(len(nearby), 6)
    h = 470 + 144 + 40 + (rows if rows else 1) * 32 + 52
    c = Canvas(800, h, GREEN, BLUE)
    c.header("HaulMP 实时定位", "LIVE", f"{info['name']} · {info['city']}")
    _paste_map(c, map_img, 20, 70, 760, 380, 16)
    c.chip(32, 82, "实时位置", GREEN, (8, 12, 18, 210), 11.5, 11, 24)
    c.text(772, 94, time.strftime("%H:%M:%S"), 11.5, WHITE, anchor="ra")
    tiles = [
        ("速度", f"{info['speed']:.0f} km/h" if info.get("speed") is not None else "—"),
        ("朝向", f"{info['heading']}" + (f" · {info['bearing']:.0f}°" if info.get("bearing") is not None else "")),
        ("游戏坐标", f"X {info['x']:.0f} · Z {info['z']:.0f}"),
        ("距最近城市", f"{info['dist_km']:.1f} km" if info.get("dist_km") is not None else "—"),
    ]
    for i, (k, v) in enumerate(tiles):
        col, row = i % 2, i // 2
        x, y = 20 + col * 386, 464 + row * 70
        c.panel(x, y, 374, 62, 12, PANEL_2, (255, 255, 255, 16))
        c.text(x + 14, y + 10, k, 11, GRAY)
        c.text(x + 14, y + 30, v, 15, WHITE, bold=True, max_w=345)
    y0 = 608
    c.text(22, y0, "附近玩家", 13, GRAY, bold=True)
    c.text(778, y0 + 2, f"{len(nearby)} 人 · 5 km 内", 11, DIM, anchor="ra")
    if not nearby:
        c.text(24, y0 + 28, "附近 5 km 内暂时没有其他司机", 12, DIM)
    for i, n in enumerate(nearby[:6]):
        y = y0 + 26 + i * 32
        c.panel(20, y, 760, 28, 9, PANEL_2, (255, 255, 255, 12))
        c.text(34, y + 14, n["name"], 11.5, WHITE, anchor="lm", max_w=520)
        c.text(766, y + 14, f"{n['dist'] / 1000:.2f} km", 11.5, (156, 198, 240), anchor="rm")
    c.footer("位置来自 HaulMP 实时地图")
    return c.img


def traffic_map_card(map_img: Image.Image, items: list[dict]) -> Image.Image:
    kinds = {
        "accident": ("事故", RED),
        "roadworks": ("施工", AMBER),
        "police": ("交警", (217, 217, 92)),
        "debris": ("障碍物", (154, 164, 173)),
        "checkpoint": ("检查站", (92, 157, 245)),
    }
    counts = {}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
    c = Canvas(800, 652, RED, AMBER)
    c.header("HaulMP 实时路况", "TRAFFIC", f"全平台 {len(items)} 处事件 · 欧洲概览")
    _paste_map(c, map_img, 20, 70, 760, 460, 16)
    c.chip(32, 82, "实时", RED, (8, 12, 18, 220), 11.5, 11, 24)
    x = 20
    for k in ["accident", "roadworks", "police", "debris", "checkpoint"]:
        if counts.get(k):
            label, color = kinds[k]
            x += c.chip(x, 546, f"{label} {counts[k]}", color, (0, 0, 0, 0), 11.5, 10, 24) + 6
    c.text(22, 584, "红=事故 · 橙=施工 · 黄=交警 · 灰=障碍 · 蓝=检查站", 11, DIM)
    c.text(778, 584, "详细列表发送「路况H」", 11, DIM, anchor="ra")
    c.footer("数据实时更新 · HaulMP 地图")
    return c.img


def footprint_card(map_img: Image.Image, name: str, label: str, stats: dict) -> Image.Image:
    c = Canvas(800, 700, GREEN, BLUE)
    c.header("HaulMP 足迹轨迹", "FOOTPRINT", f"{name} · {label}")
    _paste_map(c, map_img, 20, 70, 760, 440, 16)
    c.chip(32, 82, f"{stats['count']} 个轨迹点", GREEN, (8, 12, 18, 215), 11.5, 11, 24)
    tiles = [
        ("行驶里程（估算）", f"{stats['km']:.0f} km"),
        ("覆盖时长", f"{stats['minutes'] // 60}h {stats['minutes'] % 60}m"),
        ("行驶时长", f"{stats['moving_min'] // 60}h {stats['moving_min'] % 60}m"),
        ("最高速度", f"{stats['max_speed']:.0f} km/h"),
    ]
    for i, (k, v) in enumerate(tiles):
        col = i % 4
        x, y = 20 + col * 193, 524
        c.panel(x, y, 181, 62, 12, PANEL_2, (255, 255, 255, 16))
        c.text(x + 12, y + 10, k, 10, GRAY)
        c.text(x + 12, y + 30, v, 14, WHITE, bold=True)
    c.text(22, 598, "轨迹由本机常驻采样生成（间隔数分钟），里程按速度积分估算", 11, DIM)
    c.text(22, 620, "支持 今天 / 昨天 / 三天 / 本周 / 本月 / 三月", 11, DIM)
    c.footer("HaulMP 实时地图 · 本地足迹库")
    return c.img


def company_card(company: dict, roster: list[dict]) -> Image.Image:
    desc = str(company.get("description") or "").strip()
    desc_lines = wrap_text(desc, _font(12, False), 700 * S)[:2] if desc else []
    rows = min(len(roster), 8)
    roster_top = 278 + len(desc_lines) * 20
    h = roster_top + rows * 34 + 70
    c = Canvas(780, h, GOLD, AMBER)
    c.header("HaulMP 车队信息", "VTC", f"[{company.get('tag') or '—'}]")
    c.text(28, 82, str(company.get("name") or "—"), 26, WHITE, bold=True, max_w=600)
    c.chip(700, 84, "招募中" if company.get("recruiting") else "未招人",
           GREEN if company.get("recruiting") else GRAY, (0, 0, 0, 0), 11.5, 10, 24)
    c.text(28, 116, f"[{company.get('tag') or '—'}] · {company.get('country') or '—'}", 13, (156, 198, 240))
    stats = dict(company.get("stats") or {})
    if not stats:
        # 接口不返回汇总时，用成员名单现算
        stats = {
            "drivers": len(roster),
            "km30": sum(float(m.get("km30") or 0) for m in roster),
            "deliveries30": sum(float(m.get("deliveries30") or 0) for m in roster),
            "kmTotal": sum(float(m.get("kmTotal") or 0) for m in roster),
            "deliveriesTotal": sum(float(m.get("deliveriesTotal") or 0) for m in roster),
        }
    tiles = [
        ("司机", fmt_num(stats.get("drivers") or len(roster))),
        ("近30天里程", fmt_num(stats.get("km30") or 0) + " km"),
        ("近30天货单", fmt_num(stats.get("deliveries30") or 0)),
        ("总里程", fmt_num(stats.get("kmTotal") or 0) + " km"),
    ]
    for i, (k, v) in enumerate(tiles):
        x = 20 + i * 190
        c.panel(x, 148, 178, 64, 12, PANEL_2, (255, 255, 255, 16))
        c.text(x + 12, 158, k, 10.5, GRAY)
        c.text(x + 12, 180, v, 16, WHITE, bold=True, max_w=160)
    owner = (company.get("owner") or {}).get("handle") or "—"
    c.text(22, 224, f"队长：@{owner}", 12, GRAY)
    y = 248
    for line in desc_lines:
        c.text(22, y, line, 12, (190, 198, 206), max_w=720)
        y += 20
    if len(wrap_text(desc, _font(12, False), 700 * S)) > 2:
        c.text(22, y, "…", 12, DIM)
        y += 20
    y += 6
    c.text(22, y, "成员里程", 12.5, GRAY, bold=True)
    y += 24
    for m in roster[:rows]:
        drv = m.get("driver") or {}
        c.panel(20, y, 740, 28, 9, PANEL_2, (255, 255, 255, 12))
        c.text(34, y + 14, sanitize(drv.get("displayName") or drv.get("handle") or "—"), 11.5, WHITE,
               anchor="lm", max_w=330)
        c.text(370, y + 14, str(m.get("role") or ""), 10.5, DIM, anchor="lm", max_w=200)
        c.text(744, y + 14, fmt_num(m.get("kmTotal")) + " km", 11.5, GOLD, anchor="rm")
        y += 34
    c.footer("HaulMP VTC · vtc.haulmp.com")
    return c.img


def bind_list_card(title: str, items: list[dict], subtitle: str = "") -> Image.Image:
    h = 150 + max(1, len(items)) * 56 + 46
    c = Canvas(680, h, BLUE, GREEN)
    c.header(title, "ACCOUNT", subtitle)
    if not items:
        c.text(28, 96, "还没有绑定论坛账号", 14, GRAY)
        c.text(28, 124, "发送「绑定H 你的论坛ID」添加", 12, DIM)
    for i, it in enumerate(items):
        y = 92 + i * 56
        c.panel(20, y, 640, 48, 11, PANEL_2, (255, 255, 255, 14))
        c.text(36, y + 13, it.get("handle") or "—", 14, WHITE, bold=True, max_w=380)
        c.text(36, y + 32, it.get("displayName") or "", 11, GRAY, max_w=380)
        if it.get("primary"):
            c.chip(560, y + 13, "主账号", GREEN, (0, 0, 0, 0), 11, 9, 22)
        c.text(636, y + 24, f"#{i + 1}", 12, DIM, anchor="rm")
    c.footer("绑定后可用于排行榜与资料查询")
    return c.img


def my_mile_card(name: str, mine: Optional[dict], total: int, at: float) -> Image.Image:
    c = Canvas(660, 380, GOLD, AMBER)
    c.header("我的里程排名", "MY RANK", f"全站 {fmt_num(total)} 名司机 · 更新 {fmt_time(at)}")
    if mine and mine.get("rank"):
        c.text(34, 92, "精确名次", 12, GRAY)
        c.text(34, 112, "#" + str(mine["rank"]), 52, GOLD, bold=True)
        c.text(34, 192, name, 16, WHITE, bold=True, max_w=590)
        c.divider(34, 224, 592)
        c.text(34, 242, "累计里程", 12, GRAY)
        c.text(34, 262, fmt_num(mine.get("km")) + " km", 30, WHITE, bold=True)
        c.text(34, 316, f"超过全站 {max(0, 100 - mine['rank'] / max(1, total) * 100):.1f}% 的司机", 11.5, DIM)
    else:
        c.text(34, 100, "未收录", 30, GOLD, bold=True)
        c.text(34, 146, name, 15, WHITE, bold=True)
        c.text(34, 178, "昵称未出现在排行榜缓存中，可稍后重试或检查论坛ID", 11.5, GRAY)
    c.footer("排行榜缓存每 12 小时更新")
    return c.img


def today_mile_card(name: str, stats: dict, label: str = "今天") -> Image.Image:
    c = Canvas(680, 340, GREEN, BLUE)
    c.header("行驶里程", "TODAY", f"{name} · {label}")
    km = float(stats.get("km") or 0)
    c.text(34, 96, "本段里程（估算）", 12, GRAY)
    c.text(34, 114, f"{km:,.0f}", 46, WHITE, bold=True)
    c.text(34 + c.text_w(f"{km:,.0f}", 46, True) + 8, 144, "km", 14, GRAY)
    c.divider(34, 184, 612)
    tiles = [
        ("轨迹点", str(stats.get("count") or 0)),
        ("覆盖时长", f"{int(stats.get('minutes') or 0) // 60}h {int(stats.get('minutes') or 0) % 60}m"),
        ("行驶时长", f"{int(stats.get('moving_min') or 0) // 60}h {int(stats.get('moving_min') or 0) % 60}m"),
        ("最高速度", f"{float(stats.get('max_speed') or 0):.0f} km/h"),
    ]
    for i, (k, v) in enumerate(tiles):
        x = 34 + (i % 2) * 312
        y = 200 + (i // 2) * 52
        c.text(x, y, k, 10.5, GRAY)
        c.text(x, y + 18, v, 15, WHITE, bold=True)
    c.footer("里程按采样速度积分估算 · 仅供娱乐")
    return c.img


def about_card() -> Image.Image:
    c = Canvas(720, 420, GREEN, BLUE)
    c.header("HMP查询机器人", "ABOUT", "HaulMP 平台 QQ 官方机器人")
    lines = [
        "全部回复均为图片卡片，不刷屏、不返回纯文本。",
        "支持群聊 @、私聊、频道 @三种场景。",
        "数据来源：forum.haulmp.com / map.haulmp.com / haulmp.com / Steam。",
        "足迹功能依赖本机常驻采样，机器人需保持运行。",
        "指令末尾 H 可省略，例如「服务器h」「查询h westor」。",
    ]
    y = 92
    for line in lines:
        c.d.ellipse([28 * S, (y + 6) * S, 34 * S, (y + 12) * S], fill=GREEN)
        y = c.wrap(44, y, line, 12.5, GRAY, 630, 22) + 12
    c.text(28, 330, "反馈：直接 @机器人 发送「菜单」", 11.5, DIM)
    c.footer("HMP查询机器人 · 顶配版")
    return c.img



def hub_card(sections: list) -> Image.Image:
    """插件总览卡：sections = [(插件名, 版本, 主题色, 副标题, [(指令, 说明), ...]), ...]"""
    cols = 2
    item_h = 58
    blocks = []
    for name, ver, color, subtitle, items in sections:
        blocks.append((name, ver, color, subtitle, list(items), math.ceil(len(items) / cols)))
    h = 92 + sum(34 + rows * item_h + 18 for _n, _v, _c, _s, _i, rows in blocks) + 46
    c = Canvas(760, h, GREEN, BLUE)
    c.header("桃雾查询姬 · 插件总览", "HELP", "发「菜单」回到这里 · 共 %d 个插件" % len(blocks))
    y = 92
    for name, ver, color, subtitle, items, rows in blocks:
        c.accent_bar(20, y + 3, 18, 4, color)
        c.text(34, y, name, 15.5, WHITE, bold=True)
        x = 34 + c.text_w(name, 15.5, True) + 10
        c.chip(x, y - 2, str(ver), color, size=10.5, pad=8, h=21)
        c.text(c.w - 20, y + 2, subtitle, 11, DIM, anchor="ra")
        y += 34
        for i, (cmd, desc) in enumerate(items):
            col, row = i % cols, i // cols
            px = 20 + col * 364
            py = y + row * item_h
            c.panel(px, py, 356, 50, 12, PANEL_2, (255, 255, 255, 12))
            c.text(px + 14, py + 9, cmd, 13.5, WHITE, bold=True, max_w=330)
            c.text(px + 14, py + 29, desc, 10.8, GRAY, max_w=330)
        y += rows * item_h + 18
    c.footer("HELP / 菜单 = 总览 · 带 H 前缀看 HaulMP 完整 15 条")
    return c.img


# =============== 统一卡片套件（黑绿分块 · 与 TMP 一致） ===============
def _kit_tiles_h(tiles):
    return 96 if tiles else 0


def _kit_secs_h(secs):
    return sum(48 + len(r) * 32 + 12 for (_t, _c, r) in (secs or []))


def _kit_items_h(items):
    return (46 + len(items) * 36 + 12) if items else 0


def _kit_card(w, title, sub="", pill=None, tiles=None, sections=None, items=None,
              items_title="", accent=GREEN):
    tiles = tiles or []
    sections = sections or []
    items = items or []
    h = 108 + _kit_tiles_h(tiles) + _kit_secs_h(sections) + _kit_items_h(items) + 58
    c = Canvas(w, h, accent, BLUE)
    c.header(title, pill[0] if pill else "HAULMP", sub)
    y = 88

    if tiles:
        n = len(tiles)
        gap = 10
        tw = (w - 40 - gap * (n - 1)) / n
        for i, (val, unit, cap, col) in enumerate(tiles):
            x = 20 + i * (tw + gap)
            c.panel(x, y, tw, 84, 12, PANEL_2)
            num = str(val)
            c.text(x + 14, y + 12, num, 21, col, bold=True, max_w=tw - 26)
            if unit:
                c.text(x + 18 + c.text_w(num, 21, True), y + 30, unit, 10, GRAY)
            c.text(x + 14, y + 56, cap, 10.5, GRAY)
        y += 96

    if items:
        c.panel(20, y, w - 40, 46 + len(items) * 36, 12, PANEL_2)
        c.text(34, y + 12, items_title or "列表", 12, WHITE, bold=True)
        yy = y + 42
        for (left, right, col) in items:
            c.text(34, yy, str(left)[:26], 12.5, col, max_w=(w - 170))
            if right:
                c.text(w - 34, yy, str(right)[:22], 11, GRAY, anchor="ra")
            yy += 36
        y += 46 + len(items) * 36 + 12

    for (sec_title, sec_col, rows) in sections:
        hh = 48 + len(rows) * 32
        c.panel(20, y, w - 40, hh, 12, PANEL_2)
        c.accent_bar(30, y + 14, 18, 3, sec_col)
        c.text(40, y + 10, sec_title, 12, sec_col, bold=True)
        yy = y + 40
        for (lab, val, col) in rows:
            c.text(34, yy, str(lab)[:16], 11.5, GRAY)
            c.text(w - 34, yy, str(val)[:40], 11.5, col, anchor="ra")
            yy += 32
        y += hh + 12

    c.footer()
    return c.img


def registry_card(total: Optional[int], cn: Optional[int]) -> Image.Image:
    return _kit_card(700, "HaulMP 注册统计", "全量精确统计 · 每天随缓存更新", ("REGISTRY", BLUE),
                     [(fmt_num(total) if total else "—", "人", "全站注册", BLUE),
                      (fmt_num(cn) if cn is not None else "统计中", "人", "中国区注册", GREEN if cn else DIM)],
                     [("说明", BLUE, [("口径", "论坛注册总数 / 资料国家 = CN", GRAY),
                                     ("更新", "随排行榜缓存每日刷新", GRAY)])])


def version_card(client: dict, ets2: str, ats: str) -> Image.Image:
    notes = str(client.get("notes") or "")
    mm = re.search(r"HaulMP\s+([\d.]+)", notes, re.I)
    big = (mm.group(1).rstrip(".") if mm else (("v%s" % client.get("version")) if client.get("version") is not None else "—"))
    clean = re.sub(r"HaulMP\s+[\d.]+,?\s*", "", notes).strip()
    return _kit_card(720, "HaulMP 版本信息", "客户端与游戏版本实时同步", ("VERSION", BLUE),
                     [(big, "HaulMP", "客户端版本", BLUE),
                      (ets2 or "—", "", "ETS2 游戏", GREEN),
                      (ats or "—", "", "ATS 游戏", GREEN),
                      (fmt_bytes(client.get("bytes")), "", "包体大小", GRAY)],
                     [("客户端", BLUE, [("构建号", "v%s" % client.get("version"), WHITE),
                                     ("发布时间", fmt_time(client.get("publishedAt")), GRAY),
                                     ("更新说明", (clean[:38] or "—"), GRAY)])])


def notice_card(title: str, message: str, accent: tuple = GOLD, brand: str = "NOTICE") -> Image.Image:
    lines = max(1, len(wrap_text(message, _font(12.5, False), 600 * S)))
    h = 100 + lines * 22 + 50
    c = Canvas(660, h, accent, accent)
    c.header(title, brand)
    c.wrap(24, 66, message, 12.5, GRAY, 612, 22)
    c.footer()
    return c.img


def error_card(message: str, hint: str = "") -> Image.Image:
    body = message + ("\n" + hint if hint else "")
    lines = max(1, len(wrap_text(body, _font(12.5, False), 600 * S)))
    h = 100 + lines * 22 + 50
    c = Canvas(660, h, RED, RED)
    c.header("查询失败", "ERROR")
    c.wrap(24, 66, body, 12.5, (222, 176, 176), 612, 22)
    c.footer("换个指令或稍后重试")
    return c.img
