# -*- coding: utf-8 -*-
"""Talon 原生界面（PyQt5 纯 QtWidgets，无浏览器内核、无 WebView2）。

和 Seraphine 同一技术路线：原生控件 + PyInstaller onedir。
所有数据仍走本地 HTTP 后端（app.py），这里只负责显示和交互。
"""
from __future__ import annotations

import json
import os
import sys
import time
import math
import random
import ctypes
import ctypes.wintypes
import threading
import datetime
import urllib.error
import urllib.parse
import urllib.request

from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt, pyqtSignal

def _base_url() -> str:
    """从后端写的文件读实际端口（默认 17321）。"""
    try:
        pf = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "port.txt")
        if getattr(sys, "frozen", False):
            pf = os.path.join(os.path.dirname(sys.executable), "data", "port.txt")
        if os.path.isfile(pf):
            p = open(pf, encoding="utf-8").read().strip()
            if p.isdigit():
                return "http://127.0.0.1:" + p
    except Exception:
        pass
    return "http://127.0.0.1:17321"


BASE = _base_url()

MODES = {"CLASSIC": "匹配模式", "ARAM": "极地大乱斗", "CHERRY": "斗魂竞技场",
         "URF": "无限火力", "KIWI": "海克斯大乱斗", "PRACTICETOOL": "训练模式",
         "NEXUSBLITZ": "符文之地传奇", "TUTORIAL": "新手教程", "NONE": "自定义"}
TIERS = {"IRON": "坚韧黑铁", "BRONZE": "英勇青铜", "SILVER": "不屈白银", "GOLD": "荣耀黄金",
         "PLATINUM": "华贵铂金", "EMERALD": "流光翡翠", "DIAMOND": "璀璨钻石",
         "MASTER": "超凡大师", "GRANDMASTER": "傲世宗师", "CHALLENGER": "最强王者"}
DIVS = {"I": "I", "II": "II", "III": "III", "IV": "IV"}
POS = {"top": "上单", "jungle": "打野", "middle": "中单", "bottom": "下路", "utility": "辅助"}

# ---------------------------------------------------------------- 图标缓存

class IconCache:
    """把 LCU 静态资源（英雄头像/召唤师头像）下载到本地并缓存成 QPixmap。

    首次从本地服务 /api/asset 拉取；之后直接读 data/icons/，避免 UI 线程反复网络请求。
    """
    def __init__(self, app_dir: str):
        self.dir = os.path.join(app_dir, "icons")
        os.makedirs(self.dir, exist_ok=True)
        self.mem = {}
        self.pending = set()
        self.version = 0          # 每落一个新图标 +1，界面据此重画
        self._lock = threading.Lock()

    def _local_path(self, url: str) -> str:
        # /lol-game-data/assets/v1/champion-icons/526.png -> champion-icons_526.png
        parts = [x for x in (url or "").split("/") if x]
        name = "_".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "")
        return os.path.join(self.dir, name) if name else ""

    def pixmap(self, url: str, size: int = 32) -> QtGui.QPixmap | None:
        if not url:
            return None
        key = (url, size)
        if key in self.mem:
            return self.mem[key]
        path = self._local_path(url)
        data = None
        if path and os.path.isfile(path):
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                data = None
        if data is None and url not in self.pending:
            # 后台下载，下次刷新即可显示（不阻塞 UI）
            self.pending.add(url)
            threading.Thread(target=self._download, args=(url, path), daemon=True).start()
        if data is None:
            return None
        pix = QtGui.QPixmap()
        if not pix.loadFromData(data):
            return None
        pix = pix.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.mem[key] = pix
        return pix

    def _download(self, url: str, path: str):
        try:
            req = BASE + "/api/asset?p=" + urllib.parse.quote(url, safe="")
            with urllib.request.urlopen(req, timeout=8) as r:
                data = r.read()
            if data and path:
                tmp = path + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, path)
                # 通知界面：有新的图标落地，可以重画了
                with self._lock:
                    self.version += 1
        except Exception:
            pass
        finally:
            self.pending.discard(url)


_RANK_PIX = {}


def rank_pixmap(tier: str, height: int = 22) -> QtGui.QPixmap | None:
    """加载用户提供的透明段位图标（assets/ranks/<TIER>.png），带内存缓存。"""
    t = (tier or "").upper()
    if not t:
        return None
    key = (t, height)
    if key in _RANK_PIX:
        return _RANK_PIX[key]
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(base, "assets", "ranks", t + ".png")
    if not os.path.isfile(path):
        return None
    pix = QtGui.QPixmap(path)
    if pix.isNull():
        return None
    # 图标是宽扁的翅膀造型，保持比例缩到指定高度
    w = int(pix.width() * height / pix.height())
    pix = pix.scaled(w, height, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    _RANK_PIX[key] = pix
    return pix


_APP_PIX_CACHE: dict = {}


def app_icon_pixmap(size: int, path: str = "") -> QtGui.QPixmap | None:
    """按目标逻辑尺寸从 ICO 取最大帧（256）再平滑缩小，并按屏幕缩放比出图。

    注意：QtGui.QPixmap("app.ico") 只会读到 16×16 那一帧，放大到 18/30px 会糊成一片；
    必须走 QIcon 拿大帧再缩。
    """
    if not path:
        base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(base, "build", "app.ico")
    if not path or not os.path.isfile(path):
        return None
    dpr = 1.0
    try:
        scr = QtWidgets.QApplication.primaryScreen()
        if scr is not None:
            dpr = float(scr.devicePixelRatio() or 1.0)
    except Exception:
        dpr = 1.0
    px = max(1, int(round(size * dpr)))
    key = (path, px, dpr)
    if key in _APP_PIX_CACHE:
        return _APP_PIX_CACHE[key]
    ic = QtGui.QIcon(path)
    src = ic.pixmap(256, 256)
    if src is None or src.isNull():
        return None
    pix = src.scaled(px, px, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    pix.setDevicePixelRatio(dpr)
    _APP_PIX_CACHE[key] = pix
    return pix


def _tier_text(tier: str, div: str = "") -> str:
    """段位中文名：DIAMOND + IV -> 璀璨钻石IV。未定级返回空串。"""
    t = (tier or "").upper()
    if t in ("", "NA", "UNRANKED", "NONE"):
        return ""
    name = TIERS.get(t, "")
    if not name:
        return ""
    if t in ("MASTER", "GRANDMASTER", "CHALLENGER"):
        return name
    return name + DIVS.get((div or "").upper(), "")


def rank_badge(tier: str, size: int = 18, color: str = "#d9a441") -> QtGui.QIcon:
    """兼容旧调用：返回段位图标 QIcon。"""
    pix = rank_pixmap(tier, max(18, int(size * 1.2)))
    return QtGui.QIcon(pix) if pix else QtGui.QIcon()


class ChampAvatar(QtWidgets.QWidget):
    """圆形英雄头像 + 右下角等级角标（参考 Seraphine 战绩行，避免方框套方框）。"""
    def __init__(self, pix, level: int = 0, d: int = 40, parent=None):
        super().__init__(parent)
        self.pix = pix
        self.level = int(level or 0)
        self.d = d
        self.setFixedSize(d + 6, d + 6)

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        d = self.d
        rect = QtCore.QRectF(3, 3, d, d)
        if self.pix and not self.pix.isNull():
            path = QtGui.QPainterPath()
            path.addEllipse(rect)
            p.save()
            p.setClipPath(path)
            p.drawPixmap(rect, self.pix,
                         QtCore.QRectF(0, 0, self.pix.width(), self.pix.height()))
            p.restore()
        else:
            p.setBrush(QtGui.QColor("#3a3b40"))
            p.setPen(Qt.NoPen)
            p.drawEllipse(rect)
        # 头像外圈细描边，和底色区分开
        p.setBrush(Qt.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(0, 0, 0, 70), 1.4))
        p.drawEllipse(rect)
        # 右下角等级角标
        r = max(7, int(d * 0.23))
        cx = 3 + d - r + 2
        cy = 3 + d - r + 2
        p.setBrush(QtGui.QColor("#15161a"))
        p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 40), 1))
        p.drawEllipse(QtCore.QRectF(cx - r, cy - r, r * 2, r * 2))
        if self.level:
            p.setPen(QtGui.QColor("#ffffff"))
            f = QtGui.QFont()
            f.setPixelSize(max(9, r))
            f.setBold(True)
            p.setFont(f)
            p.drawText(QtCore.QRectF(cx - r, cy - r, r * 2, r * 2),
                       Qt.AlignCenter, str(self.level))
        p.end()


def _splash_face(pix: QtGui.QPixmap, size: int) -> QtGui.QPixmap:
    """从英雄原画（横图）里裁出人物头像：取上半部分居中，缩放到 size×size。"""
    if pix is None or pix.isNull():
        return None
    w, h = pix.width(), pix.height()
    side = int(min(w, h) * 0.78) or min(w, h)
    cx = w * 0.5
    cy = h * 0.34
    x = max(0, min(w - side, int(cx - side / 2.0)))
    y = max(0, min(h - side, int(cy - side / 2.0)))
    cropped = pix.copy(x, y, side, side)
    return cropped.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)


# ---------------------------------------------------------------- 分路图标
# 官方分路图标（SVG，打包在 assets/roles/）：top/jungle/middle/bottom/utility/fill
_ROLE_PIX: dict = {}


def _roles_dir() -> str:
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "assets", "roles")


def role_pixmap(pos: str, size: int = 16) -> QtGui.QPixmap | None:
    """把分路 SVG 渲染成指定尺寸的 QPixmap（带缓存）。未知分路用 fill 图标。"""
    p = (pos or "").lower()
    if p not in ("top", "jungle", "middle", "bottom", "utility"):
        p = "fill"
    key = (p, int(size))
    if key in _ROLE_PIX:
        return _ROLE_PIX[key]
    path = os.path.join(_roles_dir(), p + ".svg")
    pix = None
    try:
        from PyQt5 import QtSvg
        if os.path.isfile(path):
            r = QtSvg.QSvgRenderer(path)
            if r.isValid():
                pix = QtGui.QPixmap(int(size), int(size))
                pix.fill(Qt.transparent)
                pt = QtGui.QPainter(pix)
                pt.setRenderHint(QtGui.QPainter.Antialiasing, True)
                r.render(pt)
                pt.end()
    except Exception:
        pix = None
    _ROLE_PIX[key] = pix
    return pix


class _AsyncEvents(QtCore.QObject):
    """把后台线程的 HTTP 结果送回界面线程（跨线程信号自动排队）。"""
    done = pyqtSignal(object)


class ClickFrame(QtWidgets.QFrame):
    """可点击的 QFrame（战绩矩阵里的玩家卡 / 战绩小格用）。"""
    clicked = pyqtSignal()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.clicked.emit()
            ev.accept()
            return
        super().mouseReleaseEvent(ev)


class _BpGameCell(QtWidgets.QWidget):
    """战绩矩阵里的一条战绩格：纯 QPainter 自绘。

    原来一格要 9 个控件 + 3 个布局，50 格重建一次要 0.5 秒，界面明显卡顿；
    合成一个自绘控件后重建只要几十毫秒，观感保持不变。
    result: "win" / "lose" / "remake"（重开局用低饱和中性灰底色，不显示输赢颜色）。
    """
    clicked = pyqtSignal()

    def __init__(self, result, champ_pix, date_s: str, mode_s: str, kda_s: str,
                 role_pix, spell_pixs, height: int, colors: dict, font_family: str,
                 tip: str = ""):
        super().__init__()
        res = result if result in ("win", "lose", "remake") else ("win" if result else "lose")
        self._result = res
        if res == "remake":
            self._bg = colors["remake"]
            self._hov = colors["remake_hover"]
            self._hi = colors["remake_hi"]
            self._text_col = colors["remake_text"]
            self._sub_col = colors["remake_sub"]
        else:
            win = (res == "win")
            self._bg = colors["win"] if win else colors["lose"]
            self._hov = colors["win_hover"] if win else colors["lose_hover"]
            self._hi = colors["hi"]
            self._text_col = colors["text"]
            self._sub_col = colors["sub"]
        self._champ = champ_pix
        self._date = date_s or ""
        self._mode = mode_s or ""
        self._kda = kda_s or ""
        self._role = role_pix
        self._spells = [p for p in (spell_pixs or []) if p is not None and not p.isNull()]
        self._ff = font_family or ""
        self._hover = False
        self.setFixedHeight(int(height))
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        if tip:
            self.setToolTip(tip)

    def set_icons(self, champ_pix, spell_pixs):
        """图标异步下载完成后就地换图，不重建控件。"""
        self._champ = champ_pix
        self._spells = [p for p in (spell_pixs or []) if p is not None and not p.isNull()]
        self.update()

    def enterEvent(self, ev):
        self._hover = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._hover = False
        self.update()
        super().leaveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.rect().contains(ev.pos()):
            self.clicked.emit()
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
        w, h = self.width(), self.height()
        # 圆角底色（胜/负），悬停时提亮 + 描边
        r = QtCore.QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))
        p.setPen(QtGui.QPen(QtGui.QColor(self._hi), 1) if self._hover else QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(self._hov if self._hover else self._bg))
        p.drawRoundedRect(r, 6, 6)
        # 英雄头像（已裁圆）
        if self._champ is not None and not self._champ.isNull():
            p.drawPixmap(4, int((h - 32) / 2), self._champ)
        # 右侧：分路 + 召唤师技能竖排
        icons = ([self._role] if self._role is not None and not self._role.isNull() else []) + self._spells
        ix = w - 4 - 15
        if icons:
            total = len(icons) * 15 + (len(icons) - 1) * 1
            iy = int((h - total) / 2)
            for ip in icons:
                p.drawPixmap(ix, iy, ip)
                iy += 16
        # 中间三行：日期 / 模式 / KDA
        tx0 = 4 + 32 + 5
        tx1 = w - (4 + 15 + 5 if icons else 4)
        tw = max(12, tx1 - tx0)
        f = QtGui.QFont(self._ff) if self._ff else QtGui.QFont(self.font())
        f.setPixelSize(11)
        fm = QtGui.QFontMetricsF(f)
        lh = fm.height()
        y = (h - lh * 3) / 2.0
        lines = ((self._date, self._text_col, False),
                 (self._mode, self._sub_col, False),
                 (self._kda, self._text_col, True))
        for txt, col, bold in lines:
            if txt:
                f2 = QtGui.QFont(f)
                if bold:
                    f2.setWeight(QtGui.QFont.DemiBold)
                p.setFont(f2)
                p.setPen(QtGui.QColor(col))
                p.drawText(QtCore.QRectF(tx0, y, tw, lh),
                           int(Qt.AlignHCenter | Qt.AlignVCenter), txt)
            y += lh
        p.end()


