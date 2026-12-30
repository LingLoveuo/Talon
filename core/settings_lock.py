# -*- coding: utf-8 -*-
"""游戏 + 客户端设置锁定。

锁定范围：
  game   → Game/Config:    game.cfg / PersistedSettings.json / input.ini
  client → LeagueClient/Config: LCUAccountPreferences.yaml / LCULocalPreferences.yaml /
           LeagueClientSettings.yaml / PerksPreferences.yaml / TFTPreferences.yaml

纯本地文件读写，不碰客户端、不碰游戏进程、不读写内存、不注入。

工作方式：
  1. 开启锁定 → 把上述文件按「类别/文件名」快照到 data/settings_backup/<类别>/
  2. 后台线程每 1.5 秒比对哈希
  3. 被改写且不在对局中 → 写回快照，记录改了哪些键
  4. 刚打完一局 20 秒内的改写 → 判定为玩家主动修改，采纳为新基准
  5. 检测到当前登录账号变化 → 自动重新快照（换号后锁的应该是新账号的设置）
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import threading
import time
from typing import Any

from . import paths

LIVE_PORT = 2999
POLL_INTERVAL = 1.5
ADOPT_WINDOW = 20.0
MAX_EVENTS = 200


# ---------------------------------------------------------------- 工具函数

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_bytes(path: str) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _write_bytes_retry(path: str, data: bytes, tries: int = 8) -> bool:
    for i in range(tries):
        try:
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            return True
        except OSError:
            time.sleep(0.25)
    return False


def _game_running() -> bool:
    """对局中判定：游戏内数据接口 2999 是否可连（不需要任何权限）。"""
    s = socket.socket()
    s.settimeout(0.15)
    try:
        s.connect(("127.0.0.1", LIVE_PORT))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _parse_cfg(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    section = ""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        if "=" in line:
            k, _, v = line.partition("=")
            out[f"{section}.{k.strip()}" if section else k.strip()] = v.strip()
    return out


def _parse_yaml(text: str) -> dict[str, str]:
    """极简 YAML 扁平化：只取 key: value 行，忽略缩进结构（够做 diff 提示）。"""
    out: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if ":" not in s:
            continue
        k, _, v = s.partition(":")
        out[k.strip()] = v.strip()
    return out


def _flatten(obj: Any, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.update(_flatten(v, f"{prefix}[{i}]"))
    else:
        out[prefix] = str(obj)
    return out


def _parse_settings(name: str, text: str) -> dict[str, str]:
    low = name.lower()
    if low.endswith(".json"):
        try:
            return _flatten(json.loads(text))
        except ValueError:
            return _parse_cfg(text)
    if low.endswith((".yaml", ".yml")):
        return _parse_yaml(text)
    return _parse_cfg(text)


def diff_text(name: str, before: str, after: str, limit: int = 12) -> list[dict]:
    """比对两份配置文本，返回被改动的键。"""
    a, b = _parse_settings(name, before), _parse_settings(name, after)
    keys = sorted(set(a) | set(b))
    changed = []
    for k in keys:
        if a.get(k) != b.get(k):
            changed.append({"key": k, "was": b.get(k, "(无)"), "now": a.get(k, "(无)")})
            if len(changed) >= limit:
                break
    return changed


# ---------------------------------------------------------------- 主体

def _key(kind: str, name: str) -> str:
    """快照字典的 key：game/game.cfg / client/PerksPreferences.yaml"""
    return f"{kind}/{name}"


class SettingsLock:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.enabled = False
        self.snapshot: dict[str, dict] = {}      # "kind/name" -> {sha256, locked_at, size}
        self.events: list[dict] = []
        self.install: str | None = None
        self.config_dir: str | None = None        # game 目录（兼容旧字段/状态显示）
        self.last_error: str | None = None
        self.restored_count = 0
        self._in_game = False
        self._game_ended_at = 0.0
        self._pending: set[str] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._account: str | None = None          # 锁定时的账号（puuid）—— 永不随当前账号改
        self._seen_account: str | None = None     # 最近一次检测到的当前账号（仅用于避免重复日志）
        paths.ensure_app_dir()
        self._load()

    # ---------------- 持久化

    def _state_file(self) -> str:
        return paths.STATE_PATH

    def _load(self) -> None:
        try:
            with open(self._state_file(), "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        self.enabled = bool(data.get("enabled"))
        self.snapshot = data.get("snapshot") or {}
        # 兼容旧版扁平 key：无 "/"，默认归到 game
        if any("/" not in k for k in self.snapshot):
            self.snapshot = {_key("game", k) if "/" not in k else k: v
                             for k, v in self.snapshot.items()}
        self.events = (data.get("events") or [])[-MAX_EVENTS:]
        self.restored_count = int(data.get("restored_count") or 0)
        self.install = data.get("install")
        self._account = data.get("account")
        self._seen_account = data.get("seen_account") or self._account

    def _save(self) -> None:
        data = {
            "enabled": self.enabled,
            "snapshot": self.snapshot,
            "events": self.events[-MAX_EVENTS:],
            "restored_count": self.restored_count,
            "install": self.install,
            "account": self._account,
            "seen_account": self._seen_account,
            "saved_at": int(time.time()),
        }
        tmp = self._state_file() + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self._state_file())
        except OSError as e:
            self.last_error = f"保存状态失败: {e}"

    def _log(self, kind: str, text: str, extra: dict | None = None) -> None:
        ev = {"at": int(time.time()), "kind": kind, "text": text}
        if extra:
            ev.update(extra)
        self.events.append(ev)
        if len(self.events) > MAX_EVENTS:
            self.events = self.events[-MAX_EVENTS:]

    # ---------------- 目录

    def refresh_dirs(self, force: bool = False) -> None:
        install = paths.detect_install(force=force)
        self.install = install
        self.config_dir = paths.active_config_dir(install) if install else None

    def _dir_for(self, kind: str) -> str | None:
        return paths.config_dir_for(kind, self.install)

    def _file_path(self, key: str) -> str | None:
        if "/" not in key:
            return None
        kind, name = key.split("/", 1)
        d = self._dir_for(kind)
        return os.path.join(d, name) if d else None

    def _backup_path(self, key: str) -> str | None:
        if "/" not in key:
            return None
        kind, name = key.split("/", 1)
        return os.path.join(paths.BACKUP_DIR, kind, name)

    # ---------------- 账号

    def current_account(self) -> str | None:
        """从 LCU 读当前账号 puuid（失败返回 None，不影响锁定）。"""
        try:
            from .lcu import discover
            c, _ = discover()
            if not c:
                return None
            me = c.me() or {}
            return me.get("puuid") or None
        except Exception:
            return None

    def check_account_change(self) -> bool:
        """检测到账号切换 —— 强制还原到开启锁定时基准，绝不重新快照。

        用户的锁定语义是「把设置钉死」：换了号要用回锁定时那套，
        而不是把新账号的云端设置学成新基准（那样等于没锁）。
        账号字段因此保持为锁定时的账号，不被当前账号覆盖。
        """
        if not self.enabled or not self.snapshot:
            return False
        now = self.current_account()
        if not now:
            return False
        # 已经处理过这个账号，不重复记日志/还原
        if now == self._seen_account:
            return False
        with self._lock:
            self._seen_account = now
            self._save()
        # 锁定账号没变、但当前账号变了 → 强制还原到锁定基准
        if now == self._account:
            return False
        with self._lock:
            self._log("account", f"检测到账号切换（锁定账号 {self._account}），强制还原锁定基准")
        forced = self._restore_all(silent_adopt=True)
        with self._lock:
            self._log("account", f"账号切换还原完成：{len(forced.get('restored') or [])} 项")
            self._save()
        return True

    # ---------------- 快照

    def take_snapshot(self, reason: str = "手动") -> dict:
        self.refresh_dirs()
        if not self.install:
            raise RuntimeError("没找到英雄联盟的安装目录，请先指定路径")
        snap: dict[str, dict] = {}
        missing = []
        found_any = False
        for kind, names in paths.CONFIG_FILES.items():
            d = self._dir_for(kind)
            if not d:
                missing.extend(f"{kind}/{n}" for n in names)
                continue
            for name in names:
                src = os.path.join(d, name)
                data = _read_bytes(src)
                if data is None:
                    missing.append(f"{kind}/{name}")
                    continue
                key = _key(kind, name)
                dst = self._backup_path(key)
                if not _write_bytes_retry(dst, data):
                    raise RuntimeError(f"写入快照失败: {key}")
                snap[key] = {
                    "sha256": _sha256(data),
                    "size": len(data),
                    "locked_at": int(time.time()),
                }
                found_any = True
        if not found_any:
            raise RuntimeError("没有找到任何可锁定的配置文件")
        with self._lock:
            self.snapshot = snap
            self._pending.clear()
            self._log("snapshot", f"已锁定 {len(snap)} 个配置文件（{reason}）" +
                      (f"（缺失 {', '.join(missing)}）" if missing else ""))
            self._save()
        return self.status()

    def _restore_all(self, silent_adopt: bool = False) -> dict:
        """把快照写回磁盘。

        silent_adopt=True 用于账号切换强还原：绕过「刚打完一局采纳」窗口，
        因为换号时客户端写云端设置不属于玩家主动改设置。
        """
        restored, failed = [], []
        for key, meta in list(self.snapshot.items()):
            dst = self._file_path(key)
            src = self._backup_path(key)
            if not dst or not src:
                failed.append(key)
                continue
            data = _read_bytes(src)
            if data is None:
                failed.append(key)
                continue
            # 已一致就不重复写
            cur = _read_bytes(dst)
            if cur is not None and _sha256(cur) == meta["sha256"]:
                continue
            if _write_bytes_retry(dst, data):
                restored.append(key)
            else:
                failed.append(key)
        with self._lock:
            if restored:
                self.restored_count += 1
                self._save()
        return {"restored": restored, "failed": failed}

    def restore_all(self) -> dict:
        """立即把快照写回磁盘（手动触发）。"""
        r = self._restore_all()
        with self._lock:
            if r["restored"]:
                self._log("manual", f"手动还原：{', '.join(r['restored'])}")
            self._save()
        r["state"] = self.status()
        return r

    # ---------------- 开关

    def enable(self) -> dict:
        # 开关打开即"锁当前设置"：每次都以当前配置为基准
        self.take_snapshot(reason="开启锁定")
        with self._lock:
            self.enabled = True
            cur = self.current_account()
            self._account = cur or self._account
            self._seen_account = cur or self._seen_account
            self._log("enable", "已开启自动锁定")
            self._save()
        self._ensure_thread()
        return self.status()

    def disable(self) -> dict:
        with self._lock:
            self.enabled = False
            self._log("disable", "已暂停自动锁定")
            self._save()
        return self.status()

    # ---------------- 监控线程

    def _ensure_thread(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="settings-lock")
        self._thread.start()

    def start(self) -> None:
        self.refresh_dirs()
        if self.enabled:
            # 启动即强制还原一次：关软件期间换号/打游戏可能已把设置改掉，
            # 不能等 1.5 秒轮询（那样用户会看到一瞬间的错误设置）
            try:
                forced = self._restore_all(silent_adopt=True)
                if forced["restored"]:
                    with self._lock:
                        self._log("restore", "启动时还原到锁定基准：" +
                                  ", ".join(forced["restored"]))
                        self._save()
            except Exception as e:
                self.last_error = f"启动还原失败: {e}"
            self._ensure_thread()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        tick = 0
        while not self._stop.is_set():
            try:
                self._tick()
                # 账号检测每 4 秒一次（LCU 请求别太密）
                tick += 1
                if tick % 3 == 0:
                    self.check_account_change()
            except Exception as e:  # 任何异常都不能让线程死掉
                self.last_error = f"监控异常: {e}"
            self._stop.wait(POLL_INTERVAL)

    def _tick(self) -> None:
        if not self.enabled or not self.snapshot:
            return
        if not self.install:
            self.refresh_dirs()
            if not self.install:
                return

        was_in_game = self._in_game
        self._in_game = _game_running()
        if was_in_game and not self._in_game:
            self._game_ended_at = time.time()

        in_adopt_window = (time.time() - self._game_ended_at) < ADOPT_WINDOW

        for key, meta in list(self.snapshot.items()):
            dst = self._file_path(key)
            if not dst:
                continue
            cur = _read_bytes(dst)
            if cur is None:
                continue
            if _sha256(cur) == meta["sha256"]:
                self._pending.discard(key)
                continue

            # 文件被改写了
            if self._in_game:
                self._pending.add(key)
                continue

            if in_adopt_window:
                self._adopt(key, cur)
                continue

            backup = _read_bytes(self._backup_path(key) or "")
            if backup is None:
                continue
            changes = []
            try:
                changes = diff_text(key, backup.decode("utf-8", "replace"),
                                    cur.decode("utf-8", "replace"))
            except Exception:
                pass
            if _write_bytes_retry(dst, backup):
                with self._lock:
                    self.restored_count += 1
                    self._pending.discard(key)
                    self._log("restore", f"{key} 被改写，已还原",
                              {"file": key, "changes": changes})
                    self._save()
            else:
                with self._lock:
                    self.last_error = f"{key} 被占用，暂时无法还原（会继续重试）"

    def _adopt(self, key: str, data: bytes) -> None:
        dst = self._backup_path(key)
        if not dst or not _write_bytes_retry(dst, data):
            return
        with self._lock:
            self.snapshot[key] = {
                "sha256": _sha256(data),
                "size": len(data),
                "locked_at": int(time.time()),
            }
            self._pending.discard(key)
            self._log("adopt", f"{key} 检测到游戏内修改，已采纳为新基准", {"file": key})
            self._save()

    # ---------------- 状态

    def status(self) -> dict:
        self.refresh_dirs()
        files = []
        for kind, names in paths.CONFIG_FILES.items():
            d = self._dir_for(kind)
            for name in names:
                key = _key(kind, name)
                p = os.path.join(d, name) if d else None
                cur = _read_bytes(p) if p else None
                meta = self.snapshot.get(key)
                files.append({
                    "name": name,
                    "key": key,
                    "kind": kind,
                    "path": p,
                    "exists": cur is not None,
                    "size": len(cur) if cur else 0,
                    "locked": bool(meta),
                    "locked_at": meta.get("locked_at") if meta else None,
                    "same": bool(meta and cur is not None and _sha256(cur) == meta["sha256"]),
                })
        return {
            "enabled": self.enabled,
            "install": self.install,
            "config_dir": self.config_dir,
            "in_game": self._in_game,
            "account": self._account,
            "files": files,
            "restored_count": self.restored_count,
            "last_error": self.last_error,
            "events": list(reversed(self.events[-40:])),
        }
