# -*- coding: utf-8 -*-
"""记录每局排位的胜点（LP）变化。

拳头的接口只给"当前 LP"，不提供"这一局加了多少分"，所以只能自己盯：
后台每 10 秒读一次 /lol-ranked/v1/current-ranked-stats，发现某个队列的
LP 变了，就把差值记到"最近一局还没记过的同队列对局"头上。

关键前提：对局进行中 LP 不会变，所以只要对局结束时助手在跑，prev 快照
就是准的。助手没开的时候打的局，补不回来（Seraphine 也一样）。

重开 / 挂机保护 / 掉线判负但扣分豁免 → LP 不变 → 记 0，前端不显示。
"""
from __future__ import annotations

import json
import os
import threading
import time

from .lcu import discover

POLL_INTERVAL = 10.0        # 轮询间隔（秒）
ATTACH_DELAY = 3.0          # LP 变了之后等战绩接口刷出来
ATTACH_TRIES = 6            # 最多重试几次找 gameId
MAX_GAMES = 400             # 本地最多留多少条
MAX_GAME_AGE = 3 * 3600     # 只认最近 3 小时内的对局，防止把 LP 变动错记到旧局上

# 队列 -> 战绩接口里的 queueId
QUEUE_OF = {
    "RANKED_SOLO_5x5": 420,
    "RANKED_FLEX_SR": 440,
}
QUEUE_NAME = {v: k for k, v in QUEUE_OF.items()}

TIER_ORDER = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM",
              "EMERALD", "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER"]
DIV_ORDER = {"IV": 0, "III": 1, "II": 2, "I": 3}


def _rank_score(tier: str, div: str) -> int:
    t = TIER_ORDER.index(tier) if tier in TIER_ORDER else -1
    return t * 10 + DIV_ORDER.get(div, 0)


class LPTracker:
    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        self._games: dict[str, dict] = {}     # gameId -> 记录
        self._prev: dict[str, dict] = {}      # queue -> 上一次快照
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pending: list[dict] = []        # 待关联 gameId 的变化
        self._load()

    # ------------------------------------------------------------ 持久化

    def _load(self) -> None:
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d.get("games"), dict):
                self._games = d["games"]
            if isinstance(d.get("prev"), dict):
                self._prev = d["prev"]
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        data = {"games": self._games, "prev": self._prev}
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self._path)
        except OSError:
            pass

    # ------------------------------------------------------------ 查询

    def get(self, game_id) -> dict | None:
        with self._lock:
            return self._games.get(str(game_id))

    def count(self) -> int:
        with self._lock:
            return len(self._games)

    # ------------------------------------------------------------ 采集

    def _read_ranked(self, client) -> dict:
        """返回 {queue: {tier, division, lp}}，只保留有段位的队列。"""
        raw = client.ranked() or {}
        qmap = raw.get("queueMap") if isinstance(raw, dict) else None
        out = {}
        if not isinstance(qmap, dict):
            return out
        for q, v in qmap.items():
            if q not in QUEUE_OF or not isinstance(v, dict):
                continue
            if not v.get("tier"):
                continue
            out[q] = {
                "tier": v.get("tier") or "",
                "division": v.get("division") or "",
                "lp": int(v.get("leaguePoints") or 0),
                "wins": int(v.get("wins") or 0),
                "losses": int(v.get("losses") or 0),
            }
        return out

    def _tick(self) -> None:
        client, _ = discover()
        if not client:
            return
        cur = self._read_ranked(client)
        if not cur:
            return

        changed = []
        with self._lock:
            for q, now in cur.items():
                old = self._prev.get(q)
                if old is None:
                    continue  # 首次看到这个队列，只做基线，不算变化
                if now["lp"] == old["lp"] and now["tier"] == old["tier"] \
                        and now["division"] == old["division"]:
                    continue
                # 段位变了：小段之间 LP 会跨 100 结转，能算准；大段之间
                # （比如钻石一 -> 大师）结转规则不稳，只给标签不给数字
                tier_changed = now["tier"] != old["tier"]
                div_changed = now["division"] != old["division"]
                promo = tier_changed or div_changed
                delta = now["lp"] - old["lp"]
                label = ""
                if promo:
                    up = _rank_score(now["tier"], now["division"]) > \
                        _rank_score(old["tier"], old["division"])
                    label = "晋级" if up else "降级"
                    if tier_changed:
                        delta = None
                    else:
                        delta = now["lp"] - old["lp"] + (100 if up else -100)
                changed.append({
                    "q": q,
                    "delta": delta,
                    "promo": promo,
                    "label": label,
                    "tier": now["tier"],
                    "division": now["division"],
                    "lp": now["lp"],
                    "before": old,
                })
            # 先更新 prev，避免同一变化被重复捕获
            self._prev = cur
            self._pending.extend(changed)
            self._save()

        for c in changed:
            self._attach(client, c)

    def _attach(self, client, change: dict) -> None:
        """给一次 LP 变化找对应的 gameId。"""
        qid = QUEUE_OF.get(change["q"])
        me = client.me() or {}
        puuid = me.get("puuid")
        if not puuid or not qid:
            return

        for attempt in range(ATTACH_TRIES):
            if attempt:
                time.sleep(ATTACH_DELAY)
            try:
                data = client.matches(puuid, 0, 6)
            except Exception:
                continue
            games = ((data or {}).get("games") or {}).get("games") or []
            now_ms = time.time() * 1000
            for g in games[:6]:
                if g.get("queueId") != qid:
                    continue
                gid = str(g.get("gameId") or "")
                if not gid:
                    continue
                # 太久以前的局不认，避免 LP 因别的原因变动时错记到旧局
                created = g.get("gameCreation") or 0
                if created and now_ms - created > MAX_GAME_AGE * 1000:
                    continue
                with self._lock:
                    if gid in self._games:
                        continue
                    self._games[gid] = {
                        "q": change["q"],
                        "delta": change["delta"],
                        "promo": change["promo"],
                        "label": change.get("label") or "",
                        "tier": change["tier"],
                        "division": change["division"],
                        "lp": change["lp"],
                        "at": int(time.time()),
                    }
                    self._trim()
                    self._save()
                    if change in self._pending:
                        self._pending.remove(change)
                return

    def _trim(self) -> None:
        if len(self._games) <= MAX_GAMES:
            return
        keep = sorted(self._games.items(), key=lambda kv: kv[1].get("at", 0), reverse=True)
        self._games = dict(keep[:MAX_GAMES])

    # ------------------------------------------------------------ 生命周期

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                pass
            self._stop.wait(POLL_INTERVAL)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="lp-tracker")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
