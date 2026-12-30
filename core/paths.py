# -*- coding: utf-8 -*-
"""路径探测：英雄联盟安装目录、Config 目录、本工具的数据目录。"""
from __future__ import annotations

import json
import os
import string
import sys
import threading


def _base_dir() -> str:
    """程序所在目录：打包后是 exe 旁边，源码运行是项目根。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_app_dir() -> str:
    """数据目录优先放在程序旁边的 data\\，整个文件夹可以直接搬走。

    如果那个位置不可写（比如装在 Program Files 下），退回用户目录。
    """
    cand = os.path.join(_base_dir(), "data")
    try:
        os.makedirs(cand, exist_ok=True)
        probe = os.path.join(cand, ".write_test")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("1")
        os.remove(probe)
        return cand
    except OSError:
        return os.path.join(os.path.expanduser("~"), ".lolhelper")


APP_DIR = _resolve_app_dir()
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
STATE_PATH = os.path.join(APP_DIR, "lock_state.json")
BACKUP_DIR = os.path.join(APP_DIR, "settings_backup")
LOG_PATH = os.path.join(APP_DIR, "events.json")

# 需要锁定的配置文件，按「类别/文件名」组织。
# game: 游戏内画面/键位设置；client: 客户端个人偏好（音量/符文页/生涯等）
CONFIG_FILES = {
    "game": ("game.cfg", "PersistedSettings.json", "input.ini"),
    "client": ("LCUAccountPreferences.yaml", "LCULocalPreferences.yaml",
               "LeagueClientSettings.yaml", "PerksPreferences.yaml", "TFTPreferences.yaml"),
}

_io_lock = threading.Lock()


def ensure_app_dir() -> str:
    os.makedirs(APP_DIR, exist_ok=True)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    return APP_DIR


def load_config() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def save_config(cfg: dict) -> None:
    ensure_app_dir()
    with _io_lock:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)


def _looks_like_install(path: str) -> bool:
    if not path or not os.path.isdir(path):
        return False
    for sub in ("Game/Config", "Config", "Game/Data/FINAL/Config"):
        if os.path.isdir(os.path.join(path, *sub.split("/"))):
            return True
    return False


# ---------------------------------------------------------------- 从客户端进程反推安装目录
# 有些玩家把游戏装在自定义盘符/目录（比如 E:\LOL、D:\Games\英雄联盟），
# 只靠扫描固定路径找不到；直接问正在运行的 LeagueClientUx.exe 要 exe 路径最可靠。
_live_cache: dict = {"at": 0.0, "path": "", "exe": ""}


def client_pids() -> list[int]:
    """正在运行的 LeagueClientUx.exe 进程号列表（只读 tasklist，不需要权限）。"""
    if os.name != "nt":
        return []
    import re
    import subprocess
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq LeagueClientUx.exe", "/FO", "CSV", "/NH"],
            capture_output=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.decode("mbcs", "ignore")
    except Exception:
        return []
    return [int(m.group(1)) for m in re.finditer(r'^"[^"]*","(\d+)"', out, re.M)]


def _exe_of_pid(pid: int) -> str:
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return buf.value or ""
        finally:
            k32.CloseHandle(h)
    except Exception:
        pass
    return ""


def client_exe(force: bool = False) -> str:
    """正在运行的 LeagueClientUx.exe 完整路径（支持任意安装位置）；找不到返回空串。"""
    import time as _t
    now = _t.time()
    if not force and now - _live_cache["at"] < 15:
        return _live_cache["exe"]
    exe = ""
    for pid in client_pids():
        p = _exe_of_pid(pid)
        if p and os.path.isfile(p):
            exe = p
            break
    _live_cache["at"] = now
    _live_cache["exe"] = exe
    return exe


def install_from_client_exe(force: bool = False) -> str:
    """由运行中的客户端 exe 路径推出安装目录；推不出来返回空串。"""
    exe = client_exe(force=force)
    if not exe:
        return ""
    d = os.path.dirname(exe)
    # 常见结构: <安装目录>\LeagueClient\LeagueClientUx.exe
    if os.path.basename(d).lower() == "leagueclient":
        cand = os.path.dirname(d)
        if _looks_like_install(cand):
            return cand
    # 兜底：exe 就在安装目录里，或再往上一层
    for cand in (d, os.path.dirname(d)):
        if _looks_like_install(cand):
            return cand
    return ""


def config_dirs(install: str) -> list[str]:
    """返回该安装目录下可能存放 game.cfg 的目录（按优先级）。"""
    out = []
    for sub in ("Game/Config", "Config"):
        p = os.path.join(install, *sub.split("/"))
        if os.path.isdir(p):
            out.append(p)
    return out


def active_config_dir(install: str) -> str | None:
    """返回真正含有 game.cfg 的那个 Config 目录。"""
    for p in config_dirs(install):
        if os.path.isfile(os.path.join(p, "game.cfg")):
            return p
    dirs = config_dirs(install)
    return dirs[0] if dirs else None


def config_dir_for(kind: str, install: str | None) -> str | None:
    """按类别返回配置目录：game = Game/Config，client = LeagueClient/Config。"""
    if not install:
        return None
    if kind == "client":
        p = os.path.join(install, "LeagueClient", "Config")
        return p if os.path.isdir(p) else None
    return active_config_dir(install)


def _candidate_roots() -> list[str]:
    roots: list[str] = []
    for drive in string.ascii_uppercase:
        d = f"{drive}:\\"
        if not os.path.isdir(d):
            continue
        roots += [
            os.path.join(d, "Riot Games"),
            os.path.join(d, "WeGameApps", "rail_apps"),
            os.path.join(d, "WeGameApps"),
            os.path.join(d, "Program Files", "Tencent"),
            os.path.join(d, "Program Files (x86)", "Tencent"),
            os.path.join(d, "Games"),
            os.path.join(d, "游戏"),
        ]
    # 常见固定位置
    roots += [
        r"C:\Program Files\Tencent",
        r"C:\Program Files (x86)\Tencent",
        r"C:\Riot Games",
    ]
    seen = set()
    out = []
    for r in roots:
        key = r.lower()
        if key not in seen and os.path.isdir(r):
            seen.add(key)
            out.append(r)
    return out


def _scan(root: str, max_entries: int = 60) -> list[str]:
    """在 root 及其一层子目录里找安装目录。"""
    found: list[str] = []
    try:
        entries = [e for e in os.scandir(root) if e.is_dir()]
    except OSError:
        return found
    entries = entries[:max_entries]
    for e in entries:
        if _looks_like_install(e.path):
            found.append(e.path)
            continue
        try:
            sub = [s for s in os.scandir(e.path) if s.is_dir()][:max_entries]
        except OSError:
            continue
        for s in sub:
            if _looks_like_install(s.path):
                found.append(s.path)
    return found


_detect_cache: dict = {"at": 0.0, "path": None}


def detect_install(force: bool = False) -> str | None:
    import time as _t
    cfg = load_config()
    cached = cfg.get("install_dir")
    if cached and not force and _looks_like_install(cached):
        return cached
    # 再看正在运行的客户端进程：装在自定义目录也能直接拿到真实安装目录
    try:
        live = install_from_client_exe(force=force)
    except Exception:
        live = ""
    if live:
        if cfg.get("install_dir") != live:
            cfg["install_dir"] = live
            save_config(cfg)
        _detect_cache["path"] = live
        return live
    # 没找到时也缓存 20 秒，避免每次刷新界面都全盘扫一遍
    if not force and _t.time() - _detect_cache["at"] < 20:
        return _detect_cache["path"]
    _detect_cache["at"] = _t.time()
    for root in _candidate_roots():
        hits = _scan(root)
        if hits:
            # 优先含有 game.cfg 的
            hits.sort(key=lambda p: 0 if os.path.isfile(
                os.path.join(p, "Game", "Config", "game.cfg")) else 1)
            cfg["install_dir"] = hits[0]
            save_config(cfg)
            _detect_cache["path"] = hits[0]
            return hits[0]
    _detect_cache["path"] = None
    return None


def set_install(path: str) -> bool:
    path = os.path.normpath(path.strip().strip('"'))
    if not _looks_like_install(path):
        return False
    cfg = load_config()
    cfg["install_dir"] = path
    save_config(cfg)
    return True


def lockfile_candidates(install: str | None) -> list[str]:
    out = []
    if install:
        out += [
            os.path.join(install, "lockfile"),
            os.path.join(install, "LeagueClient", "lockfile"),
        ]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        out.append(os.path.join(local, "Riot Games", "Riot Client", "Config", "lockfile"))
    return out
