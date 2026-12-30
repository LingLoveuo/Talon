# -*- coding: utf-8 -*-
"""本地玩家标记与遭遇记录。

只存本地 JSON，不上传、不改客户端。数据放在程序旁 data/players.json。
"""
from __future__ import annotations

import json
import os
import threading
import time

from . import paths

STORE = os.path.join(paths.APP_DIR, "players.json")
_lock = threading.Lock()

REASONS = ("不想遇到", "挂机", "送人头", "骂人", "代练", "其他")


def _load() -> dict:
    try:
        with open(STORE, "r", encoding="utf-8") as f:
            d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("marks"), dict):
                return d
    except (OSError, ValueError):
        pass
    return {"marks": {}, "encounters": []}


def _save(d: dict) -> None:
    try:
        os.makedirs(os.path.dirname(STORE), exist_ok=True)
        tmp = STORE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, STORE)
    except OSError:
        pass


def all_marks() -> list:
    with _lock:
        d = _load()
    out = list(d["marks"].values())
    out.sort(key=lambda x: x.get("at", 0), reverse=True)
    return out


def mark(puuid: str, name: str = "", reason: str = "", note: str = "") -> dict:
    with _lock:
        d = _load()
        old = d["marks"].get(puuid, {})
        row = {
            "puuid": puuid,
            "name": name or old.get("name", ""),
            "reason": reason or old.get("reason", ""),
            "note": note or old.get("note", ""),
            "at": old.get("at", int(time.time())),
            "count": old.get("count", 0),
        }
        d["marks"][puuid] = row
        _save(d)
        return row


def unmark(puuid: str) -> bool:
    with _lock:
        d = _load()
        if puuid not in d["marks"]:
            return False
        del d["marks"][puuid]
        _save(d)
        return True


def is_marked(puuid: str) -> dict | None:
    with _lock:
        return _load()["marks"].get(puuid)


def record_encounter(puuid: str, name: str, champion: str = "", win: bool | None = None) -> None:
    """记录遇到过一次（用于"遇到过 N 次"），只在本地累积。"""
    if not puuid:
        return
    with _lock:
        d = _load()
        e = d["encounters"]
        now = int(time.time())
        # 同一天同一人只算一次，避免刷新页面重复累加
        for row in e:
            if row.get("puuid") == puuid and now - row.get("last", 0) < 86400:
                row["last"] = now
                if name:
                    row["name"] = name
                row["times"] = row.get("times", 1) + 1
                break
        else:
            e.append({"puuid": puuid, "name": name, "champion": champion,
                      "win": win, "first": now, "last": now, "times": 1})
        if len(e) > 3000:
            e[:] = e[-3000:]
        m = d["marks"].get(puuid)
        if m:
            m["count"] = m.get("count", 0) + 1
        _save(d)


def encounter(puuid: str) -> dict | None:
    with _lock:
        for row in _load()["encounters"]:
            if row.get("puuid") == puuid:
                return row
    return None


def recent_encounters(n: int = 30) -> list:
    with _lock:
        e = _load()["encounters"]
    e.sort(key=lambda x: x.get("last", 0), reverse=True)
    return e[:n]
