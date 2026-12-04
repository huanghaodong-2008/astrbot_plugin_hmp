"""地图渲染：高德瓦片（中文注记）+ 暗色化 + 标记/轨迹绘制。"""
from __future__ import annotations

import asyncio
import io
import math
import os
import random
from typing import Optional

import aiohttp
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

TILE = 256
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HaulMPBot/1.0"
ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services"
AMAP = "https://webrd0{sub}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}"


def lonlat_to_px(lon: float, lat: float, z: int) -> tuple[float, float]:
    n = 2 ** z
    x = (lon + 180.0) / 360.0 * n * TILE
    rad = math.radians(lat)
    y = (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0 * n * TILE
    return x, y


def px_to_lonlat(x: float, y: float, z: int) -> tuple[float, float]:
    n = 2 ** z
    lon = x / (n * TILE) * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi - 2.0 * math.pi * y / (n * TILE))))
    return lon, lat


class MapRenderer:
    def __init__(self, tile_dir: str):
        self.dir = tile_dir
        os.makedirs(tile_dir, exist_ok=True)
        self._session: Optional[aiohttp.ClientSession] = None
        self._mem: dict[tuple, Image.Image] = {}

    async def _sess(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=15),
                headers={"User-Agent": UA, "Referer": "https://map.haulmp.com/"},
            )
        return self._session

    def _path(self, z: int, x: int, y: int, layer: str = "base") -> str:
        return os.path.join(self.dir, layer, str(z), str(x), f"{y}.png")

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    async def _fetch(self, url: str, path: str) -> Optional[bytes]:
        try:
            s = await self._sess()
            async with s.get(url) as r:
                if r.status != 200:
                    return None
                data = await r.read()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
            return data
        except Exception:  # noqa: BLE001
            return None

    async def tile(self, z: int, x: int, y: int, layer: str = "base") -> Optional[Image.Image]:
        key = (layer, z, x, y)
        if key in self._mem:
            return self._mem[key]
        path = self._path(z, x, y, layer)
        data: Optional[bytes] = None
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except Exception:  # noqa: BLE001
                data = None
        if data is None:
            for attempt in range(2):
                if layer == "base":
                    url = f"{ESRI}/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}"
                else:
                    url = f"{ESRI}/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}"
                data = await self._fetch(url, path)
                if data is not None:
                    break
                await asyncio.sleep(0.6 * (attempt + 1))
            if data is None and layer == "base" and z <= 9:
                data = await self._fetch(AMAP.format(sub=random.choice([1, 2, 3, 4]), x=x, y=y, z=z), path)
        if not data:
            if layer == "base":
                # 最后兜底：用上一级瓦片放大填补，避免出现整块空白
                return await self._parent_tile(z, x, y)
            return None
        try:
            im = Image.open(__import__("io").BytesIO(data))
            im = im.convert("RGBA") if layer == "ref" else im.convert("RGB")
            self._mem[key] = im
            if len(self._mem) > 800:
                self._mem.clear()
            return im
        except Exception:  # noqa: BLE001
            if layer == "base":
                return await self._parent_tile(z, x, y)
            return None

    async def _parent_tile(self, z: int, x: int, y: int, depth: int = 3) -> Optional[Image.Image]:
        """取 z-1 层对应区域的 128px 子块并放大 2 倍。"""
        for d in range(1, depth + 1):
            pz = z - d
            if pz < 3:
                return None
            factor = 2 ** d
            px, py = x // factor, y // factor
            parent = await self.tile(pz, px, py, "base")
            if parent is None:
                continue
            even = TILE // factor
            cx, cy = (x % factor) * even, (y % factor) * even
            crop = parent.crop((cx, cy, cx + even, cy + even)).resize((TILE, TILE), Image.BICUBIC)
            return crop
        return None

    async def render(
        self,
        center_lon: float,
        center_lat: float,
        zoom: int,
        width: int,
        height: int,
        dark: bool = True,
    ) -> tuple[Image.Image, callable]:
        """返回 (地图图, 投影函数(lon,lat)->图内像素坐标)。"""
        cx, cy = lonlat_to_px(center_lon, center_lat, zoom)
        left, top = cx - width / 2, cy - height / 2
        tx0, ty0 = int(math.floor(left / TILE)), int(math.floor(top / TILE))
        tx1, ty1 = int(math.floor((left + width) / TILE)), int(math.floor((top + height) / TILE))
        sem = asyncio.Semaphore(8)

        async def one(x, y):
            async with sem:
                base = await self.tile(zoom, x, y, "base")
                ref = await self.tile(zoom, x, y, "ref")
                return x, y, base, ref

        tasks = [one(x, y) for x in range(tx0, tx1 + 1) for y in range(ty0, ty1 + 1)]
        results = await asyncio.gather(*tasks)

        cw, ch = (tx1 - tx0 + 1) * TILE, (ty1 - ty0 + 1) * TILE
        canvas = Image.new("RGB", (cw, ch), (33, 38, 44))
        labels = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        for x, y, base, ref in results:
            ox, oy = (x - tx0) * TILE, (y - ty0) * TILE
            if base:
                canvas.paste(base.convert("RGB"), (ox, oy))
            if ref:
                # 注记层本来是深灰字，这里用 alpha 重新上色为浅色
                alpha = ref.getchannel("A")
                light = Image.new("RGBA", ref.size, (214, 224, 235, 255))
                light.putalpha(alpha)
                labels.alpha_composite(light, (ox, oy))
        canvas = canvas.convert("RGBA")
        canvas.alpha_composite(labels)
        canvas = canvas.convert("RGB")
        if dark:
            canvas = ImageEnhance.Brightness(canvas).enhance(0.98)
        off_x, off_y = int(left - tx0 * TILE), int(top - ty0 * TILE)
        crop = canvas.crop((off_x, off_y, off_x + width, off_y + height))
        origin = (tx0 * TILE, ty0 * TILE)

        def project(lon: float, lat: float) -> tuple[float, float]:
            px, py = lonlat_to_px(lon, lat, zoom)
            return px - origin[0] - off_x, py - origin[1] - off_y

        return crop, project


