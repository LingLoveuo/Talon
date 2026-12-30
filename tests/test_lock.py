# -*- coding: utf-8 -*-
"""隔离测试：用临时目录模拟 Config，验证锁定/还原/采纳三条路径。"""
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
if not real_cfg:
    print("跳过：没找到英雄联盟配置目录")
    sys.exit(0)
tmp = tempfile.mkdtemp(prefix="loltest_")
app = os.path.join(tmp, "app")
backup = os.path.join(app, "settings_backup")
os.makedirs(backup, exist_ok=True)

# 复制两类配置做测试（测试里都放到 tmp 根目录）
client_cfg = os.path.join(install, "LeagueClient", "Config") if install else None
for kind, names in paths.CONFIG_FILES.items():
    src_dir = real_cfg if kind == "game" else client_cfg
    for name in names:
        src = os.path.join(src_dir or "", name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(tmp, name))

paths.STATE_PATH = os.path.join(app, "lock_state.json")
paths.BACKUP_DIR = backup
paths.detect_install = lambda force=False: tmp
# 两类配置都指向同一个 tmp 目录（测试用）
paths.config_dir_for = lambda kind, inst: tmp if inst else None
sl._game_running = lambda: False

lock = sl.SettingsLock()
st = lock.take_snapshot(reason="测试")
print("[1] snapshot:", {f["name"]: f["same"] for f in st["files"]})
assert all(f["same"] for f in st["files"] if f["exists"]), "快照后应全部一致"

lock.enable()
target = os.path.join(tmp, "game.cfg")
original = open(target, "rb").read()
# 模拟换号登录：客户端用云端设置覆盖本地
tampered = original.replace(b"Height=1080", b"Height=720")
assert tampered != original
open(target, "wb").write(tampered)
print("[2] 已篡改 Height=720，等待还原...")
time.sleep(3.2)
after = open(target, "rb").read()
print("[3] 还原结果:", after == original, "| 事件:",
      [e["text"] for e in lock.events][-1:])
assert after == original, "应被还原为快照内容"
ev = lock.events[-1]
print("    改动明细:", ev.get("changes"))

# 模拟游戏内修改：结束对局 20 秒内改文件应被采纳
lock._game_ended_at = time.time()
tampered2 = original.replace(b"Height=1080", b"Height=900")
open(target, "wb").write(tampered2)
print("[4] 模拟游戏内修改 Height=900，等待采纳...")
time.sleep(3.2)
after2 = open(target, "rb").read()
print("[5] 采纳结果:", after2 == tampered2, "| 事件:", lock.events[-1]["text"])
assert after2 == tampered2, "游戏内修改应被采纳"

# 验证客户端配置也被纳入（key 格式 client/xxx）
keys = list(lock.snapshot.keys())
assert any(k.startswith("client/") for k in keys), "客户端配置应纳入快照"
print("[6] 快照 key 示例:", keys[:3], "... 共", len(keys), "个")

print("[7] 事件总数:", len(lock.events), "| 还原次数:", lock.restored_count)
lock.stop()
shutil.rmtree(tmp, ignore_errors=True)
print("PASS")
