"""游戏内悬浮层（PySide6）。

- 小按钮：常驻游戏窗口右上角，点一下展开/收起详情（英雄、推荐出装、加点、识别状态）。
  点完按钮、候选或链接后把焦点还给游戏，免得空格等按键落在浮窗上；展开后鼠标离开
  AUTO_HIDE_SECONDS 秒自动收起（正在搜索框里打字时不收）。
- 卡片标签：识别到三选一时，在每张卡的标题下方显示「首选 / 可选 / 可考虑刷新」与依据。
  标签层对鼠标完全透明，不挡游戏点击；所有悬浮窗都设置为不被截图，避免识别到自己。
只有无边框/窗口化模式下悬浮层才能盖在游戏上面。
"""

from __future__ import annotations

import logging
import os
import time
from html import escape

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout, QWidget)

from .. import i18n, recommend
from ..config import OVERLAY_BGS
from ..data.metadata import display_augment_name, display_hero_name, display_hero_title
from ..messages import tr
from ..vision import window as win
from . import buildview, single_instance
from .autoshot import AutoShot

from .data_status import data_status_html
from .herosearch import hero_completer

log = logging.getLogger(__name__)

# 机器码不动，只有显示文字走目录（verdict.* / rarity.*）。
RARITY_CODES = frozenset({"silver", "gold", "prismatic"})
VERDICT = {"best": QColor(95, 211, 141), "ok": QColor(98, 168, 255),
           "reroll": QColor(255, 122, 107), "unknown": QColor(150, 150, 150),
           "nodata": QColor(150, 150, 150)}


AUTO_HIDE_SECONDS = 5
# 大厅里助手图标的位置（客户端 1280×720 下的像素，按窗口高度等比例）：图标中心离右边、离上边，直径。
# 以前从云控读，现在固定成本地常量（默认值就是原云控默认值）。
CLIENT_BADGE_RIGHT = 60
CLIENT_BADGE_TOP = 53
CLIENT_BADGE_SIZE = 26


def _dpr() -> float:
    s = QGuiApplication.primaryScreen()
    return s.devicePixelRatio() if s else 1.0


def _logical(x: float) -> int:
    return int(round(x / _dpr()))


def _flags(widget: QWidget, click_through: bool) -> None:
    f = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus
    if click_through:
        f |= Qt.WindowTransparentForInput
    widget.setWindowFlags(f)
    widget.setAttribute(Qt.WA_TranslucentBackground)
    widget.setAttribute(Qt.WA_ShowWithoutActivating)


def _pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def _unit(height: int) -> float:
    """游戏画面里 1 个「1080P 像素」等于几个屏幕物理像素：标签按这个缩放，跟卡片一样大小，
    不管游戏分辨率、Windows 缩放是多少。"""
    return min(3.0, max(0.6, height / 1080))


def _rect_text(r) -> str:
    return f"{r.left},{r.top} {r.width}x{r.height}" if r else "none"


# 标签放在卡片下方时，标签底边在标题中心往下多少（1080P 像素）：卡片内框底边约在 248
BOTTOM_EDGE = 236


class _Layer(QWidget):
    """盖在游戏或客户端上的透明层，对鼠标完全透明。

    按物理像素摆放（和截图同一套坐标），每次都读回窗口实际位置再画：以前按主显示器的缩放比例
    换算成 Qt 坐标再摆、从不核对，Windows 缩放不是 100%（例如 2K 屏 125%、游戏开 1080P 窗口）时
    有玩家看到标签放大、偏到卡片外面。位置或缩放有变化时记一行日志，方便查问题。"""

    name = "BadgeLayer"

    def __init__(self):
        super().__init__()
        _flags(self, click_through=True)
        self.origin = QPoint(0, 0)
        self.target_h = 1080
        self._diag = None

    def hideEvent(self, e):
        win.set_drawn(type(self).__name__, [])
        super().hideEvent(e)

    def _publish(self, rects, k: float) -> None:
        """登记这次画在哪：rects 是画布坐标（QRect），乘 k 再加窗口左上角就是屏幕物理像素。
        识别截图会把这些地方涂掉（浮窗不再对截图隐身）。"""
        ox, oy, pad = self.origin.x(), self.origin.y(), 2
        win.set_drawn(type(self).__name__, [
            win.Rect(int(ox + r.x() * k) - pad, int(oy + r.y() * k) - pad,
                     int(r.width() * k) + 2 * pad, int(r.height() * k) + 2 * pad) for r in rects])

    def _scale(self) -> float:
        return self.devicePixelRatioF() if win.IS_WINDOWS else _dpr()

    def _place_qt(self, rect) -> None:
        geo = QRect(_logical(rect.left), _logical(rect.top), _logical(rect.width), _logical(rect.height))
        if self.geometry() != geo:
            self.setGeometry(geo)
        self.origin = QPoint(rect.left, rect.top)
        if not self.isVisible():
            self.show()

    def _place(self, rect, target_hwnd: int = 0) -> None:
        self.target_h = rect.height
        if not win.IS_WINDOWS:
            return self._place_qt(rect)
        if not self.isVisible():
            self.show()
        hwnd = int(self.winId())
        actual = win.window_rect(hwnd)
        if actual is None:  # 读不到窗口位置（没有真窗口的无界面测试等）：按 Qt 坐标摆
            return self._place_qt(rect)
        if actual != rect:
            win.set_window_rect(hwnd, rect)
            actual = win.window_rect(hwnd) or rect
        self.origin = QPoint(actual.left, actual.top)
        key = (rect, actual, round(self._scale(), 3))
        if key != self._diag:
            self._diag = key
            screens = "; ".join(
                f"{sc.name()} {sc.geometry().x()},{sc.geometry().y()} {sc.geometry().width()}x{sc.geometry().height()}"
                f" scale {sc.devicePixelRatio():g}" for sc in QGuiApplication.screens())
            (log.warning if actual != rect else log.info)(
                "%s: should cover %s, actual %s, overlay scale %g; target window %s; app %s; screens %s", self.name,
                _rect_text(rect), _rect_text(actual), self._scale(), win.dpi_info(target_hwnd) or "?",
                win.dpi_info() or "?", screens)