def darken(im: Image.Image) -> Image.Image:
    """高德亮色瓦片 -> 深色地图（保留中文注记清晰度）。"""
    im = ImageEnhance.Color(im).enhance(0.28)
    im = ImageEnhance.Brightness(im).enhance(0.62)
    im = ImageEnhance.Contrast(im).enhance(1.08)
    overlay = Image.new("RGB", im.size, (10, 16, 24))
    return Image.blend(im, overlay, 0.42)


def rounded_map(im: Image.Image, w: int, h: int, radius: int = 16) -> Image.Image:
    im = im.resize((w, h), Image.LANCZOS)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w, h], radius=radius, fill=255)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out


def draw_glow_dot(base: Image.Image, xy: tuple[float, float], color=(53, 192, 138), r: int = 6,
                  label: str = "") -> Image.Image:
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    x, y = xy
    d.ellipse([x - r * 2.6, y - r * 2.6, x + r * 2.6, y + r * 2.6], fill=color + (70,))
    layer = layer.filter(ImageFilter.GaussianBlur(6))
    base = Image.alpha_composite(base.convert("RGBA"), layer)
    d = ImageDraw.Draw(base)
    d.ellipse([x - r, y - r, x + r, y + r], fill=color + (255,), outline=(255, 255, 255, 220), width=1)
    if label:
        from PIL import ImageFont
        f = _map_font(11)
        tw = d.textlength(label, font=f)
        box = [x + r + 6, y - 10, x + r + 12 + tw, y + 10]
        d.rounded_rectangle(box, radius=4, fill=(8, 12, 18, 210), outline=color + (160,), width=1)
        d.text((box[0] + 5, y), label, font=f, fill=(235, 242, 248, 255), anchor="lm")
    return base


_FONT: dict[int, ImageFont.FreeTypeFont] = {}


def _map_font(size: int):
    from PIL import ImageFont
    if size in _FONT:
        return _FONT[size]
    for p in (r"C:\Windows\Fonts\msyh.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"):
        if os.path.exists(p):
            try:
                f = ImageFont.truetype(p, size * 2)
                _FONT[size] = f
                return f
            except Exception:  # noqa: BLE001
                pass
    f = ImageFont.load_default()
    _FONT[size] = f
    return f


def draw_track(base: Image.Image, pts: list[tuple[float, float]], color=(53, 192, 138), width: int = 3) -> Image.Image:
    if len(pts) < 2:
        return base
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for i in range(len(pts) - 1):
        d.line([pts[i], pts[i + 1]], fill=color + (255,), width=width)
    base = Image.alpha_composite(base.convert("RGBA"), layer)
    d = ImageDraw.Draw(base)
    for p, c, r in ((pts[0], (56, 189, 248), 5), (pts[-1], color, 6)):
        d.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=c + (255,), outline=(255, 255, 255, 230))
    return base


