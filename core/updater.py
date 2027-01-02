# -*- coding: utf-8 -*-
"""在线更新：检查远程版本、下载更新包、启动替换并重启。

更新源（config.json 里的 updateUrl，或环境变量 TALON_UPDATE_URL）支持两种格式：
1) 自己放的 version.json：
   {"version": "1.2.0", "url": "https://.../Talon-1.2.0.zip",
    "sha256": "可选，更新包 sha256", "notes": "更新说明"}
2) GitHub Releases 的 latest 接口（api.github.com/repos/<owner>/<repo>/releases/latest）：
   取 tag_name 作版本号，取第一个 .zip 附件的下载地址与 digest(sha256)。

更新包就是打包好的便携版内容（Talon.exe + _internal/... 打成的 zip，不要包含 data/），
解压后直接覆盖程序目录，用户数据 data/ 原样保留。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile

from core import paths

APP_VERSION = "0.1.0"
# 默认更新源：仓库的 Releases 最新版接口（软件页填了 updateUrl 时以页面为准）。
# 地址编码存放，界面上不展示、源码/程序里也不直接出现仓库地址。
UPDATE_URL_DEFAULT = base64.b64decode(
    b"aHR0cHM6Ly9hcGkuZ2l0aHViLmNvbS9yZXBvcy9MaW5nTG92ZXVvL1RhbG9uL3JlbGVhc2VzL2xhdGVzdA=="
).decode("ascii")

_UA = "Talon/%s" % APP_VERSION


def parse_version(s) -> tuple:
    """把 'v1.2.3' 之类转成可比较的元组。"""
    out = []
    for part in str(s or "").strip().lstrip("vV").split("."):
        num = ""
        for ch in part:
            if ch.isdigit():
                num += ch
            else:
                break
        out.append(int(num or 0))
    while len(out) < 3:
        out.append(0)
    return tuple(out[:4])


def update_url() -> str:
    try:
        cfg = paths.load_config()
        u = str(cfg.get("updateUrl") or "").strip()
    except Exception:
        u = ""
    return u or UPDATE_URL_DEFAULT or str(os.environ.get("TALON_UPDATE_URL") or "").strip()


def _short_err(e) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return "服务器返回 %d" % e.code
    if isinstance(e, urllib.error.URLError):
        return str(e.reason)
    return "%s: %s" % (type(e).__name__, e)


def _fetch_json(url: str, timeout: float = 8.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(2 * 1024 * 1024)
    return json.loads(raw.decode("utf-8", "replace"))


def _parse_feed(data) -> dict:
    """兼容 version.json 与 GitHub Releases latest 两种格式。"""
    if not isinstance(data, dict):
        return {}
    if data.get("version"):
        return {
            "version": str(data.get("version") or ""),
            "notes": str(data.get("notes") or ""),
            "url": str(data.get("url") or ""),
            "sha256": str(data.get("sha256") or "").lower(),
        }
    if data.get("tag_name"):
        url = ""
        sha = ""
        for a in data.get("assets") or []:
            if not isinstance(a, dict):
                continue
            if str(a.get("name") or "").lower().endswith(".zip"):
                url = str(a.get("browser_download_url") or "")
                dg = str(a.get("digest") or "")
                if dg.lower().startswith("sha256:"):
                    sha = dg[7:].lower()
                break
        return {
            "version": str(data.get("tag_name") or ""),
            "notes": str(data.get("body") or ""),
            "url": url,
            "sha256": sha,
        }
    return {}


def check_update() -> dict:
    """查询更新源，返回是否有新版本（不修改任何文件）。"""
    cur = APP_VERSION
    url = update_url()
    if not url:
        return {"ok": False, "current": cur, "noSource": True,
                "error": "还没有配置更新源地址"}
    try:
        feed = _parse_feed(_fetch_json(url))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # 仓库还没有发布过 Release：当作「已是最新」处理
            return {"ok": True, "current": cur, "latest": cur, "hasUpdate": False,
                    "notes": "", "url": "", "sha256": ""}
        return {"ok": False, "current": cur, "error": "检查更新失败：%s" % _short_err(e)}
    except Exception as e:
        return {"ok": False, "current": cur, "error": "检查更新失败：%s" % _short_err(e)}
    if not feed or not feed.get("version"):
        return {"ok": False, "current": cur, "error": "更新源内容格式不对（缺少 version）"}
    latest = feed["version"]
    has = parse_version(latest) > parse_version(cur)
    return {
        "ok": True,
        "current": cur,
        "latest": latest.lstrip("vV"),
        "hasUpdate": bool(has),
        "notes": feed.get("notes") or "",
        "url": feed.get("url") or "",
        "sha256": feed.get("sha256") or "",
    }


def _make_bat(base: str, zip_path: str, pid: int) -> str:
    """等旧进程退出 → 用系统自带 tar（失败退回 PowerShell）解压覆盖 → 启动新程序。"""
    return "\r\n".join([
        "@echo off",
        "setlocal",
        'set "DIR=%s"' % base,
        'set "ZIP=%s"' % zip_path,
        'set "PID=%d"' % int(pid),
        "set N=0",
        ":wait",
        'tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul',
        "if errorlevel 1 goto extract",
        "set /a N+=1",
        "if %N% GEQ 60 goto extract",
        "ping -n 2 127.0.0.1 >nul",
        "goto wait",
        ":extract",
        "set N=0",
        ":try",
        'tar -xf "%ZIP%" -C "%DIR%" 2>nul',
        "if not errorlevel 1 goto done",
        'powershell -NoProfile -NonInteractive -Command "Expand-Archive -LiteralPath \'%ZIP%\' -DestinationPath \'%DIR%\' -Force" >nul 2>&1',
        "if not errorlevel 1 goto done",
        "set /a N+=1",
        "if %N% GEQ 20 goto done",
        "ping -n 2 127.0.0.1 >nul",
        "goto try",
        ":done",
        'del "%ZIP%" >nul 2>&1',
        'if exist "%DIR%\\Talon.exe" start "" "%DIR%\\Talon.exe"',
        "",
    ])


def apply_update(url: str, sha256: str = "") -> dict:
    """下载更新包并启动替换脚本；调用方随后应立即退出程序。"""
    url = str(url or "").strip()
    if not url:
        return {"ok": False, "error": "缺少更新包地址"}
    base = paths._base_dir()
    if not os.path.isfile(os.path.join(base, "Talon.exe")):
        return {"ok": False, "error": "当前不是打包版，不支持自动更新"}
    upd_dir = os.path.join(paths.APP_DIR, "update")
    try:
        os.makedirs(upd_dir, exist_ok=True)
    except OSError as e:
        return {"ok": False, "error": "无法创建更新目录：%s" % e}
    zip_path = os.path.join(upd_dir, "update.zip")
    try:
        if os.path.isfile(zip_path):
            os.remove(zip_path)
    except OSError:
        pass
    # 下载
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        h = hashlib.sha256()
        with urllib.request.urlopen(req, timeout=60) as r, open(zip_path, "wb") as f:
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
        got_sha = h.hexdigest()
    except Exception as e:
        try:
            os.remove(zip_path)
        except OSError:
            pass
        return {"ok": False, "error": "下载更新包失败：%s" % _short_err(e)}
    if sha256 and got_sha.lower() != str(sha256).lower():
        try:
            os.remove(zip_path)
        except OSError:
            pass
        return {"ok": False, "error": "更新包校验失败（文件可能损坏），请重试"}
    # 校验内容：必须是含 Talon.exe / _internal 的 zip
    try:
        with zipfile.ZipFile(zip_path) as z:
            names = [n.replace("\\", "/") for n in z.namelist()]
    except Exception:
        try:
            os.remove(zip_path)
        except OSError:
            pass
        return {"ok": False, "error": "更新包不是有效的 zip 文件"}
    ok_exe = any(n == "Talon.exe" for n in names)
    ok_int = any(n.startswith("_internal/") for n in names)
    if not (ok_exe and ok_int):
        # 兼容压缩包里多套了一层文件夹
        tops = {n.split("/")[0] for n in names if "/" in n}
        if len(tops) == 1:
            top = next(iter(tops)) + "/"
            ok_exe = any(n == top + "Talon.exe" for n in names)
            ok_int = any(n.startswith(top + "_internal/") for n in names)
    if not (ok_exe and ok_int):
        try:
            os.remove(zip_path)
        except OSError:
            pass
        return {"ok": False, "error": "更新包内容不对（缺少 Talon.exe 或 _internal）"}
    # 启动独立的替换进程（等当前进程退出后覆盖文件并重启）
    bat = os.path.join(upd_dir, "apply_update.bat")
    try:
        script = _make_bat(base, zip_path, os.getpid())
        with open(bat, "w", encoding="mbcs" if os.name == "nt" else "utf-8", newline="") as f:
            f.write(script)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            ["cmd", "/c", bat],
            cwd=upd_dir, creationflags=flags, close_fds=True,
        )
    except Exception as e:
        return {"ok": False, "error": "启动更新程序失败：%s" % e}
    return {"ok": True, "started": True, "size": os.path.getsize(zip_path)}
