# -*- coding: utf-8 -*-
"""本地服务：只监听 127.0.0.1，只提供 GET 查询与本地设置锁定操作。"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from core import live, paths
from core.lcu import discover, is_admin
from core.lp_tracker import LPTracker
from core.settings_lock import SettingsLock
from core import social
from core import updater

# 游戏阶段中文名（用于顶部状态）
PHASE_LABEL = {
    "Lobby": "房间组队中", "Matchmaking": "匹配中", "ReadyCheck": "匹配确认",
    "ChampSelect": "英雄选择", "GameStart": "正在进入游戏", "InProgress": "游戏中",
    "EndOfGame": "游戏结束", "PostGame": "结算中", "WaitingForStats": "等待结算",
    "PreEndOfGame": "即将结束", "None": "空闲",
}

# 匹配/选人阶段的双方战绩缓存：同一个 gameId 只查一次，避免 2.5 秒轮询把客户端打爆
# 队列 ID -> 清晰模式名（mode=CLASSIC 无法区分单双/灵活，必须按 queueId）
QUEUE_NAME = {
    420: "单双排位", 440: "灵活排位", 430: "匹配模式", 450: "极地大乱斗",
    490: "匹配模式", 2400: "海克斯大乱斗", 2500: "斗魂竞技场",
    700: "斗魂竞技场", 720: "斗魂竞技场", 1750: "斗魂竞技场", 1760: "斗魂竞技场",
    1020: "无限火力", 1900: "无限火力",
    2000: "无限火力", 2010: "无限火力", 2020: "无限火力",
    3140: "训练模式", 830: "训练模式",
}
# gameMode 英文兜底翻译（queueId 未命中时用）
MODE_FALLBACK = {
    "PRACTICETOOL": "训练模式", "CLASSIC": "匹配模式", "ARAM": "极地大乱斗",
    "URF": "无限火力", "NEXUSBLITZ": "符文之地传奇", "CHERRY": "斗魂竞技场",
    "KIWI": "海克斯大乱斗", "TUTORIAL": "新手教程", "NONE": "自定义",
}

# 分路排序：上单 → 打野 → 中单 → 下路 → 辅助（选人/对局里按分路排，不再按楼层）
_POS_ORDER = {"top": 0, "jungle": 1, "middle": 2, "bottom": 3, "utility": 4}
_POLL_INTERVAL = 0.5          # 后台监控线程轮询 LCU 的间隔（秒）
_RECENT_GAMES = 40            # 战绩矩阵每列拉取的近期场数：界面会按「隐藏模式」筛选，多拉一些筛选后仍够铺满一列
# 选人锁定的英雄记录：puuid / summonerId -> championId。
# 选人时写入，进游戏后继续沿用（头像固定为英雄头像），回到房间或新开房间才清空。
_CHAMP_LOCK = {"gid": None, "map": {}}
# 单个玩家的资料+近 8 场（按 summonerId 缓存）。
# 没有它时每次重建都要为 10 个人各拉 10 多次 LCU 接口，界面会卡住好几秒。
_PLAYER_CACHE: dict = {}
_PLAYER_TTL = 120
# 刚结束的对局：(gameId, 时间)。对局结束时会清空玩家缓存，回到结算页/房间立刻重拉战绩；
# 若这局还没出现在战绩列表里（LCU / SGP 尚未同步），该玩家缓存只保留 5 秒，自动重试直到出现。
_PENDING_GAME = None
_PENDING_GAME_TTL = 5
_PENDING_GAME_MAX = 180

# ---------------- 房间自动踢人（仅自己是房主时生效）

AUTOKICK_DEFAULTS = {
    "enabled": False,
    "tier": "EMERALD",       # 段位阈值（含）：达到或高于该段位就踢出
    "division": "III",
    "queue": "solo",         # 参考队列：solo 单双 / flex 灵活 / max 两者取较高
    "whitelist": [],         # 白名单：名字#tag / 名字 / puuid，忽略大小写
}
_TIER_SCORE = {"IRON": 0, "BRONZE": 1, "SILVER": 2, "GOLD": 3, "PLATINUM": 4,
               "EMERALD": 5, "DIAMOND": 6, "MASTER": 7, "GRANDMASTER": 8, "CHALLENGER": 9}
_DIV_SCORE = {"IV": 0, "III": 1, "II": 2, "I": 3}
# 运行时状态：最近踢人记录 / 每个 puuid 的尝试次数 / 当前是否房主、是否在房间
_AUTOKICK = {"log": [], "tries": {}, "last_kick": 0.0,
             "leader": False, "in_lobby": False, "active": False}


def _norm_autokick(v) -> dict:
    """把配置整理成固定结构，非法值回落到默认。"""
    out = dict(AUTOKICK_DEFAULTS)
    out["whitelist"] = []
    if isinstance(v, dict):
        out["enabled"] = bool(v.get("enabled"))
        t = str(v.get("tier") or "").upper()
        if t in _TIER_SCORE:
            out["tier"] = t
        d = str(v.get("division") or "").upper()
        if d in _DIV_SCORE:
            out["division"] = d
        q = str(v.get("queue") or "solo").lower()
        if q in ("solo", "flex", "max"):
            out["queue"] = q
        wl = v.get("whitelist")
        if isinstance(wl, list):
            seen = set()
            rows = []
            for x in wl:
                s = str(x or "").strip()
                if s and s.lower() not in seen:
                    seen.add(s.lower())
                    rows.append(s)
            out["whitelist"] = rows[:200]
    return out


def _rank_score(tier, division):
    """段位折算成可比较的分数：大段 * 4 + 小段（王者/宗师/大师不分小段）。"""
    t = _TIER_SCORE.get(str(tier or "").upper())
    if t is None:
        return None
    d = 3 if t >= 7 else _DIV_SCORE.get(str(division or "").upper(), 0)
    return t * 4 + d


# ---------------- 自动操作（接受对局 / 预选 / 自动 ban / 倒计时锁定）

AUTO_ACTIONS_DEFAULTS = {
    "acceptEnabled": False,     # 自动接受对局（匹配确认）
    "acceptDelay": 1.0,         # 出现匹配确认后延迟多少秒再接受
    "pickEnabled": False,       # 自动预选英雄（仅召唤师峡谷）
    "pickDelay": 1.0,           # 进入选人后延迟多少秒再预选
    "pickChampions": [],        # 预选英雄列表（按顺序取第一个可用的）
    "lockEnabled": False,       # 选人倒计时快结束时自动锁定（仅召唤师峡谷）
    "lockBefore": 2.0,          # 回合剩余多少秒时锁定
    "banEnabled": False,        # 自动禁用（ban）英雄（仅召唤师峡谷）
    "banDelay": 1.0,            # 轮到自己 ban 后延迟多少秒再 ban
    "banChampions": [],         # 禁用英雄列表（按顺序取第一个可用的）
    "honorEnabled": False,      # 自动点赞队友（结算阶段）
    "honorPositions": ["top", "jungle", "middle", "bottom", "utility"],  # 点赞哪些位置
    "playAgainEnabled": False,  # 对局结束自动回房间（再来一局）
    "playAgainDelay": 3.0,      # 点赞结束后延迟多少秒回房间
    "streamerBypass": False,    # 实验性：尝试补全主播模式隐藏玩家身份（默认关）
}
# 点赞可选位置（与 LCU assignedPosition 一致）
HONOR_POSITIONS = ("top", "jungle", "middle", "bottom", "utility")
POS_CN = {"top": "上单", "jungle": "打野", "middle": "中单",
          "bottom": "下路", "utility": "辅助"}
# 结算/对局结束阶段
POST_GAME_PHASES = ("PreEndOfGame", "WaitingForStats", "EndOfGame")
# 运行时状态：当前阶段 / 各功能状态 / 最近操作记录 / 选人阶段临时记录
_AUTO = {
    "phase": "", "active": False,
    "state": {"accept": "", "pick": "", "lock": "", "ban": "",
              "honor": "", "playAgain": "", "streamer": ""},
    "log": [],
    "rc_since": None,       # 首次看到匹配确认的时间
    "cs_gid": None,         # 当前选人会话的 gameId
    "pick_at": None,        # 首次可预选的时间
    "ban_at": None,         # 首次轮到自己 ban 的时间
    "tried": {},            # 已尝试过的目标（避免每 0.5 秒重复发请求）
    "locked": False,        # 本局是否已自动锁定
    "lock_tries": 0,
    "pick_retry": None,     # 轮到自己选人时重置预选失败记录的标记
    # 预选 / 禁用发送后的确认状态：HTTP 2xx 不代表客户端一定生效，
    # 要等下一次会话快照里看到结果才算成功，否则重发或换候选。
    "pick_sent": None,      # 最近一次预选 PATCH 的候选英雄
    "pick_sent_at": 0.0,
    "ban_cand": None,       # 正在尝试禁用的候选英雄
    "ban_sent_at": 0.0,
    "ban_tries": 0,         # 同一候选已发送次数
    # 选人阶段记录：summonerId -> 分路（结算点赞按位置筛选要用）
    "cs_positions": {},
    "my_sid": 0,
    # 对局结束（点赞 / 自动回房间）运行时状态
    "post_phase": "",
    "post_gid": None,
    "post_since": None,
    "post_ballot_seen": False,
    "honored_ids": [],
    "honor_last_at": 0.0,
    "honor_done_at": None,
    "honor_done_logged": False,
    "play_again_at": None,
    "play_again_sent": False,
    "play_again_tries": 0,
    # 主播模式实验性补全：championName -> 玩家信息；streamer_on 为开关状态
    "streamer_on": False,
    "streamer_gid": None,
    "streamer_found": {},
    "streamer_probe_at": 0.0,
}


def _norm_delay(v, default, lo=0.0, hi=15.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        x = default
    return round(max(lo, min(hi, x)), 2)


def _norm_champ_ids(v) -> list:
    out = []
    if isinstance(v, list):
        for x in v:
            try:
                i = int(x)
            except (TypeError, ValueError):
                continue
            if i > 0 and i not in out:
                out.append(i)
    return out[:20]


def _norm_auto_actions(v) -> dict:
    """把自动操作配置整理成固定结构，非法值回落到默认（默认全部关闭）。"""
    out = dict(AUTO_ACTIONS_DEFAULTS)
    out["pickChampions"] = []
    out["banChampions"] = []
    if isinstance(v, dict):
        for k in ("acceptEnabled", "pickEnabled", "lockEnabled", "banEnabled",
                  "honorEnabled", "playAgainEnabled", "streamerBypass"):
            out[k] = bool(v.get(k))
        out["acceptDelay"] = _norm_delay(v.get("acceptDelay"), 1.0, 0.0, 8.0)
        out["pickDelay"] = _norm_delay(v.get("pickDelay"), 1.0, 0.0, 10.0)
        out["lockBefore"] = _norm_delay(v.get("lockBefore"), 2.0, 0.5, 10.0)
        out["banDelay"] = _norm_delay(v.get("banDelay"), 1.0, 0.0, 10.0)
        out["pickChampions"] = _norm_champ_ids(v.get("pickChampions"))
        out["banChampions"] = _norm_champ_ids(v.get("banChampions"))
        out["playAgainDelay"] = _norm_delay(v.get("playAgainDelay"), 3.0, 0.0, 30.0)
        hp = v.get("honorPositions")
        if isinstance(hp, list):
            wanted = {str(x).strip().lower() for x in hp}
            out["honorPositions"] = [p for p in HONOR_POSITIONS if p in wanted]
    return out


def _act_id(a) -> int | None:
    """LCU 选人动作的 id：新版本字段名是 id，旧文档叫 actionId；注意 0 是合法值（自定义征召的 ban）。"""
    if not isinstance(a, dict):
        return None
    v = a.get("id")
    if v is None:
        v = a.get("actionId")
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _auto_log(now: float, kind: str, text: str, ok: bool = True, code: int = 0) -> None:
    _AUTO["log"].insert(0, {"at": int(now), "kind": kind, "text": text,
                            "ok": bool(ok), "code": int(code or 0)})
    del _AUTO["log"][40:]


# 队列 -> (地图, 模式) 缓存：用来判断当前选人是不是召唤师峡谷（CLASSIC / 地图 11）
_QUEUE_INFO = {"at": 0.0, "map": {}}
_RIFT_FALLBACK_QUEUES = {400, 420, 430, 440, 490, 3100, 3110, 3120, 3130}


def _queue_info(client, qid):
    now = time.time()
    if not _QUEUE_INFO["map"] or now - _QUEUE_INFO["at"] > 3600:
        rows = client.get("/lol-game-queues/v1/queues") or []
        m = {}
        if isinstance(rows, list):
            for q in rows:
                if not isinstance(q, dict):
                    continue
                try:
                    qn = int(q.get("id"))
                except (TypeError, ValueError):
                    continue
                m[qn] = {"mapId": q.get("mapId"), "gameMode": q.get("gameMode"),
                         "name": q.get("name")}
        if m:
            _QUEUE_INFO.update(at=now, map=m)
    try:
        return _QUEUE_INFO["map"].get(int(qid)) if qid is not None else None
    except (TypeError, ValueError):
        return None


def _is_rift_select(client, cs, gd0=None) -> bool:
    """自动预选 / 禁用 / 锁定只适配召唤师峡谷（CLASSIC + 地图 11），
    极地大乱斗、海克斯大乱斗、斗魂竞技场等一律不生效。"""
    qid = (cs or {}).get("queueId")
    try:
        qid = int(qid) if qid is not None else None
    except (TypeError, ValueError):
        qid = None
    if qid is not None:
        info = _queue_info(client, qid)
        if info:
            return info.get("mapId") == 11 and str(info.get("gameMode") or "").upper() == "CLASSIC"
        gq = ((gd0 or {}).get("queue") or {}) if isinstance(gd0, dict) else {}
        if gq.get("mapId") is not None or gq.get("gameMode"):
            return (gq.get("mapId") == 11
                    and str(gq.get("gameMode") or "").upper() == "CLASSIC")
        return qid in _RIFT_FALLBACK_QUEUES
    gq = ((gd0 or {}).get("queue") or {}) if isinstance(gd0, dict) else {}
    return gq.get("mapId") == 11 and str(gq.get("gameMode") or "").upper() == "CLASSIC"


def _placeholder_row() -> dict:
    """还没拉到资料时先占位（界面显示「加载中…」），后台拉完下一轮自动替换。"""
    return {
        "puuid": "", "name": "", "tag": "", "profileIcon": 0, "profileIconPath": "",
        "level": 0, "xpPercent": 0,
        "ranks": {"solo": {"tier": "", "division": "", "lp": 0},
                  "flex": {"tier": "", "division": "", "lp": 0}},
        "seasonBest": {"solo": {"tier": "", "division": ""},
                       "flex": {"tier": "", "division": ""}},
        "championId": 0, "champion": "", "position": "", "tier": "", "division": "",
        "lp": 0, "kda": "", "ratio": "", "wins": 0, "total": 0, "games": [],
        "spell1Id": 0, "spell2Id": 0, "spells": [],
        "streamerHidden": False, "isBot": False,
        "loading": True,
    }


_RANK_CACHE: dict = {}          # ck -> (时间, 资料+段位+历史最高) 轻量缓存，先于战绩返回
_RANK_TTL = 120


def _rank_entry(q):
    """解析一条队列的当前段位 + 历史最高（本赛季最高 / 上赛季结束 / 上赛季最高）。

    返回 (当前段位, 历史最高段位)；当前未定级时 tier 为空，历史最高仍可能有值。
    """
    cur = {"tier": "", "division": "", "lp": 0}
    best = {"tier": "", "division": ""}
    if not isinstance(q, dict):
        return cur, best
    tier = q.get("tier")
    tier = "" if tier in (None, "NA") else tier
    div = q.get("division")
    div = "" if div in (None, "NA") else div
    cur = {"tier": tier or "", "division": div or "", "lp": q.get("leaguePoints") or 0}
    cands = []
    for t, d in ((tier, div),
                 (q.get("highestTier"), q.get("highestDivision")),
                 (q.get("previousSeasonEndTier"), q.get("previousSeasonEndDivision")),
                 (q.get("previousSeasonHighestTier"), q.get("previousSeasonHighestDivision"))):
        sc = _rank_score(t, d)
        if sc is not None:
            cands.append((sc, t, d))
    if cands:
        _, t, d = max(cands, key=lambda x: x[0])
        best = {"tier": t, "division": d}
    return cur, best


def _rank_pack(client, m: dict, now: float) -> dict:
    """只拉「资料 + 当前段位 + 历史最高段位」（2 个 GET，很快），单独缓存。

    战绩矩阵和自动踢人都先用这份数据，不用等 20 场战绩拉完。
    """
    sid = m.get("summonerId")
    puuid = m.get("puuid")
    ck = str(sid) if sid else (puuid or "")
    hit = _RANK_CACHE.get(ck) if ck else None
    if hit and now - hit[0] < _RANK_TTL:
        return dict(hit[1])
    info = client.summoner(sid) if sid else None
    if not isinstance(info, dict) and puuid:
        info = client.summoner_by_puuid(puuid)
    name = ""
    tag = ""
    icon_id = 0
    level = 0
    xp_pct = 0
    if isinstance(info, dict):
        name = info.get("gameName") or info.get("displayName") or ""
        tag = info.get("tagLine") or ""
        icon_id = info.get("profileIconId") or 0
        level = info.get("summonerLevel") or 0
        xp_pct = info.get("percentCompleteForNextLevel") or 0
        puuid = puuid or info.get("puuid")
    if not name:
        name = m.get("gameName") or m.get("summonerName") or m.get("displayName") or ""
        tag = tag or m.get("tagLine") or ""

    ranks = {"solo": {"tier": "", "division": "", "lp": 0},
             "flex": {"tier": "", "division": "", "lp": 0}}
    best = {"solo": {"tier": "", "division": ""}, "flex": {"tier": "", "division": ""}}
    if puuid:
        rk = client.get(f"/lol-ranked/v1/ranked-stats/{puuid}")
        qmap = (rk or {}).get("queueMap") or {} if isinstance(rk, dict) else {}
        ranks["solo"], best["solo"] = _rank_entry(
            qmap.get("RANKED_SOLO_5x5") or qmap.get("JADE_RANKED_SOLO_5x5"))
        ranks["flex"], best["flex"] = _rank_entry(qmap.get("RANKED_FLEX_SR"))
        # 顶层字段兜底（上赛季结束）
        if isinstance(rk, dict) and not best["solo"]["tier"]:
            t, d = rk.get("highestPreviousSeasonEndTier"), rk.get("highestPreviousSeasonEndDivision")
            if _rank_score(t, d) is not None:
                best["solo"] = {"tier": t, "division": d}
    primary = ranks["solo"] if ranks["solo"]["tier"] else ranks["flex"]
    data = {
        "puuid": puuid, "name": name, "tag": tag,
        "profileIcon": icon_id,
        "profileIconPath": (f"/lol-game-data/assets/v1/profile-icons/{icon_id}.jpg"
                            if icon_id else ""),
        "level": level, "xpPercent": xp_pct,
        "ranks": ranks, "seasonBest": best,
        "tier": primary["tier"], "division": primary["division"], "lp": primary["lp"],
    }
    if ck and (name or ranks["solo"]["tier"] or ranks["flex"]["tier"]
               or best["solo"]["tier"] or best["flex"]["tier"]):
        # 什么都没拉到时不要缓存，下一轮立刻重试
        if len(_RANK_CACHE) > 300:
            _RANK_CACHE.clear()
        _RANK_CACHE[ck] = (now, dict(data))
    return data


def _pack_player_row(client, m: dict, champ_map: dict, now: float) -> dict:
    """拉单个玩家的资料 + 段位 + 近 20 场（带缓存）。不含英雄/锁定等实时字段。"""
    global _PENDING_GAME
    sid = m.get("summonerId")
    puuid = m.get("puuid")
    ck = str(sid) if sid else (puuid or "")
    hit = _PLAYER_CACHE.get(ck) if ck else None
    if hit and now - hit[0] < _PLAYER_TTL:
        return dict(hit[1])
    # 资料/段位走轻量缓存（通常监控线程已经提前拉好了）
    base = _rank_pack(client, m, now)
    puuid = puuid or base.get("puuid")
    name = base.get("name") or ""
    tag = base.get("tag") or ""
    icon_id = base.get("profileIcon") or 0
    level = base.get("level") or 0
    xp_pct = base.get("xpPercent") or 0
    ranks = base.get("ranks") or {}
    season_best = base.get("seasonBest") or {}
    tier, division, lp = base.get("tier") or "", base.get("division") or "", base.get("lp") or 0

    # 近 N 场战绩（N=20，够铺满战绩矩阵的一整列）
    games = []
    if puuid:
        try:
            _m = _meta(client)
            spell_meta = _m.get("spells") or {}
            item_meta = _m.get("items") or {}
        except Exception:
            spell_meta = {}
            item_meta = {}
        try:
            rec = _recent_record(client, puuid, champ_map, _RECENT_GAMES, items=item_meta)
            for g in rec["games"]:
                qid = g.get("queueId") or 0
                cid = g.get("championId") or 0
                # 每一把的分路（只在大乱斗/斗魂等无分路模式或峡谷外地图隐藏）和召唤师技能
                gpos = g.get("position") or ""
                if g.get("mapId") != 11 or gpos not in ("top", "jungle", "middle", "bottom", "utility"):
                    gpos = ""
                gspells = [
                    {"id": s,
                     "name": (spell_meta.get(str(s)) or {}).get("name") or "",
                     "icon": (spell_meta.get(str(s)) or {}).get("icon") or ""}
                    for s in (g.get("spell1Id") or 0, g.get("spell2Id") or 0) if s
                ]
                games.append({
                    "gameId": g["gameId"],
                    "championId": cid,
                    "champion": g["champion"],
                    "championIcon": (f"/lol-game-data/assets/v1/champion-icons/{cid}.png"
                                     if cid > 0 else ""),
                    "mode": g["mode"],
                    "modeLabel": QUEUE_NAME.get(qid) or g["mode"] or "其他",
                    "queueId": qid,
                    "created": g["created"],
                    "kills": g["kills"], "deaths": g["deaths"], "assists": g["assists"],
                    "win": g["win"],
                    "remake": bool(g.get("remake")),
                    "position": gpos,
                    "spells": gspells,
                })
        except Exception:
            pass

    k = sum(x["kills"] for x in games)
    d = sum(x["deaths"] for x in games)
    a = sum(x["assists"] for x in games)
    wins = sum(1 for x in games if x["win"])
    # 近 10 把峡谷（匹配/排位等 CLASSIC 模式）的平均 KDA：(K+A)/D，保留 1 位小数
    rift = [x for x in games if (x.get("mode") or "") == "CLASSIC"][:10]
    kda10 = ""
    if rift:
        rk_ = sum(x["kills"] for x in rift)
        rd_ = sum(x["deaths"] for x in rift)
        ra_ = sum(x["assists"] for x in rift)
        kda10 = "%.1f" % ((rk_ + ra_) / max(1, rd_))
    row = {
        "puuid": puuid, "name": name, "tag": tag,
        "profileIcon": icon_id,
        "profileIconPath": (f"/lol-game-data/assets/v1/profile-icons/{icon_id}.jpg"
                            if icon_id else ""),
        "level": level, "xpPercent": xp_pct, "ranks": ranks,
        "seasonBest": season_best,
        "championId": 0, "champion": "", "position": "",
        "tier": tier, "division": division, "lp": lp,
        "kda": f"{k}/{d}/{a}" if games else "",
        "ratio": f"{(k + a) / d:.2f}" if d else (f"{k + a:.2f}" if games else ""),
        "kda10": kda10,
        "wins": wins, "total": len(games), "games": games,
        "spell1Id": 0, "spell2Id": 0, "spells": [],
        "loading": False,
    }
    if ck:
        if len(_PLAYER_CACHE) > 150:
            _PLAYER_CACHE.clear()
        ttl = _PLAYER_TTL
        pg = _PENDING_GAME
        if pg:
            try:
                pg_gid, pg_t = pg
                if now - pg_t > _PENDING_GAME_MAX:
                    _PENDING_GAME = None
                elif any(g.get("gameId") == pg_gid for g in games):
                    _PENDING_GAME = None      # 刚打完的那局已经出现了，恢复正常缓存
                else:
                    ttl = _PENDING_GAME_TTL    # 还没出现：5 秒后重拉
            except Exception:
                _PENDING_GAME = None
        # 用「提前过期」的方式让这条缓存只活 ttl 秒
        _PLAYER_CACHE[ck] = (now - (_PLAYER_TTL - ttl), dict(row))
    return row


class GameMonitor(threading.Thread):
    """后台常驻监控线程：持续轮询 LCU，维护「状态快照」和「战绩矩阵快照」。

    - 玩家资料/近期战绩走 _PLAYER_CACHE（120 秒），过期或新玩家都在线程池里慢慢拉，
      监控线程本身永远不等网络，也不会把旧数据当成新数据；
    - 阶段、房间成员、选中的英雄、是否锁定、分路位置每轮（0.5 秒）都从 LCU 现读现覆盖，
      选人时点英雄/换英雄/锁定/换分路都能立刻反映到界面；
    - 界面轮询的 /api/status 和 /api/lcu/pregame 只读内存快照，毫秒级返回。
    """

    def __init__(self):
        super().__init__(daemon=True, name="game-monitor")
        self._lock = threading.Lock()
        self._status = {
            "ok": True,
            "lcu": {"ok": False, "reason": "init", "port": None},
            "identity": {"name": "", "tag": "", "phase": "", "label": "未连接"},
        }
        self._pregame = {"ok": False, "reason": "当前没有可用的对局数据"}
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="pmon")
        self._inflight = set()
        self._failed = {}
        # 段位/名字走独立小线程池：只发 2 个 GET，不等 20 场战绩，进房 1 秒内就能判断踢人
        self._rank_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="rankmon")
        self._rank_inflight = set()
        self._rank_failed = {}
        self._last_rows = {}
        self._prev_phase = ""
        self._game_gid = None
        self._me = (0.0, {})
        self._champ_map = (0.0, {})

    # ---------- 给 HTTP 接口读的快照

    def status_snapshot(self) -> dict:
        with self._lock:
            return dict(self._status)

    def pregame_snapshot(self) -> dict:
        with self._lock:
            return self._pregame

    def tick_now(self):
        self._tick()

    def run(self):
        while True:
            t0 = time.time()
            try:
                self._tick()
            except Exception:
                pass
            dt = time.time() - t0
            time.sleep(max(0.05, _POLL_INTERVAL - dt))

    # ---------- 单轮轮询

    def _fetch(self, client, m: dict, ck: str):
        try:
            champ_map = self._champ_map[1] or client.champions()
            row = _pack_player_row(client, m, champ_map, time.time())
            self._last_rows[ck] = row
        except Exception:
            self._failed[ck] = time.time()
        finally:
            self._inflight.discard(ck)

    def _fetch_rank(self, client, m: dict, ck: str):
        """快速预取资料 + 段位（2 个 GET），让名字/段位/踢人判断不用等战绩。"""
        try:
            d = _rank_pack(client, m, time.time())
            got = (d.get("name")
                   or ((d.get("ranks") or {}).get("solo") or {}).get("tier")
                   or ((d.get("ranks") or {}).get("flex") or {}).get("tier")
                   or ((d.get("seasonBest") or {}).get("solo") or {}).get("tier")
                   or ((d.get("seasonBest") or {}).get("flex") or {}).get("tier"))
            if not got:
                self._rank_failed[ck] = time.time()   # 没拉到，3 秒后再试，别刷爆接口
        except Exception:
            self._rank_failed[ck] = time.time()
        finally:
            self._rank_inflight.discard(ck)

    def _note_phase(self, flow_phase: str, gid, now: float):
        """阶段变化处理：离开对局（InProgress / GameStart / Reconnect）时清掉战绩缓存，
        这样回到结算页 / 房间的第一时间就会重新拉取，刚打完的那一局能立刻出现。
        """
        global _PENDING_GAME
        in_game = flow_phase in ("InProgress", "GameStart", "Reconnect")
        if in_game:
            if gid:
                self._game_gid = gid
        elif self._prev_phase in ("InProgress", "GameStart", "Reconnect"):
            _PLAYER_CACHE.clear()
            if self._game_gid:
                _PENDING_GAME = (self._game_gid, now)
            self._game_gid = None
        self._prev_phase = flow_phase

    def _tick(self):
        global _CHAMP_LOCK
        client, reason = discover()
        now = time.time()
        if not client:
            with self._lock:
                self._status = {
                    "ok": True,
                    "lcu": {"ok": False, "reason": reason, "port": None},
                    "identity": {"name": "", "tag": "", "phase": "", "label": "未连接"},
                }
                self._pregame = {"ok": False, "reason": reason}
            _CHAMP_LOCK = {"gid": None, "map": {}}
            _AUTO["phase"] = ""
            _AUTO["cs_gid"] = None
            _AUTO["rc_since"] = None
            _AUTO["active"] = False
            _AUTO["state"] = {k: "客户端未连接"
                              for k in ("accept", "pick", "lock", "ban",
                                        "honor", "playAgain", "streamer")}
            return

        sess = client.get("/lol-gameflow/v1/session") or {}
        gd0 = sess.get("gameData") or {}
        phase = sess.get("phase") or ""
        flow_phase = phase          # 真实阶段（下面选人时 phase 会被改成 ChampSelect）
        old_gid = gd0.get("gameId")
        cs = client.champ_select() or {}
        cs_my = cs.get("myTeam") or []
        cs_gid = cs.get("gameId")
        # 选人阶段必须以 champ-select 会话为准：此时 gameData 里往往还是上一局旧数据
        use_cs = bool(cs_my) and (
            phase == "ChampSelect"
            or not (gd0.get("teamOne") or gd0.get("teamTwo"))
            or (cs_gid and old_gid and cs_gid != old_gid))

        locked_cells = {}
        source = "gameData"
        gid = old_gid
        gd = gd0
        if use_cs:
            for group in cs.get("actions") or []:
                acts = group if isinstance(group, list) else [group]
                for a in acts:
                    if (isinstance(a, dict) and a.get("type") == "pick"
                            and a.get("completed") and a.get("championId")):
                        locked_cells[a.get("actorCellId")] = a.get("championId")
            their = cs.get("theirTeam") or []
            # 对方阵容在 champ-select 里有时拿不到 summonerId/puuid，
            # 同一局的 gameData.teamTwo 有完整信息时按楼层合并过来
            if old_gid and cs_gid and old_gid == cs_gid and (gd0.get("teamTwo") or []):
                ref = {m.get("cellId"): m for m in (gd0.get("teamTwo") or [])}
                merged = []
                for m in their:
                    r = ref.get(m.get("cellId")) or {}
                    mm = dict(r) if r else {}
                    mm.update({k: v for k, v in m.items() if v not in (None, 0, "")})
                    merged.append(mm)
                their = merged
            gd = {"teamOne": cs_my, "teamTwo": their, "gameId": cs_gid or old_gid}
            gid = gd.get("gameId")
            source = "champSelect"
            phase = "ChampSelect"
        elif not (gd0.get("teamOne") or gd0.get("teamTwo")):
            # 组队房间：用 lobby 成员，有人进出下一轮就会反映出来
            lobby = client.get("/lol-lobby/v2/lobby") or {}
            members = lobby.get("members") or []
            gd = {"teamOne": members, "teamTwo": [], "gameId": None}
            gid = None
            source = "lobby"

        # 对局结束：清掉战绩缓存，回到房间/结算页立刻重拉（刚打完的局要马上出现）
        self._note_phase(flow_phase, gid, now)

        # 当前账号信息 5 秒缓存一次
        if now - self._me[0] > 5:
            me = client.me()
            if isinstance(me, dict) and me:
                self._me = (now, me)
        me = self._me[1]
        my_puuid = me.get("puuid")

        if now - self._champ_map[0] > 30:
            try:
                cm = client.champions()
                if cm:
                    self._champ_map = (now, cm)
            except Exception:
                pass
        champ_map = self._champ_map[1]

        # 召唤师技能元数据（名称/图标路径），给战绩矩阵玩家卡显示技能用
        try:
            spell_meta = _meta(client).get("spells") or {}
        except Exception:
            spell_meta = {}

        # 回到房间 / 没进选人对局：清掉上一局的锁定记录（头像恢复召唤师头像）
        if source == "lobby" or phase in ("Lobby", "None", ""):
            _CHAMP_LOCK = {"gid": None, "map": {}}

        # 选人阶段：把已锁定玩家的英雄记下来，进游戏后继续沿用
        if source == "champSelect":
            if _CHAMP_LOCK["gid"] != gid:
                _CHAMP_LOCK = {"gid": gid, "map": {}}
            for m in (gd.get("teamOne") or []) + (gd.get("teamTwo") or []):
                cell = m.get("cellId")
                if cell in locked_cells:
                    cid = locked_cells[cell]
                    for key in (m.get("puuid"), str(m.get("summonerId") or "")):
                        if key:
                            _CHAMP_LOCK["map"][key] = cid
        lock_map = _CHAMP_LOCK["map"]
        # 游戏进行中不需要反复重拉战绩：此时战绩不会变，重拉只会把旧数据又缓存一遍；
        # 对局结束后 _note_phase 会清缓存并重新拉取。
        in_game_now = flow_phase in ("InProgress", "GameStart", "Reconnect")

        # 主播模式实验性补全：仅对局进行中尝试从游戏内本地接口补全隐藏玩家身份
        try:
            self._probe_streamer(client, flow_phase, champ_map, now, gid)
        except Exception:
            pass

        def build_rows(members):
            rows = []
            for m in members or []:
                sid = m.get("summonerId")
                puuid = m.get("puuid")
                # 主播模式隐藏玩家：选人/对局会话里 nameVisibilityType=HIDDEN，
                # gameName / puuid / summonerId 全为空；人机不算。
                is_bot = (m.get("isHumanoid") is False or bool(m.get("isBot"))
                          or bool(m.get("botDifficulty")))
                hidden_src = (str(m.get("nameVisibilityType") or "").upper() == "HIDDEN"
                              or (not puuid and not sid))
                # 实验性补全开启且已从游戏内本地接口拿到真实身份时，按英雄名回填
                if (not puuid and not sid and not is_bot
                        and _AUTO.get("streamer_on")):
                    cid0 = int(m.get("championId") or 0)
                    cinfo = champ_map.get(str(cid0)) or {}
                    sf = _AUTO.get("streamer_found") or {}
                    for key in (str(m.get("champion") or ""), cinfo.get("name") or "",
                                cinfo.get("alias") or ""):
                        if key and key in sf:
                            info = sf[key] or {}
                            puuid = info.get("puuid") or puuid
                            sid = info.get("summonerId") or sid
                            if puuid:
                                break
                ck = str(sid) if sid else (puuid or "")
                m_fetch = m
                if puuid != m.get("puuid") or sid != m.get("summonerId"):
                    m_fetch = dict(m)
                    m_fetch["puuid"] = puuid
                    m_fetch["summonerId"] = sid
                old = self._last_rows.get(ck) if ck else None
                hit = _PLAYER_CACHE.get(ck) if ck else None
                if hit and now - hit[0] < _PLAYER_TTL:
                    row = dict(hit[1])
                    if ck:
                        self._last_rows[ck] = row
                else:
                    row = dict(old) if old is not None else _placeholder_row()
                    need_fetch = (not in_game_now) or old is None
                    # 资料/段位先单独快速预取（2 个 GET），不等 20 场战绩
                    if need_fetch and ck and ck not in self._rank_inflight:
                        rh = _RANK_CACHE.get(ck)
                        if not rh or now - rh[0] >= _RANK_TTL:
                            if now - self._rank_failed.get(ck, 0) > 3:
                                self._rank_inflight.add(ck)
                                self._rank_pool.submit(self._fetch_rank, client, m_fetch, ck)
                    if need_fetch and ck and ck not in self._inflight and now - self._failed.get(ck, 0) > 5:
                        self._inflight.add(ck)
                        self._pool.submit(self._fetch, client, m_fetch, ck)
                row["isBot"] = bool(is_bot)
                row["streamerHidden"] = bool(hidden_src and not is_bot
                                             and not row.get("puuid") and not puuid)
                # 段位/名字缓存已就绪（轻量预取先到）→ 立刻覆盖，名字和段位不用等战绩
                if ck:
                    rh = _RANK_CACHE.get(ck)
                    if rh and (row.get("loading") or not row.get("name")):
                        rinfo = rh[1]
                        for k in ("puuid", "name", "tag", "profileIcon", "profileIconPath",
                                  "level", "xpPercent", "ranks", "seasonBest",
                                  "tier", "division", "lp"):
                            if k in rinfo:
                                row[k] = rinfo[k]

                # —— 实时字段：每轮都用最新的房间/选人/对局数据覆盖 ——
                cell = m.get("cellId")
                cid = m.get("championId") or 0
                lock_cid = 0
                if source == "champSelect" and cell in locked_cells:
                    lock_cid = locked_cells[cell] or 0
                elif puuid and puuid in lock_map:
                    lock_cid = lock_map[puuid] or 0
                elif sid and str(sid) in lock_map:
                    lock_cid = lock_map[str(sid)] or 0
                if lock_cid:
                    cid = lock_cid
                row["cellId"] = cell
                row["puuid"] = row.get("puuid") or puuid
                row["isMe"] = bool(row.get("puuid")) and row["puuid"] == my_puuid
                pos = (m.get("assignedPosition") or m.get("selectedPosition")
                       or m.get("teamPosition") or "").lower()
                # 进游戏后 gameData 里没有分路信息：沿用选人阶段记下的分路，排序才不会退回楼层
                if not pos and source == "gameData" and old is not None:
                    pos = old.get("position") or ""
                # 房间/BP 之前不猜分路（首选项不是这一把的分路），只有真正分配了才显示
                row["position"] = pos
                # 召唤师技能：选人/对局数据里直接有 spell1Id/spell2Id；
                # 进游戏后缺字段时沿用选人阶段记下的
                sp1 = m.get("spell1Id") or 0
                sp2 = m.get("spell2Id") or 0
                if not sp1 and not sp2 and old is not None and source != "lobby":
                    sp1 = old.get("spell1Id") or 0
                    sp2 = old.get("spell2Id") or 0
                row["spell1Id"] = sp1
                row["spell2Id"] = sp2
                row["spells"] = [
                    {"id": s,
                     "name": (spell_meta.get(str(s)) or {}).get("name") or "",
                     "icon": (spell_meta.get(str(s)) or {}).get("icon") or ""}
                    for s in (sp1, sp2) if s
                ]
                row["championId"] = cid or 0
                row["champion"] = _champ_name(champ_map, cid) if cid else ""
                row["locked"] = bool(lock_cid and cid)
                row["championIcon"] = (f"/lol-game-data/assets/v1/champion-icons/{cid}.png"
                                       if cid else "")
                row["championSplash"] = (f"/lol-game-data/assets/v1/champion-splashes/{cid}/{cid}000.jpg"
                                         if cid else "")
                rows.append(row)
            return rows

        left = build_rows(gd.get("teamOne"))
        right = build_rows(gd.get("teamTwo"))
        if any(x.get("isMe") for x in right) and not any(x.get("isMe") for x in left):
            left, right = right, left

        # 有分路就按 上单/打野/中单/下路/辅助 排；没分路（房间）按楼层/原顺序
        def sort_rows(rows):
            def key(r):
                pos = (r.get("position") or "").lower()
                known = pos in _POS_ORDER
                cell = r.get("cellId")
                return (0 if known else 1,
                        _POS_ORDER.get(pos, 99),
                        cell if isinstance(cell, int) else 99)
            return sorted(rows, key=key)

        left, right = sort_rows(left), sort_rows(right)
        # 房间自动踢人：仅自己是房主且在房间阶段（Lobby）才动作
        try:
            self._autokick(client, phase, source, left, my_puuid, now)
        except Exception:
            pass
        # 自动操作：接受对局 / 预选英雄 / 自动 ban / 倒计时锁定 / 点赞 / 自动回房间
        try:
            self._auto_actions(client, flow_phase, cs, champ_map, now, gd0)
        except Exception as e:
            try:
                _auto_log(now, "error", "自动操作异常：%s" % e, False, 0)
            except Exception:
                pass

        name = me.get("gameName") or me.get("displayName") or ""
        tag = me.get("tagLine") or ""
        has_team = bool(gd.get("teamOne") or gd.get("teamTwo"))
        with self._lock:
            self._status = {
                "ok": True,
                "lcu": {"ok": True, "reason": "ok", "port": client.port},
                "identity": {"name": name, "tag": tag, "phase": phase,
                             "label": PHASE_LABEL.get(phase, "")},
            }
            if has_team:
                self._pregame = {"ok": True, "phase": phase, "gameId": gid,
                                 "source": source, "myTeam": left, "theirTeam": right}
            else:
                self._pregame = {"ok": False, "reason": "当前没有可用的对局数据"}

    def _autokick(self, client, phase, source, rows, my_puuid, now):
        """房间自动踢人：自己是房主 + 处于 Lobby 阶段时，踢掉段位达到阈值的玩家。

        安全约束：白名单优先；查不到段位不踢；非房主不踢；匹配中/选人不踢；
        每个玩家最多尝试 3 次、间隔 8 秒，全局两次踢人至少间隔 1.2 秒。
        """
        if source != "lobby":
            _AUTOKICK["in_lobby"] = False
            _AUTOKICK["leader"] = False
            _AUTOKICK["active"] = False
            return
        try:
            cfg = _norm_autokick((paths.load_config() or {}).get("autoKick"))
        except Exception:
            cfg = _norm_autokick(None)
        _AUTOKICK["active"] = bool(cfg["enabled"])
        _AUTOKICK["in_lobby"] = (phase == "Lobby")
        if not cfg["enabled"] or phase != "Lobby":
            _AUTOKICK["leader"] = False
            return
        members = client.get("/lol-lobby/v2/lobby/members") or []
        if not isinstance(members, list):
            members = []
        me = next((m for m in members if m.get("puuid") == my_puuid), None)
        is_leader = bool(me and me.get("isLeader"))
        _AUTOKICK["leader"] = is_leader
        if not is_leader:
            return
        thr = _rank_score(cfg["tier"], cfg["division"])
        if thr is None:
            return
        wl = {x.strip().lower() for x in (cfg["whitelist"] or []) if str(x).strip()}
        by_puuid = {r.get("puuid"): r for r in rows if r.get("puuid")}
        tries = _AUTOKICK["tries"]
        # 清理很久以前的尝试记录
        for k in [k for k, v in tries.items() if now - (v.get("at") or 0) > 900]:
            tries.pop(k, None)
        for m in members:
            if m.get("puuid") == my_puuid or m.get("isBot") or m.get("isSpectator"):
                continue
            pu = m.get("puuid") or ""
            sid = m.get("summonerId")
            ck = str(sid) if sid else pu
            # 优先用轻量段位缓存（1 秒内就有），没有再退回完整玩家行
            rh = _RANK_CACHE.get(ck)
            src = rh[1] if rh else by_puuid.get(pu)
            if not src:
                continue        # 资料/段位还没拉到，等下一轮
            if not rh and src.get("loading"):
                continue
            name = src.get("name") or ""
            tag = src.get("tag") or ""
            full = (name + "#" + tag) if tag else name
            ids = {x.lower() for x in (pu, name, full) if x}
            if wl & ids:
                continue        # 白名单直接放行
            ranks = src.get("ranks") or {}
            best = src.get("seasonBest") or {}
            scores = []
            for qk in (("solo",) if cfg["queue"] == "solo" else
                       ("flex",) if cfg["queue"] == "flex" else ("solo", "flex")):
                rk = ranks.get(qk) or {}
                sc = _rank_score(rk.get("tier"), rk.get("division"))
                hist = False
                if sc is None:
                    # 当前未定级：看历史最高（本赛季最高 / 上赛季结束 / 上赛季最高）
                    bk = best.get(qk) or {}
                    sc = _rank_score(bk.get("tier"), bk.get("division"))
                    hist = sc is not None
                scores.append((sc, qk, hist))
            valid = [x for x in scores if x[0] is not None]
            if not valid:
                continue        # 当前和历史都查不到段位，不踢
            sc, qk, used_hist = max(valid, key=lambda x: x[0])
            if sc < thr:
                continue
            tr = tries.get(pu) or {"n": 0, "at": 0.0}
            if tr.get("n", 0) >= 3 or now - (tr.get("at") or 0) < 8:
                continue
            if now - _AUTOKICK["last_kick"] < 1.2:
                continue
            if not sid:
                continue
            code, _ = client.post(f"/lol-lobby/v2/lobby/members/{sid}/kick")
            ok = code in (200, 204)
            tries[pu] = {"n": tr.get("n", 0) + 1, "at": now}
            if ok:
                _AUTOKICK["last_kick"] = now
            # 记录被踢时用的段位（历史判定会带上 hist 标记），便于界面展示
            rk = (ranks.get(qk) or {}) if not used_hist else (best.get(qk) or {})
            _AUTOKICK["log"].insert(0, {
                "at": int(now), "name": full, "puuid": pu,
                "tier": rk.get("tier") or "", "division": rk.get("division") or "",
                "hist": bool(used_hist), "ok": ok, "code": code,
            })
            del _AUTOKICK["log"][30:]

    def _probe_streamer(self, client, flow_phase, champ_map, now, gid=None):
        """主播模式实验性补全：仅在对局进行中尝试读取游戏本地 Live Client Data 接口。

        说明：Riot 25.20 起开启主播模式的玩家身份由服务端隐藏（LCU 会话里 puuid /
        summonerId / gameName 全为空），本地接口通常也拿不到；这里只做尽力尝试，
        不拦截流量、不读游戏内存、不修改客户端。失败时保持「主播模式已隐藏」占位。
        """
        try:
            cfg = _norm_auto_actions((paths.load_config() or {}).get("autoActions"))
        except Exception:
            cfg = _norm_auto_actions(None)
        on = bool(cfg.get("streamerBypass"))
        _AUTO["streamer_on"] = on
        st = _AUTO["state"]
        if not on:
            st["streamer"] = "已关闭"
            return
        st["streamer"] = "开启（实验性）"
        if flow_phase not in ("InProgress", "GameStart", "Reconnect"):
            return
        if gid and _AUTO.get("streamer_gid") != gid:
            _AUTO["streamer_gid"] = gid
            _AUTO["streamer_found"] = {}
        if now - (_AUTO.get("streamer_probe_at") or 0) < 2.0:
            return
        _AUTO["streamer_probe_at"] = now
        found = _AUTO.setdefault("streamer_found", {})
        try:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            req = urllib.request.Request(
                "https://127.0.0.1:2999/liveclientdata/playerlist",
                headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, context=ctx, timeout=1.5) as r:
                rows = json.loads(r.read().decode("utf-8", "replace"))
        except Exception:
            return
        if not isinstance(rows, list):
            return
        for p in rows:
            if not isinstance(p, dict):
                continue
            cname = str(p.get("championName") or "").strip()
            rid = str(p.get("riotId") or p.get("summonerName") or "").strip()
            puuid = str(p.get("puuid") or "").strip()
            if not cname or cname in found:
                continue
            # 被隐藏时 riotId / summonerName 是英雄名或占位，不是「名字#标签」
            valid_rid = ("#" in rid and not rid.startswith("隐藏")
                         and rid != cname)
            info = None
            if valid_rid:
                try:
                    enc = urllib.parse.quote(rid)
                    data, _ = client.raw(f"/lol-summoner/v1/summoners?name={enc}", timeout=4)
                    got = json.loads(data.decode("utf-8", "replace"))
                    if isinstance(got, dict) and got.get("puuid"):
                        info = {
                            "puuid": got.get("puuid"),
                            "summonerId": got.get("summonerId") or 0,
                            "name": got.get("gameName") or got.get("displayName")
                            or rid.split("#")[0],
                            "tag": got.get("tagLine") or "",
                        }
                except Exception:
                    info = None
            if not info and puuid:
                gname, _, gtag = rid.partition("#")
                info = {"puuid": puuid, "summonerId": p.get("summonerId") or 0,
                        "name": gname, "tag": gtag}
            if info and info.get("puuid"):
                found[cname] = info
                _auto_log(now, "streamer",
                          f"已补全隐藏玩家：{info.get('name') or '未知'}（{cname}）", True, 0)

    def _auto_actions(self, client, flow_phase, cs, champ_map, now, gd0=None):
        """自动操作：接受对局 / 预选英雄 / 自动禁用 / 倒计时自动锁定。

        每项功能独立开关、默认关闭；只操作当前账号自己的匹配确认 / 选人动作，
        不碰队友和对手。所有写请求都带防重复记录，避免每 0.5 秒重复发送。
        """
        try:
            cfg = _norm_auto_actions((paths.load_config() or {}).get("autoActions"))
        except Exception:
            cfg = _norm_auto_actions(None)
        st = _AUTO["state"]
        tried = _AUTO["tried"]
        _AUTO["phase"] = flow_phase or ""
        _AUTO["active"] = bool(cfg["acceptEnabled"] or cfg["pickEnabled"]
                               or cfg["lockEnabled"] or cfg["banEnabled"]
                               or cfg["honorEnabled"] or cfg["playAgainEnabled"]
                               or cfg["streamerBypass"])

        # ---------- 对局结束：自动点赞 / 自动回房间（任意阶段都要先处理）
        try:
            self._auto_postgame(client, flow_phase, cs, champ_map, now, cfg, gd0)
        except Exception as e:
            try:
                _auto_log(now, "error", "点赞/回房间异常：%s" % e, False, 0)
            except Exception:
                pass

        # ---------- 自动接受对局（ReadyCheck）
        if flow_phase == "ReadyCheck":
            if not cfg["acceptEnabled"]:
                st["accept"] = "已关闭"
            else:
                if _AUTO["rc_since"] is None:
                    _AUTO["rc_since"] = now
                    st["accept"] = "等待确认"
                waited = now - (_AUTO["rc_since"] or now)
                flag = tried.get("accept")
                if not flag and waited >= cfg["acceptDelay"]:
                    code, _ = client.post("/lol-matchmaking/v1/ready-check/accept")
                    if code in (200, 204):
                        tried["accept"] = "ok"
                        st["accept"] = "已接受"
                        _auto_log(now, "accept", "已接受对局", True, code)
                    else:
                        tried["accept"] = "fail"
                        st["accept"] = f"接受失败({code or '无响应'})"
                        _auto_log(now, "accept", f"接受对局失败（{code or '无响应'}）",
                                  False, code)
                elif not flag:
                    st["accept"] = f"延迟中 {max(0.0, cfg['acceptDelay'] - waited):.1f}s"
        else:
            _AUTO["rc_since"] = None
            tried.pop("accept", None)
            if flow_phase != "ChampSelect" or st.get("accept") not in ("已接受",):
                st["accept"] = "等待匹配确认" if cfg["acceptEnabled"] else "已关闭"

        # ---------- 选人阶段
        in_cs = bool(cs) and flow_phase == "ChampSelect"
        if not in_cs:
            _AUTO["cs_gid"] = None
            _AUTO["pick_at"] = None
            _AUTO["ban_at"] = None
            _AUTO["locked"] = False
            _AUTO["lock_tries"] = 0
            _AUTO["pick_retry"] = None
            _AUTO["pick_sent"] = None
            _AUTO["pick_sent_at"] = 0.0
            _AUTO["ban_cand"] = None
            _AUTO["ban_sent_at"] = 0.0
            _AUTO["ban_tries"] = 0
            keep = {k: tried[k] for k in ("accept", "opt_out", "honor") if k in tried}
            tried.clear()
            tried.update(keep)
            st["pick"] = "等待进入选人" if cfg["pickEnabled"] else "已关闭"
            st["ban"] = "等待进入选人" if cfg["banEnabled"] else "已关闭"
            st["lock"] = "等待进入选人" if cfg["lockEnabled"] else "已关闭"
            return

        gid = cs.get("gameId")
        local = cs.get("localPlayerCellId")
        if local is None:
            return
        if gid != _AUTO["cs_gid"]:
            _AUTO["cs_gid"] = gid
            _AUTO["pick_at"] = None
            _AUTO["ban_at"] = None
            _AUTO["locked"] = False
            _AUTO["lock_tries"] = 0
            _AUTO["pick_retry"] = None
            _AUTO["pick_sent"] = None
            _AUTO["pick_sent_at"] = 0.0
            _AUTO["ban_cand"] = None
            _AUTO["ban_sent_at"] = 0.0
            _AUTO["ban_tries"] = 0
            _AUTO["cs_positions"] = {}
            _AUTO["my_sid"] = 0
            keep = tried.get("accept")
            tried.clear()
            if keep:
                tried["accept"] = keep

        my_team = cs.get("myTeam") or []
        their_team = cs.get("theirTeam") or []
        my_cell = next((m for m in my_team if m.get("cellId") == local), None)
        # 记录队友分路：结算点赞时按位置筛选要用
        for m in my_team:
            sid = m.get("summonerId")
            pos = (m.get("assignedPosition") or "").lower()
            if sid and pos in HONOR_POSITIONS:
                _AUTO["cs_positions"][str(sid)] = pos
            if m.get("cellId") == local and sid:
                _AUTO["my_sid"] = sid

        # 自动预选 / 自动禁用 / 倒计时锁定仅适配召唤师峡谷（CLASSIC + 地图 11），
        # 极地大乱斗、海克斯大乱斗、斗魂竞技场等模式一律不生效
        if not _is_rift_select(client, cs, gd0):
            st["pick"] = "仅支持召唤师峡谷（当前模式不生效）"
            st["ban"] = "仅支持召唤师峡谷（当前模式不生效）"
            st["lock"] = "仅支持召唤师峡谷（当前模式不生效）"
            return

        actions = []
        for group in cs.get("actions") or []:
            acts = group if isinstance(group, list) else [group]
            for a in acts:
                if isinstance(a, dict):
                    actions.append(a)
        my_cell = next((m for m in my_team if m.get("cellId") == local), None)

        # 已被禁用 / 已选 / 正在选的英雄（避免预选和禁用撞到）
        # 注意：自己的动作里的 championId 只是自己的预选/禁用尝试，不算“被占用”，
        # 否则预选被 ban 后或禁用等待确认期间会把自己正在试的英雄当成不可用而乱跳。
        used = set()
        banned = set()
        for a in actions:
            cid = int(a.get("championId") or 0)
            if a.get("actorCellId") == local:
                if a.get("type") == "ban" and a.get("completed") and cid > 0:
                    used.add(cid)
                    banned.add(cid)
                continue
            if cid > 0:
                used.add(cid)
                if a.get("type") == "ban" and a.get("completed"):
                    banned.add(cid)
        # 会话的 bans 列表也要算进来：对方/队友禁用掉的英雄在 actions 里可能是 -1 或空，
        # 预选/禁用候选必须顺位到下一个
        bans_info = cs.get("bans")
        if isinstance(bans_info, dict):
            ban_lists = (bans_info.get("myTeamBans") or [], bans_info.get("theirTeamBans") or [])
        elif isinstance(bans_info, list):
            ban_lists = (bans_info,)
        else:
            ban_lists = ()
        for lst in ban_lists:
            for v in lst or []:
                try:
                    cid = int(v)
                except (TypeError, ValueError):
                    continue
                if cid > 0:
                    used.add(cid)
                    banned.add(cid)
        for m in my_team + their_team:
            cid = int(m.get("championId") or 0)
            if cid > 0:
                used.add(cid)

        my_pick = None      # 当前轮到自己的选人动作
        my_ban = None       # 当前轮到自己的禁用动作
        for a in actions:
            if a.get("actorCellId") != local or a.get("completed"):
                continue
            if not a.get("isInProgress"):
                continue
            if a.get("type") == "pick":
                my_pick = a
            elif a.get("type") == "ban":
                my_ban = a
        my_picks = [a for a in actions
                    if a.get("actorCellId") == local and a.get("type") == "pick"]
        my_bans = [a for a in actions
                   if a.get("actorCellId") == local and a.get("type") == "ban"]
        done_pick = next((a for a in my_picks
                          if a.get("completed") and a.get("championId")), None)
        done_ban = next((a for a in my_bans
                         if a.get("completed") and a.get("championId")), None)

        timer = cs.get("timer") or {}
        tphase = timer.get("phase") or ""
        left_ms = None
        try:
            left_ms = float(timer.get("adjustedTimeLeftInPhase"))
            now_ms = float(timer.get("internalNowInEpochMs") or 0)
            if now_ms > 0:
                left_ms -= max(0.0, now * 1000.0 - now_ms)
        except (TypeError, ValueError):
            left_ms = None

        # ---------- 自动预选英雄（只预选不锁定）
        # 新版本 LCU 的 my-selection PATCH 只接受皮肤/技能字段，带 championId 会返回 204 但
        # 不生效；预选要 PATCH 自己的选人动作 actions/{id}（championId + completed=false）。
        # 而且 2xx 只代表请求被接受，最终以会话快照里是否出现该英雄为准，没生效每秒重发。
        my_cid = int((my_cell or {}).get("championId") or 0)
        my_intent = int((my_cell or {}).get("championPickIntent") or 0)
        my_pick_cid = int((my_pick or {}).get("championId") or 0)
        pick_act = my_pick or next((a for a in my_picks if not a.get("completed")), None)
        pick_aid = _act_id(pick_act)
        pick_act_cid = int((pick_act or {}).get("championId") or 0)
        cur_pick = my_cid or my_pick_cid or pick_act_cid
        # 预选/悬停的英雄被禁用（或客户端残留旧值）时不算已预选：清掉发送记录，顺位下一个候选
        if cur_pick and cur_pick in banned:
            if _AUTO["pick_sent"] == cur_pick:
                _AUTO["pick_sent"] = None
            if not tried.get(f"pickban:{cur_pick}"):
                tried[f"pickban:{cur_pick}"] = "1"
                _auto_log(now, "pick",
                          f"预选 {_champ_name(champ_map, cur_pick)} 已被禁用，顺位到下一个候选",
                          True, 0)
            if my_intent == cur_pick:
                my_intent = 0
            cur_pick = 0
        if not cfg["pickEnabled"]:
            st["pick"] = "已关闭"
        elif done_pick:
            _AUTO["locked"] = True
            st["pick"] = "已锁定 " + _champ_name(champ_map, done_pick.get("championId"))
        elif not cfg["pickChampions"]:
            st["pick"] = "未配置预选英雄"
        elif cur_pick:
            st["pick"] = "已预选 " + _champ_name(champ_map, cur_pick)
        else:
            # 轮到自己真正选人时，允许对之前失败的候选再试一次
            if my_pick and _AUTO["pick_retry"] != pick_aid:
                _AUTO["pick_retry"] = pick_aid
                _AUTO["pick_sent"] = None
                for k in [k for k, v in tried.items()
                          if k.startswith("pick:") and v == "fail"]:
                    tried.pop(k, None)
            if _AUTO["pick_at"] is None:
                _AUTO["pick_at"] = now
            waited = now - _AUTO["pick_at"]
            if waited < cfg["pickDelay"]:
                st["pick"] = f"延迟中 {max(0.0, cfg['pickDelay'] - waited):.1f}s"
            else:
                cand = None
                for cid in cfg["pickChampions"]:
                    if cid in used or tried.get(f"pick:{cid}") == "fail":
                        continue
                    cand = cid
                    break
                if cand is None:
                    if any(tried.get(f"pick:{c}") for c in cfg["pickChampions"]):
                        st["pick"] = "预选失败（候选不可用）"
                    else:
                        st["pick"] = "没有可用英雄"
                else:
                    name = _champ_name(champ_map, cand)
                    if my_intent == cand:
                        # 客户端只记录了“预选意图”也算生效
                        st["pick"] = "已预选 " + name
                    else:
                        sent = _AUTO["pick_sent"]
                        since = now - (_AUTO["pick_sent_at"] or 0)
                        if sent == cand and since < 1.0:
                            st["pick"] = "预选中…"
                        else:
                            code = 0
                            if pick_aid is not None:
                                code, _ = client.patch(
                                    f"/lol-champ-select/v1/session/actions/{pick_aid}",
                                    {"championId": cand, "completed": False})
                            if code not in (200, 204):
                                # 没有选人动作（或动作 PATCH 不被支持）时退回旧接口
                                code, _ = client.patch(
                                    "/lol-champ-select/v1/session/my-selection",
                                    {"championId": cand})
                            if code in (200, 204):
                                first = (sent != cand)
                                _AUTO["pick_sent"] = cand
                                _AUTO["pick_sent_at"] = now
                                st["pick"] = "预选中…"
                                if first:
                                    _auto_log(now, "pick",
                                              f"已发送预选 {name}（等待客户端生效）", True, code)
                            else:
                                tried[f"pick:{cand}"] = "fail"
                                _AUTO["pick_sent"] = None
                                st["pick"] = f"预选失败({code or '无响应'})"
                                _auto_log(now, "pick",
                                          f"预选 {name} 失败（{code or '无响应'}）", False, code)

        # ---------- 自动禁用英雄（ban）
        if not cfg["banEnabled"]:
            st["ban"] = "已关闭"
        elif done_ban:
            _AUTO["ban_at"] = None
            _AUTO["ban_cand"] = None
            _AUTO["ban_tries"] = 0
            st["ban"] = "已禁用 " + _champ_name(champ_map, done_ban.get("championId"))
        elif not my_ban:
            _AUTO["ban_at"] = None
            _AUTO["ban_cand"] = None
            _AUTO["ban_tries"] = 0
            if not cfg["banChampions"]:
                st["ban"] = "未配置禁用英雄"
            elif my_bans and all(a.get("completed") for a in my_bans):
                st["ban"] = "已跳过禁用"
            elif not my_bans:
                st["ban"] = "本局无禁用回合"
            else:
                st["ban"] = "等待禁用回合"
        elif not cfg["banChampions"]:
            st["ban"] = "未配置禁用英雄"
        else:
            if _AUTO["ban_at"] is None:
                _AUTO["ban_at"] = now
            waited = now - _AUTO["ban_at"]
            if waited < cfg["banDelay"]:
                st["ban"] = f"延迟中 {max(0.0, cfg['banDelay'] - waited):.1f}s"
            else:
                aid = _act_id(my_ban)
                prev = _AUTO["ban_cand"]
                prev_since = now - (_AUTO["ban_sent_at"] or 0)
                if prev and prev_since < 0.9:
                    # 刚发过请求，等下一轮会话快照确认（生效后 done_ban 会走上面的成功分支）
                    st["ban"] = "禁用中…"
                elif prev and prev in banned:
                    # 候选已经被禁用（多半是自己的禁用已生效，只是快照还没标 completed）：
                    # 等会话确认，别换下一个候选重复提交
                    st["ban"] = "禁用中…"
                else:
                    if prev:
                        # 0.9 秒后动作还没完成：重发；连续 3 次仍无效就换下一个候选
                        _AUTO["ban_tries"] = int(_AUTO["ban_tries"] or 0) + 1
                        if _AUTO["ban_tries"] >= 3:
                            tried[f"ban:{prev}"] = "fail"
                            _auto_log(now, "ban",
                                      f"禁用 {_champ_name(champ_map, prev)} 未生效，换下一个候选",
                                      False, 0)
                            _AUTO["ban_cand"] = None
                            _AUTO["ban_tries"] = 0
                    cand = None
                    for cid in cfg["banChampions"]:
                        if cid in used or tried.get(f"ban:{cid}") == "fail":
                            continue
                        cand = cid
                        break
                    if cand is None:
                        st["ban"] = ("没有可禁用的英雄"
                                     if not any(tried.get(f"ban:{c}") for c in cfg["banChampions"])
                                     else "禁用失败")
                    elif aid is None:
                        st["ban"] = "等待禁用回合"
                    else:
                        name = _champ_name(champ_map, cand)
                        first = (_AUTO["ban_cand"] != cand)
                        if first:
                            _AUTO["ban_cand"] = cand
                            _AUTO["ban_tries"] = 0
                        # 新版本客户端支持 PATCH 里直接 completed=true 一步完成；
                        # 不支持时退回“先选英雄再 POST complete”两步法
                        code, _ = client.patch(
                            f"/lol-champ-select/v1/session/actions/{aid}",
                            {"championId": cand, "completed": True})
                        code2 = 0
                        if code not in (200, 204):
                            code, _ = client.patch(
                                f"/lol-champ-select/v1/session/actions/{aid}",
                                {"championId": cand})
                            if code in (200, 204):
                                code2, _ = client.post(
                                    f"/lol-champ-select/v1/session/actions/{aid}/complete", {})
                        _AUTO["ban_sent_at"] = now
                        if code in (200, 204) and code2 in (0, 200, 204):
                            st["ban"] = "禁用中…"
                            if first:
                                _auto_log(now, "ban",
                                          f"已发送禁用 {name}（等待客户端确认）", True, code)
                        else:
                            tried[f"ban:{cand}"] = "fail"
                            _AUTO["ban_cand"] = None
                            _AUTO["ban_tries"] = 0
                            st["ban"] = f"禁用失败({code2 or code or '无响应'})"
                            _auto_log(now, "ban",
                                      f"禁用 {name} 失败（{code2 or code or '无响应'}）",
                                      False, code2 or code)

        # ---------- 倒计时快结束时自动锁定预选英雄
        if not cfg["lockEnabled"]:
            st["lock"] = "已关闭"
        elif done_pick:
            _AUTO["locked"] = True
            st["lock"] = "已锁定 " + _champ_name(champ_map, done_pick.get("championId"))
        elif _AUTO["locked"]:
            if not str(st.get("lock") or "").startswith("已锁定"):
                st["lock"] = "已锁定"
        elif not my_pick:
            st["lock"] = "等待选人回合"
        elif _AUTO["lock_tries"] >= 3:
            if not str(st.get("lock") or "").startswith("锁定失败"):
                st["lock"] = "锁定失败"
        else:
            near = (tphase == "FINALIZATION"
                    or (left_ms is not None and left_ms <= cfg["lockBefore"] * 1000.0))
            if not near:
                if left_ms is not None:
                    st["lock"] = f"倒计时 {max(0.0, left_ms / 1000.0):.0f}s 后锁定"
                else:
                    st["lock"] = "等待倒计时"
            else:
                cid = int(my_pick.get("championId") or 0)
                if not cid and my_cell:
                    cid = int(my_cell.get("championId") or 0)
                if not cid and my_cell:
                    cid = int(my_cell.get("championPickIntent") or 0)
                if cid in banned:
                    cid = 0
                if not cid:
                    for c in cfg["pickChampions"]:
                        if c not in used and c not in banned:
                            cid = c
                            break
                if not cid:
                    st["lock"] = "没有可锁定的英雄"
                else:
                    name = _champ_name(champ_map, cid)
                    _AUTO["lock_tries"] += 1
                    aid = _act_id(my_pick)
                    if aid is None:
                        st["lock"] = "等待选人回合"
                    else:
                        # 新版本客户端支持 PATCH 里直接 completed=true 一步锁定；
                        # 不支持时退回“先选英雄再 POST complete”两步法
                        code, _ = client.patch(
                            f"/lol-champ-select/v1/session/actions/{aid}",
                            {"championId": cid, "completed": True})
                        code2 = 0
                        if code not in (200, 204):
                            code, _ = client.patch(
                                f"/lol-champ-select/v1/session/actions/{aid}",
                                {"championId": cid})
                            if code in (200, 204):
                                code2, _ = client.post(
                                    f"/lol-champ-select/v1/session/actions/{aid}/complete", {})
                        if code in (200, 204) and code2 in (0, 200, 204):
                            _AUTO["locked"] = True
                            st["lock"] = "已锁定 " + name
                            _auto_log(now, "lock", f"已锁定 {name}", True, code2 or code)
                        else:
                            st["lock"] = "锁定中…" if _AUTO["lock_tries"] < 3 else "锁定失败"
                            if _AUTO["lock_tries"] >= 3:
                                _auto_log(now, "lock",
                                          f"锁定 {name} 失败（{code2 or code or '无响应'}）",
                                          False, code2 or code)


    def _reset_postgame(self):
        _AUTO.update(post_phase="", post_gid=None, post_since=None,
                     post_ballot_seen=False,
                     honored_ids=[], honor_last_at=0.0, honor_done_at=None,
                     honor_done_logged=False, play_again_at=None,
                     play_again_sent=False, play_again_tries=0)
        for k in ("honor", "opt_out", "play_again"):
            _AUTO["tried"].pop(k, None)

    def _auto_postgame(self, client, flow_phase, cs, champ_map, now, cfg, gd0):
        """对局结束：自动点赞队友（可按位置筛选）→ 延迟 → 自动回房间（再来一局）。"""
        st = _AUTO["state"]
        honor_on = bool(cfg.get("honorEnabled"))
        pa_on = bool(cfg.get("playAgainEnabled"))
        if flow_phase not in POST_GAME_PHASES:
            if _AUTO.get("post_phase"):
                self._reset_postgame()
            st["honor"] = "等待对局结束" if honor_on else "已关闭"
            st["playAgain"] = "等待对局结束" if pa_on else "已关闭"
            return
        gid = None
        if isinstance(gd0, dict):
            gid = gd0.get("gameId") or gd0.get("id")
        if not gid:
            try:
                sess = client.get("/lol-gameflow/v1/session") or {}
                gid = (sess.get("gameData") or {}).get("gameId")
            except Exception:
                gid = None
        if _AUTO.get("post_gid") != gid or not _AUTO.get("post_phase"):
            self._reset_postgame()
            _AUTO.update(post_gid=gid, post_phase=flow_phase, post_since=now)
        _AUTO["post_phase"] = flow_phase
        if _AUTO.get("post_since") is None:
            _AUTO["post_since"] = now
        tried = _AUTO["tried"]

        if not honor_on and not pa_on:
            st["honor"] = "已关闭"
            st["playAgain"] = "已关闭"
            return

        # 点赞 ballot：国服即使不在结算阶段也会返回空结构（eligibleAllies=[]、gameId=0），
        # 只有真的存在可点赞对象时才当成有效 ballot
        ballot = None
        try:
            b = client.get("/lol-honor-v2/v1/ballot")
            if isinstance(b, dict) and (b.get("eligibleAllies") or b.get("eligibleOpponents")
                                        or b.get("eligiblePlayers")):
                ballot = b
                _AUTO["post_ballot_seen"] = True
        except Exception:
            ballot = None

        # ---------- 自动点赞队友
        honor_done = False
        if not honor_on:
            st["honor"] = "已关闭"
            if _AUTO.get("honor_done_at") is None:
                if ballot is None and (_AUTO.get("post_ballot_seen")
                                       or now - (_AUTO.get("post_since") or now) >= 1.5):
                    # 没开自动点赞：等用户自己点完赞（ballot 消失）后再开始回房倒计时
                    _AUTO["honor_done_at"] = now
                # ballot 还在 = 用户还在点赞，继续等
            honor_done = _AUTO.get("honor_done_at") is not None
        elif _AUTO.get("honor_done_at") is not None:
            honor_done = True
            if not _AUTO.get("honor_done_logged"):
                _AUTO["honor_done_logged"] = True
                st["honor"] = (("已点赞 %d 人" % len(_AUTO.get("honored_ids") or []))
                               if _AUTO.get("honored_ids") else "已跳过点赞")
        elif ballot is None:
            if (_AUTO.get("honor_last_at") or tried.get("opt_out")
                    or now - (_AUTO.get("post_since") or now) >= 1.5):
                _AUTO["honor_done_at"] = now
                _AUTO["honor_done_logged"] = True
                st["honor"] = "本局无点赞界面" if not _AUTO.get("honored_ids") else (
                    "已点赞 %d 人" % len(_AUTO.get("honored_ids") or []))
                honor_done = True
            else:
                st["honor"] = "等待点赞界面…"
        else:
            allies = ballot.get("eligibleAllies") or ballot.get("eligiblePlayers") or []
            if not isinstance(allies, list):
                allies = []
            try:
                nv = ballot.get("numVotes")
                if nv is None:
                    nv = (ballot.get("votePool") or {}).get("votes")
                num_votes = max(1, int(nv or 1))
            except (TypeError, ValueError):
                num_votes = 1
            honored_now = ballot.get("honoredPlayers") or []
            honored_set = {str(x) for x in (_AUTO.get("honored_ids") or [])}
            for hp in honored_now:
                if isinstance(hp, dict):
                    sid_h = hp.get("summonerId") or hp.get("summonerID")
                    if sid_h:
                        honored_set.add(str(sid_h))
                elif hp:
                    honored_set.add(str(hp))
            my_sid = str(_AUTO.get("my_sid") or "")
            want_pos = set(cfg.get("honorPositions") or [])
            pos_map = _AUTO.get("cs_positions") or {}
            targets = []
            if want_pos:
                for p in allies:
                    if not isinstance(p, dict):
                        continue
                    sid = p.get("summonerId") or p.get("summonerID")
                    if not sid or str(sid) == my_sid or str(sid) in honored_set:
                        continue
                    pos = pos_map.get(str(sid), "")
                    # 记录过分路且不在勾选位置里的跳过；没记录分路（如自定义/匹配）不筛
                    if pos and pos not in want_pos:
                        continue
                    targets.append(p)
            sent_count = len(_AUTO.get("honored_ids") or [])
            if targets and sent_count < num_votes:
                if now - (_AUTO.get("honor_last_at") or 0) >= 0.8:
                    p = targets[0]
                    sid = p.get("summonerId") or p.get("summonerID")
                    body = {"gameId": ballot.get("gameId") or gid,
                            "honorCategory": "COOL", "summonerId": sid}
                    if p.get("puuid"):
                        body["puuid"] = p.get("puuid")
                    code, _ = client.post("/lol-honor-v2/v1/honor-player", body)
                    _AUTO["honor_last_at"] = now
                    _AUTO["honored_ids"].append(str(sid))
                    pname = (p.get("summonerName") or p.get("gameName")
                             or p.get("championName") or str(sid))
                    pos = pos_map.get(str(sid), "")
                    if code in (200, 204):
                        _auto_log(now, "honor",
                                  "已点赞 %s%s" % (pname, ("（%s）" % POS_CN.get(pos, pos)) if pos else ""),
                                  True, code)
                        st["honor"] = "已点赞 %s" % pname
                    else:
                        st["honor"] = "点赞失败(%s)" % (code or "无响应")
                        _auto_log(now, "honor",
                                  "点赞 %s 失败（%s）" % (pname, code or "无响应"), False, code)
                else:
                    st["honor"] = "点赞中…"
            else:
                # 没有更多目标：票还没用完就跳过剩余点赞，关闭点赞界面
                if sent_count < num_votes and not tried.get("opt_out"):
                    code, _ = client.post("/lol-honor-v2/v1/honor-player",
                                          {"gameId": ballot.get("gameId") or gid,
                                           "honorCategory": "OPT_OUT", "summonerId": 0})
                    tried["opt_out"] = "1" if code in (200, 204) else "fail"
                    _auto_log(now, "honor",
                              "已跳过剩余点赞（按位置设置）" if code in (200, 204)
                              else "跳过点赞失败（%s）" % (code or "无响应"),
                              code in (200, 204), code)
                _AUTO["honor_done_at"] = now
                _AUTO["honor_done_logged"] = True
                st["honor"] = (("已点赞 %d 人" % len(_AUTO.get("honored_ids") or []))
                               if _AUTO.get("honored_ids") else "无可点赞队友（已跳过）")
                honor_done = True

        # ---------- 自动回房间（点赞结束后延迟）
        if not pa_on:
            st["playAgain"] = "已关闭"
            return
        if _AUTO.get("play_again_sent"):
            st["playAgain"] = "正在返回房间…"
            return
        if not honor_done:
            st["playAgain"] = "等待点赞结束"
            return
        if _AUTO.get("play_again_at") is None:
            _AUTO["play_again_at"] = now + float(cfg.get("playAgainDelay") or 0)
        remain = (_AUTO["play_again_at"] or now) - now
        if remain > 0:
            st["playAgain"] = "%.1f 秒后回房间" % remain
            return
        if int(_AUTO.get("play_again_tries") or 0) >= 15:
            st["playAgain"] = "回房间失败"
            return
        code, _ = client.post("/lol-lobby/v2/play-again", {})
        tries_n = int(_AUTO.get("play_again_tries") or 0) + 1
        _AUTO["play_again_tries"] = tries_n
        if code in (200, 204):
            _AUTO["play_again_sent"] = True
            st["playAgain"] = "已发送回房间"
            _auto_log(now, "playAgain", "已自动返回房间（再来一局）", True, code)
        else:
            _AUTO["play_again_at"] = now + 2.0
            st["playAgain"] = "回房间失败，重试中…"
            if tries_n == 1:
                _auto_log(now, "playAgain", "返回房间失败（%s），稍后重试" % (code or "无响应"),
                          False, code)
            elif tries_n >= 15:
                _auto_log(now, "playAgain", "自动回房间多次失败，已放弃", False, code)


_MONITOR = None


def _get_monitor() -> GameMonitor:
    global _MONITOR
    if _MONITOR is None:
        _MONITOR = GameMonitor()
    return _MONITOR


# 软件偏好（只存本地，不写客户端）
PREF_DEFAULTS = {
    "matchCount": 20,          # 战绩默认拉取数量
    "rankOnly": False,         # 对局信息只显示排位模式
    "keepGameInfo": True,      # 保留上一局对局信息
    "showDetailRank": False,   # 对局详情显示段位
    "logLevel": "Info",
    "apiConcurrency": 6,       # 对局分析并发数
    "theme": "dark",           # 夜间 / 日间
    "navCollapsed": False,     # 侧边导航栏是否收起成图标
    "hideModes": [],           # 战绩矩阵隐藏的模式（如 ["海克斯大乱斗", "极地大乱斗"]）
    "autoKick": dict(AUTOKICK_DEFAULTS),   # 房间自动踢人：开关 / 段位阈值 / 参考队列 / 白名单
    "autoActions": dict(AUTO_ACTIONS_DEFAULTS),  # 自动接受/预选/禁用/锁定（默认全关）
    "disclaimerAccepted": False,           # 首次启动免责声明是否已阅读并同意
    "updateUrl": "",                       # 在线更新源地址（version.json 或 GitHub Releases latest 接口）
}

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    ROOT = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
else:
    ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")
LOCK = SettingsLock()
LP = LPTracker(os.path.join(paths.APP_DIR, "lp.json"))
START = time.time()

# 静态元数据（装备/技能/符文）缓存，避免每次请求都拉几百 KB
_META: dict = {"items": {}, "spells": {}, "perks": {}, "styles": {}, "at": 0.0}


def _live_with_ids(snap: dict) -> dict:
    """对局接口只给英雄英文名，用客户端英雄表补上 id 以便显示头像。"""
    try:
        client, _ = discover()
        if not client:
            return snap
        cm = client.champions()
        alias = {v["alias"]: int(k) for k, v in cm.items() if v.get("alias")}
        for key in ("order", "chaos"):
            for p in snap.get(key) or []:
                # 国服 championName 是中文，rawChampionName 形如
                # game_character_displayname_Warwick，末段才是英文别名
                raw = (p.get("raw") or "").split("_")[-1].lower()
                cid = alias.get(raw) or alias.get((p.get("champion") or "").lower())
                p["championId"] = cid
    except Exception:
        pass
    return snap


def _strip_html(s) -> str:
    """LCU 的说明文本是 HTML + 占位符，转成能直接显示的纯文本。"""
    if not s:
        return ""
    t = str(s)
    t = re.sub(r"<\s*br\s*/?\s*>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"\{\{[^}]*\}\}", "该数值", t)
    t = re.sub(r"@[^@]{1,24}@", "?", t)
    t = (t.replace("&nbsp;", " ").replace("&amp;", "&")
         .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"'))
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _meta(client) -> dict:
    now = time.time()
    if _META["items"] and now - _META["at"] < 3600:
        return _META
    items = client.get("/lol-game-data/assets/v1/items.json") or []
    spells = client.get("/lol-game-data/assets/v1/summoner-spells.json") or []
    perks = client.get("/lol-game-data/assets/v1/perks.json") or []
    styles = client.get("/lol-game-data/assets/v1/perkstyles.json") or {}
    if items:
        _META["items"] = {
            str(i["id"]): {"name": i.get("name"), "icon": i.get("iconPath"),
                           "desc": _strip_html(i.get("description"))}
            for i in items if isinstance(i, dict) and i.get("id")
        }
    if spells:
        _META["spells"] = {
            str(s["id"]): {"name": s.get("name"), "icon": s.get("iconPath"),
                           "desc": _strip_html(s.get("description"))}
            for s in spells if isinstance(s, dict) and s.get("id")
        }
    if perks:
        _META["perks"] = {
            str(p["id"]): {"id": p["id"], "name": p.get("name"),
                           "icon": p.get("iconPath"),
                           "desc": _strip_html(p.get("shortDesc") or p.get("tooltip"))}
            for p in perks if isinstance(p, dict) and p.get("id")
        }
    if isinstance(styles, dict):
        _META["styles"] = {
            str(s["id"]): {"id": s["id"], "name": s.get("name"), "icon": s.get("iconPath")}
            for s in (styles.get("styles") or []) if isinstance(s, dict) and s.get("id")
        }
    _META["at"] = now
    return _META


def _init_logging() -> None:
    """无控制台模式下 stdout 为 None，把输出重定向到日志文件，避免 print 崩溃。"""
    paths.ensure_app_dir()
    log = os.path.join(paths.APP_DIR, "app.log")
    try:
        f = open(log, "a", encoding="utf-8", buffering=1)
        f.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} start ---\n")
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f
    except OSError:
        pass


def _fatal(msg: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, "Talon", 0x10)
    except Exception:
        pass


# ---------------------------------------------------------------- 数据整形

def _stat(p: dict, key: str, default=0):
    st = p.get("stats") or {}
    if key in st:
        return st[key]
    return p.get(key, default)


def _identities(game: dict) -> dict:
    out = {}
    for i in game.get("participantIdentities") or []:
        pid = i.get("participantId")
        out[pid] = i.get("player") or {}
    return out


def _champ_name(champ_map: dict, cid) -> str:
    info = champ_map.get(str(cid))
    return info["name"] if info else str(cid or "?")


_CHAMP_LIST_CACHE: dict = {"at": 0.0, "rows": []}
_CHAMP_LIST_TTL = 7 * 86400
_CHAMP_LIST_FILE = os.path.join(paths.APP_DIR, "champion-list.json")


def _real_champ(cid: int, alias: str = "") -> bool:
    """过滤掉客户端英雄表里的非正常条目（id<=0、60000+ 的 jade_ 旧版复制英雄等）。"""
    if cid <= 0 or cid >= 60000:
        return False
    return not (alias or "").lower().startswith("jade_")


def _champ_list() -> list:
    """全部英雄（id / 名称 / 称号 / 别名），优先客户端，其次本地缓存，给设置页选英雄用。

    国服客户端里 name 是称号（疾风剑豪）、title 才是常用名（亚索），两个都返回，
    前端用 title 优先显示、搜索任意一个都能匹配。
    """
    now = time.time()
    hit = _CHAMP_LIST_CACHE
    if hit["rows"] and now - hit["at"] < _CHAMP_LIST_TTL:
        return list(hit["rows"])
    try:
        with open(_CHAMP_LIST_FILE, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        rows = [r for r in (d.get("rows") or [])
                if isinstance(r, dict) and _real_champ(int(r.get("id") or 0),
                                                       r.get("alias") or "")]
        if rows and now - float(d.get("at") or 0) < _CHAMP_LIST_TTL:
            if len(rows) != len(d.get("rows") or []):
                try:
                    with open(_CHAMP_LIST_FILE, "w", encoding="utf-8") as f:
                        json.dump({"at": d.get("at"), "rows": rows}, f, ensure_ascii=False)
                except OSError:
                    pass
            _CHAMP_LIST_CACHE.update(at=float(d.get("at") or 0), rows=rows)
            return list(rows)
    except (OSError, ValueError, TypeError):
        pass
    rows = []
    try:
        client, _ = discover()
        if client:
            me = client.me() or {}
            sid = me.get("summonerId")
            data = None
            if sid:
                data = client.get(
                    f"/lol-champions/v1/inventories/{sid}/champions", timeout=10)
            if isinstance(data, list):
                for r in data:
                    if not isinstance(r, dict):
                        continue
                    try:
                        cid = int(r.get("id") or 0)
                    except (TypeError, ValueError):
                        continue
                    al = (r.get("alias") or "").lower()
                    if not _real_champ(cid, al):
                        continue
                    rows.append({"id": cid, "name": r.get("name") or str(cid),
                                 "title": r.get("title") or "", "alias": al})
            if not rows:
                cm = client.champions() or {}
                for k, v in cm.items():
                    try:
                        cid = int(k)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(v, dict):
                        continue
                    al = v.get("alias") or ""
                    if not _real_champ(cid, al):
                        continue
                    rows.append({"id": cid, "name": v.get("name") or str(cid),
                                 "title": "", "alias": al})
    except Exception:
        rows = []
    if not rows:
        try:
            from core.lcu import CHAMP_CACHE
            with open(CHAMP_CACHE, "r", encoding="utf-8") as f:
                cm = (json.load(f) or {}).get("map") or {}
            for k, v in cm.items():
                try:
                    cid = int(k)
                except (TypeError, ValueError):
                    continue
                if not isinstance(v, dict):
                    continue
                al = v.get("alias") or ""
                if not _real_champ(cid, al):
                    continue
                rows.append({"id": cid, "name": v.get("name") or str(cid),
                             "title": "", "alias": al})
        except Exception:
            rows = []
    if rows:
        rows.sort(key=lambda r: r["name"])
        _CHAMP_LIST_CACHE.update(at=now, rows=rows)
        try:
            os.makedirs(paths.APP_DIR, exist_ok=True)
            with open(_CHAMP_LIST_FILE, "w", encoding="utf-8") as f:
                json.dump({"at": int(now), "rows": rows}, f, ensure_ascii=False)
        except OSError:
            pass
    return list(rows)


# 本赛季「分路任务」装备 id -> 分路。LCU 老战绩里的 timeline.lane/role 经常是错的
# （例如整局 10 个人全是 lane=NONE role=SUPPORT），但 stats.roleBoundItem 记的是
# 这局领到的分路任务装备，最准；下路做完任务后 roleBoundItem 会变成鞋子、辅助会变成
# 控制守卫，这时再退回 timeline（按 role=SUPPORT 判辅助）。
_ROLE_ITEM_IDS = {
    1200: "top", 1222: "top", 1220: "top", 1221: "top",
    1201: "middle", 1206: "middle",
    1202: "bottom", 1207: "bottom",
    1203: "utility", 1208: "utility",
    1204: "jungle", 1205: "jungle", 1209: "jungle", 1210: "jungle", 1211: "jungle",
}
_ROLE_ITEM_KEY = (("上路", "top"), ("中路", "middle"), ("下路", "bottom"),
                  ("辅助", "utility"), ("打野", "jungle"))

# 有分路的地图：召唤师峡谷(11) 与 经典模式(453)；大乱斗(12)、斗魂等没有分路
_RIFT_MAPS = (11, 453)
_ROLE_VALID = ("top", "jungle", "middle", "bottom", "utility")


def _role_of(p: dict, items: dict | None = None) -> str:
    """判断这名玩家这局的分路。

    优先级：分路任务装备 roleBoundItem（本赛季最准）> SGP 的 teamPosition
    > individualPosition > timeline.lane/role。LCU 老数据的 timeline 经常是错的
    （整局 10 人全是 lane=NONE role=SUPPORT 之类），只作最后兜底。
    """
    st = p.get("stats") or {}
    rb = st.get("roleBoundItem") or 0
    if rb:
        try:
            r = _ROLE_ITEM_IDS.get(int(rb))
        except (TypeError, ValueError):
            r = None
        if not r and items:
            nm = (items.get(str(rb)) or {}).get("name") or ""
            for kw, rr in _ROLE_ITEM_KEY:
                if kw in nm:
                    r = rr
                    break
        if r:
            return r
    pos = (p.get("teamPosition") or "").strip().lower()
    if pos not in _ROLE_VALID:
        pos = (p.get("individualPosition") or "").strip().lower()
    if pos in _ROLE_VALID:
        return pos
    tl = p.get("timeline") or {}
    lane = (tl.get("lane") or "").upper()
    role = (tl.get("role") or "").upper()
    if lane == "BOTTOM" and role == "SUPPORT":
        return "utility"
    if lane in ("TOP", "JUNGLE", "MIDDLE", "BOTTOM"):
        return lane.lower()
    if role == "SUPPORT":
        return "utility"
    if role == "DUO":
        return "bottom"
    return ""


def _norm_game(game: dict, puuid: str | None, champ_map: dict, detail: bool = False,
               items: dict | None = None) -> dict:
    idents = _identities(game)
    parts = game.get("participants") or []
    mine = None
    for p in parts:
        pl = idents.get(p.get("participantId")) or {}
        if puuid and pl.get("puuid") == puuid:
            mine = (p, pl)
            break
    if mine is None and parts:
        mine = (parts[0], idents.get(parts[0].get("participantId")) or {})
    p, pl = mine if mine else ({}, {})

    mid = game.get("mapId") or 0
    # 只有召唤师峡谷 / 经典模式有分路，大乱斗、斗魂等一律不显示分路
    rift = (mid in _RIFT_MAPS) or (not mid and (game.get("gameMode") or "") == "CLASSIC")
    rows = []
    for x in parts:
        ip = idents.get(x.get("participantId")) or {}
        rows.append({
            "team": x.get("teamId"),
            "champion": _champ_name(champ_map, x.get("championId")),
            "championId": x.get("championId"),
            "name": ip.get("gameName") or ip.get("summonerName") or ip.get("displayName") or "",
            "tag": ip.get("tagLine") or "",
            "puuid": ip.get("puuid"),
            "level": _stat(x, "champLevel") or 0,
            "kills": _stat(x, "kills"),
            "deaths": _stat(x, "deaths"),
            "assists": _stat(x, "assists"),
            "cs": _stat(x, "totalMinionsKilled") + _stat(x, "neutralMinionsKilled"),
            "gold": _stat(x, "goldEarned"),
            "damage": _stat(x, "totalDamageDealtToChampions"),
            "taken": _stat(x, "totalDamageTaken"),
            "wards": _stat(x, "wardsPlaced"),
            "turret": _stat(x, "damageDealtToTurrets"),
            "vision": _stat(x, "visionScore"),
            "items": [_stat(x, f"item{i}", 0) for i in range(7)],
            "spells": [x.get("spell1Id"), x.get("spell2Id")],
            # 符文：perk0 是主系基石，perk1-3 主系，perk4-5 副系，perk6-8 属性碎片
            "perks": [_stat(x, f"perk{i}", 0) for i in range(9)],
            "perkPrimary": _stat(x, "perkPrimaryStyle", 0),
            "perkSub": _stat(x, "perkSubStyle", 0),
            "position": _role_of(x, items) if rift else "",
        })

    pos = _role_of(p, items) if rift else ""
    # 重开局（/remake）：优先用官方的早期投降标志；LCU 摘要偶尔缺该字段，
    # 用时长兜底（正常对局不会在 5 分钟内结束，重开一般 3 分钟左右）。
    # 时长单位不统一：LCU 近期对局/详情的 gameDuration 是秒（如 580），
    # SGP 经 _sgp_to_lcu 可能已换成毫秒（580000）；统一折算成秒再判断，输出也用秒。
    try:
        raw_dur = float(game.get("gameDuration") or 0)
    except (TypeError, ValueError):
        raw_dur = 0.0
    dur_sec = raw_dur / 1000.0 if raw_dur >= 100000 else raw_dur
    remake = bool(game.get("gameEndedInEarlySurrender"))
    if not remake:
        for x in parts:
            if x.get("gameEndedInEarlySurrender"):
                remake = True
                break
    if not remake and 0 < dur_sec < 300:
        remake = True
    out = {
        "gameId": game.get("gameId"),
        "mode": game.get("gameMode"),
        "mapId": game.get("mapId") or 0,
        "queueId": game.get("queueId"),
        "duration": int(round(dur_sec)),
        "created": game.get("gameCreation") or 0,
        "champion": _champ_name(champ_map, p.get("championId")),
        "championId": p.get("championId"),
        "kills": _stat(p, "kills"),
        "deaths": _stat(p, "deaths"),
        "assists": _stat(p, "assists"),
        "win": bool(_stat(p, "win", False)),
        "remake": bool(remake),
        "cs": _stat(p, "totalMinionsKilled") + _stat(p, "neutralMinionsKilled"),
        "gold": _stat(p, "goldEarned"),
        "damage": _stat(p, "totalDamageDealtToChampions"),
        "taken": _stat(p, "totalDamageTaken"),
        "wards": _stat(p, "wardsPlaced"),
        "turret": _stat(p, "damageDealtToTurrets"),
        "vision": _stat(p, "visionScore"),
        "level": _stat(p, "champLevel") or 0,
        "position": pos,
        "spell1Id": p.get("spell1Id") or 0,
        "spell2Id": p.get("spell2Id") or 0,
    }
    if detail:
        out["players"] = rows
    return out


def _recent_record(client, puuid: str, champ_map: dict, n: int = 10,
                   items: dict | None = None) -> dict:
    # 战绩列表：SGP 为主（带 teamPosition，分路准确、支持翻页），
    # 但 SGP 有延迟，刚打完的局要过一会儿才出现；LCU 的最近战绩（客户端「近期对局」同源）
    # 更新更快，所以由 _match_list 用 LCU 把 SGP 还没同步的新局补到最前面。
    try:
        games, _src = _match_list(client, puuid, 0, n)
    except Exception:
        games = []
    games = games[:n]
    wins = 0
    rows = []
    for g in games:
        v = _norm_game(g, puuid, champ_map, items=items)
        wins += 1 if v["win"] else 0
        rows.append(v)
    return {"total": len(rows), "wins": wins, "games": rows}


# ---------------- 国服 SGP 深战绩（LCU 只给最近 20 场，翻页要靠 SGP）

_SGP_HOSTS = {
    "HN1": "https://hn1-k8s-sgp.lol.qq.com:21019",
    "HN10": "https://hn10-k8s-sgp.lol.qq.com:21019",
    "TJ100": "https://tj100-sgp.lol.qq.com:21019",
    "TJ101": "https://tj101-sgp.lol.qq.com:21019",
    "NJ100": "https://nj100-sgp.lol.qq.com:21019",
    "GZ100": "https://gz100-sgp.lol.qq.com:21019",
    "CQ100": "https://cq100-sgp.lol.qq.com:21019",
    "BGP2": "https://bgp2-k8s-sgp.lol.qq.com:21019",
    "PBE": "https://pbe-sgp.lol.qq.com:21019",
    "PREPBE": "https://prepbe-sgp.lol.qq.com:21019",
}
_SGP_UA = "LeagueOfLegendsClient/14.13.596.7996 (rcp-be-lol-match-history)"
_SGP_TOKENS: dict = {}      # 端口 -> (取到时间, accessToken)


def _sgp_base(client) -> str:
    reg = (getattr(client, "region", None) or "").strip().upper()
    return _SGP_HOSTS.get(reg, "")


def _sgp_token(client) -> str:
    port = getattr(client, "port", 0)
    now = time.time()
    hit = _SGP_TOKENS.get(port)
    if hit and now - hit[0] < 900:
        return hit[1]
    try:
        d = client.get("/entitlements/v1/token") or {}
    except Exception:
        d = {}
    tok = d.get("accessToken") if isinstance(d, dict) else ""
    if tok:
        _SGP_TOKENS[port] = (now, tok)
    return tok or ""


def _sgp_get(client, path: str):
    """向国服 SGP 发 GET（不走系统代理、不校验证书）；返回 (状态码, JSON)。"""
    base = _sgp_base(client)
    tok = _sgp_token(client)
    if not base or not tok:
        return 0, None
    try:
        import ssl
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=ctx))
        req = urllib.request.Request(base + path, headers={
            "Authorization": "Bearer " + tok,
            "User-Agent": _SGP_UA,
            "Accept": "application/json",
        })
        with opener.open(req, timeout=12) as r:
            raw = r.read()
            return r.status, (json.loads(raw.decode("utf-8", "replace")) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


# SGP（match-v5）里每个玩家真实分路信息缓存：gameId -> {puuid: {...}}
# LCU 的对局详情没有 teamPosition、timeline 又经常是错的，打开详情时用它补齐
_SGP_ROLES: dict = {}
_SGP_MISS: dict = {}          # 查过但没找到的 gameId -> 时间（10 分钟内不重复翻页）
_SGP_ROLES_MAX = 4000


def _sgp_cache_roles(gid: int, p: dict) -> None:
    pu = p.get("puuid") or ""
    if not pu:
        return
    roles = _SGP_ROLES.get(gid)
    if roles is None:
        roles = {}
        _SGP_ROLES[gid] = roles
        if len(_SGP_ROLES) > _SGP_ROLES_MAX:
            for k in list(_SGP_ROLES.keys())[:len(_SGP_ROLES) - _SGP_ROLES_MAX // 2]:
                _SGP_ROLES.pop(k, None)
    roles[pu] = {
        "tp": p.get("teamPosition") or "",
        "ip": p.get("individualPosition") or "",
        "lane": p.get("lane") or "",
        "role": p.get("role") or "",
        "rbi": p.get("roleBoundItem") or 0,
    }


def _sgp_roles_of(client, puuid: str, game_id) -> dict:
    """查某局全部玩家的 SGP 分路信息；缓存没有就翻这个人的 SGP 战绩页找（最多 60 场）。"""
    try:
        gid = int(game_id or 0)
    except (TypeError, ValueError):
        return {}
    roles = _SGP_ROLES.get(gid)
    if roles:
        return roles
    if not puuid:
        return {}
    now = time.time()
    if now - _SGP_MISS.get(gid, 0) < 60:
        return {}
    for off in (0, 20, 40):
        try:
            games = _sgp_match_list(client, puuid, off, 20) or []
        except Exception:
            break
        roles = _SGP_ROLES.get(gid)
        if roles:
            return roles
        if len(games) < 20:
            break
    if len(_SGP_MISS) > 2000:
        _SGP_MISS.clear()
    _SGP_MISS[gid] = time.time()
    return {}


def _merge_sgp_roles(client, g: dict, puuid: str, game_id) -> None:
    """把 SGP 的 teamPosition 等分路信息合并进 LCU 对局详情的 participants（原地修改）。"""
    roles = _sgp_roles_of(client, puuid, game_id)
    if not roles or not isinstance(g, dict):
        return
    idents = _identities(g)
    for p in g.get("participants") or []:
        pl = idents.get(p.get("participantId")) or {}
        r = roles.get(pl.get("puuid") or "")
        if not r:
            continue
        if r.get("tp"):
            p["teamPosition"] = r["tp"]
        if r.get("ip"):
            p["individualPosition"] = r["ip"]
        if r.get("lane") or r.get("role"):
            p["timeline"] = {"lane": r.get("lane") or "", "role": r.get("role") or ""}
        st = p.get("stats")
        if not isinstance(st, dict):
            st = {}
            p["stats"] = st
        if not st.get("roleBoundItem") and r.get("rbi"):
            st["roleBoundItem"] = r["rbi"]


def _sgp_to_lcu(g: dict):
    """把 SGP（match-v5 风格）对局转成 LCU 战绩结构，复用 _norm_game。"""
    try:
        gid = int(g.get("gameId") or 0)
    except (TypeError, ValueError):
        return None
    if gid <= 0:
        return None
    parts = g.get("participants") or []
    if not isinstance(parts, list) or not parts:
        return None
    lcu_parts, idents = [], []
    for i, p in enumerate(parts, 1):
        if not isinstance(p, dict):
            continue
        try:
            _sgp_cache_roles(gid, p)
        except Exception:
            pass
        pid = p.get("participantId") or i
        perks = p.get("perks") if isinstance(p.get("perks"), dict) else {}
        perk_ids = list(perks.get("perkIds") or [])
        stats = {
            "champLevel": p.get("champLevel") or 0,
            "kills": p.get("kills") or 0,
            "deaths": p.get("deaths") or 0,
            "assists": p.get("assists") or 0,
            "totalMinionsKilled": p.get("totalMinionsKilled") or 0,
            "neutralMinionsKilled": p.get("neutralMinionsKilled") or 0,
            "goldEarned": p.get("goldEarned") or 0,
            "totalDamageDealtToChampions": p.get("totalDamageDealtToChampions") or 0,
            "totalDamageTaken": p.get("totalDamageTaken") or 0,
            "wardsPlaced": p.get("wardsPlaced") or 0,
            "damageDealtToTurrets": p.get("damageDealtToTurrets") or 0,
            "visionScore": p.get("visionScore") or 0,
            "win": bool(p.get("win")),
            "roleBoundItem": p.get("roleBoundItem") or 0,
            "perkPrimaryStyle": perks.get("perkStyle") or 0,
            "perkSubStyle": perks.get("perkSubStyle") or 0,
        }
        for k in range(7):
            stats["item%d" % k] = p.get("item%d" % k) or 0
        for k in range(9):
            stats["perk%d" % k] = perk_ids[k] if k < len(perk_ids) else 0
        lcu_parts.append({
            "participantId": pid,
            "teamId": p.get("teamId"),
            "championId": p.get("championId") or 0,
            "spell1Id": p.get("spell1Id") or 0,
            "spell2Id": p.get("spell2Id") or 0,
            "teamPosition": p.get("teamPosition") or "",
            "individualPosition": p.get("individualPosition") or "",
            "gameEndedInEarlySurrender": bool(p.get("gameEndedInEarlySurrender")),
            "timeline": {"lane": p.get("lane") or "", "role": p.get("role") or ""},
            "stats": stats,
        })
        idents.append({
            "participantId": pid,
            "player": {
                "puuid": p.get("puuid") or "",
                "gameName": p.get("riotIdGameName") or p.get("summonerName") or "",
                "tagLine": p.get("riotIdTagline") or "",
                "summonerName": p.get("summonerName") or p.get("riotIdGameName") or "",
                "profileIcon": p.get("profileIcon") or 0,
            },
        })
    if not lcu_parts:
        return None
    dur = g.get("gameDuration") or 0
    if dur and dur < 100000:        # match-v5 的时长是秒，LCU 是毫秒
        dur = dur * 1000
    return {
        "gameId": gid,
        "gameMode": g.get("gameMode") or "",
        "mapId": g.get("mapId") or 0,
        "queueId": g.get("queueId") or 0,
        "gameDuration": dur,
        "gameCreation": g.get("gameCreation") or 0,
        "gameEndedInEarlySurrender": g.get("gameEndedInEarlySurrender"),
        "teams": g.get("teams") or [],
        "participants": lcu_parts,
        "participantIdentities": idents,
    }


def _sgp_match_list(client, puuid: str, offset: int, count: int):
    """按 startIndex/count 从 SGP 拉一页战绩（LCU 兼容格式）；不可用/失败返回 None。"""
    if not puuid:
        return None
    st, d = _sgp_get(
        client,
        f"/match-history-query/v1/products/lol/player/{urllib.parse.quote(puuid)}/SUMMARY"
        f"?startIndex={int(offset)}&count={int(count)}")
    if st != 200 or not isinstance(d, dict):
        return None
    out = []
    for item in d.get("games") or []:
        if not isinstance(item, dict):
            continue
        j = item.get("json")
        if isinstance(j, str):
            try:
                j = json.loads(j)
            except ValueError:
                continue
        if not isinstance(j, dict):
            continue
        g = _sgp_to_lcu(j)
        if g:
            out.append(g)
    return out


def _lcu_recent(client, puuid: str, count: int = 20):
    """LCU 的最近战绩（和客户端「近期对局」同源，刚打完的局比 SGP 先出现）。"""
    if not puuid:
        return []
    try:
        data = client.matches(puuid, 0, count) or {}
        gs = ((data.get("games") or {}).get("games") or [])
        return gs[:count]
    except Exception:
        return []


def _match_list(client, puuid: str, offset: int = 0, count: int = 20):
    """统一战绩列表（新→旧），返回 (games, source)。

    SGP 支持任意翻页、分路准确，但有延迟：刚打完的局要过一两分钟才同步。
    LCU 的最近 20 场和客户端「近期对局」同源、更新更及时，所以用 LCU 里比 SGP
    最新一局还新的对局补到最前面，保证上一把能立刻出现在战绩里。
    """
    offset = max(0, int(offset or 0))
    count = max(1, int(count or 20))
    want = offset + count
    sgp = []
    try:
        off = 0
        while len(sgp) < want:
            page = _sgp_match_list(client, puuid, off, 20) or []
            if not page:
                break
            have = {g.get("gameId") for g in sgp}
            fresh = [g for g in page if g.get("gameId") not in have]
            if not fresh:
                break
            sgp.extend(fresh)
            if len(page) < 20:
                break
            off += 20
    except Exception:
        sgp = []
    lcu = _lcu_recent(client, puuid, 20)
    if not sgp:
        # SGP 不可用：退回 LCU（只有最近 20 场）
        return lcu[offset:offset + count], "lcu"
    newest = max((g.get("gameId") or 0) for g in sgp)
    extra = [g for g in lcu if (g.get("gameId") or 0) > newest]
    if extra:
        extra.sort(key=lambda g: g.get("gameId") or 0, reverse=True)
    return (extra + sgp)[offset:offset + count], "sgp"


def _profile_payload(client, who: dict) -> dict:
    """玩家资料 + 单双/灵活排位统计（战绩页顶部个人信息卡用）。"""
    puuid = who.get("puuid")
    icon_id = who.get("profileIconId") or 0
    rk = {}
    if puuid:
        try:
            rk = client.get(f"/lol-ranked/v1/ranked-stats/{puuid}") or {}
        except Exception:
            rk = {}
    qm = (rk.get("queueMap") or {}) if isinstance(rk, dict) else {}
    prev_tier = (rk.get("highestPreviousSeasonEndTier") or "") if isinstance(rk, dict) else ""
    prev_div = (rk.get("highestPreviousSeasonEndDivision") or "") if isinstance(rk, dict) else ""
    rows = []
    for key, label in (("RANKED_SOLO_5x5", "单/双排"), ("RANKED_FLEX_SR", "灵活排位")):
        q = qm.get(key) or {}
        wins = int(q.get("wins") or 0)
        losses = int(q.get("losses") or 0)
        total = wins + losses
        rows.append({
            "label": label,
            "tier": q.get("tier") or "",
            "division": q.get("division") or "",
            "lp": q.get("leaguePoints") or 0,
            "wins": wins, "losses": losses, "total": total,
            "rate": (round(wins * 100.0 / total) if total else None),
            "highTier": q.get("highestTier") or "",
            "highDivision": q.get("highestDivision") or "",
            "prevTier": prev_tier, "prevDivision": prev_div,
        })
    return {
        "name": who.get("gameName") or who.get("displayName") or "",
        "tag": who.get("tagLine") or "",
        "level": who.get("summonerLevel") or 0,
        "xpPercent": who.get("percentCompleteForNextLevel") or 0,
        "icon": icon_id,
        "iconPath": (f"/lol-game-data/assets/v1/profile-icons/{icon_id}.jpg"
                     if icon_id else ""),
        "puuid": puuid,
        "queues": rows,
    }


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "Talon/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静音
        pass

    # ---------- 响应

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

    def _err(self, msg: str, code: int = 400):
        self._json({"ok": False, "error": msg}, code)

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    # ---------- 路由

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path
        try:
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/web/"):
                return self._static(path[5:])
            if path == "/api/status":
                return self._json(self.api_status())
            if path == "/api/ping":
                return self._json({"app": "lol-helper", "ok": True})  # 单实例标识，改名不影响
            if path == "/api/version":
                return self._json({"ok": True, "version": updater.APP_VERSION})
            if path == "/api/lock":
                return self._json(LOCK.status())
            if path == "/api/live":
                snap = live.snapshot()
                if snap:
                    snap = _live_with_ids(snap)
                return self._json(snap or {"ok": False, "reason": "不在对局中"})
            if path == "/api/lcu/me":
                return self._json(self.api_me())
            if path == "/api/lcu/matches":
                return self._json(self.api_matches(
                    int((q.get("count") or ["20"])[0]),
                    int((q.get("offset") or ["0"])[0])))
            if path == "/api/lcu/search":
                return self._json(self.api_search(
                    q.get("q", [""])[0],
                    int((q.get("count", ["20"])[0])),
                    (q.get("puuid") or [""])[0],
                    int((q.get("offset", ["0"])[0]))))
            if path == "/api/lcu/match":
                return self._json(self.api_match(q.get("id", [""])[0],
                                                (q.get("puuid") or [""])[0]))
            if path == "/api/lcu/mastery":
                return self._json(self.api_mastery())
            if path == "/api/lcu/champselect":
                return self._json(self.api_champselect(
                    (q.get("records") or ["0"])[0] == "1"))
            if path == "/api/lcu/pregame":
                return self._json(self.api_pregame(
                    force=(q.get("force") or ["0"])[0] == "1"))
            if path == "/api/asset":
                return self._asset((q.get("p") or [""])[0])
            if path == "/api/social/marks":
                return self._json({"ok": True, "marks": social.all_marks()})
            if path == "/api/social/encounters":
                return self._json({"ok": True, "rows": social.recent_encounters(
                    int((q.get("count") or ["30"])[0]))})
            if path == "/api/social/check":
                puuid = (q.get("puuid") or [""])[0]
                return self._json({"ok": True, "mark": social.is_marked(puuid),
                                   "encounter": social.encounter(puuid)})
            if path == "/api/prefs":
                cfg = paths.load_config()
                prefs = dict(PREF_DEFAULTS)
                for k in prefs:
                    if k in cfg:
                        prefs[k] = cfg[k]
                prefs["autoKick"] = _norm_autokick(cfg.get("autoKick"))
                prefs["autoActions"] = _norm_auto_actions(cfg.get("autoActions"))
                return self._json({"ok": True, "prefs": prefs})
            if path == "/api/autoactions":
                # 自动操作运行状态 + 最近操作记录（客户端页展示用）
                with _get_monitor()._lock:
                    snap = {"phase": _AUTO["phase"], "active": _AUTO["active"],
                            "state": dict(_AUTO["state"]), "log": list(_AUTO["log"][:30])}
                snap["ok"] = True
                return self._json(snap)
            if path == "/api/champions":
                return self._json({"ok": True, "champions": _champ_list()})
            if path == "/api/autokick":
                # 自动踢人运行状态 + 最近踢人记录（客户端页展示用）
                with _get_monitor()._lock:
                    snap = {"active": _AUTOKICK["active"], "leader": _AUTOKICK["leader"],
                            "in_lobby": _AUTOKICK["in_lobby"],
                            "log": list(_AUTOKICK["log"])}
                snap["ok"] = True
                return self._json(snap)
            if path == "/api/profile":
                return self._json(self.api_profile())
            if path == "/api/lcu/ranked":
                return self._json(self.api_ranked())
            if path == "/api/lcu/spectate":
                return self._json(self.api_spectate(q.get("puuid", [""])[0]))
            return self._err("not found", 404)
        except Exception as e:
            return self._err(f"{type(e).__name__}: {e}", 500)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/api/lock/snapshot":
                return self._json(LOCK.take_snapshot())
            if u.path == "/api/lock/enable":
                return self._json(LOCK.enable())
            if u.path == "/api/lock/disable":
                return self._json(LOCK.disable())
            if u.path == "/api/lock/restore":
                return self._json(LOCK.restore_all())
            if u.path == "/api/lock/rescan":
                LOCK.refresh_dirs(force=True)
                return self._json(LOCK.status())
            if u.path == "/api/social/mark":
                b = self._body() or {}
                puuid = b.get("puuid", "")
                if not puuid:
                    return self._err("缺少 puuid", 400)
                return self._json({"ok": True, "mark": social.mark(
                    puuid, b.get("name", ""), b.get("reason", ""), b.get("note", ""))})
            if u.path == "/api/social/unmark":
                return self._json({"ok": social.unmark((self._body() or {}).get("puuid", ""))})
            if u.path == "/api/social/encounter":
                b = self._body() or {}
                social.record_encounter(b.get("puuid", ""), b.get("name", ""),
                                        b.get("champion", ""), b.get("win"))
                return self._json({"ok": True})
            if u.path == "/api/install":
                p = (self._body() or {}).get("path", "")
                ok = paths.set_install(p)
                LOCK.refresh_dirs(force=True)
                return self._json({"ok": ok, "status": LOCK.status()})
            if u.path == "/api/elevate":
                return self._json(elevate())
            if u.path == "/api/prefs":
                b = self._body() or {}
                cfg = paths.load_config()
                for k in PREF_DEFAULTS:
                    if k in b:
                        if k == "autoKick":
                            cfg[k] = _norm_autokick(b[k])
                        elif k == "autoActions":
                            cfg[k] = _norm_auto_actions(b[k])
                        else:
                            cfg[k] = b[k]
                paths.save_config(cfg)
                return self._json({"ok": True, "prefs": cfg})
            if u.path == "/api/profile":
                return self._json(self.api_set_profile(self._body() or {}))
            if u.path == "/api/lcu/fix-window":
                return self._json(fix_lcu_window())
            if u.path == "/api/lcu/restart":
                return self._json(restart_client())
            if u.path == "/api/update/check":
                return self._json(updater.check_update())
            if u.path == "/api/update/apply":
                b = self._body() or {}
                res = updater.apply_update(b.get("url", ""), b.get("sha256", ""))
                self._json(res)
                if res.get("ok"):
                    # 给替换脚本一点时间等当前进程退出，然后自动关闭程序
                    threading.Timer(0.8, lambda: os._exit(0)).start()
                return
            if u.path == "/api/cache/clear":
                n = 0
                for name in ("champions.json", "champion-icons", "item-icons"):
                    p = os.path.join(paths.APP_DIR, name)
                    try:
                        if os.path.isdir(p):
                            n += sum(len(f) for _, _, f in os.walk(p))
                            shutil.rmtree(p, ignore_errors=True)
                        elif os.path.isfile(p):
                            os.remove(p)
                            n += 1
                    except OSError:
                        pass
                return self._json({"ok": True, "count": n})
            if u.path == "/api/data/open":
                try:
                    os.startfile(paths.APP_DIR)  # noqa: S606
                    return self._json({"ok": True})
                except OSError as e:
                    return self._json({"ok": False, "error": str(e)})
            if u.path == "/api/quit":
                self._json({"ok": True})
                threading.Timer(0.3, lambda: os._exit(0)).start()
                return
            return self._err("not found", 404)
        except Exception as e:
            return self._err(f"{type(e).__name__}: {e}", 500)

    # ---------- 静态资源

    def _static(self, rel: str):
        rel = rel.replace("\\", "/").lstrip("/")
        full = os.path.normpath(os.path.join(WEB, rel))
        if not full.startswith(WEB) or not os.path.isfile(full):
            return self._err("not found", 404)
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)

    def _asset(self, p: str):
        """代理客户端自带的静态资源（英雄头像等），只允许 game-data 路径。"""
        if not p.startswith("/lol-game-data/assets/"):
            return self._err("forbidden", 403)
        client, _ = discover()
        if not client:
            return self._err("lcu unavailable", 503)
        try:
            data, ctype = client.raw(p)
        except Exception:
            return self._err("asset failed", 502)
        self._send(200, data, ctype)

    # ---------- API

    def api_status(self) -> dict:
        """状态快照（监控线程维护）+ 锁定状态。只读内存，不再每次现查 LCU。"""
        mon = _get_monitor()
        if not mon.is_alive():
            mon.tick_now()
        out = dict(mon.status_snapshot())
        out["admin"] = is_admin()
        out["lock"] = LOCK.status()
        # 注意：不要在 status 里调 live.fetch()。对局未开时它要等 2.5s 超时。
        out["uptime"] = int(time.time() - START)
        return out

    def api_me(self) -> dict:
        client, reason = discover()
        if not client:
            return {"ok": False, "reason": reason}
        me = client.me() or {}
        ranked = client.ranked() or {}
        queues = []
        qmap = ranked.get("queueMap") if isinstance(ranked, dict) else None
        if isinstance(qmap, dict):
            for q in qmap.values():
                if isinstance(q, dict) and q.get("queueType") and q.get("tier"):
                    queues.append({
                        "queue": q.get("queueType"),
                        "tier": q.get("tier"),
                        "division": q.get("division"),
                        "lp": q.get("leaguePoints"),
                        "wins": q.get("wins"),
                        "losses": q.get("losses"),
                    })
        return {
            "ok": True,
            "name": me.get("gameName") or me.get("displayName"),
            "tag": me.get("tagLine"),
            "level": me.get("summonerLevel"),
            "icon": me.get("profileIconId"),
            "puuid": me.get("puuid"),
            "ranked": queues,
            "profile": _profile_payload(client, me),
        }

    def api_search(self, query: str, count: int = 20, puuid: str = "", offset: int = 0) -> dict:
        """按 Riot ID 或 puuid 搜索任意玩家的近期战绩。

        点界面上的玩家 ID 时会直接带 puuid，不依赖客户端按名字反查（名字带特殊字符/改名时容易查不到）。
        """
        query = (query or "").strip()
        puuid = (puuid or "").strip()
        if not query and not puuid:
            return {"ok": False, "reason": "请输入玩家名"}
        client, reason = discover()
        if not client:
            return {"ok": False, "reason": reason}
        who = None
        if puuid:
            # 国服 LCU 的 by-puuid 接口可能 404，失败就继续用名字查
            try:
                who = client.summoner_by_puuid(puuid)
            except Exception:
                who = None
        if not isinstance(who, dict) and query:
            # LCU 的 name 参数需要 Riot ID（游戏名#标签）
            enc = urllib.parse.quote(query)
            try:
                data, _ = client.raw(f"/lol-summoner/v1/summoners?name={enc}", timeout=6)
                got = json.loads(data.decode("utf-8", "replace"))
                # 带了 puuid 时要求查到的是同一个人，避免改名/重名串号
                if isinstance(got, dict) and (not puuid or got.get("puuid") == puuid):
                    who = got
            except Exception:
                who = None
        if (not isinstance(who, dict) or not who.get("puuid")) and puuid:
            # 再兜底：从最近一局里找这个 puuid 的名字
            try:
                m0 = client.matches(puuid, 0, 1) or {}
                g0 = ((m0.get("games") or {}).get("games") or [])
                if g0:
                    det = client.match_detail(g0[0].get("gameId")) or {}
                    for ident in (det.get("participantIdentities") or []):
                        pl = ident.get("player") or {}
                        if pl.get("puuid") == puuid:
                            who = {"puuid": puuid,
                                   "gameName": pl.get("gameName") or pl.get("summonerName") or "",
                                   "tagLine": pl.get("tagLine") or ""}
                            break
            except Exception:
                pass
        if not isinstance(who, dict) or not who.get("puuid"):
            if not puuid:
                return {"ok": False, "reason": "找不到该玩家（试试 游戏名#标签）"}
            # 只有 puuid 时也照样能查战绩，名字从 query 里拆
            who = {"puuid": puuid}
        puuid = who.get("puuid")
        champ_map = client.champions()
        count = max(1, min(count, 50))
        offset = max(0, int(offset or 0))
        games = None
        source = "sgp"
        try:
            games, source = _match_list(client, puuid, offset, count)
        except Exception:
            games = None
        if games is None:
            source = "lcu"
            try:
                data = client.matches(puuid, offset, offset + count) or {}
            except Exception:
                data = {}
            games = ((data.get("games") or {}).get("games") or [])[:count]
        qname, _, qtag = query.partition("#")
        champ_name = who.get("gameName") or who.get("displayName") or qname or query
        tag = who.get("tagLine") or qtag or ""
        rows = [_norm_game(g, puuid, champ_map, items=(_meta(client).get("items") or {})) for g in games]
        for r in rows:
            qid = r.get("queueId") or 0
            cid = r.get("championId") or 0
            r["modeLabel"] = QUEUE_NAME.get(qid) or MODE_FALLBACK.get(r.get("mode"), r.get("mode") or "其他")
            r["championIcon"] = (f"/lol-game-data/assets/v1/champion-icons/{cid}.png"
                                 if cid > 0 else "")
        wins = sum(1 for r in rows if r["win"])
        prof = _profile_payload(client, who)
        if not prof.get("name"):
            prof["name"] = champ_name
        if not prof.get("tag"):
            prof["tag"] = tag
        return {"ok": True, "player": {"name": champ_name, "tag": tag,
                                       "puuid": puuid, "level": who.get("summonerLevel") or 0},
                "profile": prof,
                "games": rows, "wins": wins, "total": len(rows),
                "offset": offset, "source": source}

    def api_matches(self, count: int, offset: int = 0) -> dict:
        client, reason = discover()
        if not client:
            return {"ok": False, "reason": reason}
        me = client.me() or {}
        puuid = me.get("puuid")
        if not puuid:
            return {"ok": False, "reason": "拿不到当前账号信息"}
        champ_map = client.champions()
        count = max(1, min(count, 50))
        # 优先走国服 SGP（支持任意翻页）；不可用时退回 LCU（只给最近 20 场）。
        # _match_list 会用 LCU 补上 SGP 还没同步的刚打完的局。
        games = None
        source = "sgp"
        try:
            games, source = _match_list(client, puuid, offset, count)
        except Exception:
            games = None
        if games is None:
            source = "lcu"
            data = client.matches(puuid, offset, offset + count)
            games = ((data or {}).get("games") or {}).get("games") or []
            games = games[:count]
        rows = [_norm_game(g, puuid, champ_map, items=(_meta(client).get("items") or {})) for g in games]
        for r in rows:
            # 只有助手亲眼看着打完的局才有分数变化，其余为 None（前端不显示）
            r["lp"] = LP.get(r["gameId"])
            qid = r.get("queueId") or 0
            cid = r.get("championId") or 0
            r["modeLabel"] = QUEUE_NAME.get(qid) or MODE_FALLBACK.get(r.get("mode"), r.get("mode") or "其他")
            r["championIcon"] = (f"/lol-game-data/assets/v1/champion-icons/{cid}.png"
                                 if cid > 0 else "")
        wins = sum(1 for r in rows if r["win"])
        return {"ok": True, "games": rows, "wins": wins, "total": len(rows),
                "offset": offset, "source": source}

    def api_match(self, game_id: str, puuid: str = "") -> dict:
        client, reason = discover()
        if not client:
            return {"ok": False, "reason": reason}
        if not game_id:
            return {"ok": False, "reason": "缺少 gameId"}
        g = client.match_detail(game_id)
        if not g:
            return {"ok": False, "reason": "拿不到对局详情"}
        me = client.me() or {}
        # 搜别人时用对方的 puuid 定位“我的数据”，否则用当前登录账号
        who = puuid or me.get("puuid")
        # LCU 详情没有 teamPosition、timeline 经常是错的 → 用 SGP 的准确分路补齐
        try:
            _merge_sgp_roles(client, g, who, game_id)
        except Exception:
            pass
        game = _norm_game(g, who, client.champions(), detail=True,
                          items=(_meta(client).get("items") or {}))
        game["myPuuid"] = who
        meta = _meta(client)
        qid = game.get("queueId") or 0
        game["modeLabel"] = QUEUE_NAME.get(qid) or MODE_FALLBACK.get(
            game.get("mode"), game.get("mode") or "其他")
        for p in game["players"]:
            # 装备固定 7 格（0-5 常规栏 + 6 饰品），空格留 None 让前端画空槽
            p["items"] = [
                ({"id": i, "name": meta["items"].get(str(i), {}).get("name"),
                  "icon": meta["items"].get(str(i), {}).get("icon"),
                  "desc": meta["items"].get(str(i), {}).get("desc")}
                 if i else None)
                for i in p["items"]
            ]
            p["spells"] = [
                ({"id": s, "name": meta["spells"].get(str(s), {}).get("name"),
                  "icon": meta["spells"].get(str(s), {}).get("icon"),
                  "desc": meta["spells"].get(str(s), {}).get("desc")}
                 if s else None)
                for s in p["spells"]
            ]
            p["perks"] = [meta["perks"].get(str(x)) if x else None for x in p["perks"]]
            p["perkPrimary"] = meta["styles"].get(str(p.get("perkPrimary") or ""))
            p["perkSub"] = meta["styles"].get(str(p.get("perkSub") or ""))
        game["lp"] = LP.get(game_id)
        return {"ok": True, "game": game}

    def api_profile(self) -> dict:
        """读自己的聊天状态与签名（只影响自己显示）。"""
        client, reason = discover()
        if not client:
            return {"ok": False, "reason": reason}
        me = client.get("/lol-chat/v1/me") or {}
        return {
            "ok": True,
            "availability": me.get("availability") or "chat",
            "statusMessage": me.get("statusMessage") or "",
        }

    def api_set_profile(self, body: dict) -> dict:
        """改签名 / 在线状态，只写 lol-chat/v1/me，不碰对局和游戏数据。"""
        client, reason = discover()
        if not client:
            return {"ok": False, "reason": reason}
        patch = {}
        if "statusMessage" in body:
            patch["statusMessage"] = str(body["statusMessage"])[:255]
        if "availability" in body:
            av = body["availability"]
            if av not in ("chat", "away", "dnd", "offline", "mobile"):
                return {"ok": False, "error": "无效在线状态"}
            patch["availability"] = av
        if not patch:
            return {"ok": False, "error": "没有要修改的内容"}
        r = client.put("/lol-chat/v1/me", patch)
        if r is None:
            return {"ok": False, "error": "写入失败，客户端可能不允许修改"}
        return {"ok": True, "profile": self.api_profile()}

    def api_ranked(self) -> dict:
        """赛季最高段位等详情（只读 GET）。"""
        client, reason = discover()
        if not client:
            return {"ok": False, "reason": reason}
        raw = client.ranked() or {}
        if not isinstance(raw, dict):
            return {"ok": False, "reason": "排位数据格式异常"}
        qmap = raw.get("queueMap") or {}
        queues = []
        for q, v in (qmap.items() if isinstance(qmap, dict) else []):
            if not isinstance(v, dict) or not v.get("tier"):
                continue
            queues.append({
                "queue": q, "queueType": v.get("queueType"),
                "tier": v.get("tier"), "division": v.get("division"),
                "lp": v.get("leaguePoints"), "wins": v.get("wins"),
                "losses": v.get("losses"),
                "highestTier": v.get("highestTier"),
                "highestDivision": v.get("highestDivision"),
                "highestLeaguePoints": v.get("highestLeaguePoints"),
            })
        he = raw.get("highestRankedEntry") or {}
        return {
            "ok": True, "queues": queues,
            "seasonHighest": {
                "tier": he.get("highestTier") or raw.get("highestCurrentSeasonReachedTierSR"),
                "division": he.get("highestDivision"),
                "lp": he.get("leaguePoints"),
            },
            "prevSeason": {
                "tier": raw.get("highestPreviousSeasonEndTier"),
                "division": raw.get("highestPreviousSeasonEndDivision"),
            },
        }

    def api_spectate(self, puuid: str = "") -> dict:
        """观战入口：只提供只读检查，不代为启动观战。"""
        client, reason = discover()
        if not client:
            return {"ok": False, "reason": reason}
        me = client.me() or {}
        if puuid and puuid == me.get("puuid"):
            return {"ok": False, "reason": "不能观战自己"}
        return {
            "ok": True, "available": False,
            "reason": "国服客户端未提供可用的只读观战查询接口",
            "hint": "可在客户端好友列表右键好友选择观战；此工具不代为发起观战。",
        }

    def api_mastery(self) -> dict:
        client, reason = discover()
        if not client:
            return {"ok": False, "reason": reason}
        me = client.me() or {}
        puuid = me.get("puuid")
        if not puuid:
            return {"ok": False, "reason": "拿不到当前账号信息"}
        rows = client.get(f"/lol-champion-mastery/v1/{puuid}/champion-mastery") or []
        champ_map = client.champions()
        out = []
        for r in rows:
            cid = str(r.get("championId"))
            info = champ_map.get(cid) or {}
            out.append({
                "championId": r.get("championId"),
                "champion": info.get("name") or cid,
                "level": r.get("championLevel"),
                "points": r.get("championPoints"),
                "lastPlay": r.get("lastPlayTime"),
            })
        out.sort(key=lambda x: -(x["points"] or 0))
        return {"ok": True, "mastery": out}

    def api_pregame(self, force: bool = False) -> dict:
        """战绩矩阵快照（监控线程维护，只读内存，毫秒级返回）。

        数据源优先级（在监控线程里处理）：
          ChampSelect 会话 > gameflow gameData > 组队房间 lobby 成员。
        """
        mon = _get_monitor()
        if force:
            _PLAYER_CACHE.clear()
            mon.tick_now()
        elif not mon.is_alive():
            mon.tick_now()
        return mon.pregame_snapshot()

    def api_champselect(self, with_records: bool = False) -> dict:
        client, reason = discover()
        if not client:
            return {"ok": False, "reason": reason}
        s = client.champ_select()
        if not s:
            return {"ok": False, "reason": "当前不在选人阶段"}
        champ_map = client.champions()
        local = s.get("localPlayerCellId")

        def pack(team_key: str):
            out = []
            for m in s.get(team_key) or []:
                sid = m.get("summonerId")
                info = client.summoner(sid) if sid else None
                name = ""
                puuid = None
                if isinstance(info, dict):
                    name = info.get("gameName") or info.get("displayName") or ""
                    puuid = info.get("puuid")
                out.append({
                    "cellId": m.get("cellId"),
                    "champion": _champ_name(champ_map, m.get("championId")) if m.get("championId") else "",
                    "championId": m.get("championId"),
                    "position": m.get("assignedPosition") or "",
                    "name": name or ("(隐藏)" if not sid else ""),
                    "isLocal": m.get("cellId") == local,
                    "record": None,
                    "_puuid": puuid,
                })
            return out

        my = pack("myTeam")
        their = pack("theirTeam")

        # 战绩并发拉，最多 3 路：串行 5 个人会干等五六秒
        if with_records:
            todo = [r for r in my + their if r.get("_puuid")]
            if todo:
                def grab(r):
                    try:
                        rec = _recent_record(client, r["_puuid"], champ_map, 8)
                        k = sum(g["kills"] for g in rec["games"])
                        d = sum(g["deaths"] for g in rec["games"])
                        a = sum(g["assists"] for g in rec["games"])
                        r["record"] = {
                            "total": rec["total"], "wins": rec["wins"],
                            "kills": k, "deaths": d, "assists": a,
                            "champions": [g["champion"] for g in rec["games"][:3]],
                        }
                    except Exception:
                        pass
                with ThreadPoolExecutor(max_workers=3) as pool:
                    list(pool.map(grab, todo))

        for r in my + their:
            r.pop("_puuid", None)

        return {"ok": True, "phase": client.phase(), "myTeam": my, "theirTeam": their}


# ---------------------------------------------------------------- 提权重启

def _fit_lcu_size(ww: int, wh: int) -> tuple[int, int]:
    """按显示器工作区（不含任务栏）算客户端窗口大小：16:9、宽约 85%，上限 1920、下限 960。"""
    w = max(960, min(1920, int(round(ww * 0.85))))
    w = min(w, int(ww * 0.95))
    h = int(round(w * 9 / 16))
    if h > int(wh * 0.9):
        h = int(round(wh * 0.9))
        w = int(round(h * 16 / 9))
    w = max(640, min(w, ww))
    h = max(360, min(h, wh))
    return w, h


def fix_lcu_window() -> dict:
    """把客户端窗口重置为适合当前屏幕的大小并居中（纯 Win32，不提权）。

    不再写死 1600×900：按客户端所在显示器的工作区（已扣掉任务栏）自适应，
    16:9、宽度约 85%（上限 1920×1080、下限 960×540），并居中到该显示器；
    多显示器时跟着客户端当前所在的屏幕走。只用线程级 DPI 感知，
    不改整个进程的 DPI 模式（避免影响同进程里的 Qt 界面）。
    """
    if os.name != "nt":
        return {"ok": False, "error": "仅 Windows 支持"}
    u = None
    old_ctx = None
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        try:
            fn = u.SetThreadDpiAwarenessContext
            fn.restype = ctypes.c_void_p
            fn.argtypes = [ctypes.c_void_p]
            old_ctx = fn(ctypes.c_void_p(-4))   # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        except Exception:
            old_ctx = None
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, wintypes.BOOL]
        try:
            pids = set(paths.client_pids())
        except Exception:
            pids = set()
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, lp):
            try:
                if not u.IsWindow(h) or not u.IsWindowVisible(h):
                    return True
                # 优先按进程认窗口（不受标题语言/版本影响）
                if pids:
                    pid = wintypes.DWORD(0)
                    u.GetWindowThreadProcessId(h, ctypes.byref(pid))
                    if pid.value in pids and u.GetWindowTextLengthW(h):
                        found.append((h, 0))
                        return True
                n = u.GetWindowTextLengthW(h)
                if n:
                    b = ctypes.create_unicode_buffer(n + 1)
                    u.GetWindowTextW(h, b, n + 1)
                    if b.value.strip() == "League of Legends":
                        found.append((h, 1))
            except Exception:
                pass
            return True

        u.EnumWindows(cb, 0)
        if not found:
            return {"ok": False, "error": "没找到客户端窗口，请先启动游戏"}
        found.sort(key=lambda x: x[1])
        hwnd = found[0][0]

        # 取客户端窗口所在显示器的工作区（不含任务栏）；失败退回主屏
        class _RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                        ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT),
                        ("rcWork", _RECT), ("dwFlags", wintypes.DWORD)]

        wl = wt = 0
        wr, wb = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
        try:
            u.MonitorFromWindow.restype = wintypes.HMONITOR
            u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
            mon = u.MonitorFromWindow(hwnd, 2)      # MONITOR_DEFAULTTONEAREST
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if mon and u.GetMonitorInfoW(mon, ctypes.byref(mi)):
                wk = mi.rcWork
                if wk.right > wk.left and wk.bottom > wk.top:
                    wl, wt, wr, wb = wk.left, wk.top, wk.right, wk.bottom
        except Exception:
            pass
        ww, wh = max(640, wr - wl), max(480, wb - wt)

        # 16:9 自适应：宽约 85%，上限 1920（2K 及以上），下限 960；高度不超过工作区 90%
        w, h = _fit_lcu_size(ww, wh)
        x = wl + (ww - w) // 2
        y = wt + (wh - h) // 2
        u.ShowWindow(hwnd, 9)   # SW_RESTORE
        if not u.MoveWindow(hwnd, x, y, w, h, True):
            err = ctypes.get_last_error()
            if err == 5:
                return {"ok": False, "need_admin": True,
                        "error": "权限不足：客户端以管理员身份运行，需要以管理员身份打开本工具"}
            return {"ok": False, "error": f"调整窗口失败（错误码 {err}）"}
        return {"ok": True, "size": f"{w}x{h}", "pos": f"{x},{y}",
                "work": f"{ww}x{wh}"}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        if u is not None and old_ctx:
            try:
                u.SetThreadDpiAwarenessContext(ctypes.c_void_p(old_ctx))
            except Exception:
                pass


def restart_client() -> dict:
    """重启客户端：关掉当前进程再重新启动（会中断当前排队/对局）。"""
    client, reason = discover()
    if not client:
        return {"ok": False, "error": reason}
    try:
        import subprocess
        # 优先从运行中的客户端进程拿 exe 路径（装在自定义目录也能重启）
        exe = ""
        try:
            exe = paths.client_exe(force=True)
        except Exception:
            exe = ""
        if not exe:
            install = paths.detect_install(force=True) or ""
            for root, dirs, files in os.walk(install):
                if "LeagueClientUx.exe" in files:
                    exe = os.path.join(root, "LeagueClientUx.exe")
                    break
        if not exe:
            return {"ok": False, "error": "找不到 LeagueClientUx.exe"}
        subprocess.run(["taskkill", "/F", "/IM", "LeagueClientUx.exe"],
                       capture_output=True, timeout=10,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        # 等旧进程真正退出再启动，避免新进程被一起杀掉或抢不到单实例
        t0 = time.time()
        while time.time() - t0 < 6:
            try:
                if not paths.client_pids():
                    break
            except Exception:
                break
            time.sleep(0.3)
        try:
            if paths.client_pids():
                return {"ok": False, "need_admin": (not is_admin()),
                        "error": "结束客户端进程失败（客户端可能以管理员身份运行，需要以管理员身份打开本工具）"}
        except Exception:
            pass
        subprocess.Popen([exe], cwd=os.path.dirname(exe), close_fds=True)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def elevate() -> dict:
    if is_admin():
        return {"ok": True, "already": True}
    try:
        import ctypes
        exe = sys.executable
        if FROZEN:
            params = "--relaunch"
        else:
            params = f'"{os.path.join(ROOT, "app.py")}" --relaunch'
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, ROOT, 1)
        if rc > 32:
            # 提权实例会自己挑一个空闲端口并弹出窗口，当前实例随后退出
            threading.Timer(1.5, lambda: os._exit(0)).start()
            return {"ok": True, "launched": True}
        return {"ok": False, "error": f"提权被拒绝 (code {rc})"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------- 启动

def pick_port(preferred: int = 17321) -> int:
    for p in (preferred, 0):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            port = s.getsockname()[1]
            s.close()
            return port
        except OSError:
            s.close()
    return preferred


def _already_running(port: int = 17321) -> bool:
    """已有一个实例在跑时，不再启动第二个，直接打开它的界面。"""
    ports = [port]
    # 提权重启后新实例可能用了随机端口（旧实例还占着默认端口），以 port.txt 为准再查一次
    try:
        with open(os.path.join(paths.APP_DIR, "port.txt"), "r", encoding="utf-8") as f:
            p2 = int((f.read() or "").strip() or 0)
        if p2 and p2 not in ports:
            ports.append(p2)
    except Exception:
        pass
    for p in ports:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{p}/api/ping", timeout=0.8) as r:
                if json.loads(r.read().decode("utf-8")).get("app") == "lol-helper":
                    return True
        except Exception:
            pass
    return False


def main() -> None:
    _init_logging()
    paths.ensure_app_dir()

    if _already_running() and "--relaunch" not in sys.argv:
        print("Talon 已在运行。", flush=True)
        return

    LOCK.start()
    LP.start()
    # 后台常驻监控：持续轮询 LCU 维护状态/战绩矩阵快照，界面轮询接口直接读内存
    mon = _get_monitor()
    mon.start()
    try:
        mon.tick_now()      # 先跑一轮，服务起来后接口立即可用
    except Exception:
        pass
    port = pick_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    out = [
        "=" * 56,
        "  Talon 已启动",
        f"  地址: {url}",
        f"  权限: {'管理员' if is_admin() else '普通用户'}",
        f"  安装: {LOCK.install or '未找到'}",
        f"  配置: {LOCK.config_dir or '未找到'}",
        "  关闭窗口即退出",
        "=" * 56,
    ]
    print("\n".join(out), flush=True)

    # 把实际端口写出去，给原生 Qt 界面用
    try:
        with open(os.path.join(paths.APP_DIR, "port.txt"), "w", encoding="utf-8") as f:
            f.write(str(port))
    except OSError:
        pass

    # 服务放后台线程；原生 Qt 窗口必须在主线程
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    if "--no-browser" in sys.argv:          # 无界面模式（自动化测试用）
        _block_forever()
    else:
        from ui_qt import run as run_qt
        run_qt()                            # 主线程跑 Qt，关窗即退出
        os._exit(0)


def _block_forever() -> None:
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        LOCK.stop()


def _have_webview() -> bool:
    try:
        import webview  # noqa: F401
        return True
    except Exception:
        return False


def _run_window(url: str) -> None:
    """独立桌面窗口：没有地址栏、没有标签页，像普通软件一样。"""
    import webview

    icon = os.path.join(ROOT, "build", "app.ico")
    webview.create_window(
        "Talon", url,
        width=1180, height=780,
        min_size=(920, 600),
        background_color="#0f1216",   # 和页面底色一致，避免白闪
        text_select=False,
    )
    webview.start(icon=icon if os.path.exists(icon) else None)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        tb = traceback.format_exc()
        try:
            with open(os.path.join(paths.APP_DIR, "crash.log"), "w", encoding="utf-8") as f:
                f.write(tb)
        except OSError:
            pass
        _fatal("启动失败：\n\n" + tb[-1200:])
        raise