# ===================== ETS2 游戏地图瓦片（ets_tiles） =====================
# 坐标系就是游戏世界坐标（x, z），与 TruckersMP 实时接口下发的 x/z 完全一致，
# 不需要经纬度换算。参数取自官方导出脚本的 TileMapInfo。
ETS_TILE = 512
ETS_BG = (18, 20, 26)
ETS_HOST = "https://ets_tiles.114512.xyz/20260903/{layer}/Tiles/{z}/{x}/{y}.png"
ETS_LAYERS: dict[str, dict] = {
    "ets": {
        "minx": -113177.313, "miny": -122648.086, "maxx": 97925.625, "maxy": 88454.85,
        "layer": "tmp-ets",
    },
    "ets_yellow": {
        "minx": -113177.313, "miny": -122648.086, "maxx": 97925.625, "maxy": 88454.85,
        "layer": "tmp-ets-yellow",
    },
    "promods": {
        "minx": -135110.156, "miny": -197653.719, "maxx": 205684.1, "maxy": 143140.531,
        "layer": "tmp-promods",
    },
    "promods_yellow": {
        "minx": -135110.156, "miny": -197653.719, "maxx": 205684.1, "maxy": 143140.531,
        "layer": "tmp-promods-yellow",
    },
    "ats": {
        "minx": -120098.891, "miny": -79127.37, "maxx": 41144.0938, "maxy": 82115.62,
        "layer": "tmp-ats",
    },
}


