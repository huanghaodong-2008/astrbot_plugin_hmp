"""QQ 开放平台机器人：WebSocket 收事件，REST 发送（富媒体图片）。"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from io import BytesIO
from typing import Any, Awaitable, Callable, Optional

import aiohttp

log = logging.getLogger("hmp.qq")

TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
API_BASE = "https://api.sgroup.qq.com"


class QQBot:
    def __init__(self, appid: str, secret: str, intents: int, handler: Callable[..., Awaitable[Any]]):
        self.appid = str(appid)
        self.secret = secret
        self.intents = int(intents)
        self.handler = handler
        self.session: Optional[aiohttp.ClientSession] = None
        self.token = ""
        self.token_at = 0
        self.token_ttl = 0
        self.seq = 0
        self._seq_map: dict[str, int] = {}
        self._seen: dict[str, float] = {}
        self._send_lock = asyncio.Lock()
        self.connected = False

    # ---------------- 基础 ----------------
    async def _sess(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30),
                headers={"User-Agent": "HMPQueryBot/1.0"},
            )
        return self.session

    async def access_token(self, force: bool = False) -> str:
        if not force and self.token and time.time() < self.token_at + self.token_ttl - 120:
            return self.token
        s = await self._sess()
        async with s.post(TOKEN_URL, json={"appId": self.appid, "clientSecret": self.secret}) as r:
            d = await r.json()
        if not d.get("access_token"):
            raise RuntimeError(f"获取 access_token 失败: {d}")
        self.token = d["access_token"]
        self.token_ttl = int(d.get("expires_in") or 600)
        self.token_at = time.time()
        log.info("access_token 已刷新，有效期 %ss", self.token_ttl)
        return self.token

    async def api(self, method: str, path: str, **kw) -> dict:
        await self.access_token()
        s = await self._sess()
        headers = {"Authorization": f"QQBot {self.token}", "X-Union-Appid": self.appid}
        for attempt in range(2):
            async with s.request(method, API_BASE + path, headers=headers, **kw) as r:
                text = await r.text()
                if r.status in (401, 403) and attempt == 0:
                    await self.access_token(force=True)
                    headers["Authorization"] = f"QQBot {self.token}"
                    continue
                if r.status == 429:
                    log.warning("触发限流 %s %s", method, path)
                    await asyncio.sleep(2)
                    continue
                if r.status >= 400:
                    raise RuntimeError(f"API {r.status} {path}: {text[:300]}")
                try:
                    return json.loads(text) if text else {}
                except Exception:  # noqa: BLE001
                    return {"raw": text}

    # ---------------- WebSocket ----------------
    async def run(self):
        backoff = 1
        while True:
            try:
                await self._run_once()
                backoff = 1
            except Exception as e:  # noqa: BLE001
                log.warning("WS 断开：%s，%ss 后重连", e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(30, backoff * 2)

    async def _run_once(self):
        tok = await self.access_token()
        gw = await self.api("GET", "/gateway")
        url = gw.get("url") or "wss://api.sgroup.qq.com/websocket"
        s = await self._sess()
        async with s.ws_connect(url, heartbeat=None, max_msg_size=8 * 1024 * 1024) as ws:
            hello = await ws.receive(timeout=30)
            if hello.type != aiohttp.WSMsgType.TEXT:
                raise RuntimeError("网关未返回 hello")
            payload = json.loads(hello.data)
            interval = int((payload.get("d") or {}).get("heartbeat_interval") or 41000) / 1000
            await ws.send_json(
                {
                    "op": 2,
                    "d": {
                        "token": f"QQBot {tok}",
                        "intents": self.intents,
                        "shard": [0, 1],
                        "properties": {"$os": "windows", "$browser": "hmp-bot", "$device": "hmp-bot"},
                    },
                }
            )
            hb = asyncio.create_task(self._heartbeat(ws, interval))
            log.info("WebSocket 已连接，intents=%s", self.intents)
            try:
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        await self._on_payload(json.loads(msg.data))
                    elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        break
            finally:
                hb.cancel()
                self.connected = False
                log.warning("WebSocket 会话结束")

    async def _heartbeat(self, ws, interval: float):
        while not ws.closed:
            try:
                await ws.send_json({"op": 1, "d": None})
            except Exception:  # noqa: BLE001
                return
            await asyncio.sleep(interval)

    async def _on_payload(self, p: dict):
        op = p.get("op")
        t = p.get("t") or ""
        if op == 0 and t == "READY":
            self.connected = True
            log.info("机器人就绪：%s", (p.get("d") or {}).get("user"))
            return
        if op == 0 and t:
            d = p.get("d") or {}
            mid = d.get("id") or d.get("message_id") or ""
            if t == "GROUP_MESSAGE_CREATE" and mid:
                # 全量消息与 @ 消息可能同一条推两次，补一层群内去重
                mid += "|" + str(d.get("group_openid") or "") + "|" + str((d.get("author") or {}).get("member_openid") or "")
            if mid:
                if mid in self._seen:
                    return
                self._seen[mid] = time.time()
                if len(self._seen) > 500:
                    for k, v in list(self._seen.items()):
                        if time.time() - v > 600:
                            self._seen.pop(k, None)
            asyncio.create_task(self._dispatch(t, d))
            return
        if op in (7, 9):
            log.warning("服务端要求重连 op=%s", op)
            raise RuntimeError("server reconnect request")

    async def _dispatch(self, t: str, d: dict):
        scene = None
        if t == "GROUP_MESSAGE_CREATE":
            scene = "group"
            d["_full"] = True
        elif t == "GROUP_AT_MESSAGE_CREATE":
            scene = "group"
        elif t == "C2C_MESSAGE_CREATE":
            scene = "c2c"
        elif t == "AT_MESSAGE_CREATE":
            scene = "guild"
        elif t == "DIRECT_MESSAGE_CREATE":
            scene = "guild"
        if not scene:
            return
        try:
            await self.handler(self, scene, t, d)
        except Exception as e:  # noqa: BLE001
            log.exception("处理消息失败 %s: %s", t, e)

    # ---------------- 发送 ----------------
    async def _next_seq(self, msg_id: str) -> int:
        async with self._send_lock:
            n = self._seq_map.get(msg_id, 0) + 1
            self._seq_map[msg_id] = n
            if len(self._seq_map) > 500:
                for k in list(self._seq_map)[:200]:
                    self._seq_map.pop(k, None)
            return n

    async def _upload(self, path: str, data: bytes) -> dict:
        b64 = base64.b64encode(data).decode()
        return await self.api("POST", path, json={"file_type": 1, "file_data": b64, "srv_send_msg": False})

    async def send_image(self, scene: str, d: dict, path: str) -> bool:
        with open(path, "rb") as f:
            data = f.read()
        if len(data) > 4 * 1024 * 1024:
            from PIL import Image
            im = Image.open(path).convert("RGB")
            im.thumbnail((1600, 1600))
            buf = BytesIO()
            im.save(buf, "JPEG", quality=88, optimize=True)
            data = buf.getvalue()
        msg_id = d.get("id") or d.get("message_id") or ""
        if scene == "group":
            gid = d.get("group_openid") or d.get("group_id") or ""
            up = await self._upload(f"/v2/groups/{gid}/files", data)
            info = up.get("file_info") or ""
            if not info:
                raise RuntimeError(f"群富媒体上传未返回 file_info: {up}")
            body = {
                "content": "",
                "msg_type": 7,
                "media": {"file_info": info},
                "msg_id": msg_id,
                "msg_seq": await self._next_seq(msg_id),
            }
            await self.api("POST", f"/v2/groups/{gid}/messages", json=body)
            return True
        if scene == "c2c":
            uid = (d.get("author") or {}).get("user_openid") or d.get("user_openid") or ""
            up = await self._upload(f"/v2/users/{uid}/files", data)
            info = up.get("file_info") or ""
            if not info:
                raise RuntimeError(f"私聊富媒体上传未返回 file_info: {up}")
            body = {
                "content": "",
                "msg_type": 7,
                "media": {"file_info": info},
                "msg_id": msg_id,
                "msg_seq": await self._next_seq(msg_id),
            }
            await self.api("POST", f"/v2/users/{uid}/messages", json=body)
            return True
        if scene == "guild":
            cid = d.get("channel_id") or ""
            s = await self._sess()
            form = aiohttp.FormData()
            form.add_field("file_image", data, filename="card.png", content_type="image/png")
            await self.access_token()
            async with s.post(
                f"{API_BASE}/channels/{cid}/images",
                data=form,
                headers={"Authorization": f"QQBot {self.token}", "X-Union-Appid": self.appid},
            ) as r:
                up = await r.json()
            url = up.get("url") or ""
            if not url:
                raise RuntimeError(f"频道图片上传失败: {up}")
            body = {"content": "", "image": url}
            if msg_id:
                body["msg_id"] = msg_id
            await self.api("POST", f"/channels/{cid}/messages", json=body)
            return True
        raise RuntimeError(f"未知场景 {scene}")

    async def send_text(self, scene: str, d: dict, text: str) -> bool:
        """仅用于兜底（正常路径全部走图片）。"""
        msg_id = d.get("id") or ""
        if scene == "group":
            gid = d.get("group_openid") or ""
            await self.api("POST", f"/v2/groups/{gid}/messages",
                           json={"content": text[:600], "msg_id": msg_id,
                                 "msg_seq": await self._next_seq(msg_id)})
        elif scene == "c2c":
            uid = (d.get("author") or {}).get("user_openid") or ""
            await self.api("POST", f"/v2/users/{uid}/messages",
                           json={"content": text[:600], "msg_id": msg_id,
                                 "msg_seq": await self._next_seq(msg_id)})
        return True


def event_user(scene: str, d: dict) -> tuple[str, str]:
    """返回 (用户标识, 显示名)。群聊用 member_openid，私聊用 user_openid。"""
    author = d.get("author") or {}
    if scene == "group":
        uid = author.get("member_openid") or author.get("user_openid") or author.get("id") or ""
        name = author.get("username") or author.get("name") or "群友"
    elif scene == "c2c":
        uid = author.get("user_openid") or author.get("id") or ""
        name = author.get("username") or "私聊用户"
    else:
        uid = author.get("id") or ""
        name = author.get("username") or "频道用户"
    return str(uid), str(name)
