# -*- coding: utf-8 -*-
"""LCU 客户端：只读接口封装。

凭据获取顺序（都不需要管理员权限）：
  1. config.json 里手工填的 port / token
  2. lockfile（Riot 服或部分安装会有内容）
  3. 直接读 LeagueClientUx.exe 进程的命令行 —— 用
     NtQueryInformationProcess(ProcessCommandLineInformation)
     只需要 PROCESS_QUERY_LIMITED_INFORMATION，即使客户端是管理员启动也能读
     （任务管理器能显示命令行就是这个机制）

本模块以 GET 只读为主；写请求（POST / PATCH）只用于客户端自身的正常操作：
房间踢人、接受对局、选人预选/禁用/锁定，以及个人展示数据（签名 / 在线状态）。
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.request

from . import paths

_TIMEOUT = 6
_cache: dict = {"client": None, "reason": "init", "at": 0.0, "probed": 0.0}
CHAMP_CACHE = os.path.join(paths.APP_DIR, "champions.json")

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ProcessCommandLineInformation = 60

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wt.USHORT), ("MaximumLength", wt.USHORT),
                ("Buffer", ctypes.c_void_p)]


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ---------------------------------------------------------------- 进程读取

def _pids_of(image: str) -> list[int]:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
            capture_output=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.decode("mbcs", "ignore")
    except Exception:
        return []
    return [int(m.group(1)) for m in re.finditer(r'^"[^"]*","(\d+)"', out, re.M)]


def cmdline_of(pid: int, size: int = 65536) -> str:
    """读进程命令行。只要 QUERY_LIMITED 权限，对管理员进程同样有效。"""
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        raise OSError(f"OpenProcess({pid}) err={ctypes.get_last_error()}")
    try:
        hdr = ctypes.sizeof(_UNICODE_STRING)
        block = ctypes.create_string_buffer(hdr + size)
        us = _UNICODE_STRING(0, size, ctypes.addressof(block) + hdr)
        ctypes.memmove(block, ctypes.byref(us), hdr)
        ret = ctypes.c_size_t()
        status = _ntdll.NtQueryInformationProcess(
            ctypes.c_void_p(h), _ProcessCommandLineInformation,
            block, hdr + size, ctypes.byref(ret))
        if status:
            raise OSError(f"NtQueryInformationProcess status={status & 0xFFFFFFFF:#x}")
        got = _UNICODE_STRING.from_buffer_copy(block.raw[:hdr])
        if not got.Length:
            raise OSError("命令行长度 0")
        return block.raw[hdr:hdr + got.Length].decode("utf-16-le", "replace")
    finally:
        _k32.CloseHandle(ctypes.c_void_p(h))


def _from_process() -> tuple[int, str, str, str | None] | None:
    """返回 (port, token, protocol, region)。"""
    for pid in _pids_of("LeagueClientUx.exe"):
        try:
            text = cmdline_of(pid)
        except OSError:
            continue
        port = token = region = None
        for part in text.replace('"', " ").split():
            if part.startswith("--app-port="):
                port = part.split("=", 1)[1]
            elif part.startswith("--remoting-auth-token="):
                token = part.split("=", 1)[1]
            elif part.startswith("--rso_platform_id="):
                region = part.split("=", 1)[1]
        if port and port.isdigit() and token:
            return int(port), token, "https", region
    return None


def _from_lockfile() -> tuple[int, str, str, str | None] | None:
    for p in paths.lockfile_candidates(paths.load_config().get("install_dir")):
        try:
            raw = open(p, "rb").read()
        except OSError:
            continue
        if len(raw) < 10:
            continue
        parts = raw.decode("utf-8", "replace").strip().split(":")
        if len(parts) != 5 or not parts[2].isdigit():
            continue
        return int(parts[2]), parts[3], parts[4] or "https", None
    return None


# ---------------------------------------------------------------- 客户端

class LCU:
    def __init__(self, port: int, token: str, protocol: str = "https",
                 region: str | None = None) -> None:
        self.port = port
        self.token = token
        self.protocol = protocol
        self.region = region
        self.base = f"{protocol}://127.0.0.1:{port}"
        self._auth = "Basic " + base64.b64encode(f"riot:{token}".encode()).decode()
        self._ctx = ssl.create_default_context()
        self._ctx.check_hostname = False
        self._ctx.verify_mode = ssl.CERT_NONE

    # ---------------- 底层

    def _open(self, path: str, timeout: float = _TIMEOUT):
        req = urllib.request.Request(self.base + path, headers={
            "Authorization": self._auth,
            "Accept": "application/json",
        })
        return urllib.request.urlopen(req, context=self._ctx, timeout=timeout)

    def get(self, path: str, timeout: float = _TIMEOUT):
        try:
            with self._open(path, timeout) as r:
                body = r.read()
                if not body:
                    return None
                return json.loads(body.decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise PermissionError("LCU 认证失败，令牌可能已过期")
            return None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return None

    def raw(self, path: str, timeout: float = _TIMEOUT):
        with self._open(path, timeout) as r:
            return r.read(), r.headers.get("Content-Type", "application/octet-stream")

    def put(self, path: str, body: dict, timeout: float = _TIMEOUT):
        """只用于个人展示数据（签名 / 在线状态），不碰游戏或对局。"""
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method="PUT", headers={
            "Authorization": self._auth,
            "Accept": "application/json",
            "Content-Type": "application/json",
        })
        try:
            with urllib.request.urlopen(req, context=self._ctx, timeout=timeout) as r:
                raw = r.read()
                return json.loads(raw.decode("utf-8", "replace")) if raw else True
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise PermissionError("LCU 认证失败，令牌可能已过期")
            return None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return None

    def _send(self, method: str, path: str, body: dict | None = None,
              timeout: float = _TIMEOUT):
        """通用写请求（POST / PATCH）：返回 (HTTP 状态码, 响应体)；网络错误返回 (0, None)。"""
        data = json.dumps(body if body is not None else {}).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": self._auth,
            "Accept": "application/json",
            "Content-Type": "application/json",
        })
        try:
            with urllib.request.urlopen(req, context=self._ctx, timeout=timeout) as r:
                raw = r.read()
                try:
                    return r.status, (json.loads(raw.decode("utf-8", "replace")) if raw else None)
                except ValueError:
                    return r.status, None
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
                return e.code, (json.loads(raw.decode("utf-8", "replace")) if raw else None)
            except Exception:
                return e.code, None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return 0, None

    def post(self, path: str, body: dict | None = None, timeout: float = _TIMEOUT):
        """POST（房间踢人、接受对局、选人动作完成）。"""
        return self._send("POST", path, body, timeout)

    def patch(self, path: str, body: dict | None = None, timeout: float = _TIMEOUT):
        """PATCH（选人动作：预选/禁用英雄；my-selection 选人）。"""
        return self._send("PATCH", path, body, timeout)

    # ---------------- 业务（全 GET）

    def me(self):
        return self.get("/lol-summoner/v1/current-summoner")

    def phase(self):
        return self.get("/lol-gameflow/v1/gameflow-phase")

    def summoner(self, summoner_id):
        return self.get(f"/lol-summoner/v1/summoners/{summoner_id}")

    def summoner_by_puuid(self, puuid: str):
        if not puuid:
            return None
        return self.get(f"/lol-summoner/v1/summoners/by-puuid/{puuid}")

    def matches(self, puuid: str, begin: int = 0, end: int = 12):
        return self.get(
            f"/lol-match-history/v1/products/lol/{puuid}/matches?begIndex={begin}&endIndex={end}")

    def match_detail(self, game_id):
        return self.get(f"/lol-match-history/v1/games/{game_id}")

    def champ_select(self):
        return self.get("/lol-champ-select/v1/session")

    def ranked(self):
        return self.get("/lol-ranked/v1/current-ranked-stats")

    def champions(self) -> dict:
        """英雄 id -> 名称/别名 映射，缓存在本地。"""
        try:
            with open(CHAMP_CACHE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("map") and time.time() - data.get("at", 0) < 7 * 86400:
                return data["map"]
        except (OSError, ValueError):
            pass
        rows = self.get("/lol-game-data/assets/v1/champion-summary.json")
        mapping = {}
        if isinstance(rows, list):
            for r in rows:
                if isinstance(r, dict) and r.get("id", -1) > 0:
                    mapping[str(r["id"])] = {
                        "name": r.get("name") or r.get("alias"),
                        "alias": (r.get("alias") or "").lower(),
                    }
            try:
                os.makedirs(paths.APP_DIR, exist_ok=True)
                with open(CHAMP_CACHE, "w", encoding="utf-8") as f:
                    json.dump({"at": int(time.time()), "map": mapping}, f, ensure_ascii=False)
            except OSError:
                pass
        return mapping


# ---------------------------------------------------------------- 发现

def discover(force: bool = False) -> tuple[LCU | None, str]:
    now = time.time()
    if not force and _cache["client"] and now - _cache["at"] < 10:
        return _cache["client"], "ok"
    if not force and now - _cache["probed"] < 5:
        return _cache["client"], _cache["reason"]

    _cache["probed"] = now
    cfg = paths.load_config()

    found = None
    if cfg.get("lcu_port") and cfg.get("lcu_token"):
        found = (int(cfg["lcu_port"]), cfg["lcu_token"], "https", None)
    if not found:
        found = _from_lockfile()
    if not found:
        found = _from_process()

    if found:
        client = LCU(*found)
        if client.phase() is not None or client.me() is not None:
            _cache.update(client=client, reason="ok", at=now)
            return client, "ok"

    _cache.update(client=None, at=now)
    if not _pids_of("LeagueClientUx.exe"):
        _cache["reason"] = "client_not_running"
    else:
        _cache["reason"] = "no_token"
    return None, _cache["reason"]