class EtsMapRenderer:
    """按游戏世界坐标拉取 ETS2 地图瓦片（透明底 + 白色/金色道路）。"""

    def __init__(self, tile_dir: str, layer: str = "ets_yellow"):
        self.dir = tile_dir
        self.layer = layer if layer in ETS_LAYERS else "ets_yellow"
        os.makedirs(tile_dir, exist_ok=True)
        self._session: Optional[aiohttp.ClientSession] = None
        self._mem: dict[tuple, Image.Image] = {}

    def _conf(self, layer: Optional[str] = None) -> dict:
        return ETS_LAYERS[layer or self.layer]

    async def _sess(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=15),
                headers={"User-Agent": UA, "Referer": "https://ets_tiles.114512.xyz/"},
                connector=aiohttp.TCPConnector(ssl=False),
            )
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    def _path(self, layer: str, z: int, x: int, y: int) -> str:
        return os.path.join(self.dir, layer, str(z), str(x), "%d.png" % y)

    async def tile(self, z: int, x: int, y: int, layer: Optional[str] = None) -> Optional[Image.Image]:
        name = self._conf(layer)["layer"]
        key = (name, z, x, y)
        if key in self._mem:
            return self._mem[key]
        path = self._path(name, z, x, y)
        data: Optional[bytes] = None
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except Exception:  # noqa: BLE001
                data = None
        if data is None:
            try:
                s = await self._sess()
                url = ETS_HOST.format(layer=name, z=z, x=x, y=y)
                async with s.get(url) as r:
                    if r.status != 200:
                        return await self._parent(z, x, y, layer)
                    data = await r.read()
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(data)
            except Exception:  # noqa: BLE001
                return await self._parent(z, x, y, layer)
        try:
            im = Image.open(io.BytesIO(data)).convert("RGBA")
        except Exception:  # noqa: BLE001
            return await self._parent(z, x, y, layer)
        # 该层没有导出这块时的占位瓦片（纯灰条 / 全透明），退回父层放大
        alpha = im.getchannel("A")
        opaque = sum(1 for v in alpha.getdata() if v > 60)
        if opaque < 512 * 512 * 0.003:
            parent = await self._parent(z, x, y, layer)
            if parent is not None:
                self._mem[key] = parent
                return parent
        self._mem[key] = im
        if len(self._mem) > 400:
            self._mem.clear()
        return im

    async def _parent(self, z: int, x: int, y: int, layer: Optional[str], depth: int = 4) -> Optional[Image.Image]:
        """用上一级瓦片的对应子块放大填补空缺，避免高倍层级缺图时整块空白。"""
        for d in range(1, depth + 1):
            pz = z - d
            if pz < 2:
                return None
            f = 2 ** d
            parent = await self.tile(pz, x // f, y // f, layer)
            if parent is None:
                continue
            even = ETS_TILE // f
            cx, cy = (x % f) * even, (y % f) * even
            return parent.crop((cx, cy, cx + even, cy + even)).resize((ETS_TILE, ETS_TILE), Image.BICUBIC)
        return None

    def project_factory(self, conf: dict, zoom: int, ox: float, oy: float):
        span = max(conf["maxx"] - conf["minx"], conf["maxy"] - conf["miny"])
        factor = ETS_TILE / span
        scale = 2 ** zoom

        def project(x: float, z: float) -> tuple[float, float]:
            return ((x - conf["minx"]) * factor * scale - ox,
                    (z - conf["miny"]) * factor * scale - oy)

        return project

    async def render(self, cx: float, cz: float, zoom: int, width: int, height: int,
                     layer: Optional[str] = None) -> tuple[Image.Image, callable]:
        """以世界坐标 (cx, cz) 为中心渲染 width×height 的透明底瓦片图。"""
        conf = self._conf(layer)
        span = max(conf["maxx"] - conf["minx"], conf["maxy"] - conf["miny"])
        factor = ETS_TILE / span
        scale = 2 ** zoom
        fx = (cx - conf["minx"]) * factor * scale
        fy = (cz - conf["miny"]) * factor * scale
        left, top = fx - width / 2, fy - height / 2
        tx0, ty0 = int(math.floor(left / ETS_TILE)), int(math.floor(top / ETS_TILE))
        tx1, ty1 = int(math.floor((left + width) / ETS_TILE)), int(math.floor((top + height) / ETS_TILE))
        cw, ch = (tx1 - tx0 + 1) * ETS_TILE, (ty1 - ty0 + 1) * ETS_TILE
        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        sem = asyncio.Semaphore(8)

        async def one(x, y):
            async with sem:
                return x, y, await self.tile(zoom, x, y, layer)

        results = await asyncio.gather(*[one(x, y) for x in range(tx0, tx1 + 1) for y in range(ty0, ty1 + 1)])
        for x, y, im in results:
            if im is not None:
                canvas.alpha_composite(im, ((x - tx0) * ETS_TILE, (y - ty0) * ETS_TILE))
        off_x, off_y = int(left - tx0 * ETS_TILE), int(top - ty0 * ETS_TILE)
        crop = canvas.crop((off_x, off_y, off_x + width, off_y + height))
        origin = (tx0 * ETS_TILE, ty0 * ETS_TILE)
        return crop, self.project_factory(conf, zoom, origin[0] + off_x, origin[1] + off_y)

    def choose_zoom(self, xs: list[float], zs: list[float], width: int, height: int,
                    pad: float = 0.12, max_zoom: int = 8, min_zoom: int = 3,
                    layer: Optional[str] = None) -> tuple[float, float, int]:
        """让轨迹刚好铺满卡片时选层级。"""
        conf = self._conf(layer)
        span = max(conf["maxx"] - conf["minx"], conf["maxy"] - conf["miny"])
        if not xs:
            cx = (conf["minx"] + conf["maxx"]) / 2
            cz = (conf["miny"] + conf["maxy"]) / 2
            return cx, cz, max(min(4, max_zoom), min_zoom)
        cx, cz = (min(xs) + max(xs)) / 2, (min(zs) + max(zs)) / 2
        dx = max(max(xs) - min(xs), 1.0)
        dz = max(max(zs) - min(zs), 1.0)
        for z in range(max_zoom, min_zoom - 1, -1):
            scale = 2 ** z * ETS_TILE / span
            if dx * scale <= width * (1 - pad) and dz * scale <= height * (1 - pad):
                return cx, cz, z
        return cx, cz, min_zoom

    def whole(self, layer: Optional[str] = None) -> tuple[float, float, int]:
        """整张地图（z=0 正好一张瓦片，这里给 z=3 铺满常见卡片）。"""
        conf = self._conf(layer)
        return ((conf["minx"] + conf["maxx"]) / 2, (conf["miny"] + conf["maxy"]) / 2, 3)


def choose_zoom(lons: list[float], lats: list[float], width: int, height: int, pad: float = 0.12,
                max_zoom: int = 13) -> tuple[float, float, int]:
    if not lons:
        return 15.0, 52.0, 4
    min_lon, max_lon = min(lons), max(lons)
    min_lat, max_lat = min(lats), max(lats)
    clon, clat = (min_lon + max_lon) / 2, (min_lat + max_lat) / 2
    span_lon = max(max_lon - min_lon, 0.002)
    span_lat = max(max_lat - min_lat, 0.002)
    for z in range(max_zoom, 0, -1):
        px1, py1 = lonlat_to_px(clon - span_lon / 2, clat + span_lat / 2, z)
        px2, py2 = lonlat_to_px(clon + span_lon / 2, clat - span_lat / 2, z)
        if (px2 - px1) <= width * (1 - pad) and (py2 - py1) <= height * (1 - pad):
            return clon, clat, z
    return clon, clat, 1