class BadgeLayer(_Layer):
    """覆盖游戏客户区的透明层，只画三张卡的标签。"""

    name = "AugmentBadge"

    def __init__(self):
        super().__init__()
        self.snapshot: dict = {}
        self.icons = None

    def update_from(self, snap: dict, rect, hwnd: int = 0) -> None:
        self.snapshot = snap
        ev, offer = snap.get("evaluation"), snap.get("offer")
        if not ev or not offer or rect is None:
            self.hide()
            return
        self._place(rect, hwnd)
        self.update()

    def paintEvent(self, _):
        snap = self.snapshot
        ev, offer = snap.get("evaluation"), snap.get("offer")
        if not ev or not offer:
            win.set_drawn(type(self).__name__, [])
            return
        show_win = snap.get("settings", {}).get("show_winrate", True)
        # 选了放下方就一直放下方：以前先截图量描述写到哪、放不下整组回标题上方，卡片淡入时半透明，
        # 后面的血条和名字透出来被当成描述，刷新后常误判跳回上方，玩家以为设置没生效
        below = snap.get("settings", {}).get("badge_position") == "bottom"
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # 下面都按「1080P 像素」算：标签大小跟着卡片走
        unit = _unit(self.target_h)
        p.scale(unit / self._scale(), unit / self._scale())
        ox, oy = self.origin.x(), self.origin.y()
        f_big = QFont("Microsoft YaHei UI", 12, QFont.Bold)
        f_small = QFont("Microsoft YaHei UI", 9)
        fm_big, fm_small = QFontMetrics(f_big, self), QFontMetrics(f_small, self)
        boxes = offer.get("boxes") or []
        known = [b for b in boxes if b]
        items = []
        for r in ev["slots"]:
            i = r["index"]
            box = boxes[i] if i < len(boxes) else None
            if box is None and len(known) >= 2:
                continue
            if box is None:
                continue
            x0 = (box[0] - ox) / unit
            x1 = (box[2] - ox) / unit
            y0 = (box[1] - oy) / unit
            cx = (x0 + x1) / 2
            code = r["verdict"] if r["verdict"] in VERDICT else "unknown"
            label, color = tr(f"verdict.{code}"), VERDICT[code]
            if r.get("basis") == "excluded":  # 尊我为王这类：写明原因，免得以为是助手没数据
                label = tr("augment.note.nodata")
            if r.get("thin") == "too_few":
                label = tr("overlay.badge.too_few")
            if r["verdict"] == "best" and r.get("sample_warning"):
                # 三张（或首选那张）都不到 1000 局：不写「首选」，改成相对较好、仅供参考
                label = tr("sample.best_reference")
            lines = []
            if r.get("score") is not None:
                s = f"{r['score']:+.1f}"
                if show_win and recommend.win_text(r):
                    s += " · " + recommend.win_text(r)
                lines.append(s)
            else:
                wt = recommend.win_text(r)
                if wt:
                    lines.append(wt)
            meta = []
            if r.get("rarity") and r.get("rank"):
                rarity = tr(f"rarity.{r['rarity']}") if r["rarity"] in RARITY_CODES else ""
                key = ("overlay.badge.rarity_win_rank" if r.get("rank_basis") == "hero_rarity_win_rate"
                       else "overlay.badge.rarity_rank")
                meta.append(tr(key, rarity=rarity, rank=r["rank"], total=r.get("rank_total") or "?"))
            if r.get("basis") == "pbe" and r.get("pbe_games"):  # 新海克斯先用测试服数据：直接给局数和胜率，看得出高低
                meta.append(tr("overlay.badge.pbe", games=r["pbe_games"], win=_pct(r["pbe_win"])))
            if r.get("thin") == "few" or (r.get("sample_warning") and r.get("thin") != "too_few"):
                meta.insert(0, tr("sample.few"))
            if meta:
                lines.append(" · ".join(meta))
            # 标题框只是标题文字那么宽（还没校准时）：字长的（尊我为王那句）按字撑开，不让底框比字窄
            w = max(170.0, x1 - x0, fm_big.horizontalAdvance(label) + 20,
                    max((fm_small.horizontalAdvance(ln) for ln in lines), default=0) + 16)
            h = 30 + 18 * len(lines)
            yc = ((box[1] + box[3]) / 2 - oy) / unit
            items.append((r, label, color, lines, cx, w, h, y0, yc))
        drawn = []
        for r, label, color, lines, cx, w, h, y0, yc in items:
            if below:  # 描述文字下面、卡片底边上面那块空白
                rect = QRect(int(cx - w / 2), int(yc + BOTTOM_EDGE - h), int(w), int(h))
            else:  # 默认放在标题正上方（压在海克斯图标下半部分）：不挡名字、描述和下方的刷新按钮
                # 标题校准框上下各留了约 2/9 框高的空白；利用上侧空白下移，露出图标下方的技能键。
                # 保留 4 个基准像素的文字间距，小标题框不强行下移到文字里。
                title_pad = (boxes[r["index"]][3] - boxes[r["index"]][1]) / unit * 2 / 9
                shift = min(12.0, max(0.0, title_pad)) if offer.get("padded") else 0.0
                rect = QRect(int(cx - w / 2), int(y0 - 4 + shift - h), int(w), int(h))
            drawn.append(rect)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(10, 12, 16, 215))
            p.drawRoundedRect(rect, 6, 6)
            p.setPen(QPen(color, 2 if r["verdict"] == "best" else 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 6, 6)
            p.setFont(f_big)
            p.setPen(color)
            p.drawText(QRect(rect.x(), rect.y() + 4, rect.width(), 24), Qt.AlignHCenter, label)
            p.setFont(f_small)
            p.setPen(QColor(225, 228, 235))
            for k, ln in enumerate(lines):
                p.drawText(QRect(rect.x() + 4, rect.y() + 28 + 18 * k, rect.width() - 8, 18), Qt.AlignHCenter, ln)
            hint = r.get("item_hint")
            if hint:
                hr = self._paint_item_hint(p, hint, cx, y0, yc, not below, fm_small, show_win)
                drawn.append(hr)
        p.end()
        self._publish(drawn, unit)

    _HINT_STYLES = ("ad", "ap", "tank", "support")

    @classmethod
    def _item_hint_label(cls, row: dict) -> str:
        style = row.get("style")
        if style in cls._HINT_STYLES:
            return tr("overlay.item_hint.styled_name", style=tr(f"overlay.item_hint.style.{style}"), name=row["name"])
        return row["name"]

    def _paint_item_hint(self, p, hint, cx, y0, yc, below, fm, show_win):
        rows = hint["items"][:3]
        source = {code: tr(f"overlay.item_hint.source.{code}")
                  for code in ("stats", "community", "manual")}[hint["source"]]
        texts = []
        for row in rows:
            text = self._item_hint_label(row)
            if show_win and row.get("win") is not None:
                text += tr("overlay.item_hint.row", win=_pct(row["win"]), games=row["games"])
            texts.append(text)
        # 多留 2 像素（移植 upstream 1.3.1）：Qt 在 125%/150% 缩放下测量宽度带小数，正好等宽会被省略成「55.…」
        width = min(340, max(240, max((fm.horizontalAdvance(t) + 48 for t in texts), default=240)))
        height = 42 + 28 * len(rows)
        rect = QRect(int(cx - width / 2), int(yc + BOTTOM_EDGE - height if below else y0 - 4 - height), width, height)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(10, 12, 16, 230))
        p.drawRoundedRect(rect, 6, 6)
        p.setPen(QColor(231, 195, 90))
        p.drawText(QRect(rect.x() + 8, rect.y() + 3, width - 16, 18), Qt.AlignLeft,
                   tr("overlay.item_hint.title", source=source))
        p.setPen(QColor(225, 228, 235))
        for i, (row, text) in enumerate(zip(rows, texts)):
            y = rect.y() + 23 + i * 28
            path = self.icons.local("item", row["item"], row.get("icon")) if self.icons else None
            image = QPixmap(path) if path else QPixmap()
            if not image.isNull():
                p.drawPixmap(QRect(rect.x() + 8, y, 24, 24), image)
            p.drawText(QRect(rect.x() + 38, y, width - 46, 24), Qt.AlignVCenter,
                       fm.elidedText(text, Qt.ElideRight, width - 46))
        p.setPen(QColor(170, 176, 190))
        p.drawText(QRect(rect.x() + 8, rect.bottom() - 17, width - 16, 16), Qt.AlignLeft,
                   tr("overlay.item_hint.footer"))
        return rect