class _AutoChampRow(QtWidgets.QWidget):
    """自动操作英雄列表的一行：圆形头像 + 序号/名字。

    悬停/选中只在圆形头像外画一圈细圆环，不画整行方框，避免白框高亮溢出圆框。
    """

    clicked = QtCore.pyqtSignal(int)

    def __init__(self, row: int, text: str, pix, parent=None):
        super().__init__(parent)
        self.row = int(row)
        self.text = text or ""
        self.pix = pix
        self.selected = False
        self._hover = False
        self.setFixedHeight(34)
        self.setAttribute(Qt.WA_Hover, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet("background:transparent;")

    def set_selected(self, on: bool):
        on = bool(on)
        if on != self.selected:
            self.selected = on
            self.update()

    def enterEvent(self, ev):
        self._hover = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._hover = False
        self.update()
        super().leaveEvent(ev)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.clicked.emit(self.row)
            ev.accept()
            return
        super().mousePressEvent(ev)

    def paintEvent(self, ev):
        c = THEMES.get(CURRENT_THEME, THEMES["dark"])
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
        w, h = self.width(), self.height()
        d = 26.0
        x = 8.0
        y = (h - d) / 2.0
        rect = QtCore.QRectF(x, y, d, d)
        if self.pix is not None and not self.pix.isNull():
            p.drawPixmap(rect, self.pix, QtCore.QRectF(self.pix.rect()))
        else:
            p.setBrush(QtGui.QColor(c["list"]))
            p.setPen(QtGui.QPen(QtGui.QColor(c["border"]), 1))
            p.drawEllipse(rect)
        # 只在圆形头像外描一圈（悬停=亮强调色，选中=强调色），不画整行方框
        if self._hover or self.selected:
            ring = QtGui.QColor(c["accent"] if self.selected else c["accent_hi"])
            p.setBrush(Qt.NoBrush)
            p.setPen(QtGui.QPen(ring, 2))
            p.drawEllipse(rect.adjusted(-2.0, -2.0, 2.0, 2.0))
        # 文字
        f = QtGui.QFont(self.font())
        f.setPixelSize(13)
        f.setWeight(QtGui.QFont.DemiBold if (self._hover or self.selected)
                    else QtGui.QFont.Normal)
        p.setFont(f)
        p.setPen(QtGui.QColor(c["accent"] if self.selected
                              else (c["title"] if self._hover else c["text"])))
        tx = x + d + 10
        p.drawText(QtCore.QRectF(tx, 0, max(10.0, w - tx - 6), h),
                   int(Qt.AlignVCenter | Qt.AlignLeft), self.text)
        p.end()


class _NavFrame(QtWidgets.QFrame):
    """侧栏浮层外框：宽度动画时同步内层（固定 200px 宽）的右边距，
    按钮/选中框的右边缘始终贴着侧栏右边缘，收起后不会露出被裁一半的选中框。"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._inner = None

    def set_inner(self, inner):
        self._inner = inner
        self.sync_inner()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.sync_inner()

    def sync_inner(self):
        inner = self._inner
        if inner is None:
            return
        w, h = self.width(), self.height()
        inner.setGeometry(0, 0, 200, h)
        lay = inner.layout()
        if lay is not None:
            lay.setContentsMargins(10, 14, max(10, 200 - w + 10), 12)


class LinkLabel(QtWidgets.QLabel):
    """可点击的 ID 文本：悬停变色 + 手型光标，点击发出 clicked 信号。"""
    clicked = QtCore.pyqtSignal()

    def __init__(self, text: str = "", size: int = 12, bold: bool = False,
                 align=None, parent=None):
        super().__init__(text, parent)
        self._size = size
        self._bold = bold
        self._base = ""
        self._hover = ""
        self.setCursor(Qt.PointingHandCursor)
        if align is not None:
            self.setAlignment(align)

    def set_colors(self, base: str, hover: str):
        self._base, self._hover = base, hover
        self._paint(base)

    def _paint(self, color: str):
        # 内置字体没有粗体字重，600 会触发 Qt 合成粗体，小字号下发糊；用 500 更清晰
        self.setStyleSheet(
            "QLabel{font-size:%dpx;font-weight:%s;color:%s;background:transparent;}"
            % (self._size, "500" if self._bold else "400", color))

    def enterEvent(self, ev):
        if self._hover:
            self._paint(self._hover)
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        if self._base:
            self._paint(self._base)
        super().leaveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.clicked.emit()
            ev.accept()
            return
        super().mouseReleaseEvent(ev)


class AvatarBadge(QtWidgets.QWidget):
    """圆形头像 + 外圈经验条 + 右下角等级，仿 Seraphine 玩家头像。"""
    def __init__(self, pix: QtGui.QPixmap | None, level: int = 0,
                 xp: float = 0.0, diameter: int = 46, accent: str = "#22c3e6",
                 badge: bool = True):
        super().__init__()
        self.pix = pix
        self.level = int(level or 0)
        self.badge = bool(badge)   # False 时不画右下角等级圆（避免挡住头像）
        xp = float(xp or 0)
        # 后端返回 0-100 的百分比；兼容早期 0-1 的小数
        if xp > 1:
            xp = xp / 100.0
        self.xp = max(0.0, min(1.0, xp))
        self.d = diameter
        self.accent = QtGui.QColor(accent)
        # 多留 2px 给右下角等级圆标（圆标半径 11 画在 d-8 处，d+4 会把圆标右边裁掉）
        self.setFixedSize(diameter + 6, diameter + 6)

    def set_data(self, pix, level=0, xp=0.0):
        """复用同一个控件换人/换头像，避免重建。"""
        self.pix = pix
        self.level = int(level or 0)
        try:
            xp = float(xp or 0)
        except (TypeError, ValueError):
            xp = 0.0
        if xp > 1:
            xp = xp / 100.0
        self.xp = max(0.0, min(1.0, xp))
        self.update()

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        d = self.d
        pad = 2
        # 头像圆（裁剪成圆形）
        rect = QtCore.QRectF(pad, pad, d, d)
        if self.pix and not self.pix.isNull():
            p.save()
            path = QtGui.QPainterPath()
            path.addEllipse(rect)
            p.setClipPath(path)
            p.drawPixmap(rect, self.pix, QtCore.QRectF(0, 0, self.pix.width(), self.pix.height()))
            p.restore()
        else:
            p.setBrush(QtGui.QColor("#3a3b40"))
            p.setPen(Qt.NoPen)
            p.drawEllipse(rect)
            p.setPen(QtGui.QColor("#a8a9b0"))
            f = QtGui.QFont(); f.setPointSize(9); p.setFont(f)
            p.drawText(rect, Qt.AlignCenter, "?")
        # 外圈经验条：底环 + 已获得比例弧
        ring = QtCore.QRectF(pad - 1, pad - 1, d + 2, d + 2)
        p.setPen(QtGui.QPen(QtGui.QColor("#55565e"), 2.5))
        p.setBrush(Qt.NoBrush)
        p.drawArc(ring, 0, 360 * 16)
        if self.xp > 0:
            p.setPen(QtGui.QPen(self.accent, 2.5))
            p.drawArc(ring, -90 * 16, int(-360 * 16 * self.xp))
        # 右下角等级小圆（可选）
        if not self.badge:
            p.end()
            return
        r = 11
        cx = pad + d - r + 3
        cy = pad + d - r + 3
        p.setBrush(QtGui.QColor("#1e1f22"))
        p.setPen(QtGui.QPen(self.accent, 1.5))
        p.drawEllipse(QtCore.QRectF(cx - r, cy - r, r * 2, r * 2))
        p.setPen(QtGui.QColor("#ffffff"))
        f = QtGui.QFont(); f.setPointSize(7); f.setBold(True); p.setFont(f)
        p.drawText(QtCore.QRectF(cx - r, cy - r, r * 2, r * 2),
                   Qt.AlignCenter, str(self.level) if self.level else "?")
        p.end()


def rank_color(tier: str) -> str:
    t = (tier or "").upper()
    return {
        "IRON": "#8d8d8d", "BRONZE": "#c07c4a", "SILVER": "#b0b8c0",
        "GOLD": "#d9a441", "PLATINUM": "#5fd0c0", "EMERALD": "#3fae7a",
        "DIAMOND": "#6ea8f0", "MASTER": "#b06fd8", "GRANDMASTER": "#e0526a",
        "CHALLENGER": "#f2c14e",
    }.get(t, "#d9a441")

PHASE = {"Lobby": "房间组队中", "Matchmaking": "匹配中", "ReadyCheck": "匹配确认",
         "ChampSelect": "英雄选择", "GameStart": "进入游戏", "InProgress": "游戏中",
         "EndOfGame": "游戏结束", "PostGame": "结算中", "WaitingForStats": "等待结算",
         "PreEndOfGame": "即将结束", "None": "空闲"}


def api(path: str, method: str = "GET", body: dict | None = None, timeout: int = 30):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


FONT = "ShanHaiXiaRiYanHuo W"   # 用户指定字体（加载失败时 Qt 回退）


def font_path() -> str | None:
    """内置字体路径：打包后在 _MEIPASS/assets，源码在项目根 assets。"""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    p = os.path.join(base, "assets", "fonts", "ShanHaiXiaRiYanHuoW.ttf")
    return p if os.path.isfile(p) else None


def load_font() -> str:
    """加载内置字体和图标字体，返回正文字体族名。"""
    p = font_path()
    if p:
        fid = QtGui.QFontDatabase.addApplicationFont(p)
        if fid >= 0:
            families = QtGui.QFontDatabase.applicationFontFamilies(fid)
            if families:
                body = families[0]
    else:
        body = None
    # 加载 Font Awesome 图标字体
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    fa = os.path.join(base, "assets", "fonts", "FontAwesome6-Solid.ttf")
    if os.path.isfile(fa):
        fid = QtGui.QFontDatabase.addApplicationFont(fa)
        if fid >= 0:
            fams = QtGui.QFontDatabase.applicationFontFamilies(fid)
            if fams:
                global FA_FONT
                FA_FONT = fams[0]
    if body:
        return body
    for f in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"):
        if f in QtGui.QFontDatabase.families():
            return f
    return "Sans Serif"


FA_FONT = "Font Awesome 6 Free Solid"
CURRENT_THEME = "dark"   # 全局当前主题，供模块级函数取色
# Font Awesome Solid 图标码位
_FA = {
    "client": 0xf108, "software": 0xf013, "lock": 0xf023, "restore": 0xf2f9,
    "user": 0xf007, "wrench": 0xf0ad, "game": 0xf11b, "list": 0xf03a,
    "people": 0xf0c0, "folder": 0xf07b, "trash": 0xf1f8, "info": 0xf129,
    "quit": 0xf011, "chess": 0xf439, "chart": 0xf201, "star": 0xf005,
    "sun": 0xf185, "moon": 0xf186, "bars": 0xf0c9, "angle-left": 0xf104,
    "angle-right": 0xf105, "filter": 0xf0b0,
    "download": 0xf019, "refresh": 0xf021, "cloud": 0xf0c2,
    # 自绘标题栏按钮
    "win-min": 0xf2d1, "win-max": 0xf2d0, "win-restore": 0xf2d2, "xmark": 0xf00d,
}


# 两套 Fluent 配色（照搬 qfluentwidgets light/dark 观感）
THEMES = {
    "light": {
        "bg": "#f9f9f9", "card": "#ffffff", "border": "#e5e5e5",
        "text": "#202020", "title": "#1a1a1a", "sub": "#616161", "muted": "#9a9a9a",
        "btn": "#ffffff", "btn_border": "#e0e0e0", "btn_hover": "#f5f5f5",
        "accent": "#0067c0", "accent_hi": "#005dae", "sel_bg": "#e8f2fc",
        "list": "#ffffff", "alt": "#fafafa", "line": "#f0f0f0",
        "head": "#fafafa", "nav": "#f3f3f3", "nav_border": "#e5e5e5",
        "scroll": "#c8c8c8", "win": "#eaf7dd", "lose": "#fdeceb",
        "win_text": "#0f7b0f", "lose_text": "#c42b1c",
        # 重开局：低饱和冷灰，和输赢色区分开又不刺眼（随主题适配）
        "remake": "#e9ecf1", "remake_hover": "#dfe3ea", "remake_hi": "#cdd3dd",
        "remake_text": "#2b2e34", "remake_sub": "#676c76",
        "cb_border": "#c0c0c0", "cb_bg": "#ffffff", "card_hover": "#f6f7f8",
        # 悬停立体感的亮/暗描边，以及通用的悬停叠加色
        "hi": "rgba(255,255,255,1)", "lo": "rgba(0,0,0,0.14)",
        "hover_veil": "rgba(0,0,0,0.06)",
    },
    "dark": {
        "bg": "#1e1f22", "card": "#2b2c30", "border": "#3a3b40",
        "text": "#e8e8ea", "title": "#f5f5f6", "sub": "#a8a9b0", "muted": "#7a7b82",
        "btn": "#33353a", "btn_border": "#45474f", "btn_hover": "#3d3f45",
        "accent": "#5b9dff", "accent_hi": "#7ab0ff", "sel_bg": "#333b48",
        "list": "#26272b", "alt": "#2a2b2f", "line": "#33343a",
        "head": "#2f3035", "nav": "#242528", "nav_border": "#34353a",
        "scroll": "#55565e", "win": "#2e4420", "lose": "#4a2622",
        "win_text": "#7fd35f", "lose_text": "#ff7b72",
        # 重开局：低饱和冷灰，比卡片略亮但不刺眼（随主题适配）
        "remake": "#353840", "remake_hover": "#40444e", "remake_hi": "#565b68",
        "remake_text": "#e2e4e9", "remake_sub": "#9da2ad",
        "cb_border": "#6a6c76", "cb_bg": "#2e3036", "card_hover": "#33353a",
        "hi": "rgba(255,255,255,0.22)", "lo": "rgba(0,0,0,0.34)",
        "hover_veil": "rgba(255,255,255,0.085)",
    },
}


def _hover_bg(hexcolor: str, theme: str) -> str:
    """悬停时的“相近色”：深色主题提亮一点，浅色主题压暗一点。"""
    q = QtGui.QColor(hexcolor)
    return (q.lighter(148) if theme == "dark" else q.darker(108)).name()


def qss(font_family: str = None, theme: str = "light") -> str:
    """Fluent 主题样式表，light/dark 共用一套结构、只换配色。"""
    ff = font_family or FONT
    c = THEMES.get(theme, THEMES["light"])
    return f"""
    *{{font-family:"{ff}",sans-serif;}}
    QWidget{{background:{c['bg']};color:{c['text']};font-size:13px;}}
    QFrame#card{{background:{c['card']};border:1px solid {c['border']};border-radius:8px;}}
    QFrame#subnav{{background:{c["nav"]};border-right:1px solid {c["nav_border"]};}}
    QFrame#cardgroup{{background:transparent;border:0;}}
    QFrame#item{{background:{c['card']};border:1px solid {c['border']};border-radius:11px;}}
    QFrame#item:hover{{background:{c['card_hover']};
      border-top-color:{c['hi']};border-left-color:{c['hi']};
      border-bottom-color:{c['lo']};border-right-color:{c['lo']};}}
    QLabel{{color:{c['text']};background:transparent;}}
    QLabel#sub,QLabel.sub{{color:{c['sub']};font-size:12px;}}
    QLabel#muted{{color:{c['muted']};}}
    QLabel#title{{font-size:28px;font-weight:600;color:{c['title']};}}
    QLabel#h2{{font-size:15px;font-weight:600;color:{c['title']};}}
    QLabel#group{{font-size:16px;font-weight:600;color:{c['title']};padding:14px 4px 6px;background:transparent;}}
    QPushButton{{
      background:{c['btn']};border:1px solid {c['btn_border']};border-radius:9px;
      padding:7px 16px;color:{c['text']};min-height:28px;
    }}
    QPushButton:hover{{background:{c['btn_hover']};}}
    QPushButton:pressed{{background:{c['border']};}}
    QPushButton#primary{{background:{c['accent']};color:#fff;border:1px solid {c['accent']};}}
    QPushButton#primary:hover{{background:{c['accent_hi']};}}
    QPushButton#ghost{{background:transparent;border:1px solid {c['btn_border']};}}
    QPushButton#ghost:hover{{background:{c['btn_hover']};}}
    /* 禁用态统一变灰：主按钮禁用时不能再是蓝色（例如免责声明未读到底前的确认按钮） */
    QPushButton:disabled{{background:{c['btn']};color:{c['muted']};border:1px solid {c['btn_border']};}}
    QPushButton#primary:disabled{{background:{c['btn']};color:{c['muted']};
      border:1px solid {c['btn_border']};}}
    QPushButton#ghost:disabled{{background:transparent;color:{c['muted']};
      border:1px solid {c['btn_border']};}}
    QLineEdit,QComboBox{{
      background:{c['btn']};border:1px solid {c['btn_border']};border-radius:9px;
      padding:7px 11px;color:{c['text']};min-height:28px;
    }}
    QLineEdit{{selection-background-color:{c['accent']};selection-color:#fff;}}
    /* 下拉框的选中色会被弹出列表继承，这里必须用低调的选中色，不能用强调色铺满 */
    QComboBox{{selection-background-color:{c['sel_bg']};selection-color:{c['accent']};}}
    QLineEdit:focus,QComboBox:focus{{border-color:{c['accent']};}}
    QLineEdit:hover,QComboBox:hover{{border-color:{c['scroll']};}}
    QComboBox::drop-down{{border:0;width:22px;}}
    QComboBox QAbstractItemView{{background:{c['card']};color:{c['text']};
      border:0;border-radius:6px;padding:4px;
      outline:0;selection-background-color:{c['sel_bg']};selection-color:{c['accent']};}}
    QComboBox QAbstractItemView::item{{background:transparent;color:{c['text']};
      padding:6px 10px;border:1px solid transparent;border-radius:5px;}}
    QComboBox QAbstractItemView::item:hover{{background:{c['btn_hover']};
      border-top-color:{c['hi']};border-left-color:{c['hi']};
      border-bottom-color:{c['lo']};border-right-color:{c['lo']};}}
    QComboBox QAbstractItemView::item:selected{{background:{c['sel_bg']};
      color:{c['accent']};border:1px solid {c['accent']};}}
    QCheckBox::indicator{{width:18px;height:18px;border-radius:4px;
      border:1px solid {c['cb_border']};background:{c['cb_bg']};}}
    QCheckBox::indicator:checked{{background:{c['accent']};border-color:{c['accent']};}}
    QCheckBox::indicator:hover{{border-color:{c['accent']};}}
    QListWidget, QTableWidget, QTreeWidget{{
      background:{c['list']};border:1px solid {c['border']};border-radius:8px;
      selection-background-color:{c['sel_bg']};alternate-background-color:{c['alt']};
    }}
    QListWidget::item{{padding:8px;border-bottom:1px solid {c['line']};color:{c['text']};}}
    QListWidget::item:hover{{background:{c['btn_hover']};}}
    QListWidget::item:selected{{border-left:3px solid {c['accent']};background:{c['sel_bg']};}}
    QHeaderView::section{{background:{c['head']};color:{c['sub']};border:0;
      border-bottom:1px solid {c['border']};padding:8px;font-weight:600;}}
    QTableWidget::item{{padding:6px;border-bottom:1px solid {c['line']};}}
    QScrollBar:vertical{{background:transparent;width:9px;margin:0;}}
    QScrollBar::handle:vertical{{background:{c['scroll']};border-radius:5px;min-height:28px;}}
    QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0;}}
    QTabWidget::pane{{border:0;background:{c['bg']};top:-1px;}}
    QTabBar::tab{{background:transparent;color:{c['sub']};padding:10px 20px;
      border:0;border-bottom:2px solid transparent;font-size:13px;}}
    QTabBar::tab:selected{{color:{c['accent']};border-bottom-color:{c['accent']};font-weight:600;}}
    QTabBar::tab:hover{{color:{c['text']};}}
    QToolTip{{background:{c['card']};color:{c['text']};border:1px solid {c['border']};
      border-radius:8px;padding:6px 10px;font-size:12px;}}
    QGroupBox{{border:0;font-weight:600;}}
    QTextBrowser{{background:{c['list']};border:1px solid {c['border']};border-radius:8px;padding:10px;}}
    """


# ---------------------------------------------------------------- 通用组件

def fa_char(name: str) -> str:
    """返回 Font Awesome 图标字符。"""
    return chr(_FA.get(name, _FA["info"]))


def icon_label(name: str, size: int = 18, color: str = "#d1345b") -> QtWidgets.QLabel:
    """用 Font Awesome 字体渲染图标，风格统一、清晰。"""
    l = QtWidgets.QLabel(fa_char(name))
    l.setObjectName("icon")
    l.setFont(QtGui.QFont(FA_FONT, size))
    # 内联样式里显式指定字体族，避免全局 QSS 的 font-family 覆盖
    l.setStyleSheet("QLabel#icon{font-family:'%s';font-size:%dpx;color:%s;"
                    "background:transparent;border:0;}" % (FA_FONT, size, color))
    l.setFixedWidth(size + 10)
    l.setAlignment(Qt.AlignCenter)
    return l


def icon(name: str, size: int = 18, color: str = "#a8a9b0") -> QtGui.QIcon:
    """生成一个 QIcon（FA 字形画到透明图上，供按钮 setIcon 用）。"""
    pix = QtGui.QPixmap(size * 4, size * 4)
    pix.fill(Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    f = QtGui.QFont(FA_FONT, int(size * 3.2))
    p.setFont(f)
    p.setPen(QtGui.QColor(color))
    p.drawText(pix.rect(), Qt.AlignCenter, fa_char(name))
    p.end()
    return QtGui.QIcon(pix)


def _round_pixmap(pix: QtGui.QPixmap, size: int) -> QtGui.QPixmap:
    """把图片裁成圆形，避免 QLabel 圆角样式对 pixmap 无效导致显示不全。"""
    out = QtGui.QPixmap(size, size)
    out.fill(Qt.transparent)
    p = QtGui.QPainter(out)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
    path = QtGui.QPainterPath()
    path.addEllipse(0, 0, size, size)
    p.setClipPath(path)
    p.drawPixmap(0, 0, size, size, pix)
    p.end()
    return out


def _square_pixmap(pix: QtGui.QPixmap, size: int, radius: int = 7) -> QtGui.QPixmap:
    """圆角方形裁图：英雄头像是整张立绘，裁圆会切掉四角，用圆角方最接近原画。"""
    out = QtGui.QPixmap(size, size)
    out.fill(Qt.transparent)
    p = QtGui.QPainter(out)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
    path = QtGui.QPainterPath()
    path.addRoundedRect(QtCore.QRectF(0, 0, size, size), radius, radius)
    p.setClipPath(path)
    p.drawPixmap(QtCore.QRectF(0, 0, size, size), pix,
                 QtCore.QRectF(0, 0, pix.width(), pix.height()))
    p.end()
    return out


def _fmt_k(n) -> str:
    """大数字缩写：12345 -> 12.3k"""
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        return "0"
    if n >= 10000:
        return "%.1fk" % (n / 1000.0)
    return str(n)


def _elide(text: str, width: int, px: int = 11, bold: bool = False) -> str:
    """按像素宽度截断文字，超长用省略号，避免把布局撑开。

    用应用实际字体做度量（FONT 常量只是族名，加载后可能对不上，
    用错字体会导致截断失效、文字撑出格子）。
    """
    f = QtGui.QFont(QtWidgets.QApplication.font())
    f.setPixelSize(px)
    f.setBold(bold)
    return QtGui.QFontMetrics(f).elidedText(str(text or ""), Qt.ElideRight, width)


def _dur_text(sec) -> str:
    """对局时长：向上取整到分钟，满 1 小时显示「x小时y分钟」。"""
    try:
        sec = float(sec or 0)
    except (TypeError, ValueError):
        sec = 0.0
    if sec <= 0:
        return "0分钟"
    mins = int((sec + 59) // 60)          # 3分30秒 -> 4分钟
    if mins >= 60:
        h, m = divmod(mins, 60)
        return "%d小时%d分钟" % (h, m) if m else "%d小时" % h
    return "%d分钟" % mins


def _drop_layout(lay):
    """清空布局：先摘掉再延迟删除，支持嵌套子布局。

    注意：必须把 widget 存进局部变量再 setParent(None)，
    否则 setParent 之后 item.widget() 会变成 None，再调用 deleteLater() 会抛
    AttributeError；PyQt5 槽/事件过滤器里未捕获异常会直接让整个程序闪退。
    """
    while lay.count():
        it = lay.takeAt(0)
        w = it.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
            continue
        sub = it.layout()
        if sub is not None:
            _drop_layout(sub)
            sub.deleteLater()
            continue
        sp = it.spacerItem()
        if sp is not None:
            del sp


def _screen_avail_at(pt: QtCore.QPoint) -> QtCore.QRect:
    """包含指定全局坐标点的屏幕可用区域（已扣掉任务栏）；多显示器 / 高 DPI 都适用。"""
    app = QtWidgets.QApplication.instance()
    scr = None
    try:
        scr = app.screenAt(pt) if app is not None else None
    except Exception:
        scr = None
    if scr is None:
        try:
            scr = QtWidgets.QApplication.primaryScreen()
        except Exception:
            scr = None
    if scr is None:
        return QtCore.QRect(0, 0, 1920, 1080)
    try:
        return scr.availableGeometry()
    except Exception:
        return scr.geometry()


class RuneTip(QtWidgets.QFrame):
    """符文悬停浮层：主系基石 + 主/副系符文 + 属性碎片，仿 Seraphine 的符文详情。"""

    def __init__(self, icons):
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint)
        self.icons = icons
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setObjectName("runetip")
        self._v = QtWidgets.QVBoxLayout(self)
        self._v.setContentsMargins(14, 12, 16, 14)
        self._v.setSpacing(8)

    def _clear(self):
        _drop_layout(self._v)

    def show_for(self, pl: dict, c: dict):
        """c 是当前主题色字典。"""
        self._clear()
        perks = [x for x in (pl.get("perks") or []) if x]
        if not perks:
            lab = QtWidgets.QLabel("该局没有符文数据")
            lab.setStyleSheet("color:%s;font-size:12px;" % c["sub"])
            self._v.addWidget(lab)
            self.setStyleSheet("QFrame#runetip{background:%s;border:1px solid %s;"
                               "border-radius:10px;}" % (c["card"], c["border"]))
            self._place()
            return
        pri = pl.get("perkPrimary") or {}
        sub = pl.get("perkSub") or {}
        # 标题：主系 + 副系
        head = QtWidgets.QHBoxLayout()
        head.setSpacing(6)
        for st, txt in ((pri, "主"), (sub, "副")):
            if not st.get("name"):
                continue
            ic = QtWidgets.QLabel()
            ic.setFixedSize(18, 18)
            sp = self.icons.pixmap(st.get("icon") or "", 18)
            if sp:
                ic.setPixmap(sp)
            head.addWidget(ic)
            lb = QtWidgets.QLabel("%s · %s" % (txt, st.get("name")))
            lb.setStyleSheet("color:%s;font-size:12px;font-weight:600;" % c["title"])
            head.addWidget(lb)
            head.addSpacing(4)
        head.addStretch(1)
        self._v.addLayout(head)

        # 基石符文（大图标 + 名字 + 说明）
        key = perks[0]
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(10)
        big = QtWidgets.QLabel()
        big.setFixedSize(34, 34)
        kp = self.icons.pixmap(key.get("icon") or "", 34)
        if kp:
            big.setPixmap(kp)
        row.addWidget(big, 0, Qt.AlignTop)
        kv = QtWidgets.QVBoxLayout()
        kv.setSpacing(2)
        kn = QtWidgets.QLabel(key.get("name") or "")
        kn.setStyleSheet("color:%s;font-size:13px;font-weight:700;" % c["title"])
        kv.addWidget(kn)
        kd = QtWidgets.QLabel((key.get("desc") or "")[:110] +
                              ("…" if len(key.get("desc") or "") > 110 else ""))
        kd.setWordWrap(True)
        kd.setFixedWidth(250)
        kd.setStyleSheet("color:%s;font-size:11px;" % c["sub"])
        kv.addWidget(kd)
        row.addLayout(kv, 1)
        self._v.addLayout(row)

        # 其余符文：主系 3 + 副系 2 + 属性碎片
        rest = perks[1:]
        if rest:
            sep = QtWidgets.QFrame()
            sep.setFixedHeight(1)
            sep.setStyleSheet("background:%s;" % c["line"])
            self._v.addWidget(sep)
        for pk in rest:
            r = QtWidgets.QHBoxLayout()
            r.setSpacing(8)
            ic = QtWidgets.QLabel()
            ic.setFixedSize(20, 20)
            ip = self.icons.pixmap(pk.get("icon") or "", 20)
            if ip:
                ic.setPixmap(ip)
            r.addWidget(ic)
            nm = QtWidgets.QLabel(pk.get("name") or "")
            nm.setStyleSheet("color:%s;font-size:12px;" % c["text"])
            r.addWidget(nm, 1)
            self._v.addLayout(r)
        self.setStyleSheet("QFrame#runetip{background:%s;border:1px solid %s;"
                           "border-radius:10px;}" % (c["card"], c["border"]))
        self._place()

    def _place(self):
        self.adjustSize()
        cur = QtGui.QCursor.pos()
        pos = cur + QtCore.QPoint(18, 14)
        scr = _screen_avail_at(cur)
        w, h = self.width(), self.height()
        if pos.x() + w > scr.right() + 1:
            pos.setX(cur.x() - w - 12)
        if pos.y() + h > scr.bottom() + 1:
            pos.setY(scr.bottom() - h - 7)
        if pos.y() < scr.top():
            pos.setY(scr.top() + 8)
        if pos.x() < scr.left():
            pos.setX(scr.left() + 8)
        self.move(pos)
        self.show()
        self.raise_()


def row_icon(label: str, sub: str, icon_name: str, color: str = "#d1345b"):
    """带图标的设置行，返回 (widget, hbox, sublabel)。"""
    w = QtWidgets.QFrame()
    w.setObjectName("item")
    h = QtWidgets.QHBoxLayout(w)
    h.setContentsMargins(14, 9, 14, 9)
    h.setSpacing(12)
    h.addWidget(icon_label(icon_name, 18, color))
    txt = QtWidgets.QVBoxLayout()
    t = QtWidgets.QLabel(label)
    s = QtWidgets.QLabel(sub)
    s.setObjectName("sub")
    txt.addWidget(t)
    if sub:
        txt.addWidget(s)
    h.addLayout(txt, 1)
    return w, h, s


def card(title: str | None = None, grouped: bool = False) -> tuple[QtWidgets.QFrame, QtWidgets.QVBoxLayout]:
    """grouped=True 时不画外层大框（透明容器），内部每行由 row/row_icon 自己画圆角小框。"""
    f = QtWidgets.QFrame()
    f.setObjectName("cardgroup" if grouped else "card")
    lay = QtWidgets.QVBoxLayout(f)
    if grouped:
        lay.setContentsMargins(0, 0, 0, 0)
    else:
        lay.setContentsMargins(16, 16, 16, 16)
    lay.setSpacing(8 if grouped else 12)
    if title:
        h = QtWidgets.QLabel(title)
        h.setObjectName("h2")
        # 颜色交给全局 QSS（QLabel#h2），这里只留间距；否则切换日/夜间主题后标题不会跟着变色
        h.setStyleSheet("margin-bottom:4px;")
        lay.addWidget(h)
    return f, lay


def row(label: str, sub: str = "") -> tuple[QtWidgets.QWidget, QtWidgets.QHBoxLayout, QtWidgets.QLabel]:
    w = QtWidgets.QFrame()
    w.setObjectName("item")
    h = QtWidgets.QHBoxLayout(w)
    h.setContentsMargins(14, 9, 14, 9)
    h.setSpacing(10)
    txt = QtWidgets.QVBoxLayout()
    t = QtWidgets.QLabel(label)
    s = QtWidgets.QLabel(sub)
    s.setObjectName("sub")
    txt.addWidget(t)
    if sub:
        txt.addWidget(s)
    h.addLayout(txt, 1)
    return w, h, s


class Toast(QtWidgets.QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("card")
        self.setAlignment(Qt.AlignCenter)
        self.hide()
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self.hide)

    def show_msg(self, text: str, error: bool = False):
        self.setText(text)
        c = THEMES.get(CURRENT_THEME, THEMES["dark"])
        self.setStyleSheet("color:%s;" % ("#ff7a6c" if error else c["accent"]))
        self.adjustSize()
        w = self.parent().width()
        self.move((w - self.width()) // 2, self.parent().height() - 60)
        self.show()
        self.raise_()
        self._timer.start(2600)


class ModeFilterPopup(QtWidgets.QFrame):
    """战绩模式筛选浮层（点右上角「筛选」弹出）：勾选=显示，取消勾选=隐藏该模式。"""

    def __init__(self, parent, labels, hidden, theme, on_change):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.setObjectName("filterpop")
        self._hidden = set(hidden)
        self._on_change = on_change
        c = theme
        self.setStyleSheet(
            "QFrame#filterpop{background:%(card)s;border:1px solid %(border)s;border-radius:8px;}"
            "QLabel{color:%(muted)s;font-size:11px;background:transparent;}"
            "QCheckBox{color:%(text)s;font-size:12px;spacing:6px;padding:3px 2px;background:transparent;}"
            "QCheckBox::indicator{width:16px;height:16px;border-radius:4px;"
            "border:1px solid %(cb_border)s;background:%(cb_bg)s;}"
            "QCheckBox::indicator:hover{border-color:%(accent)s;}"
            "QCheckBox::indicator:checked{background:%(accent)s;border-color:%(accent)s;}"
            % {"card": c["card"], "border": c["border"], "muted": c["muted"], "text": c["text"],
               "cb_border": c["cb_border"], "cb_bg": c["cb_bg"], "accent": c["accent"]})
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(3)
        tip = QtWidgets.QLabel("显示的模式（取消勾选即隐藏）")
        v.addWidget(tip)
        v.addSpacing(2)
        for lb in labels:
            cb = QtWidgets.QCheckBox(lb)
            cb.setChecked(lb not in self._hidden)
            cb.setCursor(Qt.PointingHandCursor)
            cb.toggled.connect(lambda on, name=lb: self._toggle(name, on))
            v.addWidget(cb)
        v.addSpacing(4)
        allb = QtWidgets.QPushButton("全部显示")
        allb.setCursor(Qt.PointingHandCursor)
        allb.setStyleSheet(
            "QPushButton{background:transparent;border:1px solid %s;border-radius:6px;"
            "color:%s;font-size:11px;padding:4px 8px;}"
            "QPushButton:hover{border-color:%s;color:%s;}"
            % (c["border"], c["sub"], c["accent"], c["accent"]))
        allb.clicked.connect(self._show_all)
        v.addWidget(allb)

    def _toggle(self, name, on):
        if on:
            self._hidden.discard(name)
        else:
            self._hidden.add(name)
        self._on_change(set(self._hidden))

    def _show_all(self):
        self._hidden.clear()
        for cb in self.findChildren(QtWidgets.QCheckBox):
            cb.blockSignals(True)
            cb.setChecked(True)
            cb.blockSignals(False)
        self._on_change(set())


# ---------------------------------------------------------------- 自绘窗口边框

class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.wintypes.DWORD),
                ("rcMonitor", ctypes.wintypes.RECT),
                ("rcWork", ctypes.wintypes.RECT),
                ("dwFlags", ctypes.wintypes.DWORD)]


class _MINMAXINFO(ctypes.Structure):
    _fields_ = [("ptReserved", ctypes.wintypes.POINT),
                ("ptMaxSize", ctypes.wintypes.POINT),
                ("ptMaxPosition", ctypes.wintypes.POINT),
                ("ptMinTrackSize", ctypes.wintypes.POINT),
                ("ptMaxTrackSize", ctypes.wintypes.POINT)]


class _FramelessMixin:
    """无边框窗口：用 WM_NCHITTEST 让窗口四边/四角可拖拽缩放（Windows 原生行为）。"""

    _resize_margin = 6

    def nativeEvent(self, eventType, message):
        try:
            et = bytes(eventType)
            if et in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == 0x0024:            # WM_GETMINMAXINFO
                    # 无边框窗口被系统最大化（拖到屏幕顶部 / Aero Snap）时会盖住任务栏，
                    # 这里把最大化区域限制在显示器工作区内。
                    try:
                        u32 = ctypes.windll.user32
                        u32.MonitorFromWindow.restype = ctypes.wintypes.HMONITOR
                        u32.MonitorFromWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.DWORD]
                        u32.GetMonitorInfoW.argtypes = [
                            ctypes.wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
                        mon = u32.MonitorFromWindow(int(self.winId()), 2)
                        mi = _MONITORINFO()
                        mi.cbSize = ctypes.sizeof(_MONITORINFO)
                        if u32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                            mm = _MINMAXINFO.from_address(msg.lParam)
                            wk, rc = mi.rcWork, mi.rcMonitor
                            mm.ptMaxPosition.x = wk.left - rc.left
                            mm.ptMaxPosition.y = wk.top - rc.top
                            mm.ptMaxSize.x = mm.ptMaxTrackSize.x = wk.right - wk.left
                            mm.ptMaxSize.y = mm.ptMaxTrackSize.y = wk.bottom - wk.top
                            # 这里全是物理像素；Qt 的最小宽高是逻辑像素，按屏幕缩放比换算
                            try:
                                dpr = float(self.devicePixelRatioF() or 1.0)
                            except Exception:
                                dpr = 1.0
                            mw, mh = self.minimumWidth(), self.minimumHeight()
                            if mw > 0:
                                mm.ptMinTrackSize.x = int(round(mw * dpr))
                            if mh > 0:
                                mm.ptMinTrackSize.y = int(round(mh * dpr))
                            return True, 0
                    except Exception:
                        pass
                if msg.message == 0x0084:            # WM_NCHITTEST
                    if self.isMaximized() or self.isFullScreen():
                        return super().nativeEvent(eventType, message)
                    # lParam 是物理像素屏幕坐标；用 GetWindowRect（同样是物理像素）直接算相对位置，
                    # 这样在 125% / 150% 缩放和高 DPI 屏幕上拖边缩放也不会错位
                    try:
                        u32 = ctypes.windll.user32
                        u32.GetWindowRect.argtypes = [
                            ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.RECT)]
                        rc = ctypes.wintypes.RECT()
                        u32.GetWindowRect(int(self.winId()), ctypes.byref(rc))
                        try:
                            dpr = float(self.devicePixelRatioF() or 1.0)
                        except Exception:
                            dpr = 1.0
                        m = int(round(self._resize_margin * dpr))
                        x = ctypes.c_short(msg.lParam & 0xFFFF).value - rc.left
                        y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value - rc.top
                        w = rc.right - rc.left
                        h = rc.bottom - rc.top
                        left, right = x < m, x >= w - m
                        top, bottom = y < m, y >= h - m
                    except Exception:
                        x = ctypes.c_short(msg.lParam & 0xFFFF).value
                        y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                        p = self.mapFromGlobal(QtCore.QPoint(x, y))
                        w, h, m = self.width(), self.height(), self._resize_margin
                        left, right = p.x() < m, p.x() >= w - m
                        top, bottom = p.y() < m, p.y() >= h - m
                    ht = 0
                    if left and top:
                        ht = 13      # HTTOPLEFT
                    elif right and top:
                        ht = 14      # HTTOPRIGHT
                    elif left and bottom:
                        ht = 16      # HTBOTTOMLEFT
                    elif right and bottom:
                        ht = 17      # HTBOTTOMRIGHT
                    elif left:
                        ht = 10      # HTLEFT
                    elif right:
                        ht = 11      # HTRIGHT
                    elif top:
                        ht = 12      # HTTOP
                    elif bottom:
                        ht = 15      # HTBOTTOM
                    if ht:
                        return True, ht
        except Exception:
            pass
        return super().nativeEvent(eventType, message)


class _TitleBtn(QtWidgets.QPushButton):
    """自绘标题栏按钮：细线图标（QPainter 画，比图标字体清晰，也不受字体缺字影响）。"""

    W, H = 40, 26

    def __init__(self, kind, tip, cb, theme, close=False):
        super().__init__("")
        self._kind = kind          # min / max / restore / close
        self._close = close
        self._theme = theme
        self._active = True
        self._hover = False
        self._down = False
        self.setFixedSize(self.W, self.H)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(tip)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_Hover, True)
        self.clicked.connect(cb)
        self.setStyleSheet(
            "QPushButton{background:transparent;border:0;border-radius:6px;"
            "padding:0;min-height:0;min-width:0;}")

    def set_kind(self, kind, tip=None):
        self._kind = kind
        if tip is not None:
            self.setToolTip(tip)
        self.update()

    def apply_theme(self, theme, active=True):
        self._theme = theme
        self._active = bool(active)
        c = THEMES.get(theme, THEMES["dark"])
        if self._close:
            hover_bg, press_bg = "#c42b1c", "#a8261a"
        else:
            hover_bg, press_bg = c["btn_hover"], c["border"]
        self.setStyleSheet(
            "QPushButton{background:transparent;border:0;border-radius:6px;"
            "padding:0;min-height:0;min-width:0;}"
            "QPushButton:hover{background:%s;}"
            "QPushButton:pressed{background:%s;}" % (hover_bg, press_bg))
        self.update()

    def enterEvent(self, ev):
        self._hover = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._hover = False
        self._down = False
        self.update()
        super().leaveEvent(ev)

    def mousePressEvent(self, ev):
        self._down = True
        self.update()
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev):
        self._down = False
        self.update()
        super().mouseReleaseEvent(ev)

    def paintEvent(self, ev):
        super().paintEvent(ev)          # 悬停/按下底色
        c = THEMES.get(self._theme, THEMES["dark"])
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        if self._hover:
            col = QtGui.QColor("#ffffff") if self._close else QtGui.QColor(c["text"])
            bgcol = QtGui.QColor("#c42b1c" if (self._close and not self._down)
                                 else ("#a8261a" if self._close else c["btn_hover"]))
        else:
            col = QtGui.QColor(c["text"] if self._active else c["muted"])
            bgcol = QtGui.QColor(c["nav"])
        pen = QtGui.QPen(col, 1.25)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        Q = QtCore.QPointF
        if self._kind == "min":
            p.drawLine(Q(cx - 5, cy + 0.5), Q(cx + 5, cy + 0.5))
        elif self._kind == "max":
            p.drawRect(QtCore.QRectF(cx - 5, cy - 5, 10, 10))
        elif self._kind == "restore":
            # 后面方框只露上边和右边，前面方框先用底色盖住再描边
            p.drawLine(Q(cx - 3.5, cy - 5), Q(cx + 5, cy - 5))
            p.drawLine(Q(cx + 5, cy - 5), Q(cx + 5, cy + 3.5))
            p.setBrush(QtGui.QBrush(bgcol))
            p.drawRect(QtCore.QRectF(cx - 5, cy - 2.5, 7.5, 7.5))
        elif self._kind == "close":
            p.drawLine(Q(cx - 4.8, cy - 4.8), Q(cx + 4.8, cy + 4.8))
            p.drawLine(Q(cx + 4.8, cy - 4.8), Q(cx - 4.8, cy + 4.8))
        p.end()


class _TitleBar(QtWidgets.QFrame):
    """自绘标题栏：应用图标 + 标题（内置字体）+ 最小化/最大化/关闭。

    系统标题栏的字体和失焦配色（Win10/11 失焦变白）改不了，所以整窗去掉系统边框，
    标题栏自己画：字体跟界面一致，失焦时底色仍是主题色（仅标题文字略微变淡）。
    """

    H = 34

    def __init__(self, win, title, theme, icon_path=None, closable=True,
                 minimizable=True, maximizable=True):
        super().__init__(win)
        self._win = win
        self._theme = theme
        self._active = True
        self._closable = closable
        self._minimizable = minimizable
        self._maximizable = maximizable
        self._drag_off = None
        self.setObjectName("titlebar")
        self.setFixedHeight(self.H)
        h = QtWidgets.QHBoxLayout(self)
        h.setContentsMargins(12, 0, 8, 0)
        h.setSpacing(8)
        self._icon = QtWidgets.QLabel()
        self._icon.setFixedSize(18, 18)
        self._icon.setAlignment(Qt.AlignCenter)
        self._icon.setStyleSheet("background:transparent;border:0;")
        if icon_path and os.path.isfile(icon_path):
            pix = app_icon_pixmap(18, icon_path)
            if pix is not None and not pix.isNull():
                self._icon.setPixmap(pix)
        h.addWidget(self._icon)
        self._title = QtWidgets.QLabel(title)
        self._title.setStyleSheet("background:transparent;border:0;")
        h.addWidget(self._title)
        h.addStretch(1)
        # 三个窗口按钮：单独一个布局，间距 4px，离窗口右边缘留 8px
        bh = QtWidgets.QHBoxLayout()
        bh.setContentsMargins(0, 0, 0, 0)
        bh.setSpacing(4)
        self._btns = {}
        if minimizable:
            self._btns["min"] = self._mk_btn("min", "最小化", self._on_min)
        if maximizable:
            self._btns["max"] = self._mk_btn("max", "最大化", self._on_max)
        if closable:
            self._btns["close"] = self._mk_btn("close", "关闭", self._on_close, close=True)
        for b in self._btns.values():
            bh.addWidget(b)
        h.addLayout(bh)
        self.apply_theme(theme, True)

    def _mk_btn(self, kind, tip, cb, close=False):
        b = _TitleBtn(kind, tip, cb, self._theme, close=close)
        b.setObjectName("tbclose" if close else "tbbtn")
        return b

    def _on_min(self):
        self._win.showMinimized()

    def _on_max(self):
        w = self._win
        if w.isMaximized():
            w.showNormal()
        else:
            w.showMaximized()
        QtCore.QTimer.singleShot(0, self.refresh_state)

    def _on_close(self):
        self._win.close()

    def apply_theme(self, theme, active=True):
        self._theme = theme
        self._active = bool(active)
        c = THEMES.get(theme, THEMES["dark"])
        fg = c["text"] if self._active else c["muted"]
        self.setStyleSheet(
            "QFrame#titlebar{background:%s;border:0;border-bottom:1px solid %s;}"
            "QFrame#titlebar QLabel{background:transparent;border:0;}"
            % (c["nav"], c["nav_border"]))
        self._title.setStyleSheet(
            "font-size:13px;color:%s;background:transparent;border:0;" % fg)
        for b in self._btns.values():
            b.apply_theme(theme, self._active)
        self.refresh_state()

    def refresh_state(self):
        b = self._btns.get("max")
        if b is None:
            return
        try:
            is_max = self._win.isMaximized() or self._win.isFullScreen()
        except RuntimeError:
            return
        b.set_kind("restore" if is_max else "max", "还原" if is_max else "最大化")

    # 拖动 / 双击最大化
    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            wh = self.window().windowHandle()
            try:
                if wh is not None and wh.startSystemMove():
                    ev.accept()
                    return
            except Exception:
                pass
            self._drag_off = ev.globalPos() - self.window().frameGeometry().topLeft()
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if (ev.buttons() & Qt.LeftButton) and self._drag_off is not None:
            self.window().move(ev.globalPos() - self._drag_off)
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        self._drag_off = None
        super().mouseReleaseEvent(ev)

    def mouseDoubleClickEvent(self, ev):
        if ev.button() == Qt.LeftButton and self._maximizable:
            self._on_max()
            ev.accept()
            return
        super().mouseDoubleClickEvent(ev)


class _FramelessDialog(_FramelessMixin, QtWidgets.QDialog):
    """带自绘标题栏的弹窗：无系统标题栏，标题文字用内置字体，失焦也保持主题配色。"""

    def __init__(self, parent, title, theme, closable=True, resizable=False):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setModal(True)
        self._theme = theme
        c = THEMES.get(theme, THEMES["dark"])
        self.setStyleSheet("QDialog{background:%s;border:1px solid %s;}" %
                           (c["bg"], c["border"]))
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._title_bar = _TitleBar(self, title, theme, icon_path=self._icon_path(),
                                    closable=closable, minimizable=False,
                                    maximizable=False)
        outer.addWidget(self._title_bar)
        self.body = QtWidgets.QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(0)
        outer.addLayout(self.body, 1)
        if not resizable:
            self._resize_margin = 0

    def showEvent(self, ev):
        super().showEvent(ev)
        # 小屏幕 / 高缩放适配：弹窗比可用桌面大时自动缩到屏幕内
        try:
            self._fit_to_screen()
        except Exception:
            pass

    def _fit_to_screen(self):
        scr = None
        try:
            scr = self.screen()
        except Exception:
            scr = None
        if scr is None:
            scr = QtWidgets.QApplication.primaryScreen()
        if scr is None:
            return
        av = scr.availableGeometry()
        max_w = max(320, av.width() - 24)
        max_h = max(240, av.height() - 24)
        mw, mh = self.minimumWidth(), self.minimumHeight()
        if mw > max_w or mh > max_h:
            self.setMinimumSize(min(mw, max_w), min(mh, max_h))
        w, h = min(self.width(), max_w), min(self.height(), max_h)
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
        # 位置跑到屏幕外时拉回来（本来就在屏幕内的居中弹窗不动）
        x, y, w, h = self.x(), self.y(), self.width(), self.height()
        nx = min(max(x, av.left()), max(av.left(), av.right() - w + 1))
        ny = min(max(y, av.top()), max(av.top(), av.bottom() - h + 1))
        if (nx, ny) != (x, y):
            self.move(nx, ny)

    @staticmethod
    def _icon_path():
        if getattr(sys, "frozen", False):
            return os.path.join(sys._MEIPASS, "build", "app.ico")
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "build", "app.ico")

    def changeEvent(self, ev):
        super().changeEvent(ev)
        if ev.type() == QtCore.QEvent.ActivationChange:
            tb = getattr(self, "_title_bar", None)
            if tb is not None:
                tb.apply_theme(self._theme, self.isActiveWindow())


class _TipBubble(QtWidgets.QWidget):
    """自绘圆角悬停提示气泡。

    系统 QToolTip 的顶层窗口是方形底，样式表圆角外会露出一圈方框；这里改成
    透明窗口 + 自绘圆角卡片（带柔和投影），和主题配色保持一致。
    """

    MARGIN = 8      # 投影留白
    PAD_X = 10
    PAD_Y = 6
    RADIUS = 8
    MAX_W = 320

    def __init__(self):
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._text = ""
        self._colors = None
        self._family = ""
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def _font(self) -> QtGui.QFont:
        f = QtGui.QFont(self._family) if self._family else QtGui.QFont(self.font())
        f.setPixelSize(12)
        return f

    def _bubble_size(self) -> QtCore.QSize:
        fm = QtGui.QFontMetricsF(self._font())
        flags = int(Qt.TextWordWrap | Qt.AlignLeft)
        br = fm.boundingRect(QtCore.QRectF(0, 0, self.MAX_W, 4000), flags, self._text or "")
        tw = max(1, int(math.ceil(br.width())))
        th = max(1, int(math.ceil(br.height())))
        return QtCore.QSize(tw + self.PAD_X * 2 + 2 + self.MARGIN * 2,
                            th + self.PAD_Y * 2 + 2 + self.MARGIN * 2)

    def show_tip(self, text: str, gpos: QtCore.QPoint, theme: str, family: str):
        self._text = text or ""
        self._colors = THEMES.get(theme, THEMES["dark"])
        self._family = family or ""
        self._timer.stop()
        self.setFixedSize(self._bubble_size())
        self._place(gpos)
        self.show()
        self.raise_()
        self.update()
        self._timer.start(9000)

    def _place(self, gpos: QtCore.QPoint):
        scr = None
        try:
            scr = QtWidgets.QApplication.screenAt(gpos) or QtWidgets.QApplication.primaryScreen()
        except Exception:
            scr = None
        avail = scr.availableGeometry() if scr is not None else QtCore.QRect(0, 0, 1920, 1080)
        w, h = self.width(), self.height()
        x = gpos.x() + 6
        y = gpos.y() + 16
        if x + w > avail.right():
            x = max(avail.left(), gpos.x() - w + 6)
        if y + h > avail.bottom():
            y = max(avail.top(), gpos.y() - h + 4)
        self.move(x, y)

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setRenderHint(QtGui.QPainter.TextAntialiasing, True)
        c = self._colors or THEMES["dark"]
        m = self.MARGIN
        r = QtCore.QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)
        # 柔和投影（两层半透明圆角矩形）
        p.setPen(QtCore.Qt.NoPen)
        for spread, dy, alpha in ((3.0, 2.0, 16), (1.5, 1.0, 22)):
            p.setBrush(QtGui.QColor(0, 0, 0, alpha))
            p.drawRoundedRect(r.adjusted(-spread, -spread + dy, spread, spread + dy),
                              self.RADIUS + spread, self.RADIUS + spread)
        p.setBrush(QtGui.QColor(c["card"]))
        p.setPen(QtGui.QPen(QtGui.QColor(c["border"]), 1))
        p.drawRoundedRect(r, self.RADIUS, self.RADIUS)
        p.setPen(QtGui.QColor(c["text"]))
        p.setFont(self._font())
        p.drawText(r.adjusted(self.PAD_X + 1, self.PAD_Y + 1, -self.PAD_X - 1, -self.PAD_Y - 1),
                   int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap), self._text)
        p.end()


class _TipFilter(QtCore.QObject):
    """全局事件过滤器：拦截所有 QToolTip 请求，统一用 _TipBubble 显示。"""

    def __init__(self, win):
        super().__init__(win)
        self._win = win
        self._owner = None
        self.bubble = _TipBubble()

    def _hide(self):
        self._owner = None
        if self.bubble.isVisible():
            self.bubble.hide()

    def hide_now(self):
        """界面重建时主动收起气泡（并清掉 owner，避免指向已被删除的控件）。"""
        self._owner = None
        if self.bubble.isVisible():
            self.bubble.hide()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QtCore.QEvent.ToolTip:
            txt = ""
            try:
                txt = obj.toolTip()
            except Exception:
                txt = ""
            if txt:
                # 界面正在重建（战绩矩阵刷新）：控件被替换会再次触发 ToolTip，静默期内不弹
                if time.time() < getattr(self._win, "_tip_quiet_until", 0.0):
                    self._owner = obj
                    return True
                self._owner = obj
                self.bubble.show_tip(txt, ev.globalPos(),
                                     getattr(self._win, "_theme", "dark"),
                                     getattr(self._win, "_font_family", ""))
                return True
            self._hide()
            return False
        if t == QtCore.QEvent.Leave:
            if obj is self._owner:
                # 移到带提示控件的子控件上时不算离开
                w = QtWidgets.QApplication.widgetAt(QtGui.QCursor.pos())
                keep = False
                while w is not None:
                    if w is obj:
                        keep = True
                        break
                    w = w.parentWidget()
                if not keep:
                    self._hide()
            return False
        if t in (QtCore.QEvent.Hide, QtCore.QEvent.Close):
            if obj is self._owner:
                self._hide()
            return False
        if t in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.Wheel, QtCore.QEvent.KeyPress,
                 QtCore.QEvent.ApplicationDeactivate, QtCore.QEvent.WindowDeactivate):
            if self.bubble.isVisible():
                self._hide()
        return False


class _FrogGame(QtWidgets.QWidget):
    """感谢声明里的小游戏：20 秒内点击横穿屏幕的飞虫喂小青蛙（手绘动漫风，纯 QPainter 绘制）。

    飞虫三种：苍蝇 +1（最常见）、蚊子 +2（偶尔、稍快）、萤火虫 +5（更少、更快）。
    所有飞虫都从屏幕左右两边飞入、横向穿过屏幕后离开；青蛙固定蹲在中间的荷叶上。
    """

    W, H = 440, 236
    ROUND = 20.0
    FS = 0.70            # 青蛙整体缩放（相对原始 108px 宽的造型）
    FX, BY = 220.0, 180.0
    EAT_T = 0.5

    _KINDS = {
        "fly":  {"score": 1, "speed": (56, 92),   "size": (0.90, 1.06), "r": 24},
        "mosq": {"score": 2, "speed": (86, 122),  "size": (0.92, 1.06), "r": 24},
        "fire": {"score": 5, "speed": (140, 176), "size": (0.94, 1.08), "r": 26},
    }

    _PAL = {
        "light": {
            "sky": ("#ded7fb", "#cad9fc", "#bfeaf7"),
            "glow": "#ffffff", "star": "#ffffff",
            "water": ("#a9e2f4", "#73c1e5"), "wave": "#3b6cb6", "ripple": "#ffffff",
            "pad": "#8ad9a5", "pad_line": "#2f9166", "pad_out": "#1f2a5c",
            "lotus": "#ffc2d8", "lotus_c": "#ffe08a",
            "frog": ("#a8eef9", "#55b4de", "#3f9fd2"), "belly": "#d2f6fc",
            "out": "#1f2a5c", "eye": "#1b2a6b", "cheek": "#ff9fbb",
            "mouth": "#f58aa6", "mouth_in": "#ffb9ca", "tongue": "#ff6f95",
            "bug": "#ffe08a", "bug_glow": "#ffe9a8", "wing": "#ffffff",
            "fly_body": "#b9c8dc", "fly_stripe": "#6c7f9c",
            "mosq_body": "#ff9d7e", "mosq_head": "#ffb59f",
            "pill_bg": "#ffffff", "panel": "#ffffff", "wash": (255, 255, 255, 70),
            "text": "#1f2a5c", "sub": "#5a6aa0",
            "btn": "#ffd166", "btn_text": "#1f2a5c", "plus": "#ffffff",
        },
        "dark": {
            "sky": ("#474a8e", "#586cb6", "#4f8fc2"),
            "glow": "#cfe0ff", "star": "#ffffff",
            "water": ("#3d80ba", "#295d93"), "wave": "#141c44", "ripple": "#cfe6ff",
            "pad": "#3fa27b", "pad_line": "#1f6e52", "pad_out": "#12183c",
            "lotus": "#e9a9c4", "lotus_c": "#f2cf7a",
            "frog": ("#8fe2f3", "#3f9fd2", "#2f86bd"), "belly": "#bdeef8",
            "out": "#12183c", "eye": "#141f55", "cheek": "#ff8fae",
            "mouth": "#e97d9b", "mouth_in": "#ffa9bf", "tongue": "#ff6f95",
            "bug": "#ffe08a", "bug_glow": "#ffe9a8", "wing": "#ffffff",
            "fly_body": "#a9b8cf", "fly_stripe": "#5d6f8c",
            "mosq_body": "#ff9478", "mosq_head": "#ffab94",
            "pill_bg": "#ffffff", "panel": "#f6f7ff", "wash": (16, 22, 60, 95),
            "text": "#1f2a5c", "sub": "#5a6aa0",
            "btn": "#ffd166", "btn_text": "#1f2a5c", "plus": "#ffffff",
        },
    }

    def __init__(self, theme="dark", parent=None):
        super().__init__(parent)
        self.pal = dict(self._PAL.get(theme, self._PAL["dark"]))
        self.setFixedSize(self.W, self.H)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setToolTip("点飞虫喂小青蛙")
        self._rng = random.Random()
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._on_tick)
        self._score = 0
        self._best = 0
        self._left = self.ROUND
        self._state = "idle"          # idle / play / over
        self._bugs = []
        self._spawn_cd = 0.6
        self._tongue = None           # [tx, ty, life, dur]
        self._floats = []             # [[x, y, text, life, kind]]
        self._pops = []               # [[x, y, life]] 命中爆点
        self._t = 0.0
        self._eat_t = 0.0             # 进食动画计时（>0 表示正在吃）
        self._blink = 2.4
        self._stars = ((46, 34, 7, 0.0), (390, 26, 9, 1.7), (302, 56, 5, 3.1),
                       (86, 82, 5, 4.2), (418, 92, 6, 2.4), (176, 24, 4, 5.0))
        self._body = self._make_body()
        # 文字字体：用应用实际加载的字体（load_font() 的真实族名），缺失时退回系统中文字体
        self._ff = FONT
        try:
            fams = set(QtGui.QFontDatabase().families())
            app_fam = QtWidgets.QApplication.font().family()
            for cand in (app_fam, FONT, "ShanHaiXiaRiYanHuo",
                         "Microsoft YaHei UI", "Microsoft YaHei", "SimHei"):
                if not cand:
                    continue
                if cand in fams:
                    self._ff = cand
                    break
                base = cand.split()[0]
                hit = sorted(f for f in fams if f == base or f.startswith(base))
                if hit:
                    self._ff = hit[0]
                    break
        except Exception:
            pass
        # 初始 3 只飞虫直接分布在屏幕中间，往各自方向横穿离开；之后的新飞虫都从左右边缘飞入
        r = self._rng
        for i in range(3):
            self._spawn_bug(x=self.W * (0.12 + 0.36 * i) + r.uniform(-22, 22))
        self._timer.start()

    def _font(self, px, bold=False):
        f = QtGui.QFont(self._ff)
        f.setPixelSize(px)
        f.setBold(bold)
        return f

    # ---- 控制
    def start(self):
        self._score = 0
        self._left = self.ROUND
        self._state = "play"
        self._tongue = None
        self._floats = []
        self._pops = []
        self._eat_t = 0.0
        while len(self._bugs) < 3:
            self._spawn_bug()
        if not self._timer.isActive():
            self._timer.start()

    def stop(self):
        self._timer.stop()
        self._tongue = None
        self._eat_t = 0.0
        if self._state == "play":
            self._state = "over"
            self._best = max(self._best, self._score)

    def hideEvent(self, ev):
        self.stop()
        super().hideEvent(ev)

    # ---- 逻辑
    def _spawn_bug(self, kind=None, x=None, y=None, vx=None):
        r = self._rng
        if kind is None:
            u = r.random()
            kind = "fly" if u < 0.74 else ("mosq" if u < 0.95 else "fire")
        spec = self._KINDS[kind]
        if vx is None:
            vx = r.choice((-1, 1)) * r.uniform(*spec["speed"])
        if x is None:
            x = -28.0 if vx > 0 else self.W + 28.0
        if y is None:
            y = r.uniform(46, 128)
        bug = {"kind": kind, "score": spec["score"], "x": x, "y": y, "vx": vx,
               "vy": r.uniform(-10, 10), "ph": r.uniform(0, 6.28),
               "size": r.uniform(*spec["size"]), "r": spec["r"]}
        self._bugs.append(bug)
        return bug

    def _on_tick(self):
        dt = 0.03
        self._t += dt
        for b in self._bugs:
            b["x"] += b["vx"] * dt
            b["y"] += (b["vy"] + math.sin(self._t * 3.0 + b["ph"]) * 18) * dt
            if b["y"] < 42:
                b["y"] = 42
                b["vy"] = abs(b["vy"])
            elif b["y"] > 132:
                b["y"] = 132
                b["vy"] = -abs(b["vy"])
        # 飞出屏幕的移掉，保持场上有 3 只左右；新飞虫只从左右边缘飞入
        self._bugs = [b for b in self._bugs if -32 < b["x"] < self.W + 32]
        self._spawn_cd -= dt
        if self._spawn_cd <= 0 and len(self._bugs) < 4:
            self._spawn_bug()
            self._spawn_cd = self._rng.uniform(0.45, 1.05)
        if self._tongue:
            self._tongue[2] -= dt
            if self._tongue[2] <= 0:
                self._tongue = None
        if self._eat_t > 0:
            self._eat_t = max(0.0, self._eat_t - dt)
        self._blink -= dt
        if self._blink < -0.12:
            self._blink = self._rng.uniform(2.2, 4.8)
        self._floats = [[x, y - 26 * dt, s, l - dt, k] for x, y, s, l, k in self._floats if l - dt > 0]
        self._pops = [[x, y, l - dt] for x, y, l in self._pops if l - dt > 0]
        if self._state == "play":
            self._left -= dt
            if self._left <= 0:
                self._left = 0.0
                self._state = "over"
                self._best = max(self._best, self._score)
                self._tongue = None
                self._floats = []
                self._pops = []
                self._eat_t = 0.0
                self._timer.stop()
        self.update()

    # ---- 交互
    def mousePressEvent(self, ev):
        if ev.button() != QtCore.Qt.LeftButton:
            return
        if self._state != "play":
            self.start()
            return
        hit = None
        for b in self._bugs:
            dx, dy = b["x"] - ev.x(), b["y"] - ev.y()
            if dx * dx + dy * dy <= (b["r"] + 6) ** 2:
                hit = b
                break
        if hit is not None:
            self._score += hit["score"]
            self._eat_t = self.EAT_T
            self._tongue = [hit["x"], hit["y"], 0.18, 0.18]
            self._floats.append([hit["x"], hit["y"] - 12, "+%d" % hit["score"], 0.7, hit["kind"]])
            self._pops.append([hit["x"], hit["y"], 0.36])
            self._bugs.remove(hit)
            self._spawn_cd = min(self._spawn_cd, 0.2)
        else:
            # 点空：只轻轻吐一下舌头，不扣分
            self._tongue = [float(ev.x()), float(ev.y()), 0.14, 0.14]
        self.update()

    # ---- 绘制工具
    @staticmethod
    def _star(cx, cy, r, inner=0.32):
        """四角星芒路径。"""
        path = QtGui.QPainterPath()
        for i in range(8):
            ang = -math.pi / 2 + i * math.pi / 4
            rr = r if i % 2 == 0 else r * inner
            x = cx + math.cos(ang) * rr
            y = cy + math.sin(ang) * rr
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        path.closeSubpath()
        return path

    @staticmethod
    def _make_body():
        """青蛙剪影：圆滚滚的身体 + 两个眼包 + 两只小脚，合并成一条手绘外轮廓。"""
        body = QtGui.QPainterPath()
        body.addEllipse(QtCore.QPointF(0, 12), 54, 38)
        for sx in (-21, 21):
            b = QtGui.QPainterPath()
            b.addEllipse(QtCore.QPointF(sx, -28), 20, 20)
            body = body.united(b)
        for sx in (-36, 36):
            f = QtGui.QPainterPath()
            f.addEllipse(QtCore.QPointF(sx, 46), 10.5, 7.5)
            body = body.united(f)
        return body

    @staticmethod
    def _pad_path(cx, cy, rx, ry, notch=28.0):
        """带缺口的小荷叶。"""
        rect = QtCore.QRectF(cx - rx, cy - ry, rx * 2, ry * 2)
        path = QtGui.QPainterPath()
        path.arcMoveTo(rect, -notch)
        path.arcTo(rect, -notch, 360.0 - notch * 2)
        path.lineTo(cx, cy)
        path.closeSubpath()
        return path

    def _pen(self, col, w):
        return QtGui.QPen(QtGui.QColor(col), w, QtCore.Qt.SolidLine,
                          QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin)

    # ---- 绘制：背景
    def _draw_sky(self, p, w, h):
        pal = self.pal
        g = QtGui.QLinearGradient(0, 0, w * 0.25, h)
        c0, c1, c2 = pal["sky"]
        g.setColorAt(0.0, QtGui.QColor(c0))
        g.setColorAt(0.55, QtGui.QColor(c1))
        g.setColorAt(1.0, QtGui.QColor(c2))
        p.setPen(QtCore.Qt.NoPen)
        p.fillRect(QtCore.QRectF(0, 0, w, h), g)
        # 右上角柔光
        rg = QtGui.QRadialGradient(w * 0.78, h * 0.16, 160)
        gc = QtGui.QColor(pal["glow"])
        gc.setAlpha(120)
        rg.setColorAt(0.0, gc)
        gc2 = QtGui.QColor(pal["glow"])
        gc2.setAlpha(0)
        rg.setColorAt(1.0, gc2)
        p.setBrush(QtGui.QBrush(rg))
        p.drawEllipse(QtCore.QPointF(w * 0.78, h * 0.16), 160, 160)
        # 会闪烁的四角星芒
        for sx, sy, sr, ph in self._stars:
            k = max(0.0, math.sin(self._t * 2.2 + ph))
            col = QtGui.QColor(pal["star"])
            col.setAlpha(int(70 + 170 * k))
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(col)
            p.drawPath(self._star(sx, sy, sr * (0.82 + 0.24 * k)))
        # 小光点
        for dx, dy, r in ((118, 54, 2.0), (338, 86, 2.4), (28, 106, 1.8),
                          (408, 62, 1.6), (232, 38, 1.6), (150, 112, 1.4)):
            col = QtGui.QColor(pal["star"])
            col.setAlpha(130)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(QtCore.QPointF(dx, dy), r, r)

    def _draw_water(self, p, w, h):
        pal = self.pal
        top = 170.0

        def wave_y(x):
            return top + 4 + math.sin(x / 46.0 + self._t * 0.9) * 3.0

        wave = QtGui.QPainterPath()
        line = QtGui.QPainterPath()
        wave.moveTo(0, wave_y(0))
        line.moveTo(0, wave_y(0))
        x = 0.0
        while x <= w:
            wave.lineTo(x, wave_y(x))
            line.lineTo(x, wave_y(x))
            x += 4.0
        wave.lineTo(w, h)
        wave.lineTo(0, h)
        wave.closeSubpath()
        g = QtGui.QLinearGradient(0, top, 0, h)
        g.setColorAt(0.0, QtGui.QColor(pal["water"][0]))
        g.setColorAt(1.0, QtGui.QColor(pal["water"][1]))
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QBrush(g))
        p.drawPath(wave)
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(self._pen(pal["wave"], 2.2))
        p.drawPath(line)
        # 涟漪弧线
        for cx, cy, rx, ry, a in ((96, 198, 26, 6, 80), (346, 190, 30, 7, 70),
                                  (250, 226, 22, 5, 60), (402, 216, 18, 4, 60)):
            col = QtGui.QColor(pal["ripple"])
            col.setAlpha(a)
            p.setPen(QtGui.QPen(col, 1.8, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawArc(QtCore.QRectF(cx - rx, cy - ry, rx * 2, ry * 2), 20 * 16, 140 * 16)

    def _draw_lotus(self, p, x, y):
        pal = self.pal
        pen = self._pen(pal["pad_out"], 1.8)
        for dx, dy, rot in ((-15, 0, -34), (15, 0, 34), (-8, -6, -15), (8, -6, 15), (0, -9, 0)):
            p.save()
            p.translate(x + dx, y + dy)
            p.rotate(rot)
            p.setPen(pen)
            p.setBrush(QtGui.QColor(pal["lotus"]))
            path = QtGui.QPainterPath()
            path.moveTo(0, 6)
            path.cubicTo(-7, 2, -7, -8, 0, -11)
            path.cubicTo(7, -8, 7, 2, 0, 6)
            path.closeSubpath()
            p.drawPath(path)
            p.restore()
        p.setPen(pen)
        p.setBrush(QtGui.QColor(pal["lotus_c"]))
        p.drawEllipse(QtCore.QPointF(x, y + 2), 4.6, 3.2)

    def _draw_pads(self, p, fx, by):
        pal = self.pal
        # 远处的小荷叶 + 小荷花
        for cx, cy, rx, ry in ((50, 220, 28, 8), (402, 227, 21, 6)):
            p.setPen(self._pen(pal["pad_out"], 2.0))
            p.setBrush(QtGui.QColor(pal["pad"]))
            p.drawPath(self._pad_path(cx, cy, rx, ry, 26))
        self._draw_lotus(p, 394, 208)
        # 青蛙脚下的大荷叶（按缩放后的青蛙尺寸收小）
        pad_y = by + 49 * self.FS
        p.setPen(QtCore.Qt.NoPen)
        sh = QtGui.QColor(pal["pad_out"])
        sh.setAlpha(42)
        p.setBrush(sh)
        p.drawEllipse(QtCore.QPointF(fx, pad_y + 5), 44, 7.5)
        p.setPen(self._pen(pal["pad_out"], 2.2))
        p.setBrush(QtGui.QColor(pal["pad"]))
        p.drawPath(self._pad_path(fx, pad_y, 52, 13.5, 30))
        # 叶脉
        p.setPen(QtGui.QPen(QtGui.QColor(pal["pad_line"]), 1.5, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        for ang in (128, 158, 188, 218, 248):
            rad = math.radians(ang)
            p.drawLine(QtCore.QPointF(fx, pad_y),
                       QtCore.QPointF(fx + math.cos(rad) * 38, pad_y + math.sin(rad) * 9.5))

    # ---- 绘制：青蛙
    def _draw_frog(self, p, fx, by):
        pal = self.pal
        fs = self.FS
        # 进食动画：身体轻轻弹一下 + 挤压回弹
        eating = self._eat_t > 0
        dy, sq = 0.0, 0.0
        if eating:
            k = 1.0 - max(0.0, self._eat_t) / self.EAT_T     # 0 → 1
            dy = -3.2 * math.sin(k * math.pi)
            sq = 0.035 * math.sin(k * math.pi * 2.0)
        p.save()
        p.translate(fx, by + dy)
        p.scale(fs * (1.0 + sq), fs * (1.0 - sq))
        body = self._body
        # 身体渐变
        g = QtGui.QLinearGradient(0, -50, 0, 54)
        g.setColorAt(0.0, QtGui.QColor(pal["frog"][0]))
        g.setColorAt(0.55, QtGui.QColor(pal["frog"][1]))
        g.setColorAt(1.0, QtGui.QColor(pal["frog"][2]))
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QBrush(g))
        p.drawPath(body)
        # 腹部亮色 + 高光（裁剪在身体内）
        p.save()
        p.setClipPath(body)
        belly = QtGui.QColor(pal["belly"])
        belly.setAlpha(150)
        p.setBrush(belly)
        p.setPen(QtCore.Qt.NoPen)
        p.drawEllipse(QtCore.QPointF(0, 30), 34, 18)
        hi = QtGui.QColor("#ffffff")
        hi.setAlpha(100)
        p.setBrush(hi)
        p.drawEllipse(QtCore.QPointF(-23, -31), 9, 5)
        p.restore()
        # 手绘描边
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(self._pen(pal["out"], 3.0 / fs * 0.82))
        p.drawPath(body)
        # 眼睛（瞳孔盯着最近的飞虫；进食 / 眨眼时闭眼）
        near = None
        if self._bugs:
            near = min(self._bugs, key=lambda b: (b["x"] - fx) ** 2 + (b["y"] - (by - 26 * fs)) ** 2)
        px = py = 0.0
        if near is not None:
            dx, dy2 = near["x"] - fx, near["y"] - (by - 26 * fs)
            d = max(1.0, math.hypot(dx, dy2))
            px, py = dx / d * 2.6, dy2 / d * 2.6
        closed = eating or (self._blink <= 0)
        for sx in (-21, 21):
            ex, ey = sx, -26
            if closed:
                path = QtGui.QPainterPath()
                if eating:
                    path.moveTo(ex - 9, ey + 3)
                    path.cubicTo(ex - 5, ey - 8, ex + 5, ey - 8, ex + 9, ey + 3)
                else:
                    path.moveTo(ex - 9, ey)
                    path.cubicTo(ex - 4, ey + 6, ex + 4, ey + 6, ex + 9, ey)
                p.setBrush(QtCore.Qt.NoBrush)
                p.setPen(self._pen(pal["out"], 3.0))
                p.drawPath(path)
            else:
                p.setPen(QtCore.Qt.NoPen)
                p.setBrush(QtGui.QColor(pal["eye"]))
                p.drawEllipse(QtCore.QPointF(ex + px, ey + py), 8.0, 10.5)
                p.setBrush(QtGui.QColor("#ffffff"))
                p.drawEllipse(QtCore.QPointF(ex + px - 2.6, ey + py - 4.0), 3.0, 3.4)
                p.drawEllipse(QtCore.QPointF(ex + px + 2.6, ey + py + 3.4), 1.5, 1.6)
        # 腮红
        p.setPen(QtCore.Qt.NoPen)
        ch = QtGui.QColor(pal["cheek"])
        ch.setAlpha(160)
        p.setBrush(ch)
        for sx in (-38, 38):
            p.drawEllipse(QtCore.QPointF(sx, 4), 8.5, 5.5)
        # 嘴巴：平时张嘴微笑；进食时快速开合「咀嚼」
        if eating:
            k = 1.0 - max(0.0, self._eat_t) / self.EAT_T
            open_k = 0.5 + 0.5 * math.cos(k * math.pi * 4.0)   # 0→1 来回两次
            mw = 16.5 + 2.5 * open_k
            mh = 11.0 + 17.0 * open_k
        else:
            mw, mh = 17.0, 20.0
        mouth = QtGui.QPainterPath()
        mouth.moveTo(-mw, 0)
        mouth.quadTo(0, 4, mw, 0)
        mouth.cubicTo(mw * 0.86, mh, -mw * 0.86, mh, -mw, 0)
        mouth.closeSubpath()
        p.setPen(self._pen(pal["out"], 2.9))
        p.setBrush(QtGui.QColor(pal["mouth"]))
        p.drawPath(mouth)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(pal["mouth_in"]))
        p.drawEllipse(QtCore.QPointF(0, mh * 0.62), mw * 0.45, mh * 0.24)
        p.restore()

    def _draw_tongue(self, p, fx, by):
        pal = self.pal
        tx, ty, life, dur = self._tongue
        x0, y0 = fx, by + 10 * self.FS
        # 伸出→收回：e 从 0 到 1 再回到 0
        e = math.sin(math.pi * max(0.0, min(1.0, 1.0 - life / max(0.01, dur))))
        cx = x0 + (tx - x0) * e
        cy = y0 + (ty - y0) * e
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(pal["out"]), 8.6, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        p.drawLine(QtCore.QPointF(x0, y0), QtCore.QPointF(cx, cy))
        p.setPen(QtGui.QPen(QtGui.QColor(pal["tongue"]), 4.8, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        p.drawLine(QtCore.QPointF(x0, y0), QtCore.QPointF(cx, cy))
        if e > 0.55:
            p.setPen(self._pen(pal["out"], 2.0))
            p.setBrush(QtGui.QColor(pal["tongue"]))
            p.drawEllipse(QtCore.QPointF(cx, cy), 4.8, 4.8)

    # ---- 绘制：飞虫
    def _draw_bug(self, p, b):
        kind = b["kind"]
        s = b["size"]
        p.save()
        p.translate(b["x"], b["y"])
        if b["vx"] < 0:
            p.scale(-1, 1)            # 向左飞时整体镜像，让头朝前进方向
        flap = 0.55 + 0.45 * abs(math.sin(self._t * 22 + b["ph"]))
        if kind == "fire":
            self._draw_firefly(p, b, s, flap)
        elif kind == "mosq":
            self._draw_mosquito(p, b, s, flap)
        else:
            self._draw_fly(p, b, s, flap)
        p.restore()

    def _draw_fly(self, p, b, s, flap):
        """苍蝇：灰蓝色圆滚滚的身体 + 背部条纹 + 大眼睛，+1。"""
        pal = self.pal
        wcol = QtGui.QColor(pal["wing"])
        wcol.setAlpha(205)
        for rot, ox in ((-28, -3.5), (26, 2.5)):
            p.save()
            p.translate(ox * s, -7 * s)
            p.rotate(rot)
            p.setPen(self._pen(pal["out"], 1.5))
            p.setBrush(wcol)
            p.drawEllipse(QtCore.QPointF(0, -3.5 * s * flap), 6.2 * s, 5.2 * s * flap)
            p.restore()
        body = QtCore.QRectF(-8.8 * s, -6.4 * s, 17.6 * s, 12.8 * s)
        p.setPen(self._pen(pal["out"], 2.0))
        p.setBrush(QtGui.QColor(pal["fly_body"]))
        p.drawEllipse(body)
        # 背部条纹（裁剪在身体内）
        p.save()
        clip = QtGui.QPainterPath()
        clip.addEllipse(body)
        p.setClipPath(clip)
        p.setPen(QtGui.QPen(QtGui.QColor(pal["fly_stripe"]), 2.2 * s, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        for ox in (-4.4, -0.8):
            p.drawLine(QtCore.QPointF(ox * s, -7 * s), QtCore.QPointF((ox + 1.4) * s, 7 * s))
        p.restore()
        # 大眼睛
        for ey in (-2.7, 2.4):
            p.setPen(self._pen(pal["out"], 1.5))
            p.setBrush(QtGui.QColor("#ffffff"))
            p.drawEllipse(QtCore.QPointF(4.4 * s, ey * s), 2.9 * s, 2.9 * s)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(pal["out"]))
            p.drawEllipse(QtCore.QPointF(5.3 * s, ey * s), 1.35 * s, 1.35 * s)

    def _draw_mosquito(self, p, b, s, flap):
        """蚊子：橙粉色细长身体 + 长针口器 + 细腿，飞得稍快，+2。"""
        pal = self.pal
        # 细腿
        p.setPen(QtGui.QPen(QtGui.QColor(pal["out"]), 1.4, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        p.setBrush(QtCore.Qt.NoBrush)
        for x0, x1 in ((-3.0, -5.5), (0.0, 0.0), (3.0, 5.5)):
            p.drawLine(QtCore.QPointF(x0 * s, 2.2 * s), QtCore.QPointF(x1 * s, 8.6 * s))
        # 窄翅膀
        wcol = QtGui.QColor(pal["wing"])
        wcol.setAlpha(195)
        for rot, ox in ((-24, -3.5), (20, 2.0)):
            p.save()
            p.translate(ox * s, -6 * s)
            p.rotate(rot)
            p.setPen(self._pen(pal["out"], 1.4))
            p.setBrush(wcol)
            p.drawEllipse(QtCore.QPointF(0, -2.2 * s * flap), 7.2 * s, 2.8 * s * flap)
            p.restore()
        # 细长身体 + 尾针
        p.setPen(self._pen(pal["out"], 2.0))
        p.setBrush(QtGui.QColor(pal["mosq_body"]))
        p.drawEllipse(QtCore.QPointF(-1.5 * s, 0), 8.2 * s, 3.6 * s)
        p.setPen(QtGui.QPen(QtGui.QColor(pal["out"]), 1.6, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        p.drawLine(QtCore.QPointF(-9.2 * s, 0), QtCore.QPointF(-12.5 * s, -1.0 * s))
        # 头 + 眼睛
        p.setPen(self._pen(pal["out"], 1.8))
        p.setBrush(QtGui.QColor(pal["mosq_head"]))
        p.drawEllipse(QtCore.QPointF(7.4 * s, -0.4 * s), 3.6 * s, 3.4 * s)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor("#ffffff"))
        p.drawEllipse(QtCore.QPointF(8.6 * s, -1.4 * s), 1.9 * s, 1.9 * s)
        p.setBrush(QtGui.QColor(pal["out"]))
        p.drawEllipse(QtCore.QPointF(9.2 * s, -1.4 * s), 1.0 * s, 1.0 * s)
        # 长针口器 + 触角
        p.setPen(QtGui.QPen(QtGui.QColor(pal["out"]), 1.8, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        p.drawLine(QtCore.QPointF(10.4 * s, 0.8 * s), QtCore.QPointF(17.2 * s, 2.0 * s))
        p.setPen(QtGui.QPen(QtGui.QColor(pal["out"]), 1.3, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        p.drawLine(QtCore.QPointF(6.6 * s, -3.4 * s), QtCore.QPointF(5.6 * s, -6.8 * s))
        p.drawLine(QtCore.QPointF(7.6 * s, -3.6 * s), QtCore.QPointF(8.4 * s, -6.6 * s))

    def _draw_firefly(self, p, b, s, flap):
        """萤火虫：发光的黄色小圆虫 + 星芒，飞得最快、出现最少，+5。"""
        pal = self.pal
        # 光晕
        rg = QtGui.QRadialGradient(0, 0, 22 * s)
        c = QtGui.QColor(pal["bug_glow"])
        c.setAlpha(155)
        rg.setColorAt(0.0, c)
        c2 = QtGui.QColor(pal["bug_glow"])
        c2.setAlpha(0)
        rg.setColorAt(1.0, c2)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QBrush(rg))
        p.drawEllipse(QtCore.QPointF(0, 0), 22 * s, 22 * s)
        # 小星芒
        tw = 0.5 + 0.5 * math.sin(self._t * 6 + b["ph"])
        scol = QtGui.QColor("#ffffff")
        scol.setAlpha(int(150 + 100 * tw))
        p.setBrush(scol)
        p.drawPath(self._star(-13 * s, -10 * s, 3.4 * s + 1.2 * s * tw))
        p.drawPath(self._star(13 * s, 9 * s, 3.0 * s + 1.0 * s * tw))
        # 翅膀
        wcol = QtGui.QColor("#ffffff")
        wcol.setAlpha(205)
        for sx in (-1, 1):
            p.save()
            p.translate(sx * 4.5 * s, -5.5 * s)
            p.rotate(sx * 28)
            p.setPen(self._pen(pal["out"], 1.6))
            p.setBrush(wcol)
            p.drawEllipse(QtCore.QPointF(0, -4 * s * flap), 5.5 * s, 5.5 * s * flap)
            p.restore()
        # 圆滚滚的身体
        p.setPen(self._pen(pal["out"], 2.0))
        p.setBrush(QtGui.QColor(pal["bug"]))
        p.drawEllipse(QtCore.QPointF(0, 0), 7.4 * s, 6.8 * s)
        # 小眼睛 + 微笑
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(pal["out"]))
        p.drawEllipse(QtCore.QPointF(-2.6 * s, -1.2 * s), 1.25 * s, 1.4 * s)
        p.drawEllipse(QtCore.QPointF(2.6 * s, -1.2 * s), 1.25 * s, 1.4 * s)
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(pal["out"]), 1.3, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        p.drawArc(QtCore.QRectF(-2.4 * s, -0.4 * s, 4.8 * s, 3.6 * s), 200 * 16, 140 * 16)
        # 触角
        for sx in (-1, 1):
            path = QtGui.QPainterPath()
            path.moveTo(sx * 2.2 * s, -6.0 * s)
            path.quadTo(sx * 3.6 * s, -9.5 * s, sx * 5.2 * s, -10.2 * s)
            p.setPen(QtGui.QPen(QtGui.QColor(pal["out"]), 1.4, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawPath(path)

    def _draw_pops(self, p):
        pal = self.pal
        for x, y, life in self._pops:
            k = 1.0 - max(0.0, life) / 0.36
            col = QtGui.QColor(pal["out"])
            col.setAlpha(int(160 * (1 - k)))
            p.setBrush(QtCore.Qt.NoBrush)
            p.setPen(QtGui.QPen(col, 2.0))
            rr = 10 + 16 * k
            p.drawEllipse(QtCore.QPointF(x, y), rr, rr)
            star_col = QtGui.QColor("#ffffff")
            star_col.setAlpha(int(235 * (1 - k)))
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(star_col)
            for i in range(4):
                ang = math.radians(45 + i * 90)
                p.drawPath(self._star(x + math.cos(ang) * rr * 1.15,
                                      y + math.sin(ang) * rr * 1.15, 4.5 * (1 - k * 0.5)))

    def _draw_floats(self, p):
        pal = self.pal
        for x, y, s, life, kind in self._floats:
            a = max(0.0, min(1.0, life / 0.7))
            f = self._font(25, True)
            fm = QtGui.QFontMetricsF(f)
            tw = fm.horizontalAdvance(s)
            path = QtGui.QPainterPath()
            path.addText(x - tw / 2.0, y + 8, f, s)
            oc = QtGui.QColor(pal["out"])
            oc.setAlpha(int(255 * a))
            p.setPen(QtGui.QPen(oc, 2.0, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
            fill = {"fly": "#ffffff", "mosq": "#ffb199", "fire": "#ffd166"}.get(kind, pal["plus"])
            fc = QtGui.QColor(fill)
            fc.setAlpha(int(255 * a))
            p.setBrush(fc)
            p.drawPath(path)

    def _draw_hud(self, p, w):
        pal = self.pal
        bg = QtGui.QColor(pal["pill_bg"])
        bg.setAlpha(222)
        for x, txt in ((12, "得分 %d" % self._score), (w - 110, "剩余 %ds" % int(self._left + 0.99))):
            r = QtCore.QRectF(x, 10, 98, 26)
            p.setPen(self._pen(pal["out"], 2.0))
            p.setBrush(bg)
            p.drawRoundedRect(r, 13, 13)
            p.setPen(QtGui.QColor(pal["text"]))
            p.setFont(self._font(12, True))
            p.drawText(r, QtCore.Qt.AlignCenter, txt)

    def _overlay(self, p, title, sub, btn):
        pal = self.pal
        w = self.W
        # 整体柔化
        wr, wg, wb, wa = pal["wash"]
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(wr, wg, wb, wa))
        p.drawRect(QtCore.QRectF(0, 0, w, self.H))
        # 面板（放在天空区域，不挡住小青蛙）
        r = QtCore.QRectF(66, 14, w - 132, 104)
        sh = QtGui.QColor(pal["out"])
        sh.setAlpha(36)
        p.setBrush(sh)
        p.drawRoundedRect(r.translated(0, 3), 18, 18)
        bg = QtGui.QColor(pal["panel"])
        bg.setAlpha(242)
        p.setPen(self._pen(pal["out"], 2.4))
        p.setBrush(bg)
        p.drawRoundedRect(r, 18, 18)
        p.setPen(QtGui.QColor(pal["text"]))
        p.setFont(self._font(18, True))
        p.drawText(QtCore.QRectF(r.left(), r.top() + 8, r.width(), 26), QtCore.Qt.AlignCenter, title)
        p.setPen(QtGui.QColor(pal["sub"]))
        p.setFont(self._font(11, False))
        p.drawText(QtCore.QRectF(r.left(), r.top() + 34, r.width(), 18), QtCore.Qt.AlignCenter, sub)
        # 按钮
        br = QtCore.QRectF(w / 2 - 56, r.top() + 60, 112, 30)
        p.setPen(self._pen(pal["out"], 2.2))
        p.setBrush(QtGui.QColor(pal["btn"]))
        p.drawRoundedRect(br, 15, 15)
        p.setPen(QtGui.QColor(pal["btn_text"]))
        p.setFont(self._font(13, True))
        p.drawText(br, QtCore.Qt.AlignCenter, btn)

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setRenderHint(QtGui.QPainter.TextAntialiasing)
        w, h = self.W, self.H
        clip = QtGui.QPainterPath()
        clip.addRoundedRect(QtCore.QRectF(0, 0, w, h), 14, 14)
        p.setClipPath(clip)
        self._draw_sky(p, w, h)
        self._draw_water(p, w, h)
        fx, by = self.FX, self.BY
        self._draw_pads(p, fx, by)
        self._draw_frog(p, fx, by)
        if self._tongue:
            self._draw_tongue(p, fx, by)
        for b in self._bugs:
            self._draw_bug(p, b)
        self._draw_pops(p)
        self._draw_floats(p)
        if self._state == "play":
            self._draw_hud(p, w)
        elif self._state == "idle":
            self._overlay(p, "小青蛙饿了", "20 秒内点飞虫喂它", "开始")
        else:
            self._overlay(p, "得分 %d" % self._score,
                          "最高 %d · 再来一局" % max(self._best, self._score), "再来一局")
        p.end()


class _ChampTile(QtWidgets.QWidget):
    """英雄选择弹窗里的单个英雄图标格子：圆角方形头像 + 名称，点击切换选中。"""

    clicked = QtCore.pyqtSignal(int)

    def __init__(self, cid: int, name: str, icon_url: str, parent=None):
        super().__init__(parent)
        self.cid = int(cid)
        self.name = name or str(cid)
        self.icon_url = icon_url or ""
        self.pix = None
        self.selected = False
        self._hover = False
        self.setFixedSize(82, 98)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(self.name)
        self.setAttribute(Qt.WA_Hover, True)

    def enterEvent(self, ev):
        self._hover = True
        self.update()

    def leaveEvent(self, ev):
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.rect().contains(ev.pos()):
            self.clicked.emit(self.cid)

    def paintEvent(self, ev):
        c = THEMES.get(CURRENT_THEME, THEMES["dark"])
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        # 选中 / 悬停底
        if self.selected:
            p.setBrush(QtGui.QColor(c["sel_bg"]))
            p.setPen(QtGui.QPen(QtGui.QColor(c["accent"]), 2))
            p.drawRoundedRect(QtCore.QRectF(1.5, 1.5, w - 3, h - 3), 9, 9)
        elif self._hover:
            p.setBrush(QtGui.QColor(c["card_hover"]))
            p.setPen(QtGui.QPen(QtGui.QColor(c["border"]), 1))
            p.drawRoundedRect(QtCore.QRectF(1.5, 1.5, w - 3, h - 3), 9, 9)
        # 图标 56x56 圆角方
        d = 56.0
        ix = (w - d) / 2.0
        iy = 6.0
        rect = QtCore.QRectF(ix, iy, d, d)
        path = QtGui.QPainterPath()
        path.addRoundedRect(rect, 8, 8)
        if self.pix and not self.pix.isNull():
            p.save()
            p.setClipPath(path)
            p.drawPixmap(rect, self.pix, QtCore.QRectF(self.pix.rect()))
            p.restore()
        else:
            p.setBrush(QtGui.QColor(c["list"]))
            p.setPen(QtGui.QPen(QtGui.QColor(c["border"]), 1))
            p.drawPath(path)
            p.setPen(QtGui.QColor(c["muted"]))
            f = p.font()
            f.setPixelSize(18)
            p.setFont(f)
            p.drawText(rect, Qt.AlignCenter, self.name[:1])
        p.setBrush(Qt.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(c["border"]), 1))
        p.drawPath(path)
        # 名称（单行省略）
        p.setPen(QtGui.QColor(c["accent"] if self.selected else c["text"]))
        f = p.font()
        f.setPixelSize(11)
        p.setFont(f)
        fm = QtGui.QFontMetrics(f)
        nm = fm.elidedText(self.name, Qt.ElideRight, w - 8)
        p.drawText(QtCore.QRectF(4, iy + d + 5, w - 8, h - (iy + d + 5) - 2),
                   Qt.AlignHCenter | Qt.AlignTop, nm)
        # 右上角选中角标（圆底白勾）
        if self.selected:
            cx, cy, r = w - 15.0, 15.0, 9.0
            p.setPen(Qt.NoPen)
            p.setBrush(QtGui.QColor(c["accent"]))
            p.drawEllipse(QtCore.QPointF(cx, cy), r, r)
            pen = QtGui.QPen(QtGui.QColor("#ffffff"), 2)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.drawLine(QtCore.QPointF(cx - 4.2, cy + 0.2), QtCore.QPointF(cx - 1.2, cy + 3.2))
            p.drawLine(QtCore.QPointF(cx - 1.2, cy + 3.2), QtCore.QPointF(cx + 4.4, cy - 3.4))
        p.end()


class ChampPickerDialog(_FramelessDialog):
    """从英雄图标网格里选择预选 / 禁用英雄：搜索过滤 + 点击图标切换选中。"""

    def __init__(self, parent, title, subtitle, champs, selected_ids, icons,
                 theme, font_family=None):
        super().__init__(parent, title, theme, closable=True, resizable=True)
        c = THEMES.get(theme, THEMES["dark"])
        # 弹窗是独立顶层窗口，主窗口样式表管不到这里，单独套一份主题样式
        self.setStyleSheet(qss(font_family, theme) +
                           "QDialog{background:%s;border:1px solid %s;}" %
                           (c["bg"], c["border"]))
        self.setWindowTitle(title)
        self.resize(780, 620)
        self.setMinimumSize(560, 440)
        self._icons = icons
        self._champs = [ch for ch in (champs or []) if int(ch.get("id") or 0) > 0]
        self._tiles = {}
        self._cols = 0
        self._query = ""
        self._icon_ver = -1
        self._queue = []
        valid = {int(ch["id"]) for ch in self._champs}
        self._order = []
        for x in selected_ids or []:
            try:
                i = int(x)
            except (TypeError, ValueError):
                continue
            if i in valid and i not in self._order:
                self._order.append(i)
        self._selected = set(self._order)
        self._existing = set(self._order)

        v = QtWidgets.QVBoxLayout()
        v.setContentsMargins(18, 12, 18, 14)
        v.setSpacing(10)
        self.body.addLayout(v)
        t = QtWidgets.QLabel(title)
        t.setStyleSheet("font-size:16px;font-weight:700;color:%s;background:transparent;" %
                        c["title"])
        v.addWidget(t)
        sub = QtWidgets.QLabel(subtitle)
        sub.setObjectName("sub")
        sub.setWordWrap(True)
        v.addWidget(sub)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(10)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText("搜索英雄名 / 称号 / 别名（留空显示全部）")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._on_search)
        top.addWidget(self.search, 1)
        self.count_lb = QtWidgets.QLabel("")
        self.count_lb.setStyleSheet("font-size:12px;font-weight:600;color:%s;"
                                    "background:transparent;" % c["accent"])
        top.addWidget(self.count_lb)
        v.addLayout(top)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea{background:transparent;border:0;}"
                                  "QScrollArea>QWidget>QWidget{background:transparent;}")
        self.grid_host = QtWidgets.QWidget()
        self.grid_host.setStyleSheet("background:transparent;")
        self.grid = QtWidgets.QGridLayout(self.grid_host)
        self.grid.setContentsMargins(4, 4, 4, 4)
        self.grid.setSpacing(4)
        self.grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.scroll.setWidget(self.grid_host)
        v.addWidget(self.scroll, 1)
        self._empty_lb = QtWidgets.QLabel("没有匹配的英雄")
        self._empty_lb.setObjectName("sub")
        self._empty_lb.setStyleSheet("font-size:12px;color:%s;background:transparent;"
                                     "padding:18px 6px;" % c["sub"])

        row = QtWidgets.QHBoxLayout()
        tip = QtWidgets.QLabel("点击图标选中 / 取消；原有英雄顺序不变，新选的追加到末尾")
        tip.setObjectName("sub")
        row.addWidget(tip)
        row.addStretch(1)
        cancel = QtWidgets.QPushButton("取消")
        cancel.setObjectName("ghost")
        cancel.clicked.connect(self.reject)
        ok = QtWidgets.QPushButton("确定")
        ok.setObjectName("primary")
        ok.clicked.connect(self.accept)
        ok.setDefault(True)
        row.addWidget(cancel)
        row.addWidget(ok)
        v.addLayout(row)

        for ch in self._champs:
            cid = int(ch["id"])
            nm = (ch.get("title") or ch.get("name") or str(cid)).strip()
            url = f"/lol-game-data/assets/v1/champion-icons/{cid}.png"
            tile = _ChampTile(cid, nm, url, self.grid_host)
            tile.selected = cid in self._selected
            tile.clicked.connect(self._on_tile)
            self._tiles[cid] = tile
            self._queue.append(cid)
        self._rebuild()
        self._update_count()
        # 图标是后台异步下载的：定时检查新落地的图标并节流请求
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._tick_icons)
        self._timer.start(150)
        self._tick_icons()

    def selected_ids(self) -> list:
        return [cid for cid in self._order if cid in self._selected]

    def _filtered_ids(self):
        q = (self._query or "").strip().lower()
        out = []
        for ch in self._champs:
            cid = int(ch["id"])
            if not q:
                out.append(cid)
                continue
            keys = (ch.get("title") or "", ch.get("name") or "",
                    ch.get("alias") or "", str(cid))
            if any(q in str(k).lower() for k in keys):
                out.append(cid)
        return out

    def _cols_now(self) -> int:
        w = self.scroll.viewport().width() if hasattr(self, "scroll") else 0
        return max(3, (int(w) + 4) // 86)

    def _rebuild(self):
        if not hasattr(self, "_tiles"):
            return
        ids = self._filtered_ids()
        cols = self._cols_now()
        self._cols = cols
        while self.grid.count():
            it = self.grid.takeAt(0)
            w = it.widget()
            if w is not None and w is not self._empty_lb:
                w.hide()
                w.setParent(None)
        if self._empty_lb.parent() is not None:
            self._empty_lb.setParent(None)
        if not ids:
            self._empty_lb.setParent(self.grid_host)
            self._empty_lb.show()
            self.grid.addWidget(self._empty_lb, 0, 0)
            return
        for i, cid in enumerate(ids):
            tile = self._tiles.get(cid)
            if tile is None:
                continue
            tile.setParent(self.grid_host)
            tile.show()
            self.grid.addWidget(tile, i // cols, i % cols)

    def _on_search(self, text):
        self._query = text or ""
        self._rebuild()

    def _on_tile(self, cid):
        tile = self._tiles.get(cid)
        if tile is None:
            return
        if cid in self._selected:
            self._selected.discard(cid)
            if cid in self._order:
                self._order.remove(cid)
            tile.selected = False
        else:
            self._selected.add(cid)
            self._order.append(cid)
            tile.selected = True
        tile.update()
        self._update_count()

    def _update_count(self):
        n = len(self._selected)
        extra = n - len(self._existing)
        txt = "已选 %d 个" % n
        if extra > 0:
            txt += "（新增 %d）" % extra
        elif extra < 0:
            txt += "（移除 %d）" % (-extra)
        self.count_lb.setText(txt)

    def _tick_icons(self):
        if not self.isVisible():
            return
        icons = self._icons
        if icons is None:
            return
        if icons.version != self._icon_ver:
            self._icon_ver = icons.version
            for tile in self._tiles.values():
                if tile.pix is None:
                    pix = icons.pixmap(tile.icon_url, 56)
                    if pix is not None:
                        tile.pix = pix
                        tile.update()
        pending = getattr(icons, "pending", None)
        tries = 0
        while self._queue and (pending is None or len(pending) < 6) and tries < 20:
            cid = self._queue.pop(0)
            tile = self._tiles.get(cid)
            if tile is None:
                continue
            pix = icons.pixmap(tile.icon_url, 56)
            if pix is not None:
                tile.pix = pix
                tile.update()
            tries += 1

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, "_tiles") and self._tiles:
            if self._cols_now() != self._cols:
                self._rebuild()

    def showEvent(self, ev):
        super().showEvent(ev)
        if hasattr(self, "_tiles") and self._tiles:
            if self._cols_now() != self._cols:
                self._rebuild()

    def done(self, r):
        try:
            self._timer.stop()
        except Exception:
            pass
        super().done(r)


# ---------------------------------------------------------------- 主窗口

class StreamerRiskDialog(QtWidgets.QDialog):
    """开启「主播模式战绩补全」前的风险声明：阅读满 5 秒并勾选确认后才能开启。"""

    COUNTDOWN = 5

    def __init__(self, parent, theme, font_family=None):
        super().__init__(parent)
        c = THEMES.get(theme, THEMES["dark"])
        self.setWindowTitle("风险声明")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setStyleSheet(qss(font_family, theme) +
                           "QDialog{background:%s;border:1px solid %s;}" % (c["bg"], c["border"]))
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        title = QtWidgets.QLabel("开启「主播模式战绩补全（实验性）」前请阅读")
        title.setStyleSheet("font-size:15px;font-weight:700;color:%s;background:transparent;"
                            % c["title"])
        v.addWidget(title)
        body = QtWidgets.QLabel(
            "1. 英雄联盟自 25.20 版本起，开启「主播模式（隐藏我的名称 / 隐藏我的身份信息）」的玩家身份"
            "由服务端隐藏，选人与对局中官方接口不再返回其真实 ID 与 puuid。本功能仅尝试读取游戏内"
            "本地数据接口补全，可能完全无效。\n"
            "2. 任何绕过官方隐藏机制的行为都可能违反 Riot / 腾讯的第三方工具规则，可能导致账号被处罚"
            "（包括封禁），风险由使用者自行承担。\n"
            "3. 本功能不拦截网络流量、不读取游戏内存、不修改客户端文件。\n"
            "4. 开启后仅在本机生效，可随时关闭。")
        body.setWordWrap(True)
        body.setStyleSheet("font-size:12px;color:%s;background:transparent;line-height:150%%;"
                           % c["text"])
        v.addWidget(body)
        self.chk = QtWidgets.QCheckBox("我已阅读并理解上述风险，自愿开启")
        self.chk.stateChanged.connect(self._sync_btn)
        v.addWidget(self.chk)
        row = QtWidgets.QHBoxLayout()
        self.count_lb = QtWidgets.QLabel("")
        self.count_lb.setStyleSheet("font-size:12px;color:%s;background:transparent;"
                                    % c["sub"])
        row.addWidget(self.count_lb, 1)
        self.cancel_btn = QtWidgets.QPushButton("取消")
        self.cancel_btn.clicked.connect(self.reject)
        self.ok_btn = QtWidgets.QPushButton("确认开启")
        self.ok_btn.setEnabled(False)
        self.ok_btn.clicked.connect(self.accept)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.ok_btn)
        v.addLayout(row)
        self._remain = int(self.COUNTDOWN)
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._update_count()
        self._timer.start()

    def _tick(self):
        self._remain = max(0, self._remain - 1)
        if self._remain <= 0:
            self._timer.stop()
        self._update_count()
        self._sync_btn()

    def _update_count(self):
        if self._remain > 0:
            self.count_lb.setText("请阅读声明，%d 秒后可确认开启" % self._remain)
        else:
            self.count_lb.setText("已阅读满 5 秒，勾选确认后可开启")

    def _sync_btn(self, *_):
        self.ok_btn.setEnabled(self._remain <= 0 and self.chk.isChecked())

    def done(self, r):
        try:
            self._timer.stop()
        except Exception:
            pass
        super().done(r)


class MainWindow(_FramelessMixin, QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        # 去掉系统标题栏，用自绘标题栏（字体/配色可控）
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
        # 先加载字体，后面创建图标时 FA 字体才可用
        self._font_family = load_font()
        self.setWindowTitle("Talon")
        # 窗口尺寸按屏幕可用区域自适应：1366×768 / 1280×720 等小屏不会超出屏幕底部
        avail = None
        try:
            scr = QtWidgets.QApplication.primaryScreen()
            avail = scr.availableGeometry() if scr is not None else None
        except Exception:
            avail = None
        if avail is not None and avail.width() > 0 and avail.height() > 0:
            w = max(640, min(1280, avail.width()))
            h = max(480, min(820, avail.height()))
            self.resize(w, h)
            self.setMinimumSize(min(1040, avail.width()), min(620, avail.height()))
            self.move(avail.x() + max(0, (avail.width() - w) // 2),
                      avail.y() + max(0, (avail.height() - h) // 2))
        else:
            self.resize(1280, 820)
            self.setMinimumSize(1040, 620)
        icon_path = self._icon_path()
        if icon_path and os.path.isfile(icon_path):
            self.setWindowIcon(QtGui.QIcon(icon_path))
        self.toast = Toast(self)
        # 悬停提示统一走自绘圆角气泡（系统 QToolTip 会在圆角外露出一圈方框）
        self._tip_filter = _TipFilter(self)
        _app = QtWidgets.QApplication.instance()
        if _app is not None:
            _app.installEventFilter(self._tip_filter)
        # 图标缓存目录与后端 APP_DIR 一致（exe 旁的 data/）
        _base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
        self.icons = IconCache(os.path.join(_base, "data"))
        self._bp_data = None
        self._bp_side = "my"
        self._bp_stale = False
        self._hist_games = []
        self._hist_filter = "all"
        self._hist_offset = 0
        self._lock_state = None
        self._detail_game = None
        self._icon_ver = 0
        self._rune_rows = {}
        self.rune_tip = RuneTip(self.icons)
        # 后台网络请求：结果通过 Qt 信号回到界面线程，切页/轮询不再卡界面
        self._async_events = _AsyncEvents()
        self._async_events.done.connect(self._on_async_done)
        self._bp_busy = False
        self._status_busy = False
        self._profile_busy = False
        self._me_busy = False
        self._matches_busy = False
        self._bp_live_sig = None
        self._bp_cards = []
        self._bp_icon_labels = []
        self._opening_profile = False
        self._open_q = ""
        self._open_puuid = ""
        self._bp_cols_w = None
        # 窗口尺寸变化后按新高度重排战绩格子（防抖）
        self._fit_timer = QtCore.QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self._on_resize_fit)
        self._init_ui()
        self._init_timers()

    # ---------------- 异步请求

    def _api_async(self, path, cb, method="GET", body=None):
        """后台线程调后端，完成后回到界面线程执行 cb(result)。"""
        def work():
            res = api(path, method, body)
            try:
                self._async_events.done.emit((cb, res))
            except RuntimeError:
                pass
        threading.Thread(target=work, daemon=True).start()

    def _on_async_done(self, payload):
        cb, res = payload
        try:
            cb(res)
        except Exception:
            pass

    def eventFilter(self, obj, ev):
        """符文图标悬停：显示整套符文浮层；导航按钮悬停：立体高亮。"""
        # 事件过滤器里抛异常会直接导致进程 abort（闪退），整段兜底
        try:
            if obj is getattr(self, "_content", None) and ev.type() == QtCore.QEvent.Resize:
                # 内容区高度变化（首次显示 / 切换标题栏显隐 / 窗口缩放）→ 导航浮层跟着调整高度
                self._relayout_nav()
                return super().eventFilter(obj, ev)
            if obj in self._rune_rows:
                t = ev.type()
                if t == QtCore.QEvent.Enter:
                    pl = self._rune_rows.get(obj)
                    if pl:
                        self.rune_tip.show_for(pl, THEMES.get(self._theme, THEMES["dark"]))
                elif t in (QtCore.QEvent.Leave, QtCore.QEvent.Hide):
                    self.rune_tip.hide()
                return super().eventFilter(obj, ev)
            key = getattr(self, "_nav_key_of", {}).get(obj)
            if key is not None:
                t = ev.type()
                if t == QtCore.QEvent.Enter:
                    obj.setStyleSheet(self._nav_style(key == getattr(self, "_cur_nav", ""), True))
                elif t == QtCore.QEvent.Leave:
                    obj.setStyleSheet(self._nav_style(key == getattr(self, "_cur_nav", "")))
        except Exception:
            pass
        return super().eventFilter(obj, ev)

    @staticmethod
    def _icon_path() -> str | None:
        if getattr(sys, "frozen", False):
            return os.path.join(sys._MEIPASS, "build", "app.ico")
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "build", "app.ico")

    # ---------------- 布局

    def _init_ui(self):
        # 主题 / 侧栏收起状态要先定下来：下面构建控件时要用配色和宽度
        cfg = (api("/api/prefs") or {}).get("prefs") or {}
        self._theme = cfg.get("theme") or "dark"
        # 全局主题标记要在建控件之前同步：card() 等模块级函数构建时会读取它
        global CURRENT_THEME
        CURRENT_THEME = self._theme
        self._nav_collapsed = bool(cfg.get("navCollapsed"))
        # 战绩矩阵隐藏的模式（按 modeLabel，如「海克斯大乱斗」「极地大乱斗」）
        self._hide_modes = set(cfg.get("hideModes") or [])
        # 房间自动踢人配置（开关在战绩矩阵筛选旁，详细设置在「客户端」页）
        _ak = cfg.get("autoKick") or {}
        self._autokick = {
            "enabled": bool(_ak.get("enabled")),
            "tier": _ak.get("tier") or "EMERALD",
            "division": _ak.get("division") or "III",
            "queue": _ak.get("queue") or "solo",
            "whitelist": list(_ak.get("whitelist") or []),
        }
        self._ak_status_busy = False
        self._ak_status_at = 0.0
        # 自动操作配置（自动接受 / 预选 / 禁用 / 锁定 / 点赞 / 自动回房间 / 主播模式实验性补全，默认全关）
        _aa = cfg.get("autoActions") or {}
        _hp = _aa.get("honorPositions")
        if not isinstance(_hp, list):
            _hp = ["top", "jungle", "middle", "bottom", "utility"]
        _hp = [p for p in ("top", "jungle", "middle", "bottom", "utility") if p in _hp]
        self._auto = {
            "acceptEnabled": bool(_aa.get("acceptEnabled")),
            "acceptDelay": self._auto_num(_aa.get("acceptDelay"), 1.0),
            "pickEnabled": bool(_aa.get("pickEnabled")),
            "pickDelay": self._auto_num(_aa.get("pickDelay"), 1.0),
            "pickChampions": self._auto_ids(_aa.get("pickChampions")),
            "lockEnabled": bool(_aa.get("lockEnabled")),
            "lockBefore": self._auto_num(_aa.get("lockBefore"), 2.0),
            "banEnabled": bool(_aa.get("banEnabled")),
            "banDelay": self._auto_num(_aa.get("banDelay"), 1.0),
            "banChampions": self._auto_ids(_aa.get("banChampions")),
            "honorEnabled": bool(_aa.get("honorEnabled")),
            "honorPositions": _hp,
            "playAgainEnabled": bool(_aa.get("playAgainEnabled")),
            "playAgainDelay": self._auto_num(_aa.get("playAgainDelay"), 3.0),
            "streamerBypass": bool(_aa.get("streamerBypass")),
        }
        self._auto_status_busy = False
        self._auto_status_at = 0.0
        self._auto_icon_ver = -1
        self._champ_names = {}      # 英雄 id -> 名称（客户端英雄表，异步加载）
        self._champ_alias = {}      # 小写名称/别名 -> id
        self._champ_rows = []       # 完整英雄列表（含 title/name/alias）
        self._champ_busy = False
        # 首次启动必须阅读并同意免责声明（同意后写进 prefs，之后不再自动弹出）
        self._disclaimer_accepted = bool(cfg.get("disclaimerAccepted"))
        central = QtWidgets.QWidget()
        self._content = central
        central.installEventFilter(self)
        root = QtWidgets.QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 右侧内容永远按「导航栏收起（64px）」排版：先放一个 64px 占位，
        # 导航栏本身是浮层（不在布局里），展开时直接盖在内容上面，不挤动右侧布局
        nav_gap = QtWidgets.QWidget()
        nav_gap.setFixedWidth(64)
        root.addWidget(nav_gap)

        # 右侧
        right = QtWidgets.QWidget()
        rv = QtWidgets.QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)

        titlebar = QtWidgets.QFrame()
        tb = QtWidgets.QHBoxLayout(titlebar)
        tb.setContentsMargins(24, 4, 24, 0)
        self.identity = QtWidgets.QLabel("未连接")
        tb.addWidget(self.identity)
        tb.addStretch(1)
        rv.addWidget(titlebar)
        self._titlebar = titlebar

        self.pages = QtWidgets.QStackedWidget()
        rv.addWidget(self.pages)
        root.addWidget(right, 1)

        # 侧栏浮层：外框宽度 64 ↔ 200 做动画；内层固定 200px 宽（始终按展开排版），
        # 收起时只是把内层右边多出来的部分裁掉，图标位置不动、不重排
        nav = _NavFrame(central)
        nav.setObjectName("navframe")
        self._nav_frame = nav
        inner = QtWidgets.QWidget(nav)
        self._nav_inner = inner
        nav.set_inner(inner)
        nv = QtWidgets.QVBoxLayout(inner)
        nv.setContentsMargins(10, 14, 10, 12)
        nv.setSpacing(3)

        # 顶部品牌：展开显示 Talon，收起变成应用图标；点它切换收起/展开
        brand_frame = ClickFrame(inner)
        brand_frame.setObjectName("brand")
        brand_frame.setFixedHeight(36)
        brand_frame.setCursor(Qt.PointingHandCursor)
        brand_frame.setToolTip("收起导航栏")
        bh = QtWidgets.QHBoxLayout(brand_frame)
        bh.setContentsMargins(0, 0, 0, 0)
        bh.setSpacing(0)
        brand = QtWidgets.QLabel("Talon")
        brand.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._brand = brand
        bh.addWidget(brand)
        bh.addStretch(1)
        brand_frame.clicked.connect(self.on_toggle_nav)
        self._nav_brand = brand_frame
        nv.addWidget(brand_frame)

        self.nav_btns = {}
        self._nav_key_of = {}
        self._nav_icons = {}
        self._nav_texts = {}
        for key, text, ic in (("game", "游戏", "game"),
                              ("hist", "战绩", "list"),
                              ("players", "玩家", "people"),
                              ("client", "客户端", "client"),
                              ("software", "软件", "software")):
            b = QtWidgets.QPushButton(text)
            b.setObjectName("ghost")
            b.setCheckable(True)
            b.setIcon(icon(ic, 20, "#a8a9b0"))
            b.setIconSize(QtCore.QSize(20, 20))
            b.clicked.connect(lambda _, k=key: self.switch_page(k))
            b.installEventFilter(self)
            nv.addWidget(b)
            self.nav_btns[key] = b
            self._nav_key_of[b] = key
            self._nav_icons[key] = ic
            self._nav_texts[key] = text

        nv.addStretch(1)

        # 锁定设置单独成一个功能，放在导航栏最底下
        lockb = QtWidgets.QPushButton("锁定")
        lockb.setObjectName("ghost")
        lockb.setCheckable(True)
        lockb.setIcon(icon("lock", 20, "#a8a9b0"))
        lockb.setIconSize(QtCore.QSize(20, 20))
        lockb.setToolTip("锁定游戏与客户端设置")
        lockb.clicked.connect(lambda: self.switch_page("lock"))
        lockb.installEventFilter(self)
        nv.addWidget(lockb)
        self.nav_btns["lock"] = lockb
        self._nav_key_of[lockb] = "lock"
        self._nav_icons["lock"] = "lock"
        self._nav_texts["lock"] = "锁定"

        # 日/夜主题切换
        self.theme_btn = QtWidgets.QPushButton("  日间")
        self.theme_btn.setObjectName("ghost")
        self.theme_btn.setIcon(icon("sun", 18, "#a8a9b0"))
        self.theme_btn.setIconSize(QtCore.QSize(18, 18))
        self.theme_btn.setToolTip("切换日间/夜间模式")
        self.theme_btn.clicked.connect(self.on_toggle_theme)
        self.theme_btn.installEventFilter(self)
        self._nav_key_of[self.theme_btn] = "_theme"
        nv.addWidget(self.theme_btn)

        status = QtWidgets.QLabel("● 客户端未连接")
        status.setObjectName("sub")
        nv.addWidget(status)
        self.nav_status = status
        self._nav_status_full = "● 客户端未连接"
        self._nav_status_ok = False

        quitb = QtWidgets.QPushButton("退出")
        quitb.setObjectName("ghost")
        quitb.setIcon(icon("quit", 18, "#a8a9b0"))
        quitb.setIconSize(QtCore.QSize(18, 18))
        quitb.clicked.connect(self.on_quit)
        quitb.installEventFilter(self)
        self._nav_key_of[quitb] = "_quit"
        nv.addWidget(quitb)
        self.quitb = quitb

        # 浮层动画：宽度 64 ↔ 200
        self._nav_anim = QtCore.QPropertyAnimation(nav, b"geometry", self)
        self._nav_anim.setDuration(200)
        self._nav_anim.setEasingCurve(QtCore.QEasingCurve.OutCubic)
        self._nav_anim.finished.connect(self._on_nav_anim_done)

        # 自绘标题栏 + 1px 窗口描边（替代系统标题栏）
        self._win_root = QtWidgets.QFrame()
        self._win_root.setObjectName("winroot")
        wl = QtWidgets.QVBoxLayout(self._win_root)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(0)
        self._title_bar = _TitleBar(self, "Talon", self._theme,
                                    icon_path=self._icon_path(),
                                    closable=True, minimizable=True, maximizable=True)
        wl.addWidget(self._title_bar)
        wl.addWidget(central, 1)
        self.setCentralWidget(self._win_root)

        # 主题已在 _init_ui 开头读好，这里只做首次应用
        self._build_game_page()
        self._build_client_page()
        self._build_lock_page()
        self._build_software_page()
        self._apply_theme()
        self._refresh_autokick_ui()
        self._apply_nav_state()
        self.switch_page("game")
        self._layout_nav()
        nav.raise_()
        # 首次启动自动弹出免责声明：必须完整阅读（滚到底部）并点击按钮才能关闭
        if not self._disclaimer_accepted:
            QtCore.QTimer.singleShot(350, self._maybe_show_disclaimer)

    def changeEvent(self, ev):
        super().changeEvent(ev)
        t = ev.type()
        if t in (QtCore.QEvent.ActivationChange, QtCore.QEvent.WindowStateChange):
            tb = getattr(self, "_title_bar", None)
            if tb is not None:
                try:
                    tb.apply_theme(self._theme, self.isActiveWindow())
                except RuntimeError:
                    pass

    def _nav_style(self, on: bool, hover: bool = False) -> str:
        """导航按钮样式：选中=淡底+强调色；悬停=相近色 + 上亮下暗的立体描边。"""
        c = THEMES.get(self._theme, THEMES["dark"])
        if on:
            bg = _hover_bg(c["sel_bg"], self._theme) if hover else c["sel_bg"]
            fg, weight = c["accent"], "600"
        else:
            bg = c["btn_hover"] if hover else "transparent"
            fg, weight = (c["text"] if hover else c["sub"]), "400"
        if hover:
            border = ("border-top:1px solid %s;border-left:1px solid %s;"
                      "border-bottom:1px solid %s;border-right:1px solid %s;" %
                      (c["hi"], c["hi"], c["lo"], c["lo"]))
        else:
            border = "border:1px solid transparent;"
        # 内层固定 200px 宽、按钮始终左对齐排版（收起只是把右边裁掉，图标不挪位）
        align = "text-align:left;padding:10px 12px;"
        return (align + "border-radius:8px;background:%s;color:%s;font-weight:%s;%s"
                % (bg, fg, weight, border))

    def on_toggle_nav(self):
        self._nav_collapsed = not getattr(self, "_nav_collapsed", False)
        self.post("/api/prefs", {"navCollapsed": self._nav_collapsed})
        self._apply_nav_state(animate=True)

    def _nav_target_w(self) -> int:
        return 64 if getattr(self, "_nav_collapsed", False) else 200

    def _nav_host(self):
        """导航栏浮层的父容器（内容区，不含自绘标题栏）。"""
        return getattr(self, "_content", None) or self.centralWidget()

    def _layout_nav(self, width: int | None = None):
        """导航栏是浮层：手动摆位置（高度跟随窗口，宽度 64/200）。"""
        frm = getattr(self, "_nav_frame", None)
        if frm is None:
            return
        cw = self._nav_host()
        if cw is None:
            return
        w = frm.width() if width is None else int(width)
        h = cw.height()
        frm.setGeometry(0, 0, w, h)
        frm.sync_inner()
        frm.raise_()

    def _on_nav_anim_done(self):
        # 收起动画结束后再清掉按钮文字（动画过程中文字随宽度被裁掉，不会跳）
        self._apply_nav_state(animate=False)

    def _relayout_nav(self):
        """按内容区当前高度重排导航浮层（动画进行中只更新高度，不打断宽度动画）。"""
        try:
            if not hasattr(self, "_nav_frame"):
                return
            running = (hasattr(self, "_nav_anim")
                       and self._nav_anim.state() == QtCore.QAbstractAnimation.Running)
            if running:
                cw = self._nav_host()
                h = cw.height() if cw is not None else 0
                g = self._nav_frame.geometry()
                self._nav_frame.setGeometry(0, 0, g.width(), h)
            else:
                self._layout_nav()
        except RuntimeError:
            pass

    def showEvent(self, ev):
        super().showEvent(ev)
        # 首次显示前 central 还没完成布局，导航浮层高度会只铺到一半；
        # 显示后立刻重排，并再兜一次（等布局稳定）
        QtCore.QTimer.singleShot(0, self._relayout_nav)
        QtCore.QTimer.singleShot(80, self._relayout_nav)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, "_nav_frame"):
            cw = self._nav_host()
            h = cw.height() if cw is not None else 0
            running = (hasattr(self, "_nav_anim")
                       and self._nav_anim.state() == QtCore.QAbstractAnimation.Running)
            if running:
                g = self._nav_frame.geometry()
                self._nav_frame.setGeometry(0, 0, g.width(), h)
            else:
                self._layout_nav()
        # 高度变了 → 按新高度重排战绩格子（防抖，避免拖动窗口时反复重建）
        ft = getattr(self, "_fit_timer", None)
        if ft is not None:
            ft.start(120)

    def _on_resize_fit(self):
        try:
            if getattr(self, "subs", None) is not None and self.subs.currentIndex() == 0:
                if self._bp_data:
                    self.render_bp()
        except RuntimeError:
            pass

    def _theme_btn_spec(self):
        """主题按钮显示「当前」模式：夜间=月亮，日间=太阳。"""
        if getattr(self, "_theme", "dark") == "dark":
            return "moon", "  夜间模式"
        return "sun", "  日间模式"

    def _apply_nav_state(self, animate: bool = False):
        """按收起/展开状态刷新侧栏：品牌（文字↔图标）、文字、宽度动画。"""
        col = bool(getattr(self, "_nav_collapsed", False))
        c = THEMES.get(self._theme, THEMES["dark"])
        # 品牌：展开显示 Talon 文字；收起变成应用图标（点它切换）
        if col:
            ip = self._icon_path()
            pix = app_icon_pixmap(30, ip) if ip and os.path.isfile(ip) else None
            if pix is not None and not pix.isNull():
                self._brand.setPixmap(pix)
                self._brand.setText("")
            else:
                self._brand.setText("T")
            self._brand.setStyleSheet("padding-left:8px;background:transparent;")
        else:
            self._brand.setPixmap(QtGui.QPixmap())
            self._brand.setText("Talon")
            self._brand.setStyleSheet("font-size:20px;font-weight:700;padding-left:4px;"
                                      "color:%s;background:transparent;" % c["title"])
        self._nav_brand.setToolTip("展开导航栏" if col else "收起导航栏")
        # 收起动画进行中先保留文字（宽度收缩时自然裁掉），动画结束再清空
        show_text = (not col) or animate
        cur = getattr(self, "_cur_nav", "")
        for k, b in self.nav_btns.items():
            name = self._nav_texts.get(k, "")
            on = (k == cur)
            b.setText(name if show_text else "")
            b.setToolTip(name)
            b.setIcon(icon(self._nav_icons.get(k, k), 20, c["accent"] if on else c["sub"]))
            b.setStyleSheet(self._nav_style(on))
        # 和导航按钮同一套样式（透明底、无边框），收起时只露出图标
        side_pad = self._nav_style(False)
        t_ic, t_txt = self._theme_btn_spec()
        self.theme_btn.setText(t_txt if show_text else "")
        self.theme_btn.setIcon(icon(t_ic, 18, c["sub"]))
        self.theme_btn.setToolTip("切换日间/夜间模式")
        self.theme_btn.setStyleSheet(side_pad)
        self.quitb.setText("退出" if show_text else "")
        self.quitb.setToolTip("退出")
        self.quitb.setStyleSheet(side_pad)
        st = getattr(self, "_nav_status_full", "● 客户端未连接")
        self.nav_status.setText(st if show_text else "●")
        self.nav_status.setToolTip(st)
        self.nav_status.setAlignment(Qt.AlignCenter if col else (Qt.AlignLeft | Qt.AlignVCenter))

        target = self._nav_target_w()
        anim = getattr(self, "_nav_anim", None)
        if animate and anim is not None:
            cw = self._nav_host()
            h = cw.height() if cw is not None else self.height()
            g = self._nav_frame.geometry()
            start = QtCore.QRect(0, 0, g.width(), h)
            end = QtCore.QRect(0, 0, target, h)
            if start.width() == end.width():
                self._layout_nav(target)
            else:
                anim.stop()
                anim.setStartValue(start)
                anim.setEndValue(end)
                anim.start()
        else:
            if anim is not None:
                anim.stop()
            self._layout_nav(target)

    def switch_page(self, key: str):
        c = THEMES.get(self._theme, THEMES["dark"])
        self._cur_nav = key
        # 游戏页去掉顶部身份条（「名字#tag · 阶段」）腾出空间；战绩/玩家等页面保留
        if hasattr(self, "_titlebar"):
            self._titlebar.setVisible(key != "game")
        ic_map = {"game": "game", "hist": "list", "players": "people",
                  "client": "client", "software": "software", "lock": "lock"}
        for k, b in self.nav_btns.items():
            on = (k == key)
            b.setChecked(on)
            b.setIcon(icon(ic_map.get(k, k), 20, c["accent"] if on else c["sub"]))
            b.setStyleSheet(self._nav_style(on))
        # 游戏/战绩/玩家共用 page_game，只是子内容不同
        sub = {"game": 0, "hist": 1, "players": 2}.get(key)
        if sub is not None:
            self.pages.setCurrentWidget(self.page_game)
            if self.subs.currentIndex() != sub:
                self.subs.setCurrentIndex(sub)
            else:
                self.on_sub_changed(sub)
        elif key == "client":
            self.pages.setCurrentWidget(self.page_client)
            self.load_status()
            self._refresh_autokick_ui()
            self._load_autokick_status()
            self._refresh_auto_ui()
            self._load_auto_status()
            self._load_champions()
        elif key == "lock":
            self.pages.setCurrentWidget(self.page_lock)
            self.load_status()
        else:
            self.pages.setCurrentWidget(self.page_software)
            self.load_prefs()
            self.load_profile()

    # ---------------- 客户端页

    def _build_client_page(self):
        page = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        # 内容较多，放进滚动区，窗口变矮时不会被压扁
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:0;}"
                             "QScrollArea>QWidget>QWidget{background:transparent;}")
        inner = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(inner)
        v.setContentsMargins(24, 14, 24, 24)
        v.setSpacing(14)
        scroll.setWidget(inner)
        outer.addWidget(scroll)
        title = QtWidgets.QLabel("客户端")
        title.setObjectName("title")
        v.addWidget(title)

        # 顶部状态卡片
        c, cl = card(grouped=True)
        r, h, _ = row_icon("客户端路径", "", "folder", "#8b8fa3")
        self.k_cfg = QtWidgets.QLabel("—")
        self.k_cfg.setObjectName("sub")
        h.addWidget(self.k_cfg)
        cl.addWidget(r)
        r, h, _ = row_icon("对局状态", "对局中暂停守护", "game", "#4c9aff")
        self.k_ingame = QtWidgets.QLabel("—")
        h.addWidget(self.k_ingame)
        cl.addWidget(r)
        v.addWidget(c)

        # 个人资料
        g = QtWidgets.QLabel("个人资料")
        g.setObjectName("group")
        v.addWidget(g)
        c2, c2l = card(grouped=True)
        r, h, _ = row_icon("个人签名", "修改个人卡片签名", "user", "#8b8fa3")
        self.pf_status = QtWidgets.QLineEdit()
        self.pf_status.setPlaceholderText("输入签名")
        self.pf_status.setMaximumWidth(240)
        save = QtWidgets.QPushButton("保存")
        save.setObjectName("primary")
        save.clicked.connect(self.on_save_status)
        h.addWidget(self.pf_status)
        h.addWidget(save)
        c2l.addWidget(r)
        r, h, _ = row_icon("在线状态", "修改你的在线状态", "people", "#6bb700")
        self.pf_avail = QtWidgets.QComboBox()
        for val, txt in (("chat", "在线"), ("away", "离开"), ("dnd", "请勿打扰"),
                         ("offline", "隐身"), ("mobile", "手机在线")):
            self.pf_avail.addItem(txt, val)
        self.pf_avail.currentIndexChanged.connect(self.on_avail_changed)
        h.addWidget(self.pf_avail)
        c2l.addWidget(r)
        v.addWidget(c2)

        # 工具
        g = QtWidgets.QLabel("工具")
        g.setObjectName("group")
        v.addWidget(g)
        c3, c3l = card(grouped=True)
        r, h, _ = row_icon("修复客户端窗口", "窗口异常或跑到屏幕外时，自动适配当前屏幕并居中",
                           "wrench", "#d29922")
        b = QtWidgets.QPushButton("修复")
        b.clicked.connect(self.on_fix_window)
        h.addWidget(b)
        c3l.addWidget(r)
        r, h, _ = row_icon("重启客户端", "重启界面不用重新排队", "restore", "#9b8ff5")
        b = QtWidgets.QPushButton("重启")
        b.clicked.connect(self.on_restart_client)
        h.addWidget(b)
        c3l.addWidget(r)
        v.addWidget(c3)

        # 房间自动踢人：开关在游戏页「筛选」旁边，这里放详细设置
        g = QtWidgets.QLabel("房间自动踢人")
        g.setObjectName("group")
        v.addWidget(g)
        cak, cakl = card(grouped=True)
        r, h, _ = row_icon("自动踢人开关",
                           "和游戏页「筛选」旁的开关同步；仅自己是房主且在房间里生效",
                           "people", "#e05a6a")
        self.ak_switch_lb = QtWidgets.QLabel("已关闭")
        h.addWidget(self.ak_switch_lb)
        cakl.addWidget(r)

        r, h, _ = row_icon("段位阈值",
                           "达到或高于该段位的玩家会被踢出房间；当前未定级时按历史最高段位（本赛季最高/上赛季结束/上赛季最高）判断",
                           "lock", "#d29922")
        self.ak_tier = QtWidgets.QComboBox()
        for val, txt in self._AK_TIERS:
            self.ak_tier.addItem(txt, val)
        self.ak_div = QtWidgets.QComboBox()
        for val, txt in self._AK_DIVS:
            self.ak_div.addItem(txt, val)
        self.ak_tier.currentIndexChanged.connect(self._on_autokick_changed)
        self.ak_div.currentIndexChanged.connect(self._on_autokick_changed)
        h.addWidget(self.ak_tier)
        h.addWidget(self.ak_div)
        cakl.addWidget(r)

        r, h, _ = row_icon("参考队列", "按哪条队列的段位判断",
                           "list", "#4c9aff")
        self.ak_queue = QtWidgets.QComboBox()
        for val, txt in (("solo", "单双排位"), ("flex", "灵活排位"), ("max", "两者取较高")):
            self.ak_queue.addItem(txt, val)
        self.ak_queue.currentIndexChanged.connect(self._on_autokick_changed)
        h.addWidget(self.ak_queue)
        cakl.addWidget(r)

        r, h, _ = row_icon("白名单",
                           "名单内的玩家即使超过段位也不会被踢（名字#tag 或 名字，忽略大小写）",
                           "user", "#6bb700")
        self.ak_input = QtWidgets.QLineEdit()
        self.ak_input.setPlaceholderText("输入 名字#tag 或 名字，回车添加")
        self.ak_input.setMaximumWidth(240)
        self.ak_input.returnPressed.connect(self._on_ak_add)
        ak_add = QtWidgets.QPushButton("添加")
        ak_add.clicked.connect(self._on_ak_add)
        h.addWidget(self.ak_input)
        h.addWidget(ak_add)
        cakl.addWidget(r)

        wlw = QtWidgets.QWidget()
        wlw.setStyleSheet("background:transparent;")
        wlv = QtWidgets.QHBoxLayout(wlw)
        wlv.setContentsMargins(0, 0, 0, 0)
        wlv.setSpacing(8)
        self.ak_list = QtWidgets.QListWidget()
        self.ak_list.setFixedHeight(84)
        self.ak_list.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        ak_rem = QtWidgets.QPushButton("删除选中")
        ak_rem.clicked.connect(self._on_ak_remove)
        wlv.addWidget(self.ak_list, 1)
        wlv.addWidget(ak_rem, 0, Qt.AlignTop)
        cakl.addWidget(wlw)

        r, h, _ = row_icon("运行状态", "最近踢人记录", "game", "#4c9aff")
        self.ak_state_lb = QtWidgets.QLabel("未开启")
        h.addWidget(self.ak_state_lb)
        cakl.addWidget(r)

        self.ak_log = QtWidgets.QLabel("还没有踢人记录")
        self.ak_log.setObjectName("sub")
        self.ak_log.setWordWrap(True)
        self.ak_log.setStyleSheet("font-size:11px;color:%s;padding:2px 14px;" %
                                  self._c("sub"))
        cakl.addWidget(self.ak_log)
        v.addWidget(cak)

        # 自动操作：自动接受对局 / 自动预选 / 自动禁用 / 倒计时自动锁定（默认全部关闭）
        g = QtWidgets.QLabel("自动操作")
        g.setObjectName("group")
        v.addWidget(g)
        caa, caal = card(grouped=True)

        def _delay_combo(vals, cur):
            cb = QtWidgets.QComboBox()
            for x in vals:
                cb.addItem(("%g 秒" % x), float(x))
            cb.setFixedWidth(96)
            if cur not in vals:
                cb.addItem(("%g 秒" % cur), float(cur))
            return cb

        def _switch():
            b = QtWidgets.QPushButton("关")
            b.setCheckable(True)
            b.setFixedSize(52, 26)
            b.setCursor(Qt.PointingHandCursor)
            return b

        # 1) 自动接受对局
        r, h, _ = row_icon("自动接受对局",
                           "匹配确认出现后自动点击接受；延迟用于给自己留一点反应时间",
                           "game", "#4c9aff")
        lb = QtWidgets.QLabel("延迟")
        lb.setObjectName("sub")
        self.auto_accept_delay = _delay_combo([0, 0.5, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8],
                                              self._auto["acceptDelay"])
        self.auto_accept_sw = _switch()
        h.addWidget(lb)
        h.addWidget(self.auto_accept_delay)
        h.addWidget(self.auto_accept_sw)
        caal.addWidget(r)

        # 1.5) 自动点赞队友（结算阶段，可按位置筛选）
        r, h, _ = row_icon("自动点赞队友",
                           "对局结算时自动给勾选位置的队友点赞；票数用完或没有匹配位置的队友时跳过",
                           "people", "#e06c9f")
        self.auto_honor_sw = _switch()
        h.addWidget(self.auto_honor_sw)
        caal.addWidget(r)

        r, h, _ = row_icon("点赞哪些位置",
                           "只给勾选位置的队友点赞（可多选）；全部取消勾选 = 本局不点赞、直接跳过",
                           "list", "#e06c9f")
        self.auto_honor_pos = {}
        for pos_key, pos_label in (("top", "上单"), ("jungle", "打野"),
                                   ("middle", "中单"), ("bottom", "下路"),
                                   ("utility", "辅助")):
            cb = QtWidgets.QCheckBox(pos_label)
            cb.setChecked(pos_key in (self._auto.get("honorPositions") or []))
            cb.stateChanged.connect(self._on_auto_changed)
            self.auto_honor_pos[pos_key] = cb
            h.addWidget(cb)
        caal.addWidget(r)

        # 2) 自动预选英雄
        r, h, _ = row_icon("自动预选英雄",
                           "进入选人后延迟片刻，按顺序预选列表里第一个可用英雄（只预选不锁定）；"
                           "仅适配召唤师峡谷，大乱斗 / 海克斯大乱斗等模式不生效",
                           "star", "#5b9dff")
        lb = QtWidgets.QLabel("延迟")
        lb.setObjectName("sub")
        self.auto_pick_delay = _delay_combo([0, 0.5, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10],
                                            self._auto["pickDelay"])
        self.auto_pick_sw = _switch()
        h.addWidget(lb)
        h.addWidget(self.auto_pick_delay)
        h.addWidget(self.auto_pick_sw)
        caal.addWidget(r)

        # 预选英雄列表（从图标网格里选，不输入文字）
        r, h, _ = row_icon("预选英雄列表",
                           "按从上到下的顺序优先；点「选择英雄」从英雄图标里选；已被禁用或已选走的会自动跳过",
                           "list", "#5b9dff")
        b = QtWidgets.QPushButton("选择英雄")
        b.clicked.connect(lambda: self._on_auto_pick_champs("pick"))
        h.addWidget(b)
        caal.addWidget(r)

        wlw = QtWidgets.QWidget()
        wlw.setStyleSheet("background:transparent;")
        wlv = QtWidgets.QHBoxLayout(wlw)
        wlv.setContentsMargins(0, 0, 0, 0)
        wlv.setSpacing(8)
        self.auto_pick_list = QtWidgets.QListWidget()
        self.auto_pick_list.setFixedHeight(112)
        self.auto_pick_list.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.auto_pick_list.currentRowChanged.connect(
            lambda r: self._sync_auto_list_sel("pick"))
        b_up = QtWidgets.QPushButton("上移")
        b_up.clicked.connect(lambda: self._on_auto_move("pick", -1))
        b_dn = QtWidgets.QPushButton("下移")
        b_dn.clicked.connect(lambda: self._on_auto_move("pick", 1))
        b_rm = QtWidgets.QPushButton("删除")
        b_rm.clicked.connect(lambda: self._on_auto_remove("pick"))
        wlv.addWidget(self.auto_pick_list, 1)
        wlv.addWidget(b_up, 0, Qt.AlignTop)
        wlv.addWidget(b_dn, 0, Qt.AlignTop)
        wlv.addWidget(b_rm, 0, Qt.AlignTop)
        caal.addWidget(wlw)

        # 3) 倒计时自动锁定
        r, h, _ = row_icon("倒计时自动锁定",
                           "轮到自己选人、剩余时间不足设定秒数时自动锁定已预选英雄；没预选则用预选列表第一个可用英雄；"
                           "仅适配召唤师峡谷，大乱斗 / 海克斯大乱斗等模式不生效",
                           "lock", "#6bb700")
        lb = QtWidgets.QLabel("提前")
        lb.setObjectName("sub")
        self.auto_lock_before = _delay_combo([0.5, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10],
                                             self._auto["lockBefore"])
        self.auto_lock_sw = _switch()
        h.addWidget(lb)
        h.addWidget(self.auto_lock_before)
        h.addWidget(self.auto_lock_sw)
        caal.addWidget(r)

        # 4) 自动禁用英雄
        r, h, _ = row_icon("自动禁用英雄",
                           "轮到自己禁用（ban）时延迟片刻，按顺序禁用列表里第一个可用英雄；"
                           "仅适配召唤师峡谷，大乱斗 / 海克斯大乱斗等模式不生效",
                           "wrench", "#e05a6a")
        lb = QtWidgets.QLabel("延迟")
        lb.setObjectName("sub")
        self.auto_ban_delay = _delay_combo([0, 0.5, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10],
                                           self._auto["banDelay"])
        self.auto_ban_sw = _switch()
        h.addWidget(lb)
        h.addWidget(self.auto_ban_delay)
        h.addWidget(self.auto_ban_sw)
        caal.addWidget(r)

        # 禁用英雄列表（从图标网格里选，不输入文字）
        r, h, _ = row_icon("禁用英雄列表",
                           "按从上到下的顺序优先；点「选择英雄」从英雄图标里选；只会在轮到自己禁用时生效",
                           "list", "#e05a6a")
        b = QtWidgets.QPushButton("选择英雄")
        b.clicked.connect(lambda: self._on_auto_pick_champs("ban"))
        h.addWidget(b)
        caal.addWidget(r)

        wlw2 = QtWidgets.QWidget()
        wlw2.setStyleSheet("background:transparent;")
        wlv2 = QtWidgets.QHBoxLayout(wlw2)
        wlv2.setContentsMargins(0, 0, 0, 0)
        wlv2.setSpacing(8)
        self.auto_ban_list = QtWidgets.QListWidget()
        self.auto_ban_list.setFixedHeight(112)
        self.auto_ban_list.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.auto_ban_list.currentRowChanged.connect(
            lambda r: self._sync_auto_list_sel("ban"))
        b_up2 = QtWidgets.QPushButton("上移")
        b_up2.clicked.connect(lambda: self._on_auto_move("ban", -1))
        b_dn2 = QtWidgets.QPushButton("下移")
        b_dn2.clicked.connect(lambda: self._on_auto_move("ban", 1))
        b_rm2 = QtWidgets.QPushButton("删除")
        b_rm2.clicked.connect(lambda: self._on_auto_remove("ban"))
        wlv2.addWidget(self.auto_ban_list, 1)
        wlv2.addWidget(b_up2, 0, Qt.AlignTop)
        wlv2.addWidget(b_dn2, 0, Qt.AlignTop)
        wlv2.addWidget(b_rm2, 0, Qt.AlignTop)
        caal.addWidget(wlw2)

        # 5) 对局结束自动回房间
        r, h, _ = row_icon("对局结束自动回房间",
                           "对局结束后自动点「再来一局」回房间；开启自动点赞时在点赞完成后计时，"
                           "未开启时等点赞界面结束后计时",
                           "restore", "#4c9aff")
        lb = QtWidgets.QLabel("延迟")
        lb.setObjectName("sub")
        self.auto_playagain_delay = _delay_combo([0, 1, 2, 3, 5, 8, 10, 15, 20, 30],
                                                 self._auto["playAgainDelay"])
        self.auto_playagain_sw = _switch()
        h.addWidget(lb)
        h.addWidget(self.auto_playagain_delay)
        h.addWidget(self.auto_playagain_sw)
        caal.addWidget(r)

        # 6) 主播模式战绩补全（实验性，开启前需阅读风险声明 5 秒）
        r, h, _ = row_icon("主播模式战绩补全（实验性）",
                           "尝试通过游戏内本地接口补全已开启主播模式的玩家身份；官方已隐藏身份，可能无效，"
                           "且存在账号风险（点击开启需先阅读声明 5 秒）",
                           "info", "#d29922")
        self.auto_streamer_sw = _switch()
        self.auto_streamer_sw.clicked.connect(self._on_streamer_switch)
        h.addWidget(self.auto_streamer_sw)
        caal.addWidget(r)

        # 运行状态 + 最近操作记录（状态文字直接放在副标题位置，保证宽度够换行）
        r, h, self.auto_state_lb = row_icon("运行状态", "全部关闭",
                                            "game", "#d29922")
        self.auto_state_lb.setWordWrap(True)
        self.auto_state_lb.setStyleSheet("font-size:12px;font-weight:600;color:%s;" %
                                         self._c("sub"))
        caal.addWidget(r)

        self.auto_log = QtWidgets.QLabel("还没有自动操作记录")
        self.auto_log.setObjectName("sub")
        self.auto_log.setWordWrap(True)
        self.auto_log.setStyleSheet("font-size:11px;color:%s;padding:2px 14px;" %
                                    self._c("sub"))
        caal.addWidget(self.auto_log)
        tip = QtWidgets.QLabel("声明：自动预选英雄、自动禁用英雄、倒计时自动锁定仅适配召唤师峡谷"
                               "（匹配 / 排位 / 自定义征召等 CLASSIC 地图），极地大乱斗、海克斯大乱斗、"
                               "斗魂竞技场等模式不会生效；自动接受对局、自动点赞队友、自动回房间不受模式限制。"
                               "所有开关默认关闭，开启后只在本机生效。")
        tip.setObjectName("sub")
        tip.setWordWrap(True)
        tip.setStyleSheet("font-size:11px;color:%s;padding:4px 6px;" % self._c("muted"))
        caal.addWidget(tip)
        v.addWidget(caa)

        # 所有控件信号统一接到 _on_auto_changed
        for w in (self.auto_accept_sw, self.auto_honor_sw, self.auto_pick_sw,
                  self.auto_lock_sw, self.auto_ban_sw, self.auto_playagain_sw):
            w.clicked.connect(self._on_auto_changed)
        for w in (self.auto_accept_delay, self.auto_pick_delay,
                  self.auto_lock_before, self.auto_ban_delay,
                  self.auto_playagain_delay):
            w.currentIndexChanged.connect(self._on_auto_changed)
        self._refresh_auto_ui()

        v.addStretch(1)
        self.page_client = page
        self.pages.addWidget(page)

    def _build_lock_page(self):
        """锁定设置：单独一页，导航栏最底下进入。"""
        page = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(page)
        v.setContentsMargins(24, 14, 24, 24)
        v.setSpacing(14)

        title = QtWidgets.QLabel("锁定设置")
        title.setObjectName("title")
        v.addWidget(title)
        tip = QtWidgets.QLabel("开启后会把当前这套游戏与客户端设置存下来，"
                               "换账号或重开客户端时自动还原。")
        tip.setObjectName("sub")
        v.addWidget(tip)

        c1, c1l = card(grouped=True)
        r, h, self.lock_hint = row_icon("锁定游戏与客户端设置",
                                        "游戏 3 项 + 客户端 5 项", "lock")
        self.lock_toggle = QtWidgets.QPushButton("关")
        self.lock_toggle.setCheckable(True)
        self.lock_toggle.setFixedSize(52, 26)
        self.lock_toggle.setToolTip("开启=锁住当前游戏与客户端设置")
        self.lock_toggle.clicked.connect(self.on_lock_toggle)
        h.addWidget(self.lock_toggle)
        c1l.addWidget(r)
        r, h, _ = row_icon("客户端路径", "", "folder", "#8b8fa3")
        self.k_cfg_lock = QtWidgets.QLabel("—")
        self.k_cfg_lock.setObjectName("sub")
        h.addWidget(self.k_cfg_lock)
        c1l.addWidget(r)
        v.addWidget(c1)
        self.on_toggle_style(False)

        g = QtWidgets.QLabel("锁定明细")
        g.setObjectName("group")
        v.addWidget(g)
        c2, c2l = card()
        self.lock_list = QtWidgets.QListWidget()
        self.lock_list.setStyleSheet("QListWidget{background:transparent;border:0;}")
        c2l.addWidget(self.lock_list)
        v.addWidget(c2, 1)

        self.page_lock = page
        self.pages.addWidget(page)

    def _build_game_page(self):
        """游戏页内容：0=战绩矩阵(默认) / 1=战绩 / 2=玩家，导航在主侧栏。"""
        subs = QtWidgets.QStackedWidget()
        self.sub_live = self._build_live_tab()
        self.sub_hist = self._build_history_tab()
        self.sub_players = self._build_players_tab()
        subs.addWidget(self.sub_live)     # 0 战绩矩阵
        subs.addWidget(self.sub_hist)     # 1 战绩
        subs.addWidget(self.sub_players)  # 2 玩家
        subs.currentChanged.connect(self.on_sub_changed)
        self.subs = subs
        self.page_game = subs
        self.pages.addWidget(subs)

    # ---------------- 对局子页（战绩矩阵 + 实时）

    def _build_live_tab(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 10, 0, 0)
        v.setSpacing(12)

        # 战绩矩阵卡（容器本身不画底色，靠每列自己的框）
        self.bp_card = QtWidgets.QFrame()
        self.bp_card.setObjectName("bpwrap")
        self.bp_card.setStyleSheet("QFrame#bpwrap{background:transparent;border:0;}")
        bv = QtWidgets.QVBoxLayout(self.bp_card)
        bv.setContentsMargins(12, 8, 12, 10)
        bv.setSpacing(6)
        bh = QtWidgets.QHBoxLayout()
        self.bp_title = QtWidgets.QLabel("战绩")
        self.bp_title.setObjectName("h2")
        bh.addWidget(self.bp_title)
        bh.addStretch(1)
        # 右上角：自动踢人开关 + 模式筛选
        self.bp_kick_btn = QtWidgets.QPushButton("自动踢人")
        self.bp_kick_btn.setCursor(Qt.PointingHandCursor)
        self.bp_kick_btn.setCheckable(True)
        self.bp_kick_btn.setToolTip("房间自动踢人开关（仅自己是房主且在房间里生效）\n"
                                    "段位阈值、白名单在左侧「客户端」页设置")
        self.bp_kick_btn.clicked.connect(self.on_toggle_autokick)
        bh.addWidget(self.bp_kick_btn)
        bh.addSpacing(2)
        # 右上角：模式筛选（取消勾选某个模式，战绩列表就不再显示该模式的战绩）
        self.bp_filter_btn = QtWidgets.QPushButton("筛选")
        self.bp_filter_btn.setCursor(Qt.PointingHandCursor)
        self.bp_filter_btn.setIconSize(QtCore.QSize(13, 13))
        self.bp_filter_btn.clicked.connect(self._open_mode_filter)
        bh.addWidget(self.bp_filter_btn)
        bv.addLayout(bh)

        mh = QtWidgets.QHBoxLayout()
        mh.setSpacing(10)
        self.bp_players = QtWidgets.QVBoxLayout()
        self.bp_players.setContentsMargins(0, 0, 0, 0)
        self.bp_players.setSpacing(6)
        pw = QtWidgets.QWidget()
        pw.setLayout(self.bp_players)
        pw.setFixedWidth(206)
        mh.addWidget(pw)
        self.bp_cols = QtWidgets.QHBoxLayout()
        self.bp_cols.setContentsMargins(0, 0, 0, 0)
        self.bp_cols.setSpacing(6)
        cw = QtWidgets.QWidget()
        cw.setLayout(self.bp_cols)
        self._bp_cols_w = cw
        mh.addWidget(cw, 1)
        bv.addLayout(mh, 1)

        # 友方/敌方切换按钮：放在左下角（左侧玩家卡下面）
        foot = QtWidgets.QHBoxLayout()
        foot.setContentsMargins(0, 4, 0, 0)
        foot.setSpacing(6)
        self.bp_side_btns = {}
        for key, txt in (("my", "友方"), ("their", "敌方")):
            b = QtWidgets.QPushButton(txt)
            b.setCheckable(True)
            b.setFixedWidth(88)
            b.clicked.connect(lambda _, k=key: self.on_bp_side(k))
            foot.addWidget(b)
            self.bp_side_btns[key] = b
        foot.addStretch(1)
        bv.addLayout(foot)
        self.bp_card.setMinimumHeight(0)
        # 窗口太矮（比如拖到最小高度）时矩阵可以上下滚动，不会把底部按钮裁掉
        self.bp_scroll = QtWidgets.QScrollArea()
        self.bp_scroll.setWidgetResizable(True)
        self.bp_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.bp_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 战绩列表固定条数、铺满可见区域，不做上下滑动
        self.bp_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.bp_scroll.setStyleSheet(
            "QScrollArea{background:transparent;border:0;}"
            "QScrollArea>QWidget>QWidget{background:transparent;}")
        self.bp_scroll.viewport().setAutoFillBackground(False)
        self.bp_scroll.setWidget(self.bp_card)
        v.addWidget(self.bp_scroll, 1)

        # 实时对局（默认隐藏）
        self.live_body = QtWidgets.QWidget()
        lv = QtWidgets.QVBoxLayout(self.live_body)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(12)
        c = QtWidgets.QFrame()
        c.setObjectName("card")
        cl = QtWidgets.QVBoxLayout(c)
        top = QtWidgets.QHBoxLayout()
        self.live_time = QtWidgets.QLabel("0:00")
        self.live_time.setStyleSheet("font-size:26px;font-weight:700;")
        self.live_mode = QtWidgets.QLabel("")
        self.live_mode.setObjectName("sub")
        self.live_score = QtWidgets.QLabel("0 : 0")
        self.live_score.setStyleSheet("font-size:20px;font-weight:700;")
        top.addWidget(self.live_time)
        top.addWidget(self.live_mode)
        top.addStretch(1)
        top.addWidget(self.live_score)
        cl.addLayout(top)
        self.live_timers = QtWidgets.QLabel("")
        self.live_timers.setObjectName("sub")
        cl.addWidget(self.live_timers)
        lv.addWidget(c)

        tr = QtWidgets.QHBoxLayout()
        for title, attr in (("蓝色方", "team_blue"), ("红色方", "team_red")):
            cc, ccl = card(title)
            tbl = QtWidgets.QTableWidget(0, 2)
            tbl.setHorizontalHeaderLabels(["玩家", "状态"])
            tbl.horizontalHeader().setStretchLastSection(False)
            tbl.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
            tbl.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
            tbl.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
            tbl.verticalHeader().setVisible(False)
            ccl.addWidget(tbl)
            setattr(self, attr, tbl)
            tr.addWidget(cc)
        lv.addLayout(tr)

        ce, cel = card("事件")
        self.live_events = QtWidgets.QListWidget()
        cel.addWidget(self.live_events)
        lv.addWidget(ce)
        v.addWidget(self.live_body)
        self.live_body.hide()

        self.live_empty = QtWidgets.QLabel("当前不在对局中")
        self.live_empty.setAlignment(Qt.AlignCenter)
        self.live_empty.setStyleSheet("color:%s;font-size:16px;padding:40px;" %
                                      THEMES.get(CURRENT_THEME, THEMES["dark"])["muted"])
        v.addWidget(self.live_empty)
        return w

    # ---------------- 战绩子页

    def _build_history_tab(self):
        """战绩页：上方搜索框 + 左侧紧凑列表 + 右侧双方10人详情。"""
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 10, 0, 10)
        v.setSpacing(10)

        # 顶部：搜索框（搜任意玩家ID的战绩），替代原刷新按钮
        search_bar = QtWidgets.QHBoxLayout()
        self.player_search = QtWidgets.QLineEdit()
        self.player_search.setPlaceholderText("搜索玩家ID（如 游戏名#标签）后回车，查看其战绩")
        self.player_search.returnPressed.connect(self.on_search_player)
        self.player_search.textEdited.connect(self._on_search_edited)
        search_bar.addWidget(self.player_search, 1)
        self.search_btn = QtWidgets.QPushButton("搜索")
        self.search_btn.setObjectName("primary")
        self.search_btn.clicked.connect(self.on_search_player)
        search_bar.addWidget(self.search_btn)
        self.search_clear = QtWidgets.QPushButton("我的")
        self.search_clear.setObjectName("ghost")
        self.search_clear.clicked.connect(self.on_search_clear)
        search_bar.addWidget(self.search_clear)
        v.addLayout(search_bar)

        self.search_status = QtWidgets.QLabel("")
        self.search_status.setObjectName("sub")
        self.search_status.setVisible(False)
        v.addWidget(self.search_status)

        # 个人信息卡（原来的"当前账号：xxx Lv39 | RANKED_FLEX_SR ..."那行删掉了）
        self.profile_card = self._build_profile_card()
        v.addWidget(self.profile_card)

        # 主体：左侧列表 + 右侧详情
        body = QtWidgets.QHBoxLayout()
        body.setSpacing(10)

        # ---- 左侧紧凑战绩列表 ----
        left = QtWidgets.QWidget()
        lv = QtWidgets.QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(8)
        filt = QtWidgets.QHBoxLayout()
        self.f_queue = QtWidgets.QComboBox()
        for val, txt in (("all", "全部"), ("420", "单双"), ("440", "灵活"), ("450", "大乱斗")):
            self.f_queue.addItem(txt, val)
        self.f_queue.currentIndexChanged.connect(self.on_hist_filter)
        self.f_queue.setMinimumWidth(120)
        filt.addWidget(self.f_queue)
        filt.addStretch(1)
        lv.addLayout(filt)
        self.hist_sum = QtWidgets.QLabel("")
        self.hist_sum.setObjectName("sub")
        lv.addWidget(self.hist_sum)
        self.match_list = QtWidgets.QListWidget()
        self.match_list.setSpacing(6)
        # 去掉列表自身的底框和每项的 padding/分隔线，否则就是"框里套框"
        self.match_list.setStyleSheet(
            "QListWidget{background:transparent;border:0;outline:0;}"
            "QListWidget::item{background:transparent;border:0;padding:0;margin:0;}"
            "QListWidget::item:hover{background:transparent;}"
            "QListWidget::item:selected{background:transparent;border:0;}")
        self.match_list.itemClicked.connect(self.on_match_clicked)
        lv.addWidget(self.match_list, 1)
        self.more_btn = QtWidgets.QPushButton("加载更多")
        self.more_btn.setObjectName("ghost")
        self.more_btn.clicked.connect(lambda: self.load_matches(False))
        self.more_btn.hide()          # 有可加载的对局时才显示，空列表时不出现突兀的按钮框
        lv.addWidget(self.more_btn)
        self.more_end = QtWidgets.QLabel("— 没有更多战绩了 —")
        self.more_end.setObjectName("sub")
        self.more_end.setAlignment(Qt.AlignCenter)
        self.more_end.hide()
        lv.addWidget(self.more_end)
        left.setFixedWidth(336)
        body.addWidget(left)

        # ---- 右侧：双方10人详情 ----
        right = QtWidgets.QFrame()
        right.setObjectName("card")
        rv = QtWidgets.QVBoxLayout(right)
        rv.setContentsMargins(12, 10, 12, 12)
        rv.setSpacing(8)
        # 顶部一行：左边日期，右边结果 · 模式 · 时长
        head = QtWidgets.QHBoxLayout()
        head.setSpacing(8)
        self.detail_head = QtWidgets.QLabel("详细战绩")
        self.detail_head.setObjectName("h2")
        head.addWidget(self.detail_head)
        head.addStretch(1)
        self.detail_meta = QtWidgets.QLabel("")
        self.detail_meta.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        head.addWidget(self.detail_meta)
        rv.addLayout(head)
        self.detail_sum = QtWidgets.QLabel("")
        self.detail_sum.setObjectName("sub")
        rv.addWidget(self.detail_sum)
        # 详情内容放进滚动区，10 人明细在窗口变小时也不会被压扁
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:0;}"
                             "QScrollArea>QWidget>QWidget{background:transparent;}")
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        inner = QtWidgets.QWidget()
        self.detail_area = QtWidgets.QVBoxLayout(inner)
        self.detail_area.setContentsMargins(0, 0, 0, 0)
        self.detail_area.setSpacing(8)
        scroll.setWidget(inner)
        rv.addWidget(scroll, 1)
        self.detail_empty = QtWidgets.QLabel("点击左侧对局，查看双方 10 人详情")
        self.detail_empty.setObjectName("sub")
        self.detail_empty.setAlignment(Qt.AlignCenter)
        rv.addWidget(self.detail_empty)
        body.addWidget(right, 1)

        v.addLayout(body, 1)
        return w

    # ---------------- 玩家子页

    def _build_profile_card(self):
        """个人信息卡：头像 + 完整 ID + 单双/灵活排位统计。"""
        card = QtWidgets.QFrame()
        card.setObjectName("card")
        v = QtWidgets.QVBoxLayout(card)
        v.setContentsMargins(14, 10, 14, 11)
        v.setSpacing(7)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(12)
        self.pf_avatar = AvatarBadge(None, 0, 0, 52)
        top.addWidget(self.pf_avatar, 0, Qt.AlignVCenter)

        col = QtWidgets.QVBoxLayout()
        col.setSpacing(1)
        idrow = QtWidgets.QHBoxLayout()
        idrow.setSpacing(3)
        self.pf_name = QtWidgets.QLabel("—")
        self.pf_name.setStyleSheet("font-size:18px;font-weight:700;background:transparent;")
        idrow.addWidget(self.pf_name)
        self.pf_tag = QtWidgets.QLabel("")
        self.pf_tag.setStyleSheet("font-size:13px;font-weight:600;color:%s;background:transparent;"
                                  % self._c("muted"))
        idrow.addWidget(self.pf_tag)
        idrow.addStretch(1)
        col.addLayout(idrow)
        self.pf_sub = QtWidgets.QLabel("")
        self.pf_sub.setStyleSheet("font-size:11px;color:%s;background:transparent;"
                                  % self._c("sub"))
        col.addWidget(self.pf_sub)
        top.addLayout(col, 1)
        v.addLayout(top)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(2)
        heads = ("类型", "总场次", "胜率", "胜场", "负场", "段位", "胜点", "赛季最高", "上赛季结算")
        for i, h in enumerate(heads):
            lb = QtWidgets.QLabel(h)
            lb.setStyleSheet("font-size:11px;color:%s;background:transparent;"
                             % self._c("muted"))
            grid.addWidget(lb, 0, i)
            grid.setColumnStretch(i, 1)

        def mk(r, c, size=12, bold=False):
            lb = QtWidgets.QLabel("—")
            lb.setStyleSheet("font-size:%dpx;font-weight:%s;background:transparent;"
                             % (size, "600" if bold else "400"))
            grid.addWidget(lb, r, c)
            return lb

        self._pf_rows = []
        for r in range(2):
            cells = {
                "label": mk(r + 1, 0, 12, True),
                "total": mk(r + 1, 1),
                "rate": mk(r + 1, 2),
                "wins": mk(r + 1, 3),
                "losses": mk(r + 1, 4),
                "lp": mk(r + 1, 6),
                "high": mk(r + 1, 7),
                "prev": mk(r + 1, 8),
            }
            # 段位列：图标 + 文字
            rw = QtWidgets.QWidget()
            rw.setStyleSheet("background:transparent;")
            rh = QtWidgets.QHBoxLayout(rw)
            rh.setContentsMargins(0, 0, 0, 0)
            rh.setSpacing(5)
            ic = QtWidgets.QLabel()
            ic.setFixedSize(18, 18)
            ic.setStyleSheet("background:transparent;")
            tx = QtWidgets.QLabel("—")
            tx.setStyleSheet("font-size:12px;background:transparent;")
            rh.addWidget(ic)
            rh.addWidget(tx)
            rh.addStretch(1)
            grid.addWidget(rw, r + 1, 5)
            cells["rank_ic"] = ic
            cells["rank_tx"] = tx
            self._pf_rows.append(cells)
        v.addLayout(grid)
        return card

    def _render_profile(self, p):
        """填个人信息卡；p 为 /api/lcu/me 或 search 返回的 profile。"""
        p = p or {}
        name = p.get("name") or ""
        tag = p.get("tag") or ""
        self.pf_name.setText(name or "—")
        self.pf_tag.setText(("#" + tag) if tag else "")
        ip = p.get("iconPath") or ""
        pix = self.icons.pixmap(ip, 52) if ip else None
        self.pf_avatar.set_data(pix, p.get("level") or 0, p.get("xpPercent") or 0)

        queues = p.get("queues") or []
        best = max(queues, key=lambda q: q.get("total") or 0, default={})
        bits = []
        if p.get("level"):
            bits.append("Lv%d" % p["level"])
        if best.get("total"):
            bits.append("本赛季 %d 场" % best["total"])
            if best.get("rate") is not None:
                bits.append("胜率 %d%%" % best["rate"])
        self.pf_sub.setText("  ·  ".join(bits) or "暂无排位数据")

        for i, cells in enumerate(self._pf_rows):
            q = queues[i] if i < len(queues) else {}
            cells["label"].setText(q.get("label") or "—")
            total = q.get("total") or 0
            cells["total"].setText(str(total))
            rate = q.get("rate")
            cells["rate"].setText("%d%%" % rate if rate is not None else "--")
            cells["wins"].setText(str(q.get("wins") or 0))
            cells["losses"].setText(str(q.get("losses") or 0))
            cells["lp"].setText(str(q.get("lp") or 0))
            tier = q.get("tier") or ""
            txt = _tier_text(tier, q.get("division"))
            if txt:
                rp = rank_pixmap(tier, 16)
                if rp:
                    cells["rank_ic"].setPixmap(rp)
                    cells["rank_ic"].setFixedSize(rp.width(), 16)
                cells["rank_tx"].setText(txt)
                cells["rank_tx"].setStyleSheet("font-size:12px;background:transparent;color:%s;"
                                               % rank_color(tier))
            else:
                cells["rank_ic"].clear()
                cells["rank_tx"].setText("未定级")
                cells["rank_tx"].setStyleSheet("font-size:12px;background:transparent;color:%s;"
                                               % self._c("muted"))
            hi = _tier_text(q.get("highTier"), q.get("highDivision"))
            cells["high"].setText(hi or "--")
            pv = _tier_text(q.get("prevTier"), q.get("prevDivision"))
            cells["prev"].setText(pv or "--")

    def _set_status(self, txt: str):
        self.search_status.setText(txt or "")
        self.search_status.setVisible(bool(txt))

    def _build_players_tab(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 10, 0, 0)
        v.setSpacing(12)

        c, cl = card("标记玩家")
        r, h, _ = row_icon("添加标记", "名字 / 原因 / 备注", "people")
        cl.addWidget(r)
        form = QtWidgets.QHBoxLayout()
        self.mark_name = QtWidgets.QLineEdit()
        self.mark_name.setPlaceholderText("召唤师名")
        self.mark_reason = QtWidgets.QComboBox()
        for txt in ("挂机", "送人头", "嘴臭", "脚本", "演员", "其他"):
            self.mark_reason.addItem(txt)
        self.mark_note = QtWidgets.QLineEdit()
        self.mark_note.setPlaceholderText("备注（可选）")
        mb = QtWidgets.QPushButton("标记")
        mb.setObjectName("primary")
        mb.clicked.connect(self.on_mark)
        for x in (self.mark_name, self.mark_reason, self.mark_note, mb):
            form.addWidget(x)
        cl.addLayout(form)
        v.addWidget(c)

        c2, c2l = card("已标记")
        self.mark_list = QtWidgets.QListWidget()
        c2l.addWidget(self.mark_list)
        v.addWidget(c2, 1)

        c3, c3l = card("遇到过")
        self.enc_list = QtWidgets.QListWidget()
        c3l.addWidget(self.enc_list)
        v.addWidget(c3, 1)
        return w

    # ---------------- 软件页

    def _build_software_page(self):
        page = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        # 内容放进滚动区：窗口不够高时滚动，而不是把每行压扁（压扁会把文字裁成乱码）
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:0;}"
                             "QScrollArea>QWidget>QWidget{background:transparent;}")
        inner = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(inner)
        v.setContentsMargins(24, 14, 24, 24)
        v.setSpacing(14)
        scroll.setWidget(inner)
        outer.addWidget(scroll)
        title = QtWidgets.QLabel("软件")
        title.setObjectName("title")
        v.addWidget(title)

        g = QtWidgets.QLabel("常规")
        g.setObjectName("group")
        v.addWidget(g)
        c, cl = card(grouped=True)
        self.prefs = {}

        self.prefs["matchCount"] = QtWidgets.QComboBox()
        for n in (10, 20, 30, 50):
            self.prefs["matchCount"].addItem(str(n), n)
        self.prefs["matchCount"].currentIndexChanged.connect(lambda: self.on_pref("matchCount"))
        r, h, _ = row_icon("默认对局数量", "每次拉取的战绩条数", "list", "#8b8fa3")
        h.addWidget(self.prefs["matchCount"])
        cl.addWidget(r)

        for key, label, sub in (("rankOnly", "排位过滤", "战绩只显示排位对局"),
                                ("keepGameInfo", "保留对局信息", "结算后保留上一局数据"),
                                ("showDetailRank", "对局详情显示段位", "")):
            self.prefs[key] = QtWidgets.QCheckBox()
            self.prefs[key].stateChanged.connect(lambda _, k=key: self.on_pref(k))
            r, h, _ = row(label, sub)
            h.addWidget(self.prefs[key])
            cl.addWidget(r)

        self.prefs["apiConcurrency"] = QtWidgets.QComboBox()
        for n in (2, 4, 6, 10):
            self.prefs["apiConcurrency"].addItem(str(n), n)
        r, h, _ = row_icon("LCU API 并发数", "同时发起的查询数", "software", "#8b8fa3")
        h.addWidget(self.prefs["apiConcurrency"])
        cl.addWidget(r)
        v.addWidget(c)

        g = QtWidgets.QLabel("日志与数据")
        g.setObjectName("group")
        v.addWidget(g)
        c2, c2l = card(grouped=True)
        self.prefs["logLevel"] = QtWidgets.QComboBox()
        for lv in ("Debug", "Info", "Warning", "Error"):
            self.prefs["logLevel"].addItem(lv, lv)
        r, h, _ = row_icon("日志等级", "", "info", "#8b8fa3")
        h.addWidget(self.prefs["logLevel"])
        c2l.addWidget(r)
        for label, sub, text, cb in (
            ("日志文件", "查看运行日志", "打开文件夹", self.on_open_log),
            ("清除缓存", "英雄与装备图标缓存", "清除", self.on_clear_cache),
            ("数据目录", "基准设置 / 胜点 / 玩家标记", "打开", self.on_open_data),
        ):
            r, h, _ = row(label, sub)
            b = QtWidgets.QPushButton(text)
            b.setObjectName("ghost")
            b.clicked.connect(cb)
            h.addWidget(b)
            c2l.addWidget(r)
        v.addWidget(c2)

        # 关于 / 免责声明（放在最下面）
        g = QtWidgets.QLabel("关于")
        g.setObjectName("group")
        v.addWidget(g)
        c3, c3l = card(grouped=True)
        r, h, sub = row_icon("版本与更新", "当前版本 v—", "download", "#4c9aff")
        self.upd_sub = sub
        self.upd_btn = QtWidgets.QPushButton("检查更新")
        self.upd_btn.setObjectName("ghost")
        self.upd_btn.setCursor(Qt.PointingHandCursor)
        self.upd_btn.clicked.connect(lambda: self.on_check_update(manual=True))
        h.addWidget(self.upd_btn)
        c3l.addWidget(r)
        r, h, sub = row("更新源地址", "留空使用默认更新源；需要自定义时填 version.json 链接")
        self.upd_url_edit = QtWidgets.QLineEdit()
        self.upd_url_edit.setPlaceholderText("留空使用默认更新源")
        self.upd_url_edit.setFixedWidth(300)
        self.upd_url_edit.editingFinished.connect(self.on_save_update_url)
        h.addWidget(self.upd_url_edit)
        c3l.addWidget(r)
        r, h, _ = row_icon("免责声明",
                           "开发方：LingLuo · 仅供学习测试，使用前请阅读并接受全部条款",
                           "info", "#d29922")
        b = QtWidgets.QPushButton("查看")
        b.setObjectName("ghost")
        b.clicked.connect(self.on_show_disclaimer)
        h.addWidget(b)
        c3l.addWidget(r)
        r, h, _ = row_icon("发行与免费说明",
                           "仅在两个 KOOK 服务器发行 · 完全免费，付费即被骗",
                           "info", "#4c9aff")
        b = QtWidgets.QPushButton("查看")
        b.setObjectName("ghost")
        b.clicked.connect(self.on_show_release_note)
        h.addWidget(b)
        c3l.addWidget(r)
        r, h, _ = row_icon("感谢声明", "致 雪蛙 与 呱呱 🐸", "people", "#6bb700")
        b = QtWidgets.QPushButton("查看")
        b.setObjectName("ghost")
        b.clicked.connect(self.on_show_thanks)
        h.addWidget(b)
        c3l.addWidget(r)
        v.addWidget(c3)
        v.addStretch(1)

        self.page_software = page
        self.pages.addWidget(page)

    # ---------------- 免责声明

    _DISCLAIMER_TEXT = """
