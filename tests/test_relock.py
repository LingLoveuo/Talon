# -*- coding: utf-8 -*-
"""隔离测试：完整复现「锁定 → 关软件 → 换号 → 重开软件」流程。

核心期望：重开后必须把设置锁回开启锁定时的基准，
不能因为账号变了就重新快照成新账号的设置。
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from core import paths
from core import settings_lock as sl

install = paths.detect_install()
real_cfg = paths.active_config_dir(install) if install else None
client_cfg = os.path.join(install, "LeagueClient", "Config") if install else None
if not real_cfg:
    print("跳过：没找到游戏配置目录")
    sys.exit(0)

tmp = tempfile.mkdtemp(prefix="relock_")
app = os.path.join(tmp, "app")
os.makedirs(app, exist_ok=True)
for kind, names in paths.CONFIG_FILES.items():
    src_dir = real_cfg if kind == "game" else client_cfg
    for n in names:
        s = os.path.join(src_dir or "", n)
        if os.path.isfile(s):
            shutil.copy2(s, os.path.join(tmp, n))

paths.STATE_PATH = os.path.join(app, "lock_state.json")
paths.BACKUP_DIR = os.path.join(app, "settings_backup")
paths.detect_install = lambda force=False: tmp
paths.config_dir_for = lambda kind, inst: tmp if inst else None
sl._game_running = lambda: False

target = os.path.join(tmp, "game.cfg")
original = open(target, "rb").read()

print("[1] A 账号开启锁定")
lock = sl.SettingsLock()
lock.current_account = lambda: "account-A"
lock.take_snapshot(reason="A 账号")
lock.enable()
assert open(target, "rb").read() == original
lock.stop()

print("[2] 关软件（丢弃内存实例，模拟进程退出）")
del lock

print("[3] 换号：客户端用 B 的云端设置覆盖本地")
tampered = original.replace(b"Height=1080", b"Height=720")
assert tampered != original
open(target, "wb").write(tampered)
assert open(target, "rb").read() == tampered

print("[4] 重开软件（从磁盘读回 A 的基准），当前账号已是 B")
lock2 = sl.SettingsLock()
print("    读回 enabled:", lock2.enabled, "基准数:", len(lock2.snapshot),
      "锁定账号:", lock2._account)
assert lock2.enabled and lock2.snapshot
assert lock2._account == "account-A"

lock2.current_account = lambda: "account-B"
lock2.start()
time.sleep(4.0)

after = open(target, "rb").read()
print("[5] 4 秒后设置:", "已锁回 A 基准" if after == original else "仍是 B 的设置 ✗")
print("    账号字段:", lock2._account)
print("    事件:", [(e["kind"], e["text"]) for e in lock2.events[-3:]])
assert after == original, "换号重开后必须还原成开启锁定时(A)的基准"
assert lock2._account == "account-A", "账号字段应保持锁定时的账号，不能被新账号覆盖"

print("[6] 账号检测不应主动重新快照（否则基准会被换成 B）")
assert not any("账号切换" in e["text"] and "快照" in e["text"] for e in lock2.events)

lock2.stop()
shutil.rmtree(tmp, ignore_errors=True)
print("PASS")