GRADE_COLOR = {"S": QColor(240, 200, 90), "A": QColor(95, 211, 141), "B": QColor(98, 168, 255),
               "C": QColor(200, 204, 214), "D": QColor(255, 122, 107)}


def win_color(win) -> QColor:
    if win is None:
        return QColor(150, 150, 150)
    if win >= 0.53:
        return QColor(95, 211, 141)
    if win >= 0.50:
        return QColor(98, 168, 255)
    if win >= 0.48:
        return QColor(225, 228, 235)
    return QColor(255, 122, 107)


def champ_select_summary(cs: dict, show_win: bool = True) -> str:
    """浮窗/主界面用的一行汇总：待选栏按胜率排序，和自己当前英雄比较。"""
    sep = tr("common.list_separator")
    mine = next((t for t in cs.get("team") or [] if t["hero_id"] == cs.get("mine")), None)
    my_win = (mine or {}).get("win")
    bench = sorted(cs.get("bench") or [], key=lambda b: -(b.get("win") or 0))
    items = []
    for b in bench:
        name = escape(display_hero_name(b.get("hero_id"), fallback=b.get("name_en")))
        txt = f"{name} {b.get('grade') or ''}"
        if show_win and b.get("win") is not None:
            txt += f" {_pct(b['win'])}"
        if my_win is not None and b.get("win") is not None and b["win"] > my_win:
            txt = f"<b style='color:#5fd38d'>{txt} ↑{(b['win'] - my_win) * 100:.1f}</b>"
        items.append(txt)
    if cs.get("cards"):
        cards = sorted(cs["cards"], key=lambda c: -(c.get("win") or 0))
        return tr("champselect.summary.cards") + " " + sep.join(
            f"{escape(display_hero_name(c.get('hero_id'), fallback=c.get('name_en')))} {c.get('grade') or ''}"
            f"{' ' + _pct(c.get('win')) if show_win else ''}"
            for c in cards)
    head = tr("champselect.summary.bench")
    if mine:
        head += tr("champselect.summary.mine",
                   name=escape(display_hero_name(mine.get("hero_id"), fallback=mine.get("name_en"))),
                   grade=mine.get("grade") or "", win=" " + _pct(my_win) if show_win else "")
    return head + ": " + sep.join(items)


class ChampSelectLayer(_Layer):
    """选英雄界面：在预选栏和我方每个英雄头像旁标评级（国服排名换算 S–D）与胜率；
    预选栏里胜率比自己当前英雄高的标绿，最高的那个加金框（值得换）。
    覆盖客户端窗口，对鼠标完全透明，不挡点击。"""

    name = "ChampSelectBadge"

    def __init__(self):
        super().__init__()
        self.cs: dict | None = None
        self.show_win = True

    def update_from(self, snap: dict, rect, hwnd: int = 0) -> None:
        cs = snap.get("champ_select")
        if not cs or rect is None:
            self.cs = None
            self.hide()
            return
        self.show_win = snap.get("settings", {}).get("show_winrate", True)
        self._place(rect, hwnd)
        if cs != self.cs:
            self.cs = cs
            self.update()

    def paintEvent(self, _):
        cs = self.cs
        if not cs:
            win.set_drawn(type(self).__name__, [])
            return
        drawn = []
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        dpr = self._scale()
        bench = cs.get("bench") or []
        mine = next((t for t in cs.get("team") or [] if t["hero_id"] == cs.get("mine")), None)
        my_win = (mine or {}).get("win")
        better = [b for b in bench if b.get("win") is not None and my_win is not None and b["win"] > my_win]
        best = max(better, key=lambda b: b["win"]) if better else None
        # 开局英雄卡：胜率最高的那张加金框
        cards = [c for c in cs.get("cards") or [] if c.get("win") is not None]
        best_card = max(cards, key=lambda c: c["win"]) if len(cards) >= 2 else None
        ox, oy = self.origin.x(), self.origin.y()
        for kind in ("cards", "bench", "team"):
            for s in cs.get(kind) or []:
                x0, y0, x1, y1 = ((s["box"][0] - ox) / dpr, (s["box"][1] - oy) / dpr,
                                  (s["box"][2] - ox) / dpr, (s["box"][3] - oy) / dpr)
                pw = x1 - x0
                # 字号跟头像大小走：不同分辨率、缩放比例、客户端尺寸下比例一致
                px = max(9, int(pw * {"bench": 0.24, "team": 0.21, "cards": 0.1}[kind]))
                big = QFont("Microsoft YaHei UI")
                big.setPixelSize(px)
                big.setBold(True)
                small = QFont("Microsoft YaHei UI")
                small.setPixelSize(max(9, int(px * 0.85)))
                rate = s.get("win")  # 别叫 win：会把模块 win 变成局部变量，上面 cs 为空时 win.set_drawn 会 UnboundLocalError
                win_txt = _pct(rate) if self.show_win else ""
                grade = s.get("grade") or ""
                if kind == "bench":
                    color = QColor(95, 211, 141) if s in better else QColor(215, 218, 226)
                    r = QRect(int(x0 - 4), int(y1 + 2), int(pw + 8), int(px * 1.45))
                elif kind == "cards":  # 卡片正下方
                    color = win_color(rate)
                    r = QRect(int(x0 + pw * 0.07), int(y1 + 6), int(pw * 0.86), int(px * 3.0))
                else:
                    color = win_color(rate)
                    r = QRect(int(x1 + pw * 1.9), int((y0 + y1) / 2 - px * 1.5), int(pw * 1.2), int(px * 3.0))
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(10, 12, 16, 225))
                p.drawRoundedRect(r, 4, 4)
                drawn.append(r)
                if s is best or s is best_card:
                    gold = QPen(QColor(240, 200, 90), 2)
                    p.setPen(gold)
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 4, 4)
                    frame = QRect(int(x0) - 2, int(y0) - 2, int(pw) + 4, int(y1 - y0) + 4)
                    p.drawRect(frame)
                    # 金框只登记四条边（中间是头像，识别要看）
                    drawn += [QRect(frame.x(), frame.y(), frame.width(), 2), QRect(frame.x(), frame.bottom() - 1, frame.width(), 2),
                              QRect(frame.x(), frame.y(), 2, frame.height()), QRect(frame.right() - 1, frame.y(), 2, frame.height())]
                line = QRect(r.x(), r.y() + (int(px * 0.15) if kind != "bench" else 0), r.width(), int(px * 1.45))
                # 第一行：评级字母（按评级着色）+ 胜率
                fm_w = QFontMetrics(big)
                gap = fm_w.horizontalAdvance(" ")
                tw = fm_w.horizontalAdvance(grade) + (gap if grade and win_txt else 0) + fm_w.horizontalAdvance(win_txt)
                x = line.x() + (line.width() - tw) / 2
                p.setFont(big)
                if grade:
                    p.setPen(GRADE_COLOR.get(grade, QColor(200, 200, 200)))
                    p.drawText(QRect(int(x), line.y(), fm_w.horizontalAdvance(grade) + 2, line.height()),
                               Qt.AlignVCenter | Qt.AlignLeft, grade)
                    x += fm_w.horizontalAdvance(grade) + gap
                if win_txt:
                    p.setPen(color)
                    p.drawText(QRect(int(x), line.y(), fm_w.horizontalAdvance(win_txt) + 2, line.height()),
                               Qt.AlignVCenter | Qt.AlignLeft, win_txt)
                if kind == "team":
                    is_me = s["hero_id"] == cs.get("mine")
                    rank = (tr("champselect.team.rank", rank=s["rank"], total=s.get("total") or "?")
                            if s.get("rank") else "")
                    sub = tr("champselect.team.me", rank=rank) if is_me else rank
                    p.setFont(small)
                    p.setPen(QColor(240, 200, 90) if is_me else QColor(170, 176, 190))
                    p.drawText(QRect(r.x(), line.bottom(), r.width(), r.bottom() - line.bottom()),
                               Qt.AlignHCenter | Qt.AlignTop, sub)
                elif kind == "cards":
                    sub = (tr("champselect.cards.win_rank", rank=s["rank"], total=s.get("total") or "?")
                           if s.get("rank") else "")
                    p.setFont(small)
                    p.setPen(QColor(240, 200, 90) if s is best_card else QColor(170, 176, 190))
                    p.drawText(QRect(r.x(), line.bottom(), r.width(), r.bottom() - line.bottom()),
                               Qt.AlignHCenter | Qt.AlignTop, tr("champselect.cards.best") if s is best_card else sub)
        p.end()
        self._publish(drawn, dpr)