# Talon 免责声明与使用授权条款
## 开发方：LingLuo
本软件（含程序、代码、资源、文档及后续更新，以下统称“本工具”）由 LingLuo（以下称“开发方”）以个人爱好者身份开发，仅供技术学习、交流与测试研究之用。在使用本工具前，请务必逐条阅读并理解本声明全部内容。
## 一、授权与使用前提
1. 在阅读并接受本授权协议所有条款之前，请勿下载、安装、运行或以任何方式使用本工具。
2. 用户只有在明确同意本授权条款的前提下，才具有使用和测试本工具的权限。
3. 一旦下载、安装、运行或继续使用本工具，即视为您已完整阅读、理解并不可撤销地接受本声明的全部条款。
4. 若您不同意本声明的任何内容，请立即停止使用并彻底删除本工具及其全部副本。
## 二、版权与传播
5. 本工具仅供爱好者测试及研究之用，版权归 LingLuo 所有。
6. 任何组织或个人不得将本工具用于任何商业用途，不得转售、付费分发、捆绑销售或以本工具牟利。
7. 未经开发方许可，不得在任何公开或半公开渠道传播、转载、分发本工具或其修改版本，不得恶意篡改、反编译后冒名发布。
8. 任何组织或个人违反上述约定进行传播或用于任何商业用途，一切后果由该组织及个人自行承担，开发方不承担任何法律及连带责任。
## 三、与官方无关
9. 本工具为非官方第三方工具，与 Riot Games、腾讯、英雄联盟及其关联公司、代理商没有任何隶属、合作、授权或背书关系。
10. 本工具不修改游戏内存、不注入进程、不破解加密、不篡改游戏数据或客户端文件；仅读取本机英雄联盟客户端提供的本地接口数据，自动踢人等功能调用的也是客户端自身的房间管理能力。
11. 本工具中出现的游戏名称、英雄、图标、段位等素材，知识产权归各自权利人所有，本工具仅作展示与测试引用；如权利人认为存在侵权，请联系开发方删除。
## 四、使用风险自担
12. 本工具按“现状”提供，不附带任何明示或默示的担保，包括但不限于可用性、稳定性、准确性、无错误或不侵权。
13. 使用本工具可能违反游戏用户协议或相关平台规则，由此导致的账号警告、封禁、处罚、数据丢失、段位变化等风险，由使用者自行承担。
14. 自动踢人等功能属于房主对房间成员的正常管理操作，使用者应自行确认其行为合法、合规并符合游戏规则；因误踢、滥用、误判段位等产生的任何纠纷、投诉、举报或损失，均由使用者自行承担。
15. 使用本工具前请自行备份重要数据；因使用、误用或无法使用本工具造成的任何直接或间接损失，开发方不承担任何责任。
16. 使用者应自行确保其使用行为符合所在地区法律法规及游戏用户协议；因使用者违法违规使用造成的后果，由使用者自行承担。
## 五、免责与责任限制
17. 对使用本测试版本后产生的任何不良影响，开发方不承担任何法律及连带责任。
18. 在法律允许的最大范围内，开发方对因使用或不能使用本工具产生的任何直接、间接、附带、特殊、惩罚性或后果性损害（包括但不限于账号损失、设备损坏、数据丢失、利润损失、名誉损害）均不承担任何责任。
19. 本工具可能因游戏更新、客户端接口变动、网络环境等原因出现异常、失效或停止维护，开发方无义务提供技术支持、更新或修复，且不对此承担任何责任。
20. 本工具可能包含指向第三方资源的链接或调用第三方接口，相关内容由第三方负责，开发方不对其可用性、合法性及安全性作任何保证。
## 六、资源与下载
21. 本工具及相关资源请于下载后 24 小时内删除，逾期未删除视为使用者自愿继续使用，产生的一切后果由使用者自行承担。
22. 本声明中未明确授予的权利均归开发方保留；开发方保留随时修改、更新、暂停或终止本工具及本声明的权利，恕不另行通知。
## 七、其他
23. 若本声明的任何条款被认定为无效或不可执行，不影响其余条款的效力。
24. 本声明的最终解释权归开发方 LingLuo 所有。
25. 如您开始使用本工具，即表示您已完全理解并同意以上全部内容，并自愿承担由此带来的一切风险与责任。
"""

    # 感谢声明（软件页「关于」里单独一个按钮，不放进免责声明）
    _THANKS_TEXT = "感谢LingLuo在开发过程中，雪蛙与呱呱两位给予的灵感与陪伴，祝天天开心，事事顺遂。"
    # 发行与免费说明
    _RELEASE_TEXT = [
        "本软件仅在两个 KOOK 服务器发行，其余任何渠道均非开发方发布。",
        "如在其他地方看到冒充开发、二次修改或改版，请联系统开发方（LingLuo）。",
        "本软件完全免费，任何形式的付费购买都是被骗了；如已付费请联系开发方让他好好笑一下😋。",
    ]

    def _disclaimer_html(self, c) -> str:
        out = []
        for line in self._DISCLAIMER_TEXT.strip().splitlines():
            line = line.strip()
            if not line:
                continue
            if line == "---":
                out.append('<hr style="border:0;border-top:1px solid %s;margin:14px 0 6px 0;">'
                           % c["border"])
                continue
            if line.startswith("# "):
                out.append('<p style="font-size:15px;font-weight:700;color:%s;'
                           'margin:2px 0 4px 0;">%s</p>' % (c["title"], line[2:]))
            elif line.startswith("## "):
                out.append('<p style="font-size:13px;font-weight:700;color:%s;'
                           'margin:12px 0 3px 0;">%s</p>' % (c["accent"], line[3:]))
            else:
                out.append('<p style="margin:3px 0;line-height:155%%;">%s</p>' % line)
        return "<html><body>" + "".join(out) + "</body></html>"

    def _accept_disclaimer(self):
        """同意免责声明：写入 prefs，之后启动不再自动弹出。"""
        self._disclaimer_accepted = True
        self.post("/api/prefs", {"disclaimerAccepted": True})

    def _maybe_show_disclaimer(self):
        """首次启动：强制弹出免责声明，必须读到底部并点击按钮才能关闭。"""
        if getattr(self, "_disclaimer_accepted", True):
            return
        dlg = self._make_disclaimer_dialog(required=True)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self._accept_disclaimer()

    def on_show_disclaimer(self):
        dlg = self._make_disclaimer_dialog(required=False)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self._accept_disclaimer()

    def _make_note_dialog(self, title, subtitle, paragraphs):
        """简单说明弹窗（感谢声明 / 发行说明），点「知道了」或右上角关闭。"""
        c = THEMES.get(self._theme, THEMES["dark"])
        dlg = _FramelessDialog(self, title, self._theme, closable=True)
        dlg.setFixedWidth(480)
        v = QtWidgets.QVBoxLayout()
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)
        dlg.body.addLayout(v)
        t = QtWidgets.QLabel(title)
        t.setStyleSheet("font-size:16px;font-weight:700;color:%s;background:transparent;" %
                        c["title"])
        v.addWidget(t)
        if subtitle:
            sub = QtWidgets.QLabel(subtitle)
            sub.setStyleSheet("font-size:11px;color:%s;background:transparent;" % c["muted"])
            v.addWidget(sub)
        box = QtWidgets.QFrame()
        box.setStyleSheet("QFrame{background:%s;border:1px solid %s;border-radius:8px;}" %
                          (c["list"], c["border"]))
        bv = QtWidgets.QVBoxLayout(box)
        bv.setContentsMargins(14, 12, 14, 12)
        bv.setSpacing(8)
        for p in paragraphs:
            lb = QtWidgets.QLabel(p)
            lb.setWordWrap(True)
            lb.setStyleSheet("font-size:13px;color:%s;background:transparent;border:0;"
                             "line-height:150%%;" % c["text"])
            bv.addWidget(lb)
        v.addWidget(box)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        ok = QtWidgets.QPushButton("知道了")
        ok.setObjectName("primary")
        ok.clicked.connect(dlg.accept)
        row.addWidget(ok)
        v.addLayout(row)
        return dlg

    def on_show_thanks(self):
        c = THEMES.get(self._theme, THEMES["dark"])
        dlg = _FramelessDialog(self, "感谢声明", self._theme, closable=True)
        dlg.setFixedWidth(500)
        v = QtWidgets.QVBoxLayout()
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)
        dlg.body.addLayout(v)
        t = QtWidgets.QLabel("感谢声明")
        t.setStyleSheet("font-size:16px;font-weight:700;color:%s;background:transparent;" % c["title"])
        v.addWidget(t)
        sub = QtWidgets.QLabel("开发方：LingLuo")
        sub.setStyleSheet("font-size:11px;color:%s;background:transparent;" % c["muted"])
        v.addWidget(sub)
        box = QtWidgets.QFrame()
        box.setStyleSheet("QFrame{background:%s;border:1px solid %s;border-radius:8px;}" %
                          (c["list"], c["border"]))
        bv = QtWidgets.QVBoxLayout(box)
        bv.setContentsMargins(14, 12, 14, 12)
        bv.setSpacing(8)
        lb = QtWidgets.QLabel(self._THANKS_TEXT)
        lb.setWordWrap(True)
        lb.setStyleSheet("font-size:13px;color:%s;background:transparent;border:0;" % c["text"])
        bv.addWidget(lb)
        v.addWidget(box)
        game = _FrogGame(self._theme, dlg)
        v.addWidget(game)
        dlg.finished.connect(lambda _=0: game.stop())
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        ok = QtWidgets.QPushButton("知道了")
        ok.setObjectName("primary")
        ok.clicked.connect(dlg.accept)
        row.addWidget(ok)
        v.addLayout(row)
        dlg.exec_()

    def on_show_release_note(self):
        self._make_note_dialog("发行与免费说明", "开发方：LingLuo", self._RELEASE_TEXT).exec_()

    # ---------------- 在线更新

    def _set_update_info(self, ver=None):
        """刷新软件页上的「当前版本」文字。"""
        if ver:
            self._app_version = ver
        v = getattr(self, "_app_version", "") or "—"
        try:
            self.upd_sub.setText("当前版本 v%s" % v)
        except (RuntimeError, AttributeError):
            pass

    def on_save_update_url(self):
        url = self.upd_url_edit.text().strip()
        if url and not url.lower().startswith(("http://", "https://")):
            self.toast.show_msg("更新源地址需要以 http:// 或 https:// 开头")
            return
        self.post("/api/prefs", {"updateUrl": url})
        self.toast.show_msg("更新源地址已保存")

    def on_check_update(self, manual=False):
        if getattr(self, "_upd_busy", False):
            return
        self._upd_busy = True
        if manual:
            try:
                self.upd_btn.setEnabled(False)
                self.upd_sub.setText("正在检查更新…")
            except (RuntimeError, AttributeError):
                pass
        self._api_async("/api/update/check",
                        lambda r: self._on_update_checked(r, manual), "POST", {})

    def _on_update_checked(self, r, manual=False):
        self._upd_busy = False
        try:
            self.upd_btn.setEnabled(True)
        except (RuntimeError, AttributeError):
            pass
        r = r or {}
        cur = r.get("current") or ""
        if cur:
            self._set_update_info(cur)
        else:
            self._set_update_info()
        if not manual:
            # 自动检查：没配置更新源 / 没网 / 已是最新，都安静跳过
            if not r.get("ok") or not r.get("hasUpdate"):
                return
            # 当前有别的弹窗（如首次免责声明）挡着：过一会儿再提醒
            try:
                if QtWidgets.QApplication.activeModalWidget() is not None:
                    QtCore.QTimer.singleShot(60000, lambda: self.on_check_update(manual=False))
                    return
            except Exception:
                pass
        if r.get("noSource"):
            if manual:
                self.toast.show_msg("还没有配置更新源地址，请先在下面填写")
            return
        if not r.get("ok"):
            if manual:
                self.toast.show_msg(r.get("error") or "检查更新失败")
            return
        if not r.get("hasUpdate"):
            if manual:
                self.toast.show_msg("已是最新版本 v%s" % cur)
            return
        latest = r.get("latest") or ""
        if not r.get("url"):
            if manual:
                self.toast.show_msg("发现新版本 v%s，但更新源没有提供更新包地址" % latest)
            return
        if getattr(self, "_upd_notified", "") == latest:
            return          # 同一版本本次运行只提醒一次
        self._upd_notified = latest
        notes = (r.get("notes") or "").strip()
        if len(notes) > 800:
            notes = notes[:800] + "…"
        text = ("发现新版本 v%s（当前 v%s）\n\n%s\n\n"
                "是否立即下载并自动更新？更新完成后程序会自动重启，本地数据与设置都会保留。"
                % (latest, cur, notes or "（更新源没有填写更新说明）"))
        if self._confirm("发现新版本", text, ok_text="立即更新", cancel_text="稍后再说"):
            self._start_update(r)

    def _start_update(self, r):
        self.toast.show_msg("正在下载更新包，请稍候…")

        def cb(res):
            res = res or {}
            if not res.get("ok"):
                self.toast.show_msg(res.get("error") or "更新失败")

        def work():
            # 下载 + 启动替换脚本可能要一会儿，用长超时；成功后后端会自行退出并重启
            res = api("/api/update/apply", "POST",
                      {"url": r.get("url", ""), "sha256": r.get("sha256", "")}, timeout=300)
            try:
                self._async_events.done.emit((cb, res))
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _make_disclaimer_dialog(self, required: bool = False):
        c = THEMES.get(self._theme, THEMES["dark"])
        title = "免责声明" if not required else "免责声明 · 首次使用请阅读"
        dlg = _FramelessDialog(self, title, self._theme,
                               closable=not required, resizable=True)
        dlg.setWindowTitle(title)
        dlg.resize(700, 640)
        dlg.setMinimumSize(560, 460)
        if required:
            # 必读弹窗：去掉标题栏关闭按钮，只能滚到底部点按钮关闭
            orig_key = dlg.keyPressEvent

            def _kp(ev):
                if ev.key() == Qt.Key_Escape:
                    ev.ignore()
                    return
                orig_key(ev)
            dlg.keyPressEvent = _kp
        v = QtWidgets.QVBoxLayout()
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(10)
        dlg.body.addLayout(v)
        t = QtWidgets.QLabel("免责声明")
        t.setStyleSheet("font-size:17px;font-weight:700;color:%s;background:transparent;" %
                        c["title"])
        v.addWidget(t)
        sub = QtWidgets.QLabel("开发方：LingLuo  ·  仅供爱好者测试及研究之用  ·  "
                               "请完整阅读（滚动到底部）后点击按钮继续")
        sub.setStyleSheet("font-size:11px;color:%s;background:transparent;" % c["muted"])
        v.addWidget(sub)
        tb = QtWidgets.QTextBrowser()
        tb.setOpenExternalLinks(False)
        tb.setHtml(self._disclaimer_html(c))
        tb.setStyleSheet(
            "QTextBrowser{background:%s;border:1px solid %s;border-radius:8px;"
            "padding:10px 12px;color:%s;font-size:12px;}"
            % (c["list"], c["border"], c["text"]))
        v.addWidget(tb, 1)
        row = QtWidgets.QHBoxLayout()
        hint = QtWidgets.QLabel("请先滚动阅读到底部")
        hint.setStyleSheet("font-size:11px;color:%s;background:transparent;" % c["muted"])
        row.addWidget(hint)
        row.addStretch(1)
        ok = QtWidgets.QPushButton("我已阅读并知悉")
        ok.setObjectName("primary")
        ok.setEnabled(False)
        ok.clicked.connect(dlg.accept)
        row.addWidget(ok)
        v.addLayout(row)
        bar = tb.verticalScrollBar()

        def _check(*_):
            at_end = bar.maximum() <= 0 or bar.value() >= bar.maximum() - 2
            ok.setEnabled(at_end)
            hint.setVisible(not at_end)
            ok.setToolTip("" if at_end else "请先滚动阅读到底部")
        bar.valueChanged.connect(_check)
        bar.rangeChanged.connect(_check)
        QtCore.QTimer.singleShot(0, _check)
        dlg._ok_btn = ok
        dlg._text = tb
        return dlg

    # ---------------- 定时器

    def _init_timers(self):
        self.t_status = QtCore.QTimer(self)
        self.t_status.timeout.connect(self.load_status)
        # 后端改成内存快照后接口只要几毫秒，1 秒轮询一次，选人/锁定/房间变化跟手
        self.t_status.start(1000)
        self.t_status.setInterval(1000)
        # 在线更新：启动 6 秒后静默检查一次，之后每 2 小时再查（有新版才弹窗提醒）
        self._upd_timer = QtCore.QTimer(self)
        self._upd_timer.timeout.connect(lambda: self.on_check_update(manual=False))
        self._upd_timer.start(2 * 3600 * 1000)
        QtCore.QTimer.singleShot(6000, lambda: self.on_check_update(manual=False))

    def on_sub_changed(self, idx: int):
        if idx == 0:
            self.live_body.hide()
            # 先拿上次的数据立刻画出来，再后台拉最新（切到游戏页不再卡）
            if self._bp_data:
                self.bp_scroll.show()
                self.live_empty.hide()
                self.render_bp()
            self.load_bp()
        elif idx == 1:
            if not getattr(self, "_opening_profile", False):
                self.load_me()

    # ---------------- 通用

    def post(self, path, body=None, msg=None):
        r = api(path, "POST", body if body is not None else {})
        if msg and r:
            self.toast.show_msg(msg)
        return r

    def on_quit(self):
        api("/api/quit", "POST", {})
        QtWidgets.QApplication.quit()

    # ---------------- 状态 / 锁定

    def load_status(self):
        if self._status_busy:
            return
        self._status_busy = True
        self._api_async("/api/status", self._on_status)

    def _on_status(self, st):
        self._status_busy = False
        if not st or st.get("ok") is False:
            return
        # 后台图标下载完成 → 重画列表和详情（首次打开时图标是空的）
        if self.icons.version != self._icon_ver:
            self._icon_ver = self.icons.version
            if self._detail_game:
                try:
                    self._render_detail(self._detail_game)
                except Exception:
                    pass
            if self._hist_games and self.subs.currentIndex() == 1:
                self.render_matches(keep_scroll=True)
            # 图标下载完成后就地换上新图，不整块重建（避免选人时闪一下）
            self._bp_live_sig = None
            for item in list(getattr(self, "_bp_icon_labels", []) or []):
                try:
                    lb, url, sz = item[0], item[1], item[2]
                    rounded = item[3] if len(item) > 3 else True
                    pix = self.icons.pixmap(url, sz) if url else None
                    if pix is not None:
                        if rounded:
                            lb.setPixmap(_round_pixmap(pix, sz))
                        else:
                            lb.setPixmap(pix.scaled(sz, sz, Qt.KeepAspectRatio,
                                                    Qt.SmoothTransformation))
                except RuntimeError:
                    pass
            for item in list(getattr(self, "_bp_cells", []) or []):
                try:
                    cell, icon_url, spell_icons = item[0], item[1], item[2]
                    cp = self.icons.pixmap(icon_url, 32) if icon_url else None
                    if cp is not None:
                        cp = _round_pixmap(cp, 32)
                    sps = []
                    for sicon in spell_icons:
                        spix = self.icons.pixmap(sicon, 15) if sicon else None
                        if spix is not None:
                            sps.append(spix.scaled(15, 15, Qt.KeepAspectRatio,
                                                   Qt.SmoothTransformation))
                    cell.set_icons(cp, sps)
                except RuntimeError:
                    pass
        lcu = st.get("lcu") or {}
        self._nav_status_full = "● 客户端已连接" if lcu.get("ok") else "● 客户端未连接"
        self._nav_status_ok = bool(lcu.get("ok"))
        self.nav_status.setText("●" if getattr(self, "_nav_collapsed", False) else self._nav_status_full)
        self.nav_status.setToolTip(self._nav_status_full)
        self.nav_status.setAlignment(Qt.AlignCenter if getattr(self, "_nav_collapsed", False)
                                     else (Qt.AlignLeft | Qt.AlignVCenter))
        c = THEMES.get(self._theme, THEMES["dark"])
        self.nav_status.setStyleSheet("color:%s;padding:6px 4px;" %
                                      (c["accent"] if lcu.get("ok") else c["muted"]))
        ident = st.get("identity") or {}
        who = ident.get("name") or ""
        if ident.get("tag"):
            who += "#" + ident["tag"]
        label = ident.get("label") or ""
        self.identity.setText(("%s  ·  %s" % (who, label)) if (who and label) else (who or label or "未连接"))

        lock = st.get("lock") or {}
        self._lock_state = lock
        if self.lock_toggle.isChecked() != bool(lock.get("enabled")):
            self.lock_toggle.blockSignals(True)
            self.lock_toggle.setChecked(bool(lock.get("enabled")))
            self.lock_toggle.blockSignals(False)
        self.on_toggle_style(bool(lock.get("enabled")))
        files = lock.get("files") or []
        g = sum(1 for f in files if f.get("kind") == "game" and f.get("locked"))
        c = sum(1 for f in files if f.get("kind") == "client" and f.get("locked"))
        self.lock_hint.setText("已锁定游戏 %d 项 · 客户端 %d 项" % (g, c) if lock.get("enabled")
                               else "游戏 3 项 + 客户端 5 项")
        self.k_cfg.setText(lock.get("install") or "未找到")
        if hasattr(self, "k_cfg_lock"):
            self.k_cfg_lock.setText(lock.get("config_dir") or lock.get("install") or "未找到")
        self.k_ingame.setText("对局中" if lock.get("in_game") else "不在对局")
        # 锁定明细列表（数据没变就不重建，避免每 3 秒闪一次）
        if hasattr(self, "lock_list"):
            sig = tuple((f.get("name"), f.get("locked"), f.get("exists"),
                         f.get("same")) for f in files)
            if sig != getattr(self, "_lock_sig", None):
                self._lock_sig = sig
                th = THEMES.get(self._theme, THEMES["dark"])
                self.lock_list.clear()
                for f in files:
                    kind = "游戏" if f.get("kind") == "game" else "客户端"
                    if not f.get("exists"):
                        state = "文件不存在"
                    elif f.get("locked"):
                        state = "已锁定"
                    elif not f.get("same", True):
                        state = "设置已变动"
                    else:
                        state = "未锁定"
                    it = QtWidgets.QListWidgetItem("%s      %s      %s" %
                                                   (f.get("name") or "?", kind, state))
                    if not f.get("locked"):
                        it.setForeground(QtGui.QColor(th["muted"]))
                    self.lock_list.addItem(it)

        # 用户不需要实时对局视图：任何阶段都只显示战绩矩阵
        self.live_body.hide()
        if self.subs.currentIndex() == 0:
            self.load_bp()
        # 停留在「客户端」页时顺便刷新自动踢人 / 自动操作运行状态（2 秒一次）
        try:
            if self.pages.currentWidget() is getattr(self, "page_client", None):
                if time.time() - getattr(self, "_ak_status_at", 0.0) > 2.0:
                    self._load_autokick_status()
                if time.time() - getattr(self, "_auto_status_at", 0.0) > 2.0:
                    self._load_auto_status()
        except Exception:
            pass

    def _c(self, key: str) -> str:
        th = getattr(self, "_theme", None) or "dark"
        return THEMES.get(th, THEMES["dark"]).get(key, "")

    def _apply_theme(self):
        global CURRENT_THEME
        CURRENT_THEME = self._theme
        c = THEMES.get(self._theme, THEMES["dark"])
        self.setStyleSheet(qss(self._font_family, self._theme))
        # 悬停提示（QToolTip）是独立顶层窗口，主窗口样式表管不到它，单独设到 QApplication 上
        try:
            _app = QtWidgets.QApplication.instance()
            if _app is not None:
                _app.setStyleSheet(
                    "QToolTip{background:%(card)s;color:%(text)s;border:1px solid %(border)s;"
                    "border-radius:8px;padding:6px 10px;font-size:12px;font-family:'%(ff)s';}"
                    % {"card": c["card"], "text": c["text"], "border": c["border"],
                       "ff": self._font_family})
        except Exception:
            pass
        # 主题切换时收起旧配色的提示气泡
        try:
            self._tip_filter.bubble.hide()
        except Exception:
            pass
        # 窗口描边 + 自绘标题栏（失焦时也保持主题配色，仅标题文字变淡）
        if hasattr(self, "_win_root"):
            self._win_root.setStyleSheet(
                "QFrame#winroot{background:%s;border:1px solid %s;}" %
                (c["bg"], c["border"]))
        if hasattr(self, "_title_bar"):
            self._title_bar.apply_theme(self._theme, self.isActiveWindow())
        # 侧栏/品牌/状态（用 #navframe 限定，避免背景/边框样式级联到内部控件）
        self._nav_frame.setStyleSheet("QFrame#navframe{background:%s;border-right:1px solid %s;}" %
                                      (c["nav"], c["nav_border"]))
        # 按钮显示当前模式（夜间=月亮 / 日间=太阳）
        t_ic, t_txt = self._theme_btn_spec()
        self.theme_btn.setText(t_txt)
        self.theme_btn.setIcon(icon(t_ic, 18, c["sub"]))
        self._refresh_nav_icons()
        if hasattr(self, "_nav_anim"):
            self._apply_nav_state()
        if hasattr(self, "bp_filter_btn"):
            self._refresh_filter_btn()
        if hasattr(self, "bp_kick_btn"):
            self._refresh_kick_btn()
        if hasattr(self, "ak_log"):
            self.ak_log.setStyleSheet("font-size:11px;color:%s;padding:2px 14px;" %
                                      self._c("sub"))
        if hasattr(self, "auto_log"):
            self.auto_log.setStyleSheet("font-size:11px;color:%s;padding:2px 14px;" %
                                        self._c("sub"))
        if hasattr(self, "auto_accept_sw"):
            self._refresh_auto_ui()
        self._refresh_dynamic_colors()

    def _refresh_nav_icons(self):
        c = THEMES.get(self._theme, THEMES["dark"])
        ic_map = {"game": "game", "hist": "list", "players": "people",
                  "client": "client", "software": "software", "lock": "lock"}
        for k, b in self.nav_btns.items():
            on = b.isChecked()
            b.setIcon(icon(ic_map.get(k, k), 20, c["accent"] if on else c["sub"]))
            b.setStyleSheet(self._nav_style(on))

    def _fix_combo_popups(self):
        """下拉列表的弹出层是独立顶层窗口，主窗口的样式表管不到它，
        会露出系统浅色底（白块），而且悬停/选中也没样式。这里单独处理。"""
        c = THEMES.get(self._theme, THEMES["dark"])
        card = QtGui.QColor(c["card"])
        for cb in self.findChildren(QtWidgets.QComboBox):
            try:
                view = cb.view()
                win = view.window()
                # 1) 容器窗口：调色板刷成卡片色，去掉白底
                pal = win.palette()
                for role in (QtGui.QPalette.Window, QtGui.QPalette.Base,
                             QtGui.QPalette.Button, QtGui.QPalette.AlternateBase):
                    pal.setColor(role, card)
                pal.setColor(QtGui.QPalette.WindowText, QtGui.QColor(c["text"]))
                pal.setColor(QtGui.QPalette.Text, QtGui.QColor(c["text"]))
                pal.setColor(QtGui.QPalette.Highlight, QtGui.QColor(c["sel_bg"]))
                pal.setColor(QtGui.QPalette.HighlightedText, QtGui.QColor(c["accent"]))
                win.setPalette(pal)
                win.setAutoFillBackground(True)
                # 2) 列表本体：样式直接挂在 view 上
                view.setStyleSheet(
                    "QAbstractItemView{background:%(card)s;color:%(text)s;border:0;"
                    "outline:0;padding:4px;selection-background-color:%(sel)s;"
                    "selection-color:%(accent)s;}"
                    "QAbstractItemView::item{padding:6px 10px;color:%(text)s;"
                    "border:1px solid transparent;border-radius:5px;}"
                    "QAbstractItemView::item:hover{background:%(hov)s;"
                    "border-top-color:%(hi)s;border-left-color:%(hi)s;"
                    "border-bottom-color:%(lo)s;border-right-color:%(lo)s;}"
                    "QAbstractItemView::item:selected{background:%(sel)s;"
                    "color:%(accent)s;border:1px solid %(accent)s;}"
                    % {"card": c["card"], "text": c["text"], "sel": c["sel_bg"],
                       "accent": c["accent"], "hov": c["btn_hover"],
                       "hi": c["hi"], "lo": c["lo"]})
            except Exception:
                pass

    def _refresh_dynamic_colors(self):
        c = THEMES.get(self._theme, THEMES["dark"])
        self._fix_combo_popups()
        # 锁定开关
        if hasattr(self, "lock_toggle"):
            self.on_toggle_style(self.lock_toggle.isChecked())
        # 状态文字
        if hasattr(self, "nav_status"):
            ok = bool(getattr(self, "_nav_status_ok", False))
            self.nav_status.setStyleSheet("color:%s;padding:6px 4px;" %
                                          (c["accent"] if ok else c["muted"]))
        if hasattr(self, "identity"):
            self.identity.setStyleSheet("font-size:13px;color:%s;" % c["sub"])
        if hasattr(self, "live_empty"):
            self.live_empty.setStyleSheet("color:%s;font-size:16px;padding:40px;" % c["muted"])
        # 详情区是内联样式，切主题后按新配色重画
        if getattr(self, "_detail_game", None):
            try:
                self._render_detail(self._detail_game)
            except Exception:
                pass
        if getattr(self, "_bp_data", None):
            self._bp_sig = None       # 强制按新配色重画战绩矩阵
            self.render_bp()
        # 战绩列表行也是内联配色，切主题后要重画
        if getattr(self, "_hist_games", None):
            self.render_matches()
        # 友方/敌方切换按钮是内联样式，切主题后要重刷
        if hasattr(self, "bp_side_btns"):
            self.on_bp_side(self._bp_side)

    def on_toggle_theme(self):
        self._theme = "dark" if self._theme == "light" else "light"
        self._apply_theme()
        self.post("/api/prefs", {"theme": self._theme})

    def on_toggle_style(self, on: bool):
        self.lock_toggle.setText("开" if on else "关")
        bg = self._c("accent") if on else self._c("scroll")
        self.lock_toggle.setStyleSheet(
            "QPushButton{background:%s;color:#fff;border:0;border-radius:13px;"
            "font-weight:600;}QPushButton:hover{background:%s;}"
            % (bg, _hover_bg(bg, self._theme)))

    def on_lock_toggle(self):
        on = self.lock_toggle.isChecked()
        self.on_toggle_style(on)
        path = "/api/lock/enable" if on else "/api/lock/disable"
        r = self.post(path, {}, "已锁定" if on else "已解锁")
        if not r or r.get("ok") is False:
            self.lock_toggle.blockSignals(True)
            self.lock_toggle.setChecked(not on)
            self.lock_toggle.blockSignals(False)
            self.on_toggle_style(not on)
        self.load_status()

    # ---------------- 个人资料 / 工具

    def load_profile(self):
        if self._profile_busy:
            return
        self._profile_busy = True
        self._api_async("/api/profile", self._on_profile)

    def _on_profile(self, d):
        self._profile_busy = False
        if not d or d.get("ok") is False:
            return
        self.pf_status.setText(d.get("statusMessage") or "")
        avail = d.get("availability") or "chat"
        idx = self.pf_avail.findData(avail)
        if idx >= 0:
            self.pf_avail.blockSignals(True)
            self.pf_avail.setCurrentIndex(idx)
            self.pf_avail.blockSignals(False)

    def on_save_status(self):
        self.post("/api/profile", {"statusMessage": self.pf_status.text()}, "签名已保存")

    def on_avail_changed(self):
        val = self.pf_avail.currentData()
        if val:
            self.post("/api/profile", {"availability": val}, "状态已更新")

    def _offer_elevate(self, text):
        """客户端是管理员进程时，普通权限改不了它：引导用户一键以管理员身份重启 Talon。"""
        if not self._confirm(
                "需要管理员权限",
                text + "\n\n是否以管理员身份重新启动 Talon？"
                       "（会弹出系统授权提示，重启后重新点一次即可）",
                ok_text="以管理员身份重启", cancel_text="取消"):
            return
        res = api("/api/elevate", "POST", {}) or {}
        if not res.get("ok"):
            self.toast.show_msg("提权失败：" + (res.get("error") or "已取消"))

    def on_fix_window(self):
        r = api("/api/lcu/fix-window", "POST", {}) or {}
        if r.get("ok"):
            sz = (r.get("size") or "").replace("x", "×")
            self.toast.show_msg(("已重置为 %s 并居中" % sz) if sz else "已修复")
        elif r.get("need_admin"):
            self._offer_elevate("客户端当前以管理员身份运行，普通权限无法调整它的窗口。")
        else:
            self.toast.show_msg("修复失败：" + (r.get("error") or "未知原因"))

    def on_restart_client(self):
        if not self._confirm("确认", "重启客户端会中断当前排队或对局，确定吗？",
                             ok_text="重启", cancel_text="取消"):
            return
        r = api("/api/lcu/restart", "POST", {}) or {}
        if r.get("ok"):
            self.toast.show_msg("正在重启客户端")
        elif r.get("need_admin"):
            self._offer_elevate("客户端当前以管理员身份运行，普通权限无法结束并重启它。")
        else:
            self.toast.show_msg("重启失败：" + (r.get("error") or "未知原因"))

    def _confirm(self, title, text, ok_text="确定", cancel_text="取消") -> bool:
        """自绘确认弹窗（替代系统 QMessageBox，保证字体与主题一致）。"""
        c = THEMES.get(self._theme, THEMES["dark"])
        dlg = _FramelessDialog(self, title, self._theme, closable=True)
        dlg.setFixedWidth(420)
        v = QtWidgets.QVBoxLayout()
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(16)
        dlg.body.addLayout(v)
        lb = QtWidgets.QLabel(text)
        lb.setWordWrap(True)
        lb.setStyleSheet("font-size:13px;color:%s;background:transparent;" % c["text"])
        v.addWidget(lb)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        cancel = QtWidgets.QPushButton(cancel_text)
        cancel.setObjectName("ghost")
        cancel.clicked.connect(dlg.reject)
        ok = QtWidgets.QPushButton(ok_text)
        ok.setObjectName("primary")
        ok.clicked.connect(dlg.accept)
        ok.setDefault(True)
        row.addWidget(cancel)
        row.addWidget(ok)
        v.addLayout(row)
        return dlg.exec_() == QtWidgets.QDialog.Accepted

    # ---------------- 战绩矩阵

    def on_bp_side(self, key):
        self._bp_side = key
        c = THEMES.get(self._theme, THEMES["dark"])
        for k, b in self.bp_side_btns.items():
            on = (k == key)
            b.setChecked(on)
            b.setStyleSheet(
                "QPushButton{background:%s;color:%s;border:1px solid %s;border-radius:8px;}"
                "QPushButton:hover{background:%s;}" %
                (c["accent"] if on else c["btn"],
                 "#ffffff" if on else c["text"],
                 c["accent"] if on else c["btn_border"],
                 c["accent_hi"] if on else c["btn_hover"]))
        self.render_bp()

    def load_bp(self):
        # 后台拉取：界面线程不等网络，切页/轮询都不卡
        if self._bp_busy:
            return
        self._bp_busy = True
        self._api_async("/api/lcu/pregame", self._on_bp_data)

    def _on_bp_data(self, d):
        self._bp_busy = False
        if not d or d.get("ok") is False:
            reason = (d or {}).get("reason") or ""
            # 客户端没开（client_not_running / no_token）才清空；只是两局之间的空档要保留上一局
            down = reason in ("client_not_running", "no_token") or "客户端" in reason
            if not self._bp_data or down:
                # 客户端没开 / 从来没有数据 → 空状态
                self.bp_scroll.hide()
                self.live_empty.show()
                self._bp_data = None
                self._bp_sig = None
                self._bp_stale = False
            else:
                # 两局之间的空档：继续显示上一局，等新队友出现再替换
                self.bp_scroll.show()
                self.live_empty.hide()
                if not self._bp_stale:
                    self._bp_stale = True
                    self.bp_title.setText(self._bp_title_text(self._bp_data))
            return
        gid = d.get("gameId")
        self._bp_stale = False
        self._bp_data = d
        if not hasattr(self, "_bp_gid") or self._bp_gid != gid:
            self._bp_gid = gid
            self._bp_sig = None
            self.on_bp_side("my")     # 内部会 render_bp
        else:
            self.render_bp()

    def _bp_title_text(self, d):
        if getattr(self, "_bp_stale", False):
            return "上一局 · 近期战绩"
        return "%s · 近期战绩" % PHASE.get((d or {}).get("phase") or "", "战绩")

    def _bp_avatar_pix(self, p, d):
        """玩家卡头像：锁定后固定英雄原画人物头像；选人预选显示英雄图标；否则召唤师头像。"""
        pix = None
        cid = p.get("championId") or 0
        if cid and p.get("locked"):
            sp = self.icons.pixmap(p.get("championSplash") or "", 120)
            if sp is not None:
                pix = _splash_face(sp, 46)
        if pix is None and cid and (d.get("phase") == "ChampSelect" or p.get("locked")):
            pix = self.icons.pixmap(p.get("championIcon") or "", 46)
        if pix is None:
            pix = self.icons.pixmap(p.get("profileIconPath") or "", 46)
        return pix

    def _bp_champ_text(self, p):
        if not p.get("champion"):
            return "", ""
        return ("%s · %s" % (p.get("champion"), "已锁定" if p.get("locked") else "选择中"),
                self._c("accent") if p.get("locked") else self._c("sub"))

    # ---------------- 模式筛选

    _MODE_FILTER_ORDER = ("单双排位", "灵活排位", "匹配模式", "极地大乱斗",
                          "海克斯大乱斗", "斗魂竞技场", "无限火力", "训练模式")

    def _mode_filter_labels(self):
        """筛选浮层里列出的模式：常用模式固定顺序 + 数据里出现的其它模式。"""
        found = set()
        d = getattr(self, "_bp_data", None) or {}
        for key in ("myTeam", "theirTeam"):
            for p in d.get(key) or []:
                for g in p.get("games") or []:
                    lb = g.get("modeLabel") or g.get("mode") or ""
                    if lb:
                        found.add(lb)
        found |= set(getattr(self, "_hide_modes", ()) or ())
        labels = [x for x in self._MODE_FILTER_ORDER]
        labels += sorted(found - set(labels))
        return labels

    def _refresh_filter_btn(self):
        btn = getattr(self, "bp_filter_btn", None)
        if btn is None:
            return
        c = THEMES.get(self._theme, THEMES["dark"])
        hidden = getattr(self, "_hide_modes", set()) or set()
        n = len(hidden)
        active = n > 0
        btn.setText(("筛选 · 隐藏 %d" % n) if active else "筛选")
        btn.setIcon(icon("filter", 13, c["accent"] if active else c["sub"]))
        btn.setToolTip(("已隐藏：" + "、".join(sorted(hidden))) if active else "按模式筛选战绩")
        btn.setStyleSheet(
            "QPushButton{background:transparent;color:%s;border:1px solid %s;border-radius:6px;"
            "padding:3px 9px;font-size:12px;}"
            "QPushButton:hover{border-color:%s;color:%s;}"
            % ((c["accent"] if active else c["sub"]),
               (c["accent"] if active else c["border"]), c["accent"], c["accent"]))

    # ---------------- 房间自动踢人（开关在筛选旁，详细设置在客户端页）

    _AK_TIERS = (("IRON", "黑铁"), ("BRONZE", "青铜"), ("SILVER", "白银"), ("GOLD", "黄金"),
                 ("PLATINUM", "铂金"), ("EMERALD", "翡翠"), ("DIAMOND", "钻石"),
                 ("MASTER", "超凡大师"), ("GRANDMASTER", "傲世宗师"), ("CHALLENGER", "最强王者"))
    _AK_DIVS = (("IV", "IV"), ("III", "III"), ("II", "II"), ("I", "I"))

    def _refresh_kick_btn(self):
        btn = getattr(self, "bp_kick_btn", None)
        if btn is None:
            return
        c = THEMES.get(self._theme, THEMES["dark"])
        ak = getattr(self, "_autokick", None) or {}
        on = bool(ak.get("enabled"))
        btn.setChecked(on)
        btn.setText("自动踢人 · 开" if on else "自动踢人")
        btn.setStyleSheet(
            "QPushButton{background:transparent;color:%s;border:1px solid %s;border-radius:6px;"
            "padding:3px 9px;font-size:12px;}"
            "QPushButton:hover{border-color:%s;color:%s;}"
            % ((c["accent"] if on else c["sub"]),
               (c["accent"] if on else c["border"]), c["accent"], c["accent"]))

    def on_toggle_autokick(self):
        ak = getattr(self, "_autokick", None)
        if ak is None:
            return
        ak["enabled"] = not bool(ak.get("enabled"))
        self._save_autokick()
        if ak["enabled"]:
            self.toast.show_msg("自动踢人已开启（仅自己是房主时生效）")
        else:
            self.toast.show_msg("自动踢人已关闭")

    def _save_autokick(self):
        """保存自动踢人配置到后端 prefs，并刷新界面。"""
        ak = getattr(self, "_autokick", None) or {}
        self.post("/api/prefs", {"autoKick": {
            "enabled": bool(ak.get("enabled")),
            "tier": ak.get("tier") or "EMERALD",
            "division": ak.get("division") or "III",
            "queue": ak.get("queue") or "solo",
            "whitelist": list(ak.get("whitelist") or []),
        }})
        self._refresh_kick_btn()
        self._refresh_autokick_ui()
        self._load_autokick_status()

    def _on_autokick_changed(self):
        ak = getattr(self, "_autokick", None)
        if ak is None or not hasattr(self, "ak_tier"):
            return
        ak["tier"] = self.ak_tier.currentData() or "EMERALD"
        ak["division"] = self.ak_div.currentData() or "III"
        ak["queue"] = self.ak_queue.currentData() or "solo"
        self._save_autokick()

    def _on_ak_add(self):
        ak = getattr(self, "_autokick", None)
        if ak is None or not hasattr(self, "ak_input"):
            return
        s = self.ak_input.text().strip()
        if not s:
            return
        wl = list(ak.get("whitelist") or [])
        if s.lower() not in {x.lower() for x in wl}:
            wl.append(s)
            ak["whitelist"] = wl[:200]
            self._save_autokick()
        self.ak_input.clear()

    def _on_ak_remove(self):
        ak = getattr(self, "_autokick", None)
        if ak is None or not hasattr(self, "ak_list"):
            return
        sel = {it.text() for it in self.ak_list.selectedItems()}
        if not sel:
            return
        ak["whitelist"] = [x for x in (ak.get("whitelist") or []) if x not in sel]
        self._save_autokick()

    def _refresh_autokick_ui(self):
        """把 _autokick 配置同步到客户端页的控件（不触发保存信号）。"""
        ak = getattr(self, "_autokick", None) or {}
        if not hasattr(self, "ak_tier"):
            return
        for w in (self.ak_tier, self.ak_div, self.ak_queue):
            w.blockSignals(True)
        i = self.ak_tier.findData(ak.get("tier") or "EMERALD")
        if i >= 0:
            self.ak_tier.setCurrentIndex(i)
        i = self.ak_div.findData(ak.get("division") or "III")
        if i >= 0:
            self.ak_div.setCurrentIndex(i)
        i = self.ak_queue.findData(ak.get("queue") or "solo")
        if i >= 0:
            self.ak_queue.setCurrentIndex(i)
        for w in (self.ak_tier, self.ak_div, self.ak_queue):
            w.blockSignals(False)
        # 大师及以上没有小段
        self.ak_div.setEnabled((ak.get("tier") or "") not in
                               ("MASTER", "GRANDMASTER", "CHALLENGER"))
        self.ak_list.clear()
        for x in (ak.get("whitelist") or []):
            self.ak_list.addItem(x)
        self.ak_switch_lb.setText("已开启" if ak.get("enabled") else "已关闭")
        self.ak_switch_lb.setStyleSheet(
            "font-size:12px;font-weight:600;color:%s;" %
            (self._c("accent") if ak.get("enabled") else self._c("sub")))

    def _load_autokick_status(self):
        if getattr(self, "_ak_status_busy", False):
            return
        self._ak_status_busy = True
        self._api_async("/api/autokick", self._on_autokick_status)

    def _on_autokick_status(self, d):
        self._ak_status_busy = False
        if not d or d.get("ok") is False:
            return
        self._ak_status_at = time.time()
        if not hasattr(self, "ak_state_lb"):
            return
        c = THEMES.get(self._theme, THEMES["dark"])
        if not (getattr(self, "_autokick", None) or {}).get("enabled"):
            txt, col = "未开启", c["sub"]
        elif not d.get("in_lobby"):
            txt, col = "已开启 · 当前不在房间", c["sub"]
        elif d.get("leader"):
            txt, col = "已开启 · 正在生效（你是房主）", c["accent"]
        else:
            txt, col = "已开启 · 你不是房主，不会生效", c["sub"]
        self.ak_state_lb.setText(txt)
        self.ak_state_lb.setStyleSheet("font-size:12px;font-weight:600;color:%s;" % col)
        log = d.get("log") or []
        if log:
            lines = []
            for e in log[:5]:
                t = time.strftime("%H:%M", time.localtime(e.get("at") or 0))
                tier = TIERS.get(e.get("tier") or "", e.get("tier") or "")
                div = "" if (e.get("tier") or "") in ("MASTER", "GRANDMASTER", "CHALLENGER") \
                    else (e.get("division") or "")
                res = "已踢出" if e.get("ok") else ("失败(%s)" % (e.get("code") or "?"))
                hist = "历史·" if e.get("hist") else ""
                lines.append("%s  %s  %s%s%s  %s" % (t, res, hist, tier, div, e.get("name") or ""))
            self.ak_log.setText("\n".join(lines))
        else:
            self.ak_log.setText("还没有踢人记录")

    # ---------------- 自动操作（接受对局 / 预选 / 禁用 / 倒计时锁定）

    @staticmethod
    def _auto_num(v, default):
        try:
            return round(float(v), 2)
        except (TypeError, ValueError):
            return float(default)

    @staticmethod
    def _auto_ids(v):
        out = []
        if isinstance(v, list):
            for x in v:
                try:
                    i = int(x)
                except (TypeError, ValueError):
                    continue
                if i > 0 and i not in out:
                    out.append(i)
        return out[:20]

    def _auto_switch_style(self, btn, on):
        bg = self._c("accent") if on else self._c("scroll")
        btn.setChecked(bool(on))
        btn.setText("开" if on else "关")
        btn.setStyleSheet(
            "QPushButton{background:%s;color:#fff;border:0;border-radius:13px;"
            "font-weight:600;padding:0;min-height:0;font-size:12px;}"
            "QPushButton:hover{background:%s;}"
            % (bg, _hover_bg(bg, self._theme)))

    def _collect_auto(self):
        aa = getattr(self, "_auto", None)
        if aa is None or not hasattr(self, "auto_accept_sw"):
            return aa
        aa["acceptEnabled"] = self.auto_accept_sw.isChecked()
        aa["acceptDelay"] = float(self.auto_accept_delay.currentData() or 0)
        aa["pickEnabled"] = self.auto_pick_sw.isChecked()
        aa["pickDelay"] = float(self.auto_pick_delay.currentData() or 0)
        aa["lockEnabled"] = self.auto_lock_sw.isChecked()
        aa["lockBefore"] = float(self.auto_lock_before.currentData() or 2.0)
        aa["banEnabled"] = self.auto_ban_sw.isChecked()
        aa["banDelay"] = float(self.auto_ban_delay.currentData() or 0)
        aa["honorEnabled"] = self.auto_honor_sw.isChecked()
        aa["honorPositions"] = [k for k, cb in self.auto_honor_pos.items()
                                if cb.isChecked()]
        aa["playAgainEnabled"] = self.auto_playagain_sw.isChecked()
        aa["playAgainDelay"] = float(self.auto_playagain_delay.currentData() or 0)
        aa["streamerBypass"] = self.auto_streamer_sw.isChecked()
        return aa

    def _save_auto(self):
        aa = self._collect_auto()
        if aa is None:
            return
        self.post("/api/prefs", {"autoActions": {
            "acceptEnabled": bool(aa.get("acceptEnabled")),
            "acceptDelay": float(aa.get("acceptDelay") or 0),
            "pickEnabled": bool(aa.get("pickEnabled")),
            "pickDelay": float(aa.get("pickDelay") or 0),
            "pickChampions": list(aa.get("pickChampions") or []),
            "lockEnabled": bool(aa.get("lockEnabled")),
            "lockBefore": float(aa.get("lockBefore") or 2.0),
            "banEnabled": bool(aa.get("banEnabled")),
            "banDelay": float(aa.get("banDelay") or 0),
            "banChampions": list(aa.get("banChampions") or []),
            "honorEnabled": bool(aa.get("honorEnabled")),
            "honorPositions": list(aa.get("honorPositions") or []),
            "playAgainEnabled": bool(aa.get("playAgainEnabled")),
            "playAgainDelay": float(aa.get("playAgainDelay") or 0),
            "streamerBypass": bool(aa.get("streamerBypass")),
        }})
        self._refresh_auto_ui()
        self._load_auto_status()

    def _on_auto_changed(self, *_):
        self._save_auto()

    def _on_streamer_switch(self, *_):
        """主播模式战绩补全：关闭立即生效；开启需先阅读风险声明 5 秒并确认。"""
        aa = getattr(self, "_auto", None)
        if aa is None or not hasattr(self, "auto_streamer_sw"):
            return
        sw = self.auto_streamer_sw
        was_on = bool(aa.get("streamerBypass"))
        if was_on and not sw.isChecked():
            # 关闭不需要声明
            self._save_auto()
            return
        if not was_on and sw.isChecked():
            dlg = StreamerRiskDialog(self, self._theme,
                                     getattr(self, "_font_family", None))
            if dlg.exec_() == QtWidgets.QDialog.Accepted:
                self._save_auto()
            else:
                sw.setChecked(False)
                self._refresh_auto_ui()
            return
        self._refresh_auto_ui()

    def _auto_list_style(self, lst):
        """列表去掉整行方框高亮/选中底色，只保留容器边框（高亮改由行内头像圆环负责）。"""
        c = THEMES.get(self._theme, THEMES["dark"])
        lst.setStyleSheet(
            "QListWidget{background:%s;border:1px solid %s;border-radius:8px;"
            "outline:0;padding:2px;}"
            "QListWidget::item{background:transparent;border:0;padding:0;margin:0;}"
            "QListWidget::item:hover{background:transparent;}"
            "QListWidget::item:selected{background:transparent;border:0;}"
            % (c["list"], c["border"]))

    def _sync_auto_list_sel(self, kind):
        lst = self.auto_pick_list if kind == "pick" else self.auto_ban_list
        cur = lst.currentRow()
        for i in range(lst.count()):
            it = lst.item(i)
            w = lst.itemWidget(it)
            if w is not None and hasattr(w, "set_selected"):
                w.set_selected(i == cur)

    def _fill_auto_list(self, kind):
        lst = self.auto_pick_list if kind == "pick" else self.auto_ban_list
        self._auto_list_style(lst)
        key = "pickChampions" if kind == "pick" else "banChampions"
        ids = list((getattr(self, "_auto", None) or {}).get(key) or [])
        cur = lst.currentRow()
        names = getattr(self, "_champ_names", {}) or {}
        icons = getattr(self, "icons", None)
        lst.blockSignals(True)
        lst.clear()
        for i, cid in enumerate(ids, 1):
            nm = names.get(cid) or ("英雄 %d" % cid)
            pix = None
            if icons is not None:
                raw = icons.pixmap(
                    f"/lol-game-data/assets/v1/champion-icons/{cid}.png", 26)
                if raw is not None:
                    pix = _round_pixmap(raw, 26)
            it = QtWidgets.QListWidgetItem()
            it.setData(Qt.UserRole, cid)
            it.setSizeHint(QtCore.QSize(120, 34))
            lst.addItem(it)
            row = _AutoChampRow(i - 1, "%d. %s" % (i, nm), pix)
            row.clicked.connect(lambda r, l=lst: l.setCurrentRow(r))
            lst.setItemWidget(it, row)
        if 0 <= cur < lst.count():
            lst.setCurrentRow(cur)
        elif lst.count():
            lst.setCurrentRow(0)
        lst.blockSignals(False)
        self._sync_auto_list_sel(kind)

    def _refresh_auto_ui(self):
        """把 _auto 配置同步到客户端页控件（不触发保存信号）。"""
        aa = getattr(self, "_auto", None) or {}
        if not hasattr(self, "auto_accept_sw"):
            return
        self._auto_switch_style(self.auto_accept_sw, aa.get("acceptEnabled"))
        self._auto_switch_style(self.auto_honor_sw, aa.get("honorEnabled"))
        self._auto_switch_style(self.auto_pick_sw, aa.get("pickEnabled"))
        self._auto_switch_style(self.auto_lock_sw, aa.get("lockEnabled"))
        self._auto_switch_style(self.auto_ban_sw, aa.get("banEnabled"))
        self._auto_switch_style(self.auto_playagain_sw, aa.get("playAgainEnabled"))
        self._auto_switch_style(self.auto_streamer_sw, aa.get("streamerBypass"))
        hp = set(aa.get("honorPositions") or [])
        for key, cb in (getattr(self, "auto_honor_pos", None) or {}).items():
            cb.blockSignals(True)
            cb.setChecked(key in hp)
            cb.blockSignals(False)
        for cb, key, dft in ((self.auto_accept_delay, "acceptDelay", 1.0),
                             (self.auto_pick_delay, "pickDelay", 1.0),
                             (self.auto_lock_before, "lockBefore", 2.0),
                             (self.auto_ban_delay, "banDelay", 1.0),
                             (self.auto_playagain_delay, "playAgainDelay", 3.0)):
            cb.blockSignals(True)
            val = float(aa.get(key) if aa.get(key) is not None else dft)
            i = cb.findData(val)
            if i < 0:
                cb.addItem("%g 秒" % val, val)
                i = cb.count() - 1
            cb.setCurrentIndex(i)
            cb.blockSignals(False)
        self._fill_auto_list("pick")
        self._fill_auto_list("ban")

    def _on_auto_pick_champs(self, kind):
        """打开英雄图标选择弹窗，确定后写回预选 / 禁用列表。"""
        aa = getattr(self, "_auto", None)
        if aa is None or not hasattr(self, "auto_pick_list"):
            return
        champs = list(getattr(self, "_champ_rows", None) or [])
        if not champs:
            if getattr(self, "_champ_names", None):
                champs = [{"id": cid, "name": nm, "title": "", "alias": ""}
                          for cid, nm in self._champ_names.items()]
            else:
                self._load_champions()
                self.toast.show_msg("英雄列表还没加载好，请稍后再试")
                return
        champs.sort(key=lambda r: ((r.get("title") or r.get("name") or ""), int(r.get("id") or 0)))
        key = "pickChampions" if kind == "pick" else "banChampions"
        if kind == "pick":
            title = "选择预选英雄"
            subtitle = ("选中的英雄会按顺序用于自动预选（只预选不锁定）；"
                        "点击图标选中 / 取消，点「确定」生效。"
                        "仅适配召唤师峡谷，大乱斗 / 海克斯大乱斗等模式不生效。")
        else:
            title = "选择禁用英雄"
            subtitle = ("选中的英雄会按顺序用于自动禁用（ban）；"
                        "点击图标选中 / 取消，点「确定」生效。"
                        "仅适配召唤师峡谷，大乱斗 / 海克斯大乱斗等模式不生效。")
        dlg = ChampPickerDialog(self, title, subtitle, champs,
                                list(aa.get(key) or []), self.icons, self._theme,
                                font_family=getattr(self, "_font_family", None))
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            aa[key] = dlg.selected_ids()
            self._save_auto()
        else:
            # 取消也可能已经下载了一批图标，刷新一下列表图标
            self._fill_auto_list("pick")
            self._fill_auto_list("ban")

    def _on_auto_remove(self, kind):
        aa = getattr(self, "_auto", None)
        if aa is None or not hasattr(self, "auto_pick_list"):
            return
        lst = self.auto_pick_list if kind == "pick" else self.auto_ban_list
        key = "pickChampions" if kind == "pick" else "banChampions"
        it = lst.currentItem()
        if it is None:
            return
        cid = it.data(Qt.UserRole)
        ids = [x for x in (aa.get(key) or []) if x != cid]
        if ids != list(aa.get(key) or []):
            aa[key] = ids
            self._save_auto()

    def _on_auto_move(self, kind, delta):
        aa = getattr(self, "_auto", None)
        if aa is None or not hasattr(self, "auto_pick_list"):
            return
        lst = self.auto_pick_list if kind == "pick" else self.auto_ban_list
        key = "pickChampions" if kind == "pick" else "banChampions"
        row = lst.currentRow()
        ids = list(aa.get(key) or [])
        j = row + delta
        if row < 0 or j < 0 or j >= len(ids):
            return
        ids[row], ids[j] = ids[j], ids[row]
        aa[key] = ids
        self._save_auto()
        lst.setCurrentRow(j)

    def _load_champions(self):
        if getattr(self, "_champ_busy", False):
            return
        self._champ_busy = True
        self._api_async("/api/champions", self._on_champions)

    def _on_champions(self, d):
        self._champ_busy = False
        if not d or d.get("ok") is False:
            return
        rows = []
        names, alias = {}, {}
        for r in d.get("champions") or []:
            try:
                cid = int(r.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if cid <= 0 or cid >= 60000:
                continue
            if str(r.get("alias") or "").lower().startswith("jade_"):
                continue
            # 国服客户端 name 是称号（疾风剑豪），title 才是常用名（亚索），优先显示常用名
            nm = (r.get("title") or r.get("name") or str(cid)).strip()
            full = (r.get("name") or "").strip()
            rows.append({"id": cid, "name": full or nm, "title": nm,
                         "alias": (r.get("alias") or "").strip()})
            names[cid] = nm
            for key in (nm, full, r.get("alias") or ""):
                key = str(key).strip().lower()
                if key:
                    alias[key] = cid
        if names:
            self._champ_names = names
            self._champ_alias = alias
            self._champ_rows = rows
            if hasattr(self, "auto_pick_list"):
                self._fill_auto_list("pick")
                self._fill_auto_list("ban")

    def _load_auto_status(self):
        if getattr(self, "_auto_status_busy", False):
            return
        self._auto_status_busy = True
        self._api_async("/api/autoactions", self._on_auto_status)

    def _on_auto_status(self, d):
        self._auto_status_busy = False
        if not d or d.get("ok") is False:
            return
        self._auto_status_at = time.time()
        if not hasattr(self, "auto_state_lb"):
            return
        # 英雄头像异步下载完成后，刷新列表里的图标
        if self.icons.version != getattr(self, "_auto_icon_ver", -1):
            self._auto_icon_ver = self.icons.version
            self._fill_auto_list("pick")
            self._fill_auto_list("ban")
        c = THEMES.get(self._theme, THEMES["dark"])
        aa = getattr(self, "_auto", None) or {}
        st = d.get("state") or {}
        phase = d.get("phase") or ""
        on_any = any(bool(aa.get(k)) for k in ("acceptEnabled", "pickEnabled",
                                               "lockEnabled", "banEnabled",
                                               "honorEnabled", "playAgainEnabled",
                                               "streamerBypass"))
        if not on_any:
            self.auto_state_lb.setText("全部关闭")
            self.auto_state_lb.setStyleSheet("font-size:12px;font-weight:600;color:%s;" %
                                             c["sub"])
        else:
            ph = PHASE.get(phase, "空闲") if phase else "空闲"
            active = bool(d.get("active")) and phase in (
                "ReadyCheck", "ChampSelect", "PreEndOfGame", "WaitingForStats", "EndOfGame")
            head = "当前阶段：%s%s" % (ph, " · 生效中" if active else "")
            parts = []
            if aa.get("acceptEnabled"):
                parts.append("接受：" + (st.get("accept") or "等待匹配确认"))
            if aa.get("honorEnabled"):
                parts.append("点赞：" + (st.get("honor") or "等待对局结束"))
            if aa.get("pickEnabled"):
                parts.append("预选：" + (st.get("pick") or "等待进入选人"))
            if aa.get("banEnabled"):
                parts.append("禁用：" + (st.get("ban") or "等待进入选人"))
            if aa.get("lockEnabled"):
                parts.append("锁定：" + (st.get("lock") or "等待进入选人"))
            if aa.get("playAgainEnabled"):
                parts.append("回房：" + (st.get("playAgain") or "等待对局结束"))
            if aa.get("streamerBypass"):
                parts.append("主播补全：" + (st.get("streamer") or "开启（实验性）"))
            self.auto_state_lb.setText(head + ("\n" + "    ".join(parts) if parts else ""))
            self.auto_state_lb.setStyleSheet(
                "font-size:12px;font-weight:600;color:%s;" %
                (c["accent"] if active else c["sub"]))
        log = d.get("log") or []
        if log:
            lines = []
            for e in log[:6]:
                t = time.strftime("%H:%M:%S", time.localtime(e.get("at") or 0))
                mark = "✓" if e.get("ok") else "✗"
                lines.append("%s  %s %s" % (t, mark, e.get("text") or ""))
            self.auto_log.setText("\n".join(lines))
        else:
            self.auto_log.setText("还没有自动操作记录")

    def _open_mode_filter(self):
        c = THEMES.get(self._theme, THEMES["dark"])
        pop = ModeFilterPopup(self, self._mode_filter_labels(), self._hide_modes, c,
                              self._on_modes_changed)
        pop.setAttribute(Qt.WA_DeleteOnClose, True)
        pop.adjustSize()
        btn = self.bp_filter_btn
        gp = btn.mapToGlobal(QtCore.QPoint(btn.width(), btn.height() + 4))
        x = gp.x() - pop.width()
        y = gp.y()
        scr = _screen_avail_at(gp)
        x = max(scr.left() + 4, x)
        if y + pop.height() > scr.bottom() + 1:
            y = btn.mapToGlobal(QtCore.QPoint(0, -pop.height() - 4)).y()
        if y < scr.top() + 4:
            y = scr.top() + 4
        pop.move(x, y)
        pop.show()

    def _on_modes_changed(self, hidden):
        hidden = set(hidden or ())
        if hidden == getattr(self, "_hide_modes", set()):
            return
        self._hide_modes = hidden
        self.post("/api/prefs", {"hideModes": sorted(hidden)})
        self._refresh_filter_btn()
        self._bp_sig = None
        self.render_bp()

    def _bp_player_sig(self, p):
        if p is None:
            return None
        return (p.get("puuid"), p.get("name"), p.get("tag"), p.get("kda10"), p.get("ratio"),
                p.get("level"), p.get("xpPercent"), p.get("loading"),
                p.get("position"), p.get("streamerHidden"), p.get("isBot"),
                tuple(s.get("id") for s in (p.get("spells") or [])),
                json.dumps(p.get("ranks") or {}, sort_keys=True),
                tuple((g.get("gameId"), g.get("queueId"), g.get("win"), g.get("position"),
                       tuple(s.get("id") for s in (g.get("spells") or [])))
                      for g in (p.get("games") or [])))

    def _bp_layout_sig(self, d, team):
        return (d.get("gameId"), self._bp_side, d.get("phase"),
                self._bp_fit_n(), self._bp_cell_h(), self._bp_compact_players(),
                tuple(sorted(getattr(self, "_hide_modes", ()) or ())))

    def _bp_struct_sig(self, d, team):
        """决定控件结构/内容的签名：变了才重建（新对局、有人进出、战绩刷新）。"""
        return (self._bp_layout_sig(d, team),
                tuple(self._bp_player_sig(p) for p in team))

    # 战绩小格尺寸：每列最多固定显示 10 场（不滚动）；窗口很矮时少放几行、格子不缩到放不下文字
    _BP_ROWS = 10
    _BP_CELL_MIN = 46
    _BP_CELL_MAX = 62
    _BP_CELL_GAP = 4

    def _bp_viewport_h(self) -> int:
        """战绩滚动区域当前可见高度（不靠滚动条，内容必须完全放得下）。"""
        sc = getattr(self, "bp_scroll", None)
        h = 0
        if sc is not None:
            try:
                h = sc.viewport().height()
            except RuntimeError:
                h = 0
        if h < 200:
            # 还没显示/布局时按窗口高度估算（去掉标题栏和页边距）
            h = max(300, self.height() - 46)
        return h

    def _bp_overhead(self) -> int:
        """矩阵卡片里除战绩格子之外的固定高度（卡片边距、标题行、底部按钮、列头）。"""
        try:
            card, cols = self.bp_card, self._bp_cols_w
            if card.height() > 150 and cols is not None and cols.height() > 100:
                v = card.height() - cols.height()
                # 只接受正常布局稳定后的值（刚缩放时列高还没跟上会偏大，退回下面的估算值）
                if 100 <= v <= 132:
                    return v + 36      # 卡片级开销 + 列头/列内边距（多留 3px 余量）
        except Exception:
            pass
        try:
            title_h = max(self.bp_title.sizeHint().height(),
                          self.bp_kick_btn.sizeHint().height(),
                          self.bp_filter_btn.sizeHint().height())
            foot_h = max([b.sizeHint().height() for b in self.bp_side_btns.values()] or [30])
            return 18 + 12 + title_h + 4 + foot_h + 36
        except Exception:
            return 150

    def _bp_card_overhead(self) -> int:
        """矩阵卡片里除「玩家卡/战绩列」那一行之外的固定高度（卡片边距、标题行、底部按钮）。"""
        return max(60, self._bp_overhead() - 38)

    def _bp_compact_players(self) -> bool:
        """窗口较矮、5 张玩家卡按正常尺寸放不下时改用紧凑卡（保证整个矩阵不滚动）。"""
        mh_h = self._bp_viewport_h() - self._bp_card_overhead()
        # 正常卡片最小高度约 116，间距 6，另留 20 余量；放不下就切紧凑卡
        return mh_h < 5 * 118 + 4 * 6 + 20

    def _bp_avail_h(self) -> int:
        """战绩列里可用于放格子的高度（已扣掉卡片其它固定部分与列头）。"""
        return max(self._BP_CELL_MIN, self._bp_viewport_h() - self._bp_overhead())

    def _bp_fit_n(self) -> int:
        """一列显示几场：默认固定 10 场；窗口太矮时减少到刚好放得下（保证不出现滚动条）。"""
        avail = self._bp_avail_h()
        n = self._BP_ROWS
        while n > 1 and (avail - self._BP_CELL_GAP * (n - 1)) // n < self._BP_CELL_MIN:
            n -= 1
        return max(1, n)

    def _bp_cell_h(self) -> int:
        """每条战绩格子的高度：按当前可见高度均分，限制在 [46, 62]。"""
        n = self._bp_fit_n()
        avail = self._bp_avail_h()
        h = (avail - self._BP_CELL_GAP * (n - 1)) // n
        return max(self._BP_CELL_MIN, min(self._BP_CELL_MAX, int(h)))

    def _bp_live_sig_of(self, team):
        return tuple((p.get("championId"), p.get("locked"), p.get("champion")) if p else None
                     for p in team)

    def _bp_apply_live(self, team, d):
        """只更新会实时变的头像/英雄文字，不重建控件（选人换英雄、锁定时不闪不卡）。"""
        cards = getattr(self, "_bp_cards", None) or []
        for idx, p in enumerate(team[:5]):
            card = cards[idx] if idx < len(cards) else None
            if card is None or p is None:
                continue
            pix = self._bp_avatar_pix(p, d)
            card["avatar"].set_data(pix, p.get("level") or 0, p.get("xpPercent") or 0)
            txt, col = self._bp_champ_text(p)
            lb = card.get("champ_lb")
            if lb is not None:
                lb.setText(txt)
                lb.setVisible(bool(txt))
                if txt:
                    lb.setStyleSheet("font-size:11px;background:transparent;color:%s;" % col)

    def render_bp(self):
        d = self._bp_data
        if not d:
            return
        team = list(d.get("myTeam") if self._bp_side == "my" else d.get("theirTeam") or [])
        team = team[:5]
        # 固定留 5 个位置，不足的用空占位（Seraphine 风格）
        while len(team) < 5:
            team.append(None)
        if self.bp_scroll.isHidden():
            self.bp_scroll.show()
        if not self.live_empty.isHidden():
            self.live_empty.hide()
        self.bp_title.setText(self._bp_title_text(d))
        lsig = self._bp_layout_sig(d, team)
        psigs = tuple(self._bp_player_sig(p) for p in team)
        ssig = (lsig, psigs)
        live = self._bp_live_sig_of(team)
        if ssig == getattr(self, "_bp_sig", None):
            if live != getattr(self, "_bp_live_sig", None):
                self._bp_live_sig = live
                self._bp_apply_live(team, d)
            return
        # 布局没变、槽位齐全时只替换数据变了的槽位（谁的数据到了只重画谁）；否则整块重建
        same_layout = (lsig == getattr(self, "_bp_lsig", None)
                       and getattr(self, "_bp_psigs", None) is not None
                       and self.bp_players.count() == 5 and self.bp_cols.count() == 5)
        self._bp_sig = ssig
        self._bp_live_sig = live
        # 重建期间鼠标底下的控件会被替换：收起提示气泡并静默一会儿，避免提示反复弹出
        try:
            self._tip_filter.hide_now()
            self._tip_quiet_until = time.time() + 1.2
        except Exception:
            pass
        # 胜/负格子的配色只算一次，所有战绩格共用
        _cw, _cl = self._c("win"), self._c("lose")
        cell_colors = {
            "win": _cw, "lose": _cl,
            "win_hover": _hover_bg(_cw, self._theme),
            "lose_hover": _hover_bg(_cl, self._theme),
            "hi": self._c("hi"), "lo": self._c("lo"),
            "text": self._c("text"), "sub": self._c("sub"),
            # 重开局：低饱和中性灰 + 随主题变化的文字色（和输赢色区分开，不刺眼）
            "remake": self._c("remake"),
            "remake_hover": self._c("remake_hover"),
            "remake_hi": self._c("remake_hi"),
            "remake_text": self._c("remake_text"),
            "remake_sub": self._c("remake_sub"),
        }
        compact = self._bp_compact_players()
        cell_h = self._bp_cell_h()
        if not same_layout:
            self._bp_cards = [None] * 5
            self._bp_slot_cells = [[] for _ in range(5)]
            self._bp_slot_icons = [[] for _ in range(5)]
            while self.bp_players.count():
                it = self.bp_players.takeAt(0)
                if it.widget():
                    it.widget().deleteLater()
            while self.bp_cols.count():
                it = self.bp_cols.takeAt(0)
                if it.widget():
                    it.widget().deleteLater()
            for idx in range(5):
                lw, rw = self._bp_build_slot(idx, team[idx], d, compact, cell_h, cell_colors)
                self.bp_players.addWidget(lw)
                self.bp_cols.addWidget(rw, 1)
            self._bp_lsig = lsig
            self._bp_psigs = psigs
        else:
            old = self._bp_psigs
            for idx in range(5):
                if old[idx] == psigs[idx]:
                    continue
                lw, rw = self._bp_build_slot(idx, team[idx], d, compact, cell_h, cell_colors)
                it = self.bp_players.takeAt(idx)
                if it and it.widget():
                    it.widget().deleteLater()
                self.bp_players.insertWidget(idx, lw)
                it = self.bp_cols.takeAt(idx)
                if it and it.widget():
                    it.widget().deleteLater()
                self.bp_cols.insertWidget(idx, rw, 1)
            self._bp_psigs = psigs
        self._bp_icon_labels = [x for lst in self._bp_slot_icons for x in lst]
        self._bp_cells = [x for lst in self._bp_slot_cells for x in lst]
        if not same_layout:
            # 布局刚变化时尺寸要等这一轮事件循环才稳定：马上再校一次，免得 1 秒后突然又重建一下
            QtCore.QTimer.singleShot(0, self._bp_after_layout)

    def _bp_after_layout(self):
        try:
            if self._bp_data:
                self.render_bp()
        except RuntimeError:
            pass

    def _bp_build_slot(self, idx, p, d, compact, cell_h, cell_colors):
        """构建第 idx 个位置（左边玩家卡 + 右边战绩列），返回 (左控件, 右控件)。"""
        self._bp_slot_cells[idx] = []
        self._bp_slot_icons[idx] = []
        if p is None:
            # 左侧灰色空位（和真实卡片一样可伸展，房间缺人时高度也对齐）
            empty = QtWidgets.QFrame()
            empty.setObjectName("card")
            empty.setMinimumHeight(58 if compact else 104)
            empty.setStyleSheet("QFrame#card{background:%s;border:1px dashed %s;border-radius:8px;}" %
                                (self._c("list"), self._c("border")))
            self._bp_cards[idx] = None
            # 右侧空列：占位保持 5 列对齐
            ew = QtWidgets.QFrame()
            ew.setObjectName("bpcol")
            ew.setStyleSheet(
                "QFrame#bpcol{background:transparent;border:1px dashed %s;"
                "border-radius:10px;}" % self._c("border"))
            return empty, ew

        icons = self._bp_slot_icons[idx]   # (控件, 图标url, 尺寸, 是否裁圆)：图标下载完就地换图
        # ---- 左侧玩家卡：头像 + 可点击 ID + KDA + 双队列段位 ----
        # 整卡不做选中/悬停高亮，只有 ID 可点（看战绩点右边列表就行）
        pf = QtWidgets.QFrame()
        pf.setObjectName("card")
        pf.setStyleSheet("QFrame#card{background:%s;border:1px solid %s;}" %
                         (self._c("card"), self._c("border")))
        pl = QtWidgets.QVBoxLayout(pf)
        pl.setContentsMargins(*((6, 4, 6, 4) if compact else (8, 7, 8, 7)))
        pl.setSpacing(2 if compact else 4)
        top = QtWidgets.QHBoxLayout()
        top.setSpacing(5 if compact else 8)
        # 头像右下角等级圆标（恢复经典样式：经验环 + 等级小圆）
        av = AvatarBadge(self._bp_avatar_pix(p, d), p.get("level") or 0,
                         p.get("xpPercent") or 0, 36 if compact else 46, badge=True)
        top.addWidget(av)
        info = QtWidgets.QVBoxLayout()
        info.setSpacing(1)
        shidden = bool(p.get("streamerHidden"))
        if shidden:
            pname = "已隐藏（主播模式）"
        elif not p.get("name") and p.get("isBot"):
            pname = "人机"
        else:
            pname = p.get("name") or ("加载中…" if p.get("loading") else "…")
        ptag = p.get("tag") or ""
        ppuuid = p.get("puuid") or ""
        full_id = pname + (("#" + ptag) if ptag else "")
        idrow = QtWidgets.QHBoxLayout()
        idrow.setSpacing(3)
        # 整个 ID（名字#tag）作为一个可点击链接：本人用强调色，其它人普通色，悬停高亮
        nm = LinkLabel(_elide(full_id, 118, 12 if compact else 13, True),
                       12 if compact else 13, True)
        nm.set_colors(self._c("accent") if p.get("isMe") else self._c("text"),
                      self._c("accent_hi"))
        if shidden:
            nm.setToolTip("对方已开启主播模式，身份与战绩已隐藏")
            nm.clicked.connect(lambda: self.toast.show_msg("对方已开启主播模式，身份与战绩已隐藏"))
        else:
            nm.setToolTip(full_id + " · 点击查看资料")
            nm.clicked.connect(lambda n=pname, t=ptag, pu=ppuuid: self.open_profile(n, t, pu))
        idrow.addWidget(nm)
        idrow.addStretch(1)
        info.addLayout(idrow)
        krow = QtWidgets.QHBoxLayout()
        krow.setSpacing(3)
        krow.addSpacing(5)          # KDA 往右挪一点，别贴着头像
        # 近 10 把峡谷（匹配/排位）平均 KDA，例如 2.4；只显示数字，悬停说明算法
        k10 = p.get("kda10") or ""
        kda = QtWidgets.QLabel(k10 or "—")
        kda.setToolTip("近十场峡谷 (K+A)/D" if k10 else "近十场没有峡谷对局")
        kda.setStyleSheet("color:%s;font-size:%dpx;font-weight:600;background:transparent;"
                          % (self._c("sub"), 11 if compact else 12))
        krow.addWidget(kda)
        krow.addStretch(1)
        # 这一把的分路图标 + 两个召唤师技能（空间有限只放图标，悬停看名称）
        _isz = 13 if compact else 16
        pos = (p.get("position") or "").lower()
        if pos:
            rp = role_pixmap(pos, _isz)
            if rp is not None:
                rl = QtWidgets.QLabel()
                rl.setPixmap(rp)
                rl.setFixedSize(_isz, _isz)
                rl.setToolTip("分路：%s" % POS.get(pos, "补位"))
                krow.addWidget(rl)
        for sp in (p.get("spells") or [])[:2]:
            sicon = sp.get("icon") or ""
            sl = QtWidgets.QLabel()
            sl.setFixedSize(_isz, _isz)
            spix = self.icons.pixmap(sicon, _isz) if sicon else None
            if spix is not None:
                sl.setPixmap(spix.scaled(_isz, _isz, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            sl.setToolTip(sp.get("name") or "召唤师技能")
            icons.append((sl, sicon, _isz, False))
            krow.addWidget(sl)
        info.addLayout(krow)
        clb = QtWidgets.QLabel()
        ctxt, ccol = self._bp_champ_text(p)
        clb.setText(ctxt)
        if not ctxt:
            clb.setVisible(False)      # 没有英雄文字时先隐藏再加入布局（避免加入后再触发布局）
        clb.setStyleSheet("font-size:%dpx;background:transparent;color:%s;"
                          % (10 if compact else 11, ccol or self._c("sub")))
        info.addWidget(clb)
        top.addLayout(info, 1)
        pl.addLayout(top)

        ranks = p.get("ranks") or {}
        _rh = 14 if compact else 20
        _rf = 10 if compact else 12
        for rlabel, rkey in (("单双", "solo"), ("灵活", "flex")):
            rk = ranks.get(rkey) or {}
            tier = rk.get("tier") or ""
            name = TIERS.get(tier, "")
            div = DIVS.get(rk.get("division"), "")
            if tier in ("MASTER", "GRANDMASTER", "CHALLENGER"):
                text = name + " %dLP" % (rk.get("lp") or 0)
            else:
                text = name + div + " %d" % (rk.get("lp") or 0) if name else "未定级"
            rowr = QtWidgets.QHBoxLayout()
            rowr.setSpacing(4 if compact else 5)
            # 标签在前：单双 [图标] 璀璨钻石IV 50
            lb = QtWidgets.QLabel(rlabel)
            lb.setStyleSheet("color:%s;font-size:%dpx;" % (self._c("sub"), _rf))
            rowr.addWidget(lb)
            badge = QtWidgets.QLabel()
            rp = rank_pixmap(tier, _rh)
            if rp:
                badge.setPixmap(rp)
                badge.setFixedSize(rp.width(), _rh)
            else:
                badge.setFixedSize(_rh, _rh)
            rowr.addWidget(badge)
            rl = QtWidgets.QLabel(text)
            rl.setStyleSheet("color:%s;font-size:%dpx;" % (rank_color(tier), _rf))
            rowr.addWidget(rl)
            rowr.addStretch(1)
            pl.addLayout(rowr)
        self._bp_cards[idx] = {"avatar": av, "champ_lb": clb}

        # ---- 一列战绩：独立外框 + 顶部玩家名 + 战绩条 ----
        cw = QtWidgets.QFrame()
        cw.setObjectName("bpcol")
        cw.setStyleSheet(
            "QFrame#bpcol{background:%s;border:1px solid %s;border-radius:10px;}"
            "QFrame#bpcol:hover{border-color:%s;}"
            % (self._c("list"), self._c("line"), self._c("accent")))
        col = QtWidgets.QVBoxLayout(cw)
        col.setContentsMargins(6, 7, 6, 7)
        col.setSpacing(4)
        hname = p.get("name") or "…"
        htag = p.get("tag") or ""
        hid = hname + (("#" + htag) if htag else "")
        head = LinkLabel(_elide(hid, 118, 12, True), 12, True, Qt.AlignCenter)
        head.set_colors(self._c("text"), self._c("accent_hi"))
        head.setToolTip(hid)
        if shidden:
            head.setToolTip("对方已开启主播模式，身份与战绩已隐藏")
            head.clicked.connect(lambda: self.toast.show_msg("对方已开启主播模式，身份与战绩已隐藏"))
        else:
            head.clicked.connect(lambda n=hname, t=htag, pu=ppuuid: self.open_profile(n, t, pu))
        col.addWidget(head)
        # 战绩铺满整列：先按模式筛选，再按当前高度算能放几条，有多少放多少
        hide = getattr(self, "_hide_modes", None) or set()
        raw_games = p.get("games") or []
        games = [g for g in raw_games
                 if (g.get("modeLabel") or g.get("mode") or "其他") not in hide]
        hidden_n = len(raw_games) - len(games)
        shown = games[:self._bp_fit_n()]
        cells = self._bp_slot_cells[idx]
        for g in shown:
            gid_s = str(g.get("gameId") or "")
            gpos = (g.get("position") or "").lower()
            if gpos not in ("top", "jungle", "middle", "bottom", "utility"):
                gpos = ""
            gspells = [s for s in (g.get("spells") or []) if s.get("icon")][:2]
            tip_parts = [g.get("champion") or ""]
            if gpos:
                tip_parts.append(POS.get(gpos, "补位"))
            snames = [s.get("name") for s in gspells if s.get("name")]
            if snames:
                tip_parts.append("/".join(snames))
            icon_url = g.get("championIcon") or ""
            cpix = self.icons.pixmap(icon_url, 32)
            if cpix is not None:
                # 裁成圆形，避免显示不全
                cpix = _round_pixmap(cpix, 32)
            rp = role_pixmap(gpos, 15) if gpos else None
            spell_pixs, spell_icons = [], []
            for sp in gspells:
                sicon = sp.get("icon") or ""
                spix = self.icons.pixmap(sicon, 15)
                spell_icons.append(sicon)
                if spix is not None:
                    spell_pixs.append(spix.scaled(15, 15, Qt.KeepAspectRatio,
                                                  Qt.SmoothTransformation))
            created = g.get("created") or 0
            try:
                date_s = datetime.datetime.fromtimestamp(created / 1000).strftime("%m/%d") \
                    if created > 1e12 else ""
            except Exception:
                date_s = ""
            cell = _BpGameCell(
                ("remake" if g.get("remake") else ("win" if g.get("win") else "lose")),
                cpix, date_s,
                g.get("modeLabel") or g.get("mode") or "",
                "%s/%s/%s" % (g.get("kills"), g.get("deaths"), g.get("assists")),
                rp, spell_pixs, cell_h, cell_colors,
                getattr(self, "_font_family", ""),
                "点击查看这局（%s）的详细战绩" % " · ".join([x for x in tip_parts if x]))
            cell.clicked.connect(lambda gid=gid_s, n=hname, t=htag, pu=ppuuid:
                                 self.open_profile(n, t, pu, gid))
            cells.append((cell, icon_url, spell_icons))
            col.addWidget(cell, 0)
        # 主播模式隐藏玩家：没有身份也就查不到战绩，给一个明确占位
        if shidden and not raw_games:
            shint = QtWidgets.QLabel("已开启主播模式\n战绩不可见")
            shint.setAlignment(Qt.AlignCenter)
            shint.setWordWrap(True)
            shint.setStyleSheet("color:%s;font-size:%dpx;background:transparent;padding:14px 4px;"
                                % (self._c("muted"), 11))
            col.addWidget(shint)
        # 被模式筛选隐藏掉的场次给个说明：否则整列空着 / 只剩一两场时看不出原因
        if hidden_n > 0 and len(shown) < self._bp_fit_n():
            hf = ClickFrame()
            hf.setCursor(Qt.PointingHandCursor)
            hf.setToolTip("点击调整模式筛选")
            hf.setStyleSheet("QFrame{background:transparent;border:0;}")
            hf.clicked.connect(self._open_mode_filter)
            hl = QtWidgets.QVBoxLayout(hf)
            hl.setContentsMargins(0, 0, 0, 0)
            if not shown:
                htxt = "最近 %d 场均为已隐藏模式\n点这里调整筛选" % len(raw_games)
                hpad = "14px 4px"
            else:
                htxt = "另有 %d 场已隐藏模式" % hidden_n
                hpad = "3px 0 0"
            hint = QtWidgets.QLabel(htxt)
            hint.setAlignment(Qt.AlignCenter)
            hint.setWordWrap(True)
            hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            hint.setStyleSheet("color:%s;font-size:%dpx;background:transparent;padding:%s;"
                               % (self._c("muted"), 11 if not shown else 10, hpad))
            hl.addWidget(hint)
            col.addWidget(hf)
        # 战绩不够就空着，贴顶排列
        col.addStretch(1)
        return pf, cw

    # ---------------- 实时对局

    def load_live(self):
        st = api("/api/status")
        phase = ((st or {}).get("identity") or {}).get("phase") or ""
        if phase != "InProgress":
            self.live_body.hide()
            self.load_bp()
            return
        d = api("/api/live")
        if not d or d.get("ok") is False:
            self.live_body.hide()
            self.load_bp()
            return
        self.bp_scroll.hide()
        self.live_empty.hide()
        self.live_body.show()
        self.live_time.setText(d.get("gameTime") or "0:00")
        self.live_mode.setText("%s · %s" %
                               (MODES.get(d.get("gameMode"), d.get("gameMode") or ""),
                                d.get("mapName") or ""))
        teams = d.get("teams") or {}
        self.live_score.setText("%s : %s" %
                                ((teams.get("ORDER") or {}).get("kills", 0),
                                 (teams.get("CHAOS") or {}).get("kills", 0)))
        self.live_timers.setText("  |  ".join("%s %s" % (t.get("label"), t.get("next"))
                                               for t in (d.get("timers") or [])))
        self._fill_team(self.team_blue, d.get("order") or [], d.get("me"))
        self._fill_team(self.team_red, d.get("chaos") or [], d.get("me"))
        self.live_events.clear()
        for e in (d.get("events") or []):
            self.live_events.addItem("%s  %s" % (e.get("at"), e.get("text")))

    def _fill_team(self, tbl, players, me):
        tbl.setRowCount(0)
        for p in players:
            r = tbl.rowCount()
            tbl.insertRow(r)
            name = "%s  %s/%s/%s · %s刀" % (p.get("champion") or "", p.get("kills"),
                                            p.get("deaths"), p.get("assists"), p.get("cs"))
            it = QtWidgets.QTableWidgetItem(name)
            if p.get("name") and p.get("name") == me:
                it.setForeground(QtGui.QColor("#e5486f"))
            tbl.setItem(r, 0, it)
            tbl.setItem(r, 1, QtWidgets.QTableWidgetItem(
                "Lv%s%s" % (p.get("level"), " · 复活%s" % p.get("respawn") if p.get("isDead") else "")))

    # ---------------- 战绩

    def load_me(self):
        if self._me_busy:
            return
        self._me_busy = True
        self._api_async("/api/lcu/me", self._on_me)

    def _on_me(self, me):
        self._me_busy = False
        if not me or me.get("ok") is False:
            self._set_status("未连接客户端")
            return
        self._set_status("")
        self._render_profile(me.get("profile") or {})
        if not self._hist_games:
            self.load_matches(True)

    def _set_more_state(self, has_more: bool, has_any: bool = None):
        """加载更多按钮：还有更多→显示按钮；已加载完→只显示一行淡字；列表为空→都隐藏。"""
        btn = getattr(self, "more_btn", None)
        end = getattr(self, "more_end", None)
        if btn is None:
            return
        if has_any is None:
            has_any = bool(self._hist_games)
        btn.setEnabled(bool(has_more))
        btn.setText("加载更多")
        btn.setVisible(bool(has_more))
        if end is not None:
            end.setVisible(bool(has_any and not has_more))

    def load_matches(self, reset=True):
        if self._matches_busy:
            return
        self._matches_busy = True
        pref = (api("/api/prefs") or {}).get("prefs") or {}
        count = int(pref.get("matchCount") or 20)
        off = 0 if reset else len(self._hist_games)

        def done(d):
            self._matches_busy = False
            if not d or d.get("ok") is False:
                return
            games = d.get("games") or []
            if reset:
                self._hist_games = list(games)
                self._set_more_state(len(games) >= count, bool(self._hist_games))
                self._hist_offset = len(self._hist_games)
                self.render_matches()
                return
            have = {g.get("gameId") for g in self._hist_games}
            fresh = [g for g in games if g.get("gameId") not in have]
            if not fresh:
                # 没有新对局（或客户端只给最近 20 场）→ 明确提示，不再重复追加
                self._set_more_state(False, bool(self._hist_games))
                self.toast.show_msg("没有更多战绩了")
                return
            self._hist_games = self._hist_games + fresh
            self._set_more_state(len(fresh) >= count, bool(self._hist_games))
            self._hist_offset = len(self._hist_games)
            # 增量追加：只把符合当前筛选的新对局加到列表末尾，
            # 不重建整个列表、不把滚动条拉回顶部，用户停在原地继续往下看
            queue = self.f_queue.currentData()
            added = [g for g in fresh
                     if not queue or queue == "all" or str(g.get("queueId")) == queue]
            for g in added:
                self._add_match_row(g)
            self._update_hist_summary()

        if getattr(self, "_search_mode", False):
            # 正在看别人的战绩：加载更多要接着查这个人，不能混进自己的战绩
            q = self.player_search.text().strip()
            pu = getattr(self, "_detail_puuid", "") or ""
            url = "/api/lcu/search?q=%s&count=%d&offset=%d" % (
                urllib.parse.quote(q), count, off)
            if pu:
                url += "&puuid=" + urllib.parse.quote(pu)
        else:
            url = "/api/lcu/matches?count=%d&offset=%d" % (count, off)
        self._api_async(url, done)

    def on_hist_filter(self):
        self.render_matches()

    def _filtered_hist_games(self):
        games = self._hist_games
        queue = self.f_queue.currentData()
        if queue and queue != "all":
            games = [g for g in games if str(g.get("queueId")) == queue]
        return games

    def _update_hist_summary(self, games=None):
        if games is None:
            games = self._filtered_hist_games()
        wins = sum(1 for g in games if g.get("win"))
        rate = round(wins / len(games) * 100) if games else 0
        self.hist_sum.setText("%d 场 · %d 胜 %d 负 · 胜率 %d%%" %
                              (len(games), wins, len(games) - wins, rate))

    def render_matches(self, keep_scroll=False):
        games = self._filtered_hist_games()
        self._update_hist_summary(games)
        sb = self.match_list.verticalScrollBar()
        pos = sb.value() if keep_scroll else 0
        self.match_list.clear()
        for g in games:
            self._add_match_row(g)
        if keep_scroll:
            sb.setValue(pos)
            QtCore.QTimer.singleShot(0, lambda p=pos: self._restore_match_scroll(p))

    def _restore_match_scroll(self, pos):
        try:
            sb = self.match_list.verticalScrollBar()
            if sb is not None:
                sb.setValue(min(int(pos), sb.maximum()))
        except RuntimeError:
            pass

    def _add_match_row(self, g):
        # 横向卡片（参考 Seraphine）：圆形英雄头像+等级角标 | 模式+英雄 | KDA/时长 | 日期
        row = QtWidgets.QFrame()
        row.setObjectName("matchrow")
        win = bool(g.get("win"))
        remake = bool(g.get("remake"))
        if remake:
            # 重开局：低饱和中性灰卡片，不显示输赢颜色（随主题适配）
            base, hov, edge = self._c("remake"), self._c("remake_hover"), self._c("remake_hi")
            fg, sub_c = self._c("remake_text"), self._c("remake_sub")
            bhi = blo = self._c("remake_hi")
        else:
            base = self._c("win") if win else self._c("lose")
            hov = _hover_bg(base, self._theme)
            qc = QtGui.QColor(base)
            edge = (qc.lighter(118) if self._theme == "dark" else qc.darker(110)).name()
            fg, sub_c = self._c("text"), self._c("sub")
            bhi, blo = self._c("hi"), self._c("lo")
        row.setStyleSheet(
            "QFrame#matchrow{background:%s;border:1px solid %s;"
            "border-radius:10px;}"
            "QFrame#matchrow:hover{background:%s;border-top-color:%s;"
            "border-left-color:%s;border-bottom-color:%s;border-right-color:%s;}"
            % (base, edge, hov, bhi, bhi, blo, blo))
        rl = QtWidgets.QHBoxLayout(row)
        rl.setContentsMargins(8, 5, 10, 5)
        rl.setSpacing(9)
        # 英雄头像：圆形 + 右下角等级角标
        cpix = self.icons.pixmap(g.get("championIcon") or "", 40)
        ch = ChampAvatar(cpix, g.get("level") or 0, 40)
        rl.addWidget(ch, 0, Qt.AlignVCenter)
        # 模式 + 英雄名
        info = QtWidgets.QVBoxLayout()
        info.setSpacing(1)
        mlabel = g.get("modeLabel") or MODES.get(g.get("mode"), g.get("mode") or "")
        if remake:
            mlabel = "重开 · " + mlabel if mlabel else "重开"
        mm = QtWidgets.QLabel(mlabel)
        mm.setStyleSheet("font-size:12px;font-weight:600;background:transparent;"
                         "color:%s;" % fg)
        cn = QtWidgets.QLabel(g.get("champion") or "")
        cn.setStyleSheet("font-size:10px;color:%s;background:transparent;" % sub_c)
        info.addWidget(mm)
        info.addWidget(cn)
        rl.addLayout(info, 1)
        # KDA + 时长
        kv = QtWidgets.QVBoxLayout()
        kv.setSpacing(1)
        kda = QtWidgets.QLabel("%s/%s/%s" %
                               (g.get("kills"), g.get("deaths"), g.get("assists")))
        kda.setStyleSheet("font-size:12px;font-weight:700;background:transparent;"
                          "color:%s;" % fg)
        kda.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cs = QtWidgets.QLabel(_dur_text(g.get("duration")))
        cs.setStyleSheet("font-size:10px;color:%s;background:transparent;" % sub_c)
        cs.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        kv.addWidget(kda)
        kv.addWidget(cs)
        rl.addLayout(kv)
        # 日期时间
        created = g.get("created") or 0
        try:
            dt = datetime.datetime.fromtimestamp(created / 1000) \
                if created > 1e12 else None
            dtxt = dt.strftime("%m/%d\n%H:%M") if dt else ""
        except Exception:
            dtxt = ""
        dl = QtWidgets.QLabel(dtxt)
        dl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        dl.setStyleSheet("font-size:10px;color:%s;background:transparent;" % sub_c)
        rl.addWidget(dl)
        it = QtWidgets.QListWidgetItem(self.match_list)
        it.setSizeHint(QtCore.QSize(row.sizeHint().width(), 56))
        it.setData(Qt.UserRole, str(g.get("gameId")))
        self.match_list.setItemWidget(it, row)

    # ---------------- 详情区

    _DCOLS = (("player", 168), ("role", 30), ("rune", 26), ("spell", 46), ("kda", 68),
              ("cs", 44), ("gold", 52), ("dmg", 56), ("items", 158))

    def _clear_detail(self):
        _drop_layout(self.detail_area)
        self._rune_rows.clear()

    def _slot(self, itm, size, c):
        """装备/技能格子：有图就画图并挂说明，没图留一个空格子。"""
        lb = QtWidgets.QLabel()
        lb.setFixedSize(size, size)
        lb.setAlignment(Qt.AlignCenter)
        ic = itm.get("icon") if isinstance(itm, dict) else None
        if ic:
            pix = self.icons.pixmap(ic, size)
            if pix:
                lb.setPixmap(_square_pixmap(pix, size, 4))
                tip = (itm.get("name") or "").strip() or "装备"
                desc = (itm.get("desc") or "").strip()
                if desc:
                    tip += "\n" + (desc[:160] + ("…" if len(desc) > 160 else ""))
                lb.setToolTip(tip)
                return lb
        lb.setStyleSheet("background:transparent;border:1px solid %s;"
                         "border-radius:4px;" % c["border"])
        return lb

    def _col_label(self, text, width, c, align=Qt.AlignLeft):
        lb = QtWidgets.QLabel(text)
        lb.setFixedWidth(width)
        lb.setAlignment(align | Qt.AlignVCenter)
        lb.setStyleSheet("font-size:10px;color:%s;" % c["muted"])
        return lb

    def _col_header(self, c):
        w = QtWidgets.QWidget()
        w.setFixedHeight(18)
        h = QtWidgets.QHBoxLayout(w)
        h.setContentsMargins(4, 0, 4, 0)
        h.setSpacing(6)
        # 所有列的表头都居中，和列内内容保持一致
        for key, txt in (("player", "玩家"), ("role", "分路"), ("rune", "符文"),
                         ("spell", "技能"), ("kda", "KDA"), ("cs", "补刀"),
                         ("gold", "金币"), ("dmg", "伤害"), ("items", "装备")):
            h.addWidget(self._col_label(txt, dict(self._DCOLS)[key], c, Qt.AlignHCenter))
        return w

    def _player_row(self, pl, c, is_me=False, mypuuid=None):
        w = QtWidgets.QFrame()
        w.setObjectName("prow")
        w.setFixedHeight(38)
        base = c["sel_bg"] if is_me else "transparent"
        w.setStyleSheet(
            "QFrame#prow{background:%s;border:1px solid transparent;border-radius:6px;}"
            "QFrame#prow:hover{background:%s;border-top-color:%s;border-left-color:%s;"
            "border-bottom-color:%s;border-right-color:%s;}"
            % (base, c["sel_bg"] if is_me else c["hover_veil"],
               c["hi"], c["hi"], c["lo"], c["lo"]))
        h = QtWidgets.QHBoxLayout(w)
        h.setContentsMargins(4, 2, 4, 2)
        h.setSpacing(6)

        # 玩家：[等级] 英雄头像（圆角方，整张立绘）+ 名字 / 英雄
        pc = QtWidgets.QWidget()
        pc.setObjectName("pcell")
        pc.setStyleSheet("QWidget#pcell{background:transparent;}")
        pc.setFixedWidth(dict(self._DCOLS)["player"])
        ph = QtWidgets.QHBoxLayout(pc)
        ph.setContentsMargins(0, 0, 0, 0)
        ph.setSpacing(6)
        # 等级数字放在英雄图标前面，不带 Lv
        lv = QtWidgets.QLabel(str(pl.get("level") or 0))
        lv.setFixedWidth(17)
        lv.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lv.setStyleSheet("font-size:13px;font-weight:600;color:%s;" % c["sub"])
        ph.addWidget(lv, 0, Qt.AlignVCenter)
        cid = pl.get("championId") or 0
        pix = self.icons.pixmap(
            f"/lol-game-data/assets/v1/champion-icons/{cid}.png", 30) if cid else None
        ch = QtWidgets.QLabel()
        ch.setFixedSize(30, 30)
        if pix:
            ch.setPixmap(_square_pixmap(pix, 30, 7))
        else:
            ch.setText("?")
            ch.setAlignment(Qt.AlignCenter)
            ch.setStyleSheet("color:%s;" % c["sub"])
        ph.addWidget(ch, 0, Qt.AlignVCenter)
        tx = QtWidgets.QVBoxLayout()
        tx.setSpacing(0)
        dname = pl.get("name") or "…"
        dtag = pl.get("tag") or ""
        did = dname + (("#" + dtag) if dtag else "")
        nm = LinkLabel(_elide(did, 104, 11, True), 11, True)
        nm.set_colors(c["accent"] if is_me else c["text"], c["accent_hi"])
        nm.setToolTip(did)
        nm.clicked.connect(lambda n=dname, t=dtag, pu=(pl.get("puuid") or ""):
                           self.open_profile(n, t, pu))
        tx.addWidget(nm)
        sub = QtWidgets.QLabel(_elide(pl.get("champion") or "", 92, 10))
        sub.setStyleSheet("font-size:10px;color:%s;background:transparent;" % c["sub"])
        tx.addWidget(sub)
        ph.addLayout(tx, 1)
        h.addWidget(pc)

        # 分路：官方分路图标（大乱斗/斗魂等没有分路的显示 —）
        dpos = (pl.get("position") or "").lower()
        rl = QtWidgets.QLabel()
        rl.setFixedSize(30, 26)
        rl.setAlignment(Qt.AlignCenter)
        rpix = role_pixmap(dpos, 18) if dpos in POS else None
        if rpix is not None:
            rl.setPixmap(rpix)
            rl.setToolTip("分路：%s" % POS.get(dpos, "补位"))
        else:
            rl.setText("—")
            rl.setStyleSheet("font-size:11px;color:%s;background:transparent;" % c["muted"])
        h.addWidget(rl)

        # 符文：基石图标，鼠标移上去看整套符文
        perks = [x for x in (pl.get("perks") or []) if x]
        rw = QtWidgets.QLabel()
        rw.setFixedSize(26, 26)
        rw.setAlignment(Qt.AlignCenter)
        if perks:
            rp = self.icons.pixmap(perks[0].get("icon") or "", 24)
            if rp:
                rw.setPixmap(_round_pixmap(rp, 24))
            rw.setCursor(Qt.PointingHandCursor)
            self._rune_rows[rw] = pl
            rw.installEventFilter(self)
        else:
            rw.setText("—")
            rw.setStyleSheet("font-size:11px;color:%s;" % c["muted"])
        h.addWidget(rw)

        # 召唤师技能
        spw = QtWidgets.QWidget()
        spw.setObjectName("scell")
        spw.setStyleSheet("QWidget#scell{background:transparent;}")
        spw.setFixedWidth(46)
        sph = QtWidgets.QHBoxLayout(spw)
        sph.setContentsMargins(0, 0, 0, 0)
        sph.setSpacing(3)
        for sp in (pl.get("spells") or [])[:2]:
            sph.addWidget(self._slot(sp, 20, c))
        h.addWidget(spw)

        # KDA
        kda = QtWidgets.QLabel("%s/%s/%s" % (pl.get("kills"), pl.get("deaths"),
                                             pl.get("assists")))
        kda.setFixedWidth(68)
        kda.setAlignment(Qt.AlignCenter)
        kda.setStyleSheet("font-size:11px;font-weight:600;color:%s;" %
                          (c["accent"] if is_me else c["text"]))
        h.addWidget(kda)

        # 补刀 / 金币 / 伤害（居中，和表头对齐）
        for wd, txt, col in ((44, str(pl.get("cs") or 0), c["text"]),
                             (52, _fmt_k(pl.get("gold")), c["sub"]),
                             (56, _fmt_k(pl.get("damage")), c["sub"])):
            lb = QtWidgets.QLabel(txt)
            lb.setFixedWidth(wd)
            lb.setAlignment(Qt.AlignCenter)
            lb.setStyleSheet("font-size:11px;color:%s;" % col)
            h.addWidget(lb)

        # 装备：固定 7 格（6 件 + 饰品），空格子也留位
        iw = QtWidgets.QWidget()
        iw.setObjectName("icell")
        iw.setStyleSheet("QWidget#icell{background:transparent;}")
        iw.setFixedWidth(158)
        ih = QtWidgets.QHBoxLayout(iw)
        ih.setContentsMargins(0, 0, 0, 0)
        ih.setSpacing(2)
        items = list(pl.get("items") or [])
        items = (items + [None] * 7)[:7]
        for idx, itm in enumerate(items):
            if idx == 6:
                ih.addSpacing(5)
            ih.addWidget(self._slot(itm, 20, c))
        h.addWidget(iw)
        return w

    def _stat_tiles(self, game, players, c):
        """详情顶部的数据卡片：KDA/参团/补刀/金币/伤害/承伤/视野。"""
        myteam = None
        myp = game.get("myPuuid")
        for pl in players:
            if myp and pl.get("puuid") == myp:
                myteam = pl.get("team")
                break
        team_kills = sum(int(p.get("kills") or 0) for p in players
                         if p.get("team") == myteam) if myteam else 0
        k = int(game.get("kills") or 0)
        a = int(game.get("assists") or 0)
        part = round((k + a) / team_kills * 100) if team_kills else 0
        d = int(game.get("deaths") or 0)
        ratio = (k + a) / d if d else float(k + a)
        tiles = (("KDA", "%d / %d / %d" % (k, d, a), "%.2f" % ratio),
                 ("参团率", "%d%%" % part, "团队 %d 击杀" % team_kills),
                 ("补刀", str(game.get("cs") or 0), _dur_text(game.get("duration"))),
                 ("金币", _fmt_k(game.get("gold")), "经济"),
                 ("伤害", _fmt_k(game.get("damage")), "对英雄"),
                 ("承伤", _fmt_k(game.get("taken")), "被击"),
                 ("视野", str(game.get("vision") or 0), "眼 %s" % (game.get("wards") or 0)))
        box = QtWidgets.QFrame()
        box.setObjectName("tiles")
        box.setStyleSheet("QFrame#tiles{background:transparent;border:0;}")
        h = QtWidgets.QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        for name, val, sub in tiles:
            t = QtWidgets.QFrame()
            t.setObjectName("tile")
            t.setStyleSheet("QFrame#tile{background:%s;border:1px solid %s;"
                            "border-radius:8px;}" % (c["head"], c["border"]))
            tv = QtWidgets.QVBoxLayout(t)
            tv.setContentsMargins(10, 7, 10, 8)
            tv.setSpacing(0)
            lb = QtWidgets.QLabel(name)
            lb.setStyleSheet("font-size:10px;color:%s;" % c["muted"])
            tv.addWidget(lb)
            vv = QtWidgets.QLabel(val)
            vv.setStyleSheet("font-size:14px;font-weight:700;color:%s;" % c["title"])
            tv.addWidget(vv)
            ss = QtWidgets.QLabel(sub)
            ss.setStyleSheet("font-size:9px;color:%s;" % c["sub"])
            tv.addWidget(ss)
            h.addWidget(t, 1)
        return box

    def _team_block(self, title, members, c, mine=False, mypuuid=None):
        box = QtWidgets.QFrame()
        box.setObjectName("tblock")
        box.setStyleSheet("QFrame#tblock{background:%s;border:1px solid %s;"
                          "border-radius:9px;}" % (c["alt"], c["border"]))
        v = QtWidgets.QVBoxLayout(box)
        v.setContentsMargins(10, 7, 10, 8)
        v.setSpacing(3)
        kills = sum(int(p.get("kills") or 0) for p in members)
        gold = sum(int(p.get("gold") or 0) for p in members)
        head = QtWidgets.QHBoxLayout()
        t = QtWidgets.QLabel("%s%s" % (title, " · 我方" if mine else ""))
        t.setStyleSheet("font-size:12px;font-weight:700;color:%s;" %
                        (c["accent"] if mine else c["sub"]))
        head.addWidget(t)
        head.addStretch(1)
        kk = QtWidgets.QLabel("%d 击杀 · 团队金币 %s" % (kills, _fmt_k(gold)))
        kk.setStyleSheet("font-size:10px;color:%s;" % c["muted"])
        head.addWidget(kk)
        v.addLayout(head)
        v.addWidget(self._col_header(c))
        for pl in members:
            is_me = bool(mypuuid) and pl.get("puuid") == mypuuid
            v.addWidget(self._player_row(pl, c, is_me, mypuuid))
        return box

    def on_match_clicked(self, item):
        self.on_match_clicked_id(item.data(Qt.UserRole))

    def on_match_clicked_id(self, gid):
        if not gid:
            return
        url = "/api/lcu/match?id=" + gid
        pu = getattr(self, "_detail_puuid", "")
        if pu:
            url += "&puuid=" + urllib.parse.quote(pu)
        d = api(url)
        if not d or d.get("ok") is False:
            return
        self._detail_game = d.get("game") or {}
        self._render_detail(self._detail_game)

    def _render_detail(self, game):
        c = THEMES.get(self._theme, THEMES["dark"])
        self._clear_detail()
        players = game.get("players") or []
        win = bool(game.get("win"))
        mode = game.get("modeLabel") or MODES.get(game.get("mode"), game.get("mode") or "")
        dur_txt = _dur_text(game.get("duration"))
        # 左边日期（12/14），右边 结果 · 模式 · 时长
        created = game.get("created") or 0
        try:
            dt = datetime.datetime.fromtimestamp(created / 1000) if created > 1e12 else None
            date_txt = dt.strftime("%m/%d") if dt else "—"
        except Exception:
            date_txt = "—"
        self.detail_head.setText(date_txt)
        self.detail_head.setStyleSheet("font-size:15px;font-weight:700;color:%s;" % c["title"])
        if game.get("remake"):
            self.detail_meta.setText("重开 · %s · %s" % (mode, dur_txt))
            self.detail_meta.setStyleSheet("font-size:13px;font-weight:700;color:%s;" %
                                           c["remake_text"])
        else:
            self.detail_meta.setText("%s · %s · %s" %
                                     ("胜利" if win else "失败", mode, dur_txt))
            self.detail_meta.setStyleSheet("font-size:13px;font-weight:700;color:%s;" %
                                           (c["win_text"] if win else c["lose_text"]))
        self.detail_sum.setText(
            "我的英雄    %s    ·    %s" %
            (game.get("champion") or "—",
             POS.get(game.get("position") or "", "位置未知")))
        self.detail_sum.setStyleSheet("font-size:11px;color:%s;" % c["sub"])
        self.detail_empty.hide()
        if not players:
            empty = QtWidgets.QLabel("这局拿不到玩家明细（客户端只保留最近的对局详情）")
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet("color:%s;font-size:12px;padding:24px;" % c["sub"])
            self.detail_area.addWidget(empty)
            return
        mypuuid = game.get("myPuuid")
        teams = {}
        for pl in players:
            teams.setdefault(pl.get("team"), []).append(pl)
        self.detail_area.addWidget(self._stat_tiles(game, players, c))
        for tname, tkey in (("蓝色方", 100), ("红色方", 200)):
            members = teams.get(tkey) or []
            if not members:
                continue
            mine = bool(mypuuid) and any(p.get("puuid") == mypuuid for p in members)
            self.detail_area.addWidget(self._team_block(tname, members, c, mine, mypuuid))
        self.detail_area.addStretch(1)

    def on_search_player(self, puuid: str = "", count: int = 20):
        """搜索任意玩家ID（或按 puuid 直接查）的战绩，成功返回 True。"""
        q = self.player_search.text().strip()
        pu = puuid if isinstance(puuid, str) else ""
        if not pu and q and q == getattr(self, "_open_q", "") and getattr(self, "_open_puuid", ""):
            pu = self._open_puuid
        if not q and not pu:
            self._set_status("请输入玩家ID（如 游戏名#标签）")
            return False
        try:
            count = max(1, min(int(count or 20), 50))
        except (TypeError, ValueError):
            count = 20
        self._set_status("正在搜索 %s ..." % (q or pu[:10]))
        url = "/api/lcu/search?q=" + urllib.parse.quote(q) + "&count=%d" % count
        if pu:
            url += "&puuid=" + urllib.parse.quote(pu)
        d = api(url)
        if not d or d.get("ok") is False:
            self._set_status("搜索失败：" + ((d or {}).get("reason") or "无响应"))
            return False
        pl = d.get("player") or {}
        self._set_status("")
        self._render_profile(d.get("profile") or {
            "name": pl.get("name"), "tag": pl.get("tag"), "level": pl.get("level")})
        self._hist_games = d.get("games") or []
        self._hist_offset = len(self._hist_games)
        self._set_more_state(len(self._hist_games) >= count, bool(self._hist_games))
        self._search_mode = True
        self._detail_puuid = pl.get("puuid") or ""
        self._open_q = q
        self._open_puuid = self._detail_puuid
        self.render_matches()
        return True

    def _on_search_edited(self, _txt):
        # 手动改了搜索框，就不再沿用上次点击带来的 puuid
        self._open_q = ""
        self._open_puuid = ""

    def open_profile(self, name: str, tag: str = "", puuid: str = "", game_id: str = ""):
        """从任意位置点击玩家/战绩：跳到战绩页并载入这个人的资料与详细战绩。

        puuid 有值就直接按 puuid 查，不再依赖客户端按名字反查；
        game_id 有值时展开矩阵里点的那一局。
        """
        name = (name or "").strip()
        puuid = (puuid or "").strip()
        if not name and not puuid:
            return
        q = name + (("#" + tag) if tag else "")
        self.player_search.setText(q)
        self._open_q = q
        self._open_puuid = puuid
        # 切页时别顺手把“我的战绩”也拉一遍，避免白等
        self._opening_profile = True
        try:
            if getattr(self, "_cur_nav", None) != "hist":
                self.switch_page("hist")
        finally:
            self._opening_profile = False
        if not self.on_search_player(puuid=puuid, count=(40 if game_id else 20)):
            return
        item = None
        if game_id:
            for i in range(self.match_list.count()):
                it = self.match_list.item(i)
                if str(it.data(Qt.UserRole)) == str(game_id):
                    item = it
                    break
        if item is not None:
            self.match_list.setCurrentRow(self.match_list.row(item))
            self.match_list.scrollToItem(item, QtWidgets.QAbstractItemView.PositionAtCenter)
            self.on_match_clicked(item)
        elif game_id:
            # 点的那局不在已加载列表里：直接按 gameId 拉详情，别退回到第一场
            self.match_list.setCurrentRow(-1)
            self.on_match_clicked_id(str(game_id))
        elif self.match_list.count():
            item = self.match_list.item(0)
            self.match_list.setCurrentRow(0)
            self.on_match_clicked(item)

    def on_search_clear(self):
        """清除搜索，恢复自己的战绩。"""
        self.player_search.clear()
        self._set_status("")
        self._search_mode = False
        self._detail_puuid = ""
        self._open_q = ""
        self._open_puuid = ""
        self._hist_games = []
        self._hist_offset = 0
        self.load_me()
        self.load_matches(True)

    # ---------------- 玩家

    def load_social(self):
        marks = api("/api/social/marks") or {}
        self.mark_list.clear()
        for m in (marks.get("marks") or []):
            it = QtWidgets.QListWidgetItem("%s · %s · %s" %
                                           (m.get("name"), m.get("reason"), m.get("note") or ""))
            it.setData(Qt.UserRole, m.get("puuid"))
            self.mark_list.addItem(it)
        enc = api("/api/social/encounters") or {}
        self.enc_list.clear()
        for e in (enc.get("encounters") or []):
            self.enc_list.addItem("%s · 遇到 %s 次" % (e.get("name"), e.get("count")))

    def on_mark(self):
        name = self.mark_name.text().strip()
        if not name:
            self.toast.show_msg("请输入名字", True)
            return
        self.post("/api/social/mark", {
            "puuid": self.mark_name.property("puuid") or "manual-" + name,
            "name": name,
            "reason": self.mark_reason.currentText(),
            "note": self.mark_note.text(),
        }, "已标记")
        self.mark_name.clear()
        self.mark_note.clear()
        self.load_social()

    # ---------------- 软件偏好

    def load_prefs(self):
        p = (api("/api/prefs") or {}).get("prefs") or {}
        for key, w in self.prefs.items():
            if key not in p:
                continue
            val = p[key]
            w.blockSignals(True)
            if isinstance(w, QtWidgets.QCheckBox):
                w.setChecked(bool(val))
            else:
                idx = w.findData(val)
                if idx >= 0:
                    w.setCurrentIndex(idx)
            w.blockSignals(False)
        # 更新源地址 + 当前版本号
        try:
            self.upd_url_edit.setText(str(p.get("updateUrl") or ""))
        except (RuntimeError, AttributeError):
            pass
        try:
            ver = (api("/api/version", timeout=3) or {}).get("version") or ""
        except Exception:
            ver = ""
        self._set_update_info(ver or None)

    def on_pref(self, key):
        w = self.prefs[key]
        val = w.isChecked() if isinstance(w, QtWidgets.QCheckBox) else w.currentData()
        self.post("/api/prefs", {key: val})

    def on_open_log(self):
        api("/api/data/open", "POST", {})

    def on_open_data(self):
        api("/api/data/open", "POST", {})

    def on_clear_cache(self):
        r = api("/api/cache/clear", "POST", {})
        self.toast.show_msg("已清除 %d 个缓存文件" % (r.get("count", 0) if r else 0))


# ---------------------------------------------------------------- 入口

def run():
    # 高分屏适配：按 Windows 缩放比例（125% / 150% / 200% 等）自动缩放界面与图标
    try:
        QtCore.QCoreApplication.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling, True)
        QtCore.QCoreApplication.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps, True)
    except Exception:
        pass
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    fam = load_font()
    app.setFont(QtGui.QFont(fam, 13))
    win = MainWindow()
    win.show()
    sys.exit(app.exec_())
