"""足迹采集：按固定间隔采样 HaulMP 实时地图，落地 SQLite，供轨迹图使用。"""
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import time
from typing import Optional

log = logging.getLogger("hmp.track")


class FootTracker:
    def __init__(self, db_path: str, interval: int = 150, days: int = 4):
        self.path = db_path
        self.interval = max(60, int(interval))
        self.days = max(1, int(days))
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS pts (name TEXT, ts INTEGER, x REAL, z REAL, speed REAL, h REAL)"
        )
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_pts_name_ts ON pts(name, ts)")
        self.db.commit()
        self.samples = 0
        self.players_last = 0
        self.last_at = 0

    async def run(self, api):
        while True:
            try:
                live = await api.live()
                players = live.get("players") or []
                now = int(time.time())
                rows = [
                    (str(p.get("name") or ""), now, float(p.get("x") or 0), float(p.get("z") or 0),
                     float(p.get("speed") or 0), float(p.get("h") or 0))
                    for p in players if p.get("name")
                ]
                if rows:
                    self.db.executemany("INSERT INTO pts VALUES (?,?,?,?,?,?)", rows)
                    self.db.commit()
                    self.samples += 1
                    self.players_last = len(rows)
                    self.last_at = now
                    if self.samples % 40 == 0:
                        self.db.execute("DELETE FROM pts WHERE ts < ?", (now - self.days * 86400,))
                        self.db.commit()
                log.info("足迹采样 %d 名玩家（累计 %d 次）", len(rows), self.samples)
            except Exception as e:  # noqa: BLE001
                log.warning("足迹采样失败：%s", e)
            await asyncio.sleep(self.interval)

    # ---------- 查询 ----------
    def names(self, keyword: str) -> list[str]:
        q = "%" + keyword + "%"
        try:
            rows = self.db.execute(
                "SELECT name, MAX(ts) m FROM pts WHERE name LIKE ? GROUP BY name ORDER BY m DESC LIMIT 10",
                (q,),
            ).fetchall()
            return [r[0] for r in rows]
        except Exception:  # noqa: BLE001
            return []

    def points(self, name: str, since: int, until: Optional[int] = None) -> list[dict]:
        until = until or int(time.time()) + 1
        rows = self.db.execute(
            "SELECT ts, x, z, speed, h FROM pts WHERE name = ? AND ts BETWEEN ? AND ? ORDER BY ts",
            (name, since, until),
        ).fetchall()
        out = []
        for ts, x, z, speed, h in rows:
            out.append({"ts": ts, "x": x, "z": z, "speed": speed, "h": h})
        return out

    def resolve(self, keyword: str) -> Optional[str]:
        """精确优先，其次模糊，返回库中最匹配的玩家名。"""
        try:
            row = self.db.execute(
                "SELECT name FROM pts WHERE LOWER(name)=LOWER(?) ORDER BY ts DESC LIMIT 1", (keyword,)
            ).fetchone()
            if row:
                return row[0]
        except Exception:  # noqa: BLE001
            pass
        cands = self.names(keyword)
        return cands[0] if cands else None


def day_start(ts: Optional[float] = None, offset_days: int = 0) -> int:
    """本地 0 点时间戳（东八区）。"""
    ts = ts or time.time()
    lt = time.localtime(ts)
    base = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    return int(base) + offset_days * 86400


def summarize(points: list[dict]) -> dict:
    if not points:
        return {"count": 0, "km": 0.0, "minutes": 0, "max_speed": 0.0, "moving_min": 0}
    km = 0.0
    moving = 0
    max_speed = 0.0
    for i in range(1, len(points)):
        dt = points[i]["ts"] - points[i - 1]["ts"]
        if dt <= 0 or dt > 900:
            continue
        sp = max(0.0, float(points[i - 1]["speed"] or 0))
        km += sp * dt / 3600.0
        if sp > 5:
            moving += dt
        max_speed = max(max_speed, sp)
    return {
        "count": len(points),
        "km": km,
        "minutes": int((points[-1]["ts"] - points[0]["ts"]) // 60),
        "max_speed": max_speed,
        "moving_min": int(moving // 60),
    }
