"""BP 页（选人阶段）整形逻辑的离线自测。

用一份与国服 LCU /lol-champ-select/v1/session 同结构的数据喂进去，
验证 app.api_champselect() 的打包逻辑不会崩、字段对得上。
不进游戏、不连客户端、不需要管理员。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app  # noqa: E402

CHAMPS = {
    "1": {"name": "黑暗之女", "alias": "Annie"},
    "64": {"name": "盲僧", "alias": "LeeSin"},
    "103": {"name": "九尾妖狐", "alias": "Ahri"},
    "222": {"name": "暴走萝莉", "alias": "Jinx"},
    "412": {"name": "魂锁典狱长", "alias": "Thresh"},
    "875": {"name": "沙漠死神", "alias": "Sett"},
}

SUMMONERS = {
    1001: {"gameName": "小森蛙", "puuid": "puuid-local"},
    1002: {"gameName": "队友一", "puuid": "puuid-a"},
    1003: {"gameName": "队友二", "puuid": "puuid-b"},
    1004: {"gameName": "队友三", "puuid": "puuid-c"},
    1005: {"gameName": "队友四", "puuid": "puuid-d"},
}

# 真实 session 的关键结构：敌方 summonerId 恒为 0（拳头就是不给看）
SESSION = {
    "localPlayerCellId": 2,
    "myTeam": [
        {"cellId": 0, "championId": 875, "assignedPosition": "top", "summonerId": 1001},
        {"cellId": 1, "championId": 64, "assignedPosition": "jungle", "summonerId": 1002},
        {"cellId": 2, "championId": 103, "assignedPosition": "middle", "summonerId": 1003},
        {"cellId": 3, "championId": 222, "assignedPosition": "bottom", "summonerId": 1004},
        {"cellId": 4, "championId": 0, "assignedPosition": "utility", "summonerId": 1005},
    ],
    "theirTeam": [
        {"cellId": 5, "championId": 1, "assignedPosition": "", "summonerId": 0},
        {"cellId": 6, "championId": 0, "assignedPosition": "", "summonerId": 0},
        {"cellId": 7, "championId": 0, "assignedPosition": "", "summonerId": 0},
        {"cellId": 8, "championId": 0, "assignedPosition": "", "summonerId": 0},
        {"cellId": 9, "championId": 0, "assignedPosition": "", "summonerId": 0},
    ],
    "actions": [[{"actorCellId": 2, "championId": 103, "type": "pick", "completed": True}]],
    "timer": {"phase": "BAN_PICK", "adjustedTimeLeftInPhase": 27000},
}


def make_game(puuid, idx, win):
    """造一场国服结构的战绩。"""
    return {
        "gameId": 7000000 + idx,
        "gameMode": "CLASSIC",
        "queueId": 420,
        "gameDuration": 1800,
        "gameCreation": 1700000000000 + idx,
        "participantIdentities": [
            {"participantId": 1, "player": {"puuid": puuid, "gameName": "我"}},
            {"participantId": 2, "player": {"puuid": "x", "gameName": "对手"}},
        ],
        "participants": [
            {
                "participantId": 1, "teamId": 100, "championId": 103,
                "teamPosition": "MIDDLE",
                "stats": {
                    "win": win, "kills": 8, "deaths": 2, "assists": 5,
                    "totalMinionsKilled": 180, "neutralMinionsKilled": 12,
                    "goldEarned": 12000, "totalDamageDealtToChampions": 24000,
                    "visionScore": 18,
                    "item0": 1001, "item1": 3157, "item2": 0, "item3": 0,
                    "item4": 0, "item5": 0, "item6": 3340,
                },
            },
            {
                "participantId": 2, "teamId": 200, "championId": 1,
                "teamPosition": "MIDDLE",
                "stats": {"win": not win, "kills": 2, "deaths": 8, "assists": 3},
            },
        ],
    }


class FakeClient:
    """国服 /lol-match-history 会忽略 endIndex，这里故意多返回几场。"""

    def __init__(self, games_per_call=12, matches_none=False):
        self.calls = []
        self.games_per_call = games_per_call
        self.matches_none = matches_none

    def phase(self):
        return "ChampSelect"

    def champ_select(self):
        return SESSION

    def champions(self):
        return CHAMPS

    def summoner(self, sid):
        return SUMMONERS.get(sid)

    def matches(self, puuid, begin, end):
        self.calls.append((puuid, begin, end))
        if self.matches_none:
            return None
        games = [make_game(puuid, i, i % 3 != 0) for i in range(self.games_per_call)]
        return {"games": {"games": games}}


def run(client, with_records=True):
    """绕开真实 HTTP，直接调 Handler 上的业务方法。"""
    app.discover = lambda: (client, "ok")
    h = app.Handler.__new__(app.Handler)  # 不绑定 socket
    return app.Handler.api_champselect(h, with_records=with_records)


def main():
    fails = []

    def check(cond, msg):
        if cond:
            print(f"  ok   {msg}")
        else:
            print(f"  FAIL {msg}")
            fails.append(msg)

    print("[1] 基础结构")
    c = FakeClient()
    r = run(c, with_records=False)
    check(r.get("ok") is True, "ok=True")
    check(r.get("phase") == "ChampSelect", "phase 透传")
    check(len(r["myTeam"]) == 5, "我方 5 人")
    check(len(r["theirTeam"]) == 5, "敌方 5 人")

    print("[2] 英雄名解析")
    names = [m["champion"] for m in r["myTeam"]]
    check(names[0] == "沙漠死神", f"championId 875 -> {names[0]}")
    check(names[4] == "", "未选英雄 championId=0 -> 空串（不是 '?' 也不是 '0'）")

    print("[3] 本人标记")
    local = [m for m in r["myTeam"] if m["isLocal"]]
    check(len(local) == 1 and local[0]["cellId"] == 2, "localPlayerCellId=2 命中且唯一")

    print("[4] 名字与位置")
    check(r["myTeam"][0]["name"] == "小森蛙", "summonerId -> gameName")
    check(r["myTeam"][0]["position"] == "top", "assignedPosition 透传")

    print("[5] 敌方不可见（拳头的真实限制）")
    check(all(m["name"] == "(隐藏)" for m in r["theirTeam"]), "敌方全部 (隐藏)")
    check(all(m["record"] is None for m in r["theirTeam"]), "敌方不拉战绩（summonerId=0 直接跳过）")
    check(len(c.calls) == 0, "with_records=False 时不发任何战绩请求")

    print("[6] 战绩聚合 + 国服截断")
    c = FakeClient(games_per_call=12)
    r = run(c, with_records=True)
    rec = r["myTeam"][0]["record"]
    check(rec is not None, "我方拉到 record")
    check(rec["total"] == 8, f"要 8 场就只算 8 场（实际 {rec['total']}，接口返回了 12）")
    check(rec["wins"] == 5, f"胜场按 win 字段统计（{rec['wins']}/8，i%3==0 的 3 场为负）")
    check(len(rec["champions"]) == 3, "最近 3 个英雄")
    check(rec["kills"] == 8 * 8, f"KDA 求和 kills={rec['kills']}")
    check(len(c.calls) == 5, f"5 个队友各拉一次（实际 {len(c.calls)}）")

    print("[7] 接口返回空/None 时不崩")
    c = FakeClient(matches_none=True)
    r = run(c, with_records=True)
    check(r.get("ok") is True, "matches 返回 None 仍 ok")
    check(not r["myTeam"][0]["record"] or r["myTeam"][0]["record"]["total"] == 0,
          "record 退化为 0 场（前端渲染成 —，不报错）")

    print("[8] with_records=False 走轻量路径")
    c = FakeClient()
    r = run(c, with_records=False)
    check(all(m["record"] is None for m in r["myTeam"]), "关掉后不带 record")
    check(len(c.calls) == 0, "不发战绩请求")

    print("[9] 内部字段不外泄")
    leaked = [k for m in r["myTeam"] + r["theirTeam"] for k in m if k.startswith("_")]
    check(not leaked, f"响应里没有 _ 前缀的内部字段（发现 {leaked}）")

    print()
    if fails:
        print(f"FAILED ({len(fails)})")
        for f in fails:
            print("  -", f)
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