def client_badge(rect) -> tuple[int, int, int]:
    """客户端窗口（物理像素）→ 大厅图标的中心 x、y 和直径（物理像素）。
    客户端界面按窗口大小整体缩放，所以用 1280×720 下量的位置乘以「窗口高度 / 720」。"""
    s = rect.height / 720
    return (round(rect.right - CLIENT_BADGE_RIGHT * s), round(rect.top + CLIENT_BADGE_TOP * s),
            round(CLIENT_BADGE_SIZE * s))


def cards_unrecognised_notice(vision: dict) -> str | None:
    """当前仍持续的「三张卡在、却没有认出一个标题」提示；恢复后返回 None。

    事件本身（本局是否提示过）由 engine 的锁存字段单独记录，所以这里只表示当前状态，
    不会把一次提示变成常驻的“坏了”标记。
    """
    return tr("warning.cards_unrecognised") if (vision or {}).get("cards_unrecognised") else None


class ControlPanel(QWidget):
    """右上角的小按钮 + 可展开详情。选英雄阶段跟随客户端窗口，进游戏后跟随游戏窗口。

    图标和详情是两个窗口（1.1.1）：以前放在一个窗口里，展开/收起时窗口在图标大小和 360 宽之间变，
    Qt 先按左边不动撑大、再摆回右对齐，中间约 30 毫秒图标跳到别处（231 逐帧采样实测），玩家看到图标闪一下。
    现在图标窗口大小、位置都不因展开收起而变，详情窗口贴在图标下面单独显示、隐藏。"""

    # 详情的背景（移植 upstream 1.2.0）：Qt 把 8 位颜色读成 #AARRGGBB，#101318ee 实际是极透的蓝色，
    # 留作默认「透明」；半透明约 70%，不透明 100%，底色均为 #101318。
    PANEL_BG = {"standard": "#101318ee", "dark": "#b3101318", "solid": "#ff101318"}
    bg_picked = Signal(str)  # 详情里点了背景按钮：要换成的那档，由 Overlay 存设置并生效
    STYLE_BODY = ("QWidget#body{background:%s;border:1px solid #2c3240;border-radius:8px}"
                  "QLabel{color:#e6e8ee;font:12px 'Microsoft YaHei UI'}"
                  "QLineEdit{background:#0c0e12;color:#e6e8ee;border:1px solid #2c3240;border-radius:4px;padding:3px 6px}"
                  "QPushButton{background:#1b2130;color:#e6e8ee;border:1px solid #2c3240;border-radius:4px;padding:2px 8px}"
                  "QPushButton:hover{border-color:#62a8ff}")

    BTN_STYLE = ("QPushButton{background:#171a21ee;color:#e7c35a;border:1px solid #3a4150;border-radius:%dpx}"
                 "QPushButton:hover{border-color:#62a8ff}")

    def __init__(self, engine, corner: str = "top-right"):
        super().__init__()
        # 面板需要能输入（搜英雄），所以不设 WindowDoesNotAcceptFocus；
        # 平时用 WS_EX_NOACTIVATE 不抢前台（_no_activate），只有点进搜索框才临时可激活
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.engine = engine
        self.corner = corner
        self.expanded = False
        self.target_hwnd = 0      # 游戏窗口（进游戏后）或客户端窗口，点完浮窗把焦点还给它
        self._typing_on = False   # 点进了搜索框、详情窗口真拿到了前台；选好、Esc、收起、玩家点回别处时结束
        self._typing_from = 0     # 点进搜索框之前在前台的窗口（从游戏或客户端点进来的才按对应窗口在前台画）
        self._away_since = None   # 展开后鼠标离开浮窗的时刻
        self._hovered = False     # 这次展开后鼠标是否进过浮窗
        self._auto_opened = False
        self._auto_opened_for = None
        self._missing_hero_notified = False
        self._names = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        from .mainwindow import app_icon
        self.btn = QPushButton()
        self.btn.setIcon(app_icon())
        self.btn.setIconSize(QSize(30, 30))
        self.btn.setToolTip(tr("overlay.button.tooltip"))
        self.btn.setFixedSize(40, 40)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.setStyleSheet(self.BTN_STYLE % 20)
        self.btn.clicked.connect(self._click_toggle)

        # 详情：单独的窗口（属于图标窗口，跟着它一起关），贴在图标下面
        self.body_win = QWidget(self, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.body_win.setAttribute(Qt.WA_TranslucentBackground)
        self.body_win.setAttribute(Qt.WA_ShowWithoutActivating)
        bw_lay = QVBoxLayout(self.body_win)
        bw_lay.setContentsMargins(0, 0, 0, 0)
        self.body = QWidget()
        self.body.setObjectName("body")
        self.body.setAttribute(Qt.WA_StyledBackground)
        self.bg_level = "standard"
        self.body.setStyleSheet(self.STYLE_BODY % self.PANEL_BG[self.bg_level])
        self.body.setFixedWidth(360)
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(10, 10, 10, 10)
        bl.setSpacing(6)
        # 英雄：识别结果 / 候选 / 搜索手动选
        self.hero_label = QLabel()
        self.hero_label.setTextFormat(Qt.RichText)
        self.hero_label.setWordWrap(True)
        self.cands = QHBoxLayout()
        self.cands.setSpacing(4)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("overlay.search.placeholder"))
        self._completer_ready = False
        self.search.returnPressed.connect(self._search_pick)
        self.search.installEventFilter(self)
        self.body_win.installEventFilter(self)  # 打字中途详情失去前台
        self.confirm_hero = QPushButton(tr("common.confirm"))
        self.confirm_hero.clicked.connect(self._search_pick)
        search_row = QHBoxLayout()
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.confirm_hero)
        self.search_feedback = QLabel(tr("overlay.search.not_found"))
        self.search_feedback.setWordWrap(True)
        self.search_feedback.setStyleSheet("color:#e7c35a")
        self.search_feedback.hide()
        self.info = QLabel()
        self.info.setTextFormat(Qt.RichText)
        self.info.setWordWrap(True)
        self.info.setOpenExternalLinks(False)
        self.info.linkActivated.connect(self._link)
        bl.addWidget(self.hero_label)
        bl.addLayout(self.cands)
        bl.addLayout(search_row)
        bl.addWidget(self.search_feedback)
        bl.addWidget(self.info)
        # 详情的背景：点一下换下一档，方便在亮色地图上看清文字
        self.bg_btn = QPushButton()
        self.bg_btn.setToolTip(tr("overlay.bg.tooltip"))
        self.bg_btn.clicked.connect(self._next_bg)
        self._show_bg_btn()
        bg_row = QHBoxLayout()
        bg_row.addStretch(1)
        bg_row.addWidget(self.bg_btn)
        bl.addLayout(bg_row)
        bw_lay.addWidget(self.body)
        lay.addWidget(self.btn)
        self._cand_ids = []

    def showEvent(self, e):
        win.add_companion(int(self.winId()))  # 点浮窗不算离开客户端，标注照常显示
        self._no_activate()
        super().showEvent(e)
        self._publish()

    def _no_activate(self) -> None:
        """移植 upstream 1.1.9：点图标、点详情都不抢前台，键盘一直归游戏（游戏丢一次前台再拿回来，
        可能被 Windows 改成合成显示、锁帧）。只有点进搜索框打字时详情窗口才临时能当前台（_start_typing），
        选好、Esc、收起、点回别处时改回。"""
        win.set_no_activate(int(self.winId()), True)
        win.set_no_activate(int(self.body_win.winId()), not self._typing_on)

    def owns_foreground(self) -> bool:
        """前台是不是图标、详情或搜索框的补全列表（玩家点进搜索框在打字）。"""
        return self.isVisible() and win.foreground_window() in self._panel_hwnds()

    def typing_source(self) -> int | None:
        """玩家点进搜索框、现在还在详情或补全列表里打字时，点进来之前在前台的窗口；没在打字或未知来源返回 None。"""
        return (self._typing_from or None) if self._typing_on and self.owns_foreground() else None

    def _panel_hwnds(self) -> set[int]:
        """图标、详情和搜索框的补全列表。"""
        out = {int(self.winId()), int(self.body_win.winId())}
        c = self.search.completer()
        if c is not None and c.popup().isVisible():
            out.add(int(c.popup().winId()))
        return out

    def _sync_no_activate(self) -> None:
        """每轮摆放、详情失去前台时：打字中途玩家点回游戏或别处，只把样式改回去，不抢前台。"""
        if self._typing_on and win.foreground_window() not in self._panel_hwnds():
            self._typing_on = False
            self._typing_from = 0
            log.debug("Overlay: foreground left while typing, body back to no-activate")
        self._no_activate()

    def _start_typing(self) -> None:
        hb = int(self.body_win.winId())
        prev = win.foreground_window()
        if prev not in self._panel_hwnds():
            self._typing_from = prev
        elif not self._typing_on:
            self._typing_from = 0
        self._typing_on = True
        if win.set_no_activate(hb, False):
            # 刚点了本进程的窗口，Windows 允许换前台；不看 isActiveWindow：点过之后 Qt 就当它是活动窗口了，其实前台还是游戏
            win.give_focus(hb)
        if win.foreground_window() != hb:
            self._typing_on = False  # 没换成（Windows 拒绝）：改回去，免得之后点详情别处又抢前台
            self._typing_from = 0
            self._no_activate()
        self.search.setFocus()

    def hideEvent(self, e):
        self._typing_on = False
        self._typing_from = 0
        self.body_win.hide()
        win.set_drawn("ControlPanel", [])
        super().hideEvent(e)

    def moveEvent(self, e):
        super().moveEvent(e)
        self._publish()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._publish()

    def _publish(self) -> None:
        """图标和展开的详情登记成「自己画的」，识别截图时涂掉（详情里有英雄名、海克斯名）。"""
        if not self.isVisible():
            return
        k = self.devicePixelRatioF() or 1.0
        rects = []
        for w in [self] + ([self.body_win] if self.body_win.isVisible() else []):
            r = win.window_rect(int(w.winId())) if win.IS_WINDOWS else None
            if r is None:
                g = w.geometry()
                r = win.Rect(round(g.x() * k), round(g.y() * k), round(g.width() * k), round(g.height() * k))
            rects.append(win.Rect(r.left - 2, r.top - 2, r.width + 4, r.height + 4))
        win.set_drawn("ControlPanel", rects)

    def _place_body(self) -> None:
        """详情窗口贴在图标下面：浮窗在右上角时右边和图标对齐，在左上角时左边对齐。"""
        bw = self.body_win
        if not self.expanded or not self.isVisible():
            if bw.isVisible():
                bw.hide()
                self._typing_on = False
                self._no_activate()
                self._publish()
            return
        bw.adjustSize()
        k = self.devicePixelRatioF() or 1.0
        icon = win.window_rect(int(self.winId())) if win.IS_WINDOWS else None
        if icon:
            hb = int(bw.winId())
            w, h = round(bw.width() * k), round(bw.height() * k)
            x = icon.left + icon.width - w if self.corner == "top-right" else icon.left
            target = win.Rect(x, icon.top + icon.height + round(4 * k), w, h)
            if win.window_rect(hb) != target:
                win.set_window_rect(hb, target)  # 还没显示时先摆好再显示，不会在别处闪一下
            if not bw.isVisible():
                win.add_companion(hb)  # 点详情不算离开客户端
                self._no_activate()
                bw.show()
                if win.window_rect(hb) != target:  # Qt 显示时按它记的位置又挪了：摆回来
                    log.debug("Overlay body: position after show %s, expected %s",
                              _rect_text(win.window_rect(hb)), _rect_text(target))
                    win.set_window_rect(hb, target)
        else:
            x = self.x() + self.width() - bw.width() if self.corner == "top-right" else self.x()
            bw.move(x, self.y() + self.height() + 4)
            bw.show()
        self._publish()

    def toggle(self):
        self.expanded = not self.expanded
        self._away_since, self._hovered, self._auto_opened = None, False, False
        log.debug("Overlay %s", "expanded" if self.expanded else "collapsed")
        self._place_body()

    def _click_toggle(self):
        self.toggle()
        self.give_back_focus()

    def give_back_focus(self):
        # 等这次点击处理完再还焦点，否则 Windows 会在点击结束时又把浮窗激活。
        # 只在前台确实是浮窗（打字中，或系统没按不激活样式处理）时还；前台本来就在游戏、玩家切到了别的程序，什么也不做
        self._typing_on = False
        self._typing_from = 0
        self._no_activate()
        target = self.target_hwnd

        def back():
            if target and target == self.target_hwnd and win.foreground_window() in self._panel_hwnds():
                win.give_focus(target)
        QTimer.singleShot(0, back)

    def eventFilter(self, obj, ev):
        if obj is self.body_win and ev.type() == QEvent.WindowDeactivate and self._typing_on:
            QTimer.singleShot(0, self._sync_no_activate)  # 等 Windows 换完前台再看是不是点到别处了
        if obj is self.search and ev.type() == QEvent.MouseButtonPress:
            self._start_typing()  # 点进搜索框才让详情窗口当前台，不然字打不进来
        if obj is self.search and ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Escape:
            self.search.clear()
            self.give_back_focus()
            return True
        return super().eventFilter(obj, ev)

    def _typing(self) -> bool:
        return self._typing_on and self.search.hasFocus()

    def auto_hide(self, phase, in_champ_select: bool = True) -> None:
        """展开后鼠标离开一段时间就收起。选英雄阶段自动展开的不收（进了游戏才开始计时）。"""
        if not self.expanded or not self.isVisible():
            return
        pos = QCursor.pos()
        if self.frameGeometry().contains(pos) or (self.body_win.isVisible() and self.body_win.frameGeometry().contains(pos)):
            self._hovered, self._away_since = True, None
            return
        # 选英雄阶段自动展开的：一直开着，换英雄时内容跟着换；只有手动点图标收起，进游戏后再按时收起
        # 选英雄阶段秒退回大厅（还是 client 但不在选英雄界面）：照常计时收起，不一直盖在客户端右上角
        if self._typing() or (self._auto_opened and phase == "client" and in_champ_select):
            self._away_since = None
            return
        now = time.monotonic()
        if self._away_since is None:
            self._away_since = now
        elif now - self._away_since >= AUTO_HIDE_SECONDS:
            log.debug("Overlay: cursor away for %d s, auto-collapsed (%s)", AUTO_HIDE_SECONDS, phase)
            self.toggle()

    def _ensure_completer(self):
        heroes = self.engine.store.heroes
        if self._completer_ready or not heroes:
            return
        comp, self._names = hero_completer(self.engine.store, self)
        comp.activated.connect(self._completer_pick)
        self.search.setCompleter(comp)
        self._completer_ready = True

    def _completer_pick(self, text):
        hid = self._names.get(text)
        if hid:
            self.engine.set_hero(hid)
            self.search.clear()
            self.search_feedback.hide()
            self.give_back_focus()

    def _search_pick(self):
        t = self.search.text().strip()
        hid = self.engine.store.resolve_hero(self._names.get(t, t)) if t else None
        if not hid:
            self.search_feedback.show()
            return
        self.engine.set_hero(hid)
        self.search.clear()
        self.search_feedback.hide()
        self.give_back_focus()

    def _link(self, href):
        if href == "rescan":
            self.engine.rescan()
            self.give_back_focus()
        elif href == "quit":
            from .mainwindow import quit_app
            quit_app(self.engine)

    def set_bg(self, level: str) -> None:
        """详情的背景（见 Overlay.apply_bg）。"""
        self.bg_level = level if level in self.PANEL_BG else "standard"
        self.body.setStyleSheet(self.STYLE_BODY % self.PANEL_BG[self.bg_level])
        self._show_bg_btn()

    def _show_bg_btn(self) -> None:
        self.bg_btn.setText(tr("overlay.bg.button", level=tr(f"overlay.bg.{self.bg_level}")))

    def _next_bg(self) -> None:
        nxt = OVERLAY_BGS[(OVERLAY_BGS.index(self.bg_level) + 1) % len(OVERLAY_BGS)] if self.bg_level in OVERLAY_BGS else OVERLAY_BGS[0]
        self.bg_picked.emit(nxt)
        self.give_back_focus()

    def _set_btn_size(self, d: int) -> None:
        """图标按钮直径（逻辑像素）。"""
        if self.btn.width() != d:
            self.btn.setFixedSize(d, d)
            self.btn.setIconSize(QSize(round(d * 0.75), round(d * 0.75)))
            self.btn.setStyleSheet(self.BTN_STYLE % (d // 2))

    def place(self, rect, in_client: bool = False) -> None:
        """rect：游戏或客户端窗口（物理像素）。在客户端（大厅、选英雄）且浮窗在右上角时，
        图标放在头像右边「在线」那一行、铃铛左边，大小跟着客户端窗口走；进游戏后和以前一样贴在右上角。"""
        self._sync_no_activate()
        badge = client_badge(rect) if in_client and rect is not None and self.corner == "top-right" else None
        k = self.devicePixelRatioF() or 1.0
        self._set_btn_size(max(20, round(badge[2] / k)) if badge else 40)
        self.adjustSize()
        if rect is not None and win.IS_WINDOWS and self.isVisible():
            # 和标注层一样按物理像素摆
            hwnd = int(self.winId())
            cur = win.window_rect(hwnd)
            if cur:
                if badge:  # 图标（浮窗最上面靠右）的中心对准算好的位置
                    bw = round(self.btn.width() * k)
                    x, y = badge[0] + bw // 2 - cur.width, badge[1] - bw // 2
                else:
                    x = rect.right - cur.width - round(12 * k) if self.corner == "top-right" else rect.left + round(12 * k)
                    y = rect.top + round(90 * k)
                key = (_rect_text(rect), in_client, x, y, cur.width, cur.height)
                if key != getattr(self, "_place_logged", None):
                    self._place_logged = key
                    log.debug("Overlay placement: %s window %s, icon %s, overlay now %s -> move to %d,%d (%s, scale %g)",
                              "client" if in_client else "game", _rect_text(rect), badge, _rect_text(cur), x, y,
                              "expanded" if self.expanded else "collapsed", k)
                if (cur.left, cur.top) != (x, y):
                    win.set_window_rect(hwnd, win.Rect(x, y, cur.width, cur.height))
                    self._publish()  # SetWindowPos 不一定触发 Qt 的 moveEvent
                self._place_body()
                return
        if badge:
            bw = self.btn.width()
            self.move(_logical(badge[0]) + bw // 2 - self.width(), _logical(badge[1]) - bw // 2)
            self._place_body()
            return
        if rect is not None:
            left, top, right = _logical(rect.left), _logical(rect.top), _logical(rect.right)
        else:
            g = QGuiApplication.primaryScreen().availableGeometry()
            left, top, right = g.left(), g.top(), g.right()
        x = right - self.width() - 12 if self.corner == "top-right" else left + 12
        self.move(x, top + 90)
        self._place_body()

    def _set_candidates(self, cands):
        ids = [c.get("id") for c in cands]
        if ids == self._cand_ids:
            return
        self._cand_ids = ids
        while self.cands.count():
            w = self.cands.takeAt(0).widget()
            if w:
                w.deleteLater()
        heroes = getattr(getattr(self.engine, "store", None), "heroes", None) or {}
        for c in cands[:5]:
            cid = c.get("id")
            fb = c.get("name_en") or (heroes.get(str(cid)) or {}).get("name_en")
            b = QPushButton(display_hero_name(cid, fallback=fb))
            b.clicked.connect(lambda _=False, hid=cid: (self.engine.set_hero(hid), self.give_back_focus()))
            self.cands.addWidget(b)
        self.cands.addStretch(1)

    def update_from(self, snap: dict) -> None:
        # 选英雄阶段识别到新英雄时自动展开一次，方便看胜率、出装、加点
        hid = snap.get("hero_id")
        if snap.get("phase") != "ingame":
            self._missing_hero_notified = False
        elif not hid and not self._missing_hero_notified:
            self._missing_hero_notified = True
            if not self.expanded:
                self.toggle()
            log.info("No champion recognised - pick one manually")
        if not hid:
            self._auto_opened_for = None  # 英雄清掉了（新的一把）：下一把同一个英雄也再自动展开
        if hid and snap.get("phase") == "client" and self._auto_opened_for != hid:
            self._auto_opened_for = hid
            if not self.expanded:
                log.debug("Champ select: champion %s recognised, overlay auto-expanded", hid)
                self.toggle()
                self._auto_opened = True
        if not self.expanded:
            return
        self._ensure_completer()
        show_win = snap.get("settings", {}).get("show_winrate", True)
        h = snap.get("hero")
        d = self.engine.hero_panel(hid) if hid else None
        if h:
            r = (d or {}).get("rank") or {}
            b = self.engine.hero_brief(hid)
            rating = []
            if b.get("grade"):
                rating.append(tr("stats.grade", grade=b["grade"]))
            if b.get("rank"):
                rating.append(tr("stats.win_rank_short", rank=b["rank"], total=b.get("total") or "?"))
            if show_win and r.get("win") is not None:
                rating.append(tr("stats.winrate", pct=_pct(r["win"])))
            if r.get("pick") is not None:
                rating.append(tr("stats.pickrate", pct=_pct(r["pick"])))
            name = escape(display_hero_name(hid, fallback=h.get("name_en")))
            title = escape(display_hero_title(hid, fallback=h.get("nick_en")))
            hero_html = (f"<b style='color:#e7c35a;font-size:14px'>{name}</b> {title}"
                         f"<br>{' · '.join(rating)}")
        else:
            hero_html = f"<span style='color:#e7c35a'>{tr('hero.none_selected')}</span>"
        if self.hero_label.text() != hero_html:
            self.hero_label.setText(hero_html)
        self._set_candidates(snap.get("candidates") or [])

        parts = []
        cs = snap.get("champ_select")
        if cs and (cs.get("bench") or cs.get("cards")):
            parts.append(champ_select_summary(cs, show_win))
        ev = snap.get("evaluation")
        if ev:
            parts.append(f"<b>{ev['advice']}</b>")
            pk = recommend.pentakill_text(ev.get("pentakill"))
            if pk:
                parts.append(f"<span style='color:#c9a0ff'>{escape(pk)}</span>")
        if d:
            parts.extend(buildview.lines(d, self.engine.icons, show_win, size=22, compact=True))
            top = [a for a in d.get("augments", []) if a.get("delta") is not None and a.get("sample") != "low"]
            top.sort(key=lambda a: -a["delta"])
            if top:
                augs = getattr(getattr(self.engine, "store", None), "augments", None) or {}
                parts.append(tr("augment.recommended_label") + " " + tr("common.list_separator").join(
                    f"{escape(display_augment_name(a.get('id'), fallback=a.get('name_en') or (augs.get(str(a.get('id'))) or {}).get('name_en')))}({a['delta']:+.1f})"
                    for a in top[:5]))
        vision = snap.get("vision") or {}
        error = vision.get("error") or {}
        if error.get("code") == "ocr_unavailable":
            parts.append(f"<span style='color:#ff7a6b'>"
                         f"{i18n.ocr_unavailable_notice(error.get('language'))}</span>")
        if vision.get("blank"):
            parts.append(f"<span style='color:#ff7a6b'>{tr('warning.fullscreen')}</span>")
        cards_line = cards_unrecognised_notice(vision)
        if cards_line:
            parts.append(f"<span style='color:#ff7a6b'>{cards_line}</span>")
        parts.append(f"<span style='color:#8b93a7'>{data_status_html(snap.get('data', {}))}</span>")
        parts.append(f"<a href='rescan' style='color:#62a8ff'>{tr('common.rescan')}</a>&nbsp;&nbsp;"
                     f"<a href='quit' style='color:#ff7a6b'>{tr('overlay.link.quit')}</a>")
        html = "<br>".join(parts)
        if self.info.text() != html:
            self.info.setText(html)
            self._place_body()  # 详情变高：往下长，位置不变


class Overlay:
    def __init__(self, engine):
        self.engine = engine
        self.badges = BadgeLayer()
        self.badges.icons = engine.icons
        self.champ = ChampSelectLayer()
        self.panel = ControlPanel(engine, engine.settings.overlay_corner)
        self._bg = None
        self.panel.bg_picked.connect(self._bg_picked)
        self.apply_bg()
        self.panel.show()
        self.autoshot = AutoShot(engine)  # 设置里开了自动截图时，三选一和选英雄时自动截整屏
        self._cards_notice_key = None  # 已提示过的三卡零识别事件 id
        self.timer = QTimer()
        self.timer.timeout.connect(self._tick)
        self.timer.start(250)

    def _notify_vision_warnings(self, snap: dict) -> None:
        """三卡零识别的托盘提示：每个事件 id 只提示一次，下一局的新事件重新提示。"""
        event = ((snap.get("vision") or {}).get("cards_unrecognised_event") or {})
        key = event.get("id")
        if key == getattr(self, "_cards_notice_key", None):
            return
        self._cards_notice_key = key
        notify = getattr(self, "notify", None)
        if key is not None and notify:
            notify(tr("warning.cards_unrecognised"))

    def set_visible(self, on: bool):
        self.visible = on
        if on:
            self.panel.show()
        else:
            self.panel.hide()
            self.badges.hide()
            self.champ.hide()

    def apply_bg(self) -> None:
        """详情的背景（透明 / 半透明 / 不透明），只改右上角详情面板。"""
        level = getattr(self.engine.settings, "overlay_bg", "standard")
        if level not in ControlPanel.PANEL_BG:
            level = "standard"
        if level == self._bg:
            return
        self._bg = level
        log.info("Overlay detail background set to %s", level)
        self.panel.set_bg(level)

    def _bg_picked(self, code: str) -> None:
        """详情里点了背景按钮：直接保存并生效。"""
        self.engine.settings.set_by_user("overlay_bg", code)
        self.engine.settings.save()
        self.apply_bg()

    def _tick(self):
        snap = self.engine.snapshot()
        # 缺识别器只在条件变化时提醒一次（浮窗关掉也要提醒：没有识别包整局都用不了）；
        # 恢复后再次缺包会重新提醒。
        error = (snap.get("vision") or {}).get("error") or {}
        key = (error.get("code"), error.get("language")) if error else None
        if key != getattr(self, "_ocr_notice_key", None):
            self._ocr_notice_key = key
            notify = getattr(self, "notify", None)
            if key and key[0] == "ocr_unavailable" and notify:
                notify(i18n.ocr_unavailable_notice(key[1]))
        self._notify_vision_warnings(snap)  # 三卡零识别：每局一次，恢复不影响事件锁存
        if not getattr(self, "visible", True):
            return
        vision = snap.get("vision") or {}
        if not vision.get("blank"):
            self._blank_warned = False
        elif not getattr(self, "_blank_warned", False):
            self._blank_warned = True  # 每次连续黑屏最多提醒一次，恢复后若再次黑屏会重新提醒
            notify = getattr(self, "notify", None)
            if notify:
                notify(tr("warning.fullscreen"))
        if not vision.get("failing"):
            self._failing_warned = False
        elif not getattr(self, "_failing_warned", False):
            self._failing_warned = True  # 每次连续异常最多提醒一次，恢复后若再次异常会重新提醒；日志里有原因
            notify = getattr(self, "notify", None)
            if notify:
                notify(tr("warning.vision_failing"))
        game = win.find_game_window()
        grect = win.client_rect(game) if game else None
        game_foreground = bool(grect and win.is_foreground(game))
        # 从游戏或客户端点进详情搜英雄（含补全下拉框）时，记录点进来之前的前台窗口，
        # 避免补全弹窗不在 companion 集合里导致浮窗被藏、输入框丢焦点；从别的程序点进来的不算。
        source = self.panel.typing_source() if hasattr(self.panel, "typing_source") else None
        over_game = game_foreground if source is None else bool(grect) and source == game
        # 游戏不在前台（Alt-Tab 到别的程序）时隐藏标签，免得盖在别的窗口上；点自己的浮窗不算离开
        # （window.is_foreground 认 companion），切回游戏马上恢复，识别状态不丢。
        self.badges.update_from(snap, grect if over_game else None, game)
        client = None if grect else win.find_client_window()
        crect = win.client_rect(client) if client else None
        client_foreground = bool(crect and win.is_foreground(client))
        over_client = client_foreground if source is None else bool(crect) and source == client
        # 标注层置顶：客户端不在前台（切到别的窗口）时隐藏，免得盖在别的程序上
        self.champ.update_from(snap, crect if over_client else None, client or 0)
        shot_grect = grect if over_game else None
        shot_crect = crect if over_client else None
        shot_ghwnd = (game or 0) if over_game else 0
        shot_chwnd = (client or 0) if over_client else 0
        if isinstance(self.autoshot, AutoShot):
            self.autoshot.tick(snap, shot_grect, shot_crect,
                               game_hwnd=shot_ghwnd, client_hwnd=shot_chwnd)
        else:
            try:
                self.autoshot.tick(snap, shot_grect, shot_crect,
                                   game_hwnd=shot_ghwnd, client_hwnd=shot_chwnd)
            except TypeError:
                self.autoshot.tick(snap, shot_grect, shot_crect)
        self.panel.target_hwnd = game or client or 0
        self.panel.update_from(snap)
        self.panel.auto_hide(snap.get("phase"), bool(snap.get("champ_select")))
        # 选英雄阶段跟随客户端窗口，进游戏后跟随游戏窗口；两者都不在时不显示浮窗（用托盘和主界面）
        rect = grect or crect
        if rect is None:
            if self.panel.isVisible():
                log.debug("Overlay: neither game nor client window found, hiding")
            self.panel.hide()
            return
        # 和标签一样：游戏/客户端不在前台（切到浏览器、聊天）时图标也隐藏，不浮在别的程序上；
        # 用自己的浮窗（详情、搜英雄含补全列表）不算离开。
        if not (over_game if grect else over_client):
            if self.panel.isVisible():
                log.debug("Overlay: League not in front, hiding icon")
            self.panel.hide()
            return
        if not self.panel.isVisible():
            log.debug("Overlay: showing (%s)", "game" if grect else "client")
            self.panel.show()
        self.panel.place(rect, in_client=grect is None)


SINGLE_INSTANCE = "aramhex-single-instance"


def version_notice(settings) -> str | None:
    """刚更新过（这次的版本和上次运行的不一样）就返回一句提示；第一次安装不提示。记下这次的版本。
    老版本没记过 last_version：有设置文件就算更新过来的。"""
    from .. import __version__
    last = settings.last_version
    if last == __version__:
        return None
    settings.last_version = __version__
    settings.save()
    return tr("overlay.version.updated", version=__version__) if last or not getattr(settings, "fresh_install", True) else None


def _instance_user() -> str:
    """单实例名字里的用户名。getpass 在没有 USERNAME/LOGNAME 的环境里会抛 OSError
    （打包后由计划任务、服务或剥掉环境变量的启动器拉起时会遇到），那种情况下不能崩。"""
    try:
        return getpass.getuser()
    except Exception:
        return str(os.environ.get("USERNAME") or os.environ.get("USER") or "default")


def run(make_engine, minimized: bool = False) -> int:
    """启动图形界面。已有实例在运行时，只通知它显示主窗口然后退出。"""
    import getpass
    import sys

    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    from .mainwindow import MainWindow, Tray, app_icon

    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(tr("app.name"))
    app.setWindowIcon(app_icon())
    # 界面颜色是按浅色配的（卡片底色、灰字写死）：不跟随 Windows 深色模式，否则白字压在浅色卡片上看不见
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)

    name = f"{SINGLE_INSTANCE}-{_instance_user()}"

    def notify_running() -> bool:
        for _ in range(3):  # 已有的助手可能正忙，多试几次
            probe = QLocalSocket()
            probe.connectToServer(name)
            if probe.waitForConnected(1000):
                probe.write(b"show")
                probe.flush()
                probe.waitForBytesWritten(1000)
                return True
        return False

    if not single_instance.acquire(name):
        # 已经有助手在跑：让它显示主窗口。通知不到时多半是旧进程正在退出（例如更新后自动重启），
        # 等它退出后接班；等不到就不再起第二个
        if notify_running():
            return 0
        if single_instance.denied:  # 通知不到以管理员身份运行的那个：告诉玩家它在哪，不再起第二个
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(None, tr("dialog.single_instance.title"),
                                    tr("dialog.single_instance.body"))
            return 0
        if not single_instance.acquire(name, 10_000):
            return 0
    QLocalServer.removeServer(name)
    server = QLocalServer()
    server.listen(name)

    engine = make_engine()
    engine.start()
    ov = Overlay(engine)
    ov.set_visible(engine.settings.overlay)
    main_win = MainWindow(engine, ov)
    tray = Tray(engine, main_win, ov)
    main_win.tray = tray
    tray.show()

    def on_second_instance():
        conn = server.nextPendingConnection()
        if conn:
            conn.readAll()
        main_win.show_and_raise()

    server.newConnection.connect(on_second_instance)
    note = version_notice(engine.settings)
    if note:
        tray.showMessage(tr("app.name"), note, app_icon(), 8000)
    ov.notify = lambda text: tray.showMessage(tr("app.name"), text, app_icon(), 12000)
    if not engine.settings.seen_welcome:
        def welcome():
            engine.settings.seen_welcome = True
            engine.settings.save()
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(main_win, tr("dialog.welcome.title"), tr("dialog.welcome.body"))
        QTimer.singleShot(1200, welcome)
    if not minimized:
        main_win.show_and_raise()
    app._keep = (ov, main_win, tray, server)  # 保持引用
    return app.exec()
