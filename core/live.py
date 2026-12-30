# -*- coding: utf-8 -*-
"""对局实时数据：拳头自带的 Live Client Data 本地接口（127.0.0.1:2999）。

只读、无需令牌、不注入、不读内存。对局结束端口即关闭。

刻意不做的两件事：
  * 不推算「敌方技能冷却」——接口不提供，只能靠读内存，本工具不做
  * 不推算「经济差」——接口只给补刀/击杀/视野，金币只有自己可见，
    硬算出来是假数据，所以只展示真实可得的字段
"""
from __future__ import annotations

import json
import ssl
import urllib.request

BASE = "https://127.0.0.1:2999/liveclientdata"
TIMEOUT = 2.5

DRAGON_FIRST = 300
DRAGON_RESPAWN = 300
BARON_FIRST = 1200
BARON_RESPAWN = 360
ELDER_DELAY = 360

_NOTABLE = {
    "ChampionKill": "击杀",
    "DragonKill": "小龙",
    "BaronKill": "大龙",
    "HeraldKill": "峡谷先锋",
    "TurretKilled": "防御塔",
    "InhibKilled": "水晶",
    "FirstBlood": "一血",
    "Multikill": "多杀",
    "Ace": "团灭",
}


def _ctx():
    c = ssl.create_default_context()
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE
    return c


def fetch() -> dict | None:
    try:
        with urllib.request.urlopen(f"{BASE}/allgamedata", context=_ctx(), timeout=TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _fmt(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec // 60}:{sec % 60:02d}"


def _dragon_timer(events: list, game_time: float) -> dict:
    kills = [e for e in events if e.get("EventName") == "DragonKill"]
    if not kills:
        left = DRAGON_FIRST - game_time
        return {"label": "小龙", "state": "spawning" if left > 0 else "alive",
                "next": _fmt(left) if left > 0 else "已刷新", "killed": 0}
    last = max(k["EventTime"] for k in kills)
    left = last + DRAGON_RESPAWN - game_time
    elder = len(kills) >= 4
    return {
        "label": "远古龙" if elder else "小龙",
        "state": "spawning" if left > 0 else "alive",
        "next": _fmt(left) if left > 0 else "已刷新",
        "killed": len(kills),
    }


def _baron_timer(events: list, game_time: float) -> dict:
    kills = [e for e in events if e.get("EventName") == "BaronKill"]
    if not kills:
        left = BARON_FIRST - game_time
        return {"label": "大龙", "state": "spawning" if left > 0 else "alive",
                "next": _fmt(left) if left > 0 else "已刷新", "killed": 0}
    last = max(k["EventTime"] for k in kills)
    left = last + BARON_RESPAWN - game_time
    return {"label": "大龙", "state": "spawning" if left > 0 else "alive",
            "next": _fmt(left) if left > 0 else "已刷新", "killed": len(kills)}


def snapshot() -> dict | None:
    data = fetch()
    if not data:
        return None
    gd = data.get("gameData") or {}
    game_time = float(gd.get("gameTime") or 0)
    events = (data.get("events") or {}).get("Events") or []

    players = []
    teams = {}
    for p in data.get("allPlayers") or []:
        sc = p.get("scores") or {}
        team = p.get("team") or "?"
        sp = p.get("summonerSpells") or {}
        spells = []
        if isinstance(sp, dict):
            for v in sp.values():
                if isinstance(v, dict) and v.get("displayName"):
                    spells.append(v["displayName"])
        teams.setdefault(team, {"kills": 0, "cs": 0, "wards": 0.0, "deaths": 0})
        teams[team]["kills"] += int(sc.get("kills") or 0)
        teams[team]["deaths"] += int(sc.get("deaths") or 0)
        teams[team]["cs"] += int(sc.get("creepScore") or 0)
        teams[team]["wards"] += float(sc.get("wardScore") or 0)
        players.append({
            "team": team,
            "name": p.get("riotId") or p.get("riotIdGameName") or p.get("summonerName") or "?",
            "champion": p.get("championName") or "?",
            "raw": p.get("rawChampionName") or "",
            "level": p.get("level"),
            "kills": int(sc.get("kills") or 0),
            "deaths": int(sc.get("deaths") or 0),
            "assists": int(sc.get("assists") or 0),
            "cs": int(sc.get("creepScore") or 0),
            "wards": round(float(sc.get("wardScore") or 0), 1),
            "items": [i.get("itemID") for i in (p.get("items") or [])],
            "isDead": bool(p.get("isDead")),
            "respawn": round(float(p.get("respawnTimer") or 0)),
            "spells": spells,
            "position": p.get("position") or "",
        })

    order = [p for p in players if p["team"] == "ORDER"]
    chaos = [p for p in players if p["team"] == "CHAOS"]

    recent = []
    for e in events:
        name = e.get("EventName")
        if name not in _NOTABLE:
            continue
        text = _NOTABLE[name]
        if name == "ChampionKill":
            text = f"{e.get('KillerName', '?')} 击杀 {e.get('VictimName', '?')}"
        elif name in ("DragonKill", "BaronKill", "HeraldKill"):
            text = f"{e.get('KillerName', '?')} 拿下{_NOTABLE[name]}"
        elif name == "TurretKilled":
            text = f"{e.get('KillerName', '?')} 推掉防御塔"
        elif name == "InhibKilled":
            text = f"{e.get('KillerName', '?')} 摧毁水晶"
        recent.append({"at": _fmt(e.get("EventTime") or 0), "text": text})
    recent = recent[-8:][::-1]

    return {
        "ok": True,
        "gameTime": _fmt(game_time),
        "gameTimeSec": round(game_time),
        "gameMode": gd.get("gameMode"),
        "mapName": gd.get("mapName"),
        "teams": teams,
        "order": sorted(order, key=lambda x: -(x["level"] or 0)),
        "chaos": sorted(chaos, key=lambda x: -(x["level"] or 0)),
        "timers": [_dragon_timer(events, game_time), _baron_timer(events, game_time)],
        "events": recent,
        "me": (data.get("activePlayer") or {}).get("summonerName"),
    }
