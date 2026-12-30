# -*- coding: utf-8 -*-
"""胜点变化记录器的离线自测。

不连客户端：monkeypatch core.lp_tracker.discover 返回假 client，
直接喂"上一秒 LP / 这一秒 LP"两个快照，验证差值算得对不对、
以及重开（LP 不变）时不会凭空造出一条记录。
"""
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import lp_tracker as lpm  # noqa: E402


class FakeClient:
    def __init__(self):
        self.rank = {}      # queue -> dict
        self.games = []     # 战绩列表（新的在前）

    def ranked(self):
        return {"queueMap": {k: dict(v) for k, v in self.rank.items()}}

    def me(self):
        return {"puuid": "puuid-me", "summonerId": 1}

    def matches(self, puuid, begin, end):
        return {"games": {"games": [dict(g) for g in self.games]}}


def game(gid, queue=420, age=60):
    """age = 这局是多久以前打完的（秒）。默认 1 分钟前，算"刚打完"。"""
    return {"gameId": gid, "queueId": queue,
            "gameCreation": int(time.time() * 1000) - age * 1000}


def main():
    tmp = tempfile.mkdtemp(prefix="lptest-")
    path = os.path.join(tmp, "lp.json")
    fails = []

    def check(cond, msg):
        print(("  ok   " if cond else "  FAIL ") + msg)
        if not cond:
            fails.append(msg)

    c = FakeClient()
    lpm.discover = lambda force=False: (c, "ok")
    lpm.ATTACH_DELAY = 0
    lpm.ATTACH_TRIES = 2

    t = lpm.LPTracker(path)

    def set_rank(tier, div, lp, wins=10, losses=8, queue="RANKED_SOLO_5x5"):
        c.rank = {queue: {"tier": tier, "division": div, "leaguePoints": lp,
                          "wins": wins, "losses": losses}}

    print("[1] 首次只做基线，不产生记录")
    set_rank("DIAMOND", "I", 45)
    t._tick()
    check(t.count() == 0, "首次 tick 不记录")

    print("[2] 赢一局 +23")
    c.games = [game(7001), game(7000)]
    set_rank("DIAMOND", "I", 68, wins=11, losses=8)
    t._tick()
    r = t.get(7001)
    check(r is not None, "记到了新对局 7001")
    check(r and r["delta"] == 23, f"delta=+23（实际 {r and r['delta']}）")
    check(r and r["promo"] is False, "非晋级赛")
    check(t.get(7000) is None, "没把变化算到旧对局上")

    print("[3] 重开 / 挂机保护：LP 不变，不产生记录")
    c.games = [game(7002), game(7001), game(7000)]
    t._tick()
    check(t.get(7002) is None, "7002 没有记录（前端就不会显示角标）")
    check(t.count() == 1, "记录数仍是 1")

    print("[4] 输一局 -18")
    c.games = [game(7003), game(7002), game(7001)]
    set_rank("DIAMOND", "I", 50, wins=11, losses=9)
    t._tick()
    r = t.get(7003)
    check(r and r["delta"] == -18, f"delta=-18（实际 {r and r['delta']}）")

    print("[5] 小段晋级：钻石二 92 +25 -> 钻石一 17（跨 100 结转）")
    set_rank("DIAMOND", "II", 92)
    c.games = []                   # 基线 tick 时清空，免得抓到未记录的旧局
    t._tick()
    c.games = [game(7004), game(7003)]
    set_rank("DIAMOND", "I", 17, wins=12, losses=9)
    t._tick()
    r = t.get(7004)
    check(r and r["delta"] == 25, f"结转后 delta=+25（实际 {r and r['delta']}）")
    check(r and r["label"] == "晋级", f"label=晋级（实际 {r and r['label']}）")

    print("[6] 小段降级：钻石一 5 -20 -> 钻石二 85")
    set_rank("DIAMOND", "I", 5)
    c.games = []
    t._tick()
    c.games = [game(7005), game(7004)]
    set_rank("DIAMOND", "II", 85, wins=12, losses=10)
    t._tick()
    r = t.get(7005)
    check(r and r["delta"] == -20, f"delta=-20（实际 {r and r['delta']}）")
    check(r and r["label"] == "降级", f"label=降级（实际 {r and r['label']}）")

    print("[7] 大段晋级：钻石一 90 -> 大师 15，只给标签不给数字")
    set_rank("DIAMOND", "I", 90)
    c.games = []
    t._tick()
    c.games = [game(7006), game(7005)]
    set_rank("MASTER", "I", 15, wins=13, losses=10)
    t._tick()
    r = t.get(7006)
    check(r and r["delta"] is None, f"delta=None（实际 {r and r['delta']}）")
    check(r and r["label"] == "晋级", f"label=晋级（实际 {r and r['label']}）")

    print("[8] 灵活排位单独记账，不串到单双排")
    set_rank("PLATINUM", "II", 40, queue="RANKED_FLEX_SR")
    c.games = []
    t._tick()
    c.games = [game(7007, queue=440), game(7006)]
    set_rank("PLATINUM", "II", 62, wins=3, losses=1, queue="RANKED_FLEX_SR")
    t._tick()
    r = t.get(7007)
    check(r is not None and r["delta"] == 22, f"灵活排 +22（实际 {r and r['delta']}）")
    check(r and r["q"] == "RANKED_FLEX_SR", "队列标记正确")

    print("[9] 大乱斗/匹配没有 LP 队列，不产生记录")
    before = t.count()
    c.games = [game(7008, queue=450), game(7007)]
    t._tick()
    check(t.count() == before, "无段位队列不变动，记录数不变")

    print("[10] LP 变了但只有很久以前的局 -> 不硬记")
    before = t.count()
    set_rank("PLATINUM", "II", 90, wins=4, losses=1, queue="RANKED_FLEX_SR")
    c.games = [game(7009, queue=440, age=5 * 3600), game(7007)]
    t._tick()
    check(t.count() == before, "5 小时前的局不认，宁可不显示也不记错")

    print("[11] 重启后从磁盘读回")
    t2 = lpm.LPTracker(path)
    check(t2.count() == t.count(), f"落盘后条数一致（{t2.count()}）")
    check(t2.get(7001) and t2.get(7001)["delta"] == 23, "旧记录内容完整")

    print()
    shutil.rmtree(tmp, ignore_errors=True)
    if fails:
        print(f"FAILED ({len(fails)})")
        for f in fails:
            print("  -", f)
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
