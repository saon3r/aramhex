"""海克斯三选一画面的识别与低负载跟踪。

怎么判定"现在要选海克斯"：不依赖固定坐标，而是看画面里是否同时出现
≥2 个能匹配到海克斯字典的文字，且它们在同一水平线上、左右排开。

负载控制分三级：
1. 未校准：每 bootstrap_interval 秒截取画面中部，缩小后做一次"检测+识别"（单线程约 1 秒）。
   一旦完整识别到三张，就记住三个标题的位置（按窗口比例保存，换分辨率自动失效）。
2. 已校准：每 scan_interval 只截三个标题所在的一条窄带；先算缩略图指纹，
   和上次一样就直接复用结果（几乎零开销）；变了才对三个小块做"仅识别"（每块约 20ms）。
3. 已校准但识别不到：说明没在选海克斯，保持第 2 级的轻量检查。
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import threading
import time
import unicodedata
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..config import atomic_write_text
from .matcher import NameMatcher
from .ocr import TextLine, get_ocr
from .window import Rect

log = logging.getLogger(__name__)

# 未校准时扫描的区域（相对窗口）：三张卡片都在屏幕中部。
BAND = (0.12, 0.10, 0.88, 0.85)  # x0, y0, x1, y1
DETECT_MAX_W = 1600               # 检测前把扫描带归一到这个宽度：放大缩小都做，识别引擎每次都拿到同样的像素
REC_HEIGHT = 48                   # 识别前把标题块缩放到这个高度
# 没有本机校准时先用的默认标题位置：国服 4K（16:9）实机多次校准的结果，按窗口比例。
# 游戏界面按高度缩放、水平居中，其他宽高比按这个规律换算。猜错了也没关系：
# 识别不到就照常整块扫描，扫到三张后换成本机的校准结果。
DEFAULT_BOXES = [(0.2309, 0.3869, 0.3923, 0.4335), (0.4231, 0.3869, 0.5845, 0.4335),
                 (0.6152, 0.3869, 0.7767, 0.4335)]
# 实机三张卡的水平间距（相对窗口高度，约 0.34H）；用于同排几何筛选，避免描述里的海克斯名挤掉真卡（移植 upstream 1.3.1）
CARD_SPACING_H = (DEFAULT_BOXES[2][0] - DEFAULT_BOXES[0][0]) / 2 * 16 / 9
# 属性碎片（「韧性碎片」「Tenacity Shard」「…のかけら」「Care Package」等）和三选一标题在同一位置。
# 读到两列以上是碎片时，NON_OFFER_HOLD_S 秒内不做兜底整块扫描（移植 upstream 1.3.1）。
NON_OFFER_SUFFIXES = ("碎片", "shard", "shards", "かけら")
NON_OFFER_HOLD_S = 5.0
SHARD_NEAR = 80.0
# 标题条连续读到半截名字（高置信度但不匹配，多半是三选一/四选一布局错位）：先切另一种张数试读，再整块扫描（移植 upstream 1.1.8/1.2.0）
GARBLED_READS = 2
GARBLED_HOLD_S = 1.0
GARBLED_CONF = 0.8
CARD_COUNTS = (3, 4)  # 三选一和四选一：卡距、卡宽和标题高度相同，整组以屏幕中心对称
TRIAL_S = 3.0


def _band(W: int, H: int) -> tuple[int, int, int, int]:
    """整块扫描的区域（像素）。16:9 及更宽照旧；窄屏四选一两边的卡贴近画面边缘，左右适当放宽。"""
    half = min(0.5, (1.5 * CARD_SPACING_H + 0.11) * H / max(1, W))
    bx0, bx1 = min(BAND[0], 0.5 - half), max(BAND[2], 0.5 + half)
    return int(bx0 * W), int(BAND[1] * H), int(bx1 * W), int(BAND[3] * H)


def _shifted_boxes(boxes, count: int) -> list[tuple[float, float, float, float]]:
    """按已有卡距和框宽，排出 count 张以中心对称的标题框（比例坐标）。"""
    centers = [(b[0] + b[2]) / 2 for b in boxes]
    spacing = (centers[-1] - centers[0]) / (len(boxes) - 1)
    mid = sum(centers) / len(centers)
    half = (boxes[0][2] - boxes[0][0]) / 2
    y0, y1 = boxes[0][1], boxes[0][3]
    return [(c - half, y0, c + half, y1) for c in (mid + (i - (count - 1) / 2) * spacing for i in range(count))]


def _layout_boxes(boxes, count: int) -> list[tuple[float, float, float, float]]:
    """把本机现有的标题框换成 count 张的排法：卡距、框高照旧，窄屏最外侧贴边时收窄框宽（卡心不动）。"""
    shifted = _shifted_boxes(boxes, count)
    centers = [(b[0] + b[2]) / 2 for b in shifted]
    spacing = (centers[-1] - centers[0]) / (count - 1)
    half = min((shifted[0][2] - shifted[0][0]) / 2, centers[0], 1 - centers[-1], spacing / 2)
    y0, y1 = shifted[0][1], shifted[0][3]
    return [(c - half, y0, c + half, y1) for c in centers]


@dataclass
class Calibration:
    """三/四个标题框，存为相对窗口的比例坐标 (x0, y0, x1, y1)。guess：默认位置，还没在本机确认过。"""
    boxes: list[tuple[float, float, float, float]]
    size: tuple[int, int]
    guess: bool = False

    @classmethod
    def default(cls, w: int, h: int, count: int = 3) -> "Calibration":
        k = (16 / 9) * h / max(1, w)  # 16:9 → 1；更宽的屏幕卡片往中间收
        raw = DEFAULT_BOXES if count == 3 else _shifted_boxes(DEFAULT_BOXES, count)
        boxes = [(0.5 + (x0 - 0.5) * k, y0, 0.5 + (x1 - 0.5) * k, y1) for x0, y0, x1, y1 in raw]
        return cls(boxes, (w, h), guess=True)

    @property
    def count(self) -> int:
        return len(self.boxes)

    def pixel_boxes(self, w: int, h: int) -> list[tuple[int, int, int, int]]:
        return [(int(a * w), int(b * h), int(c * w), int(d * h)) for a, b, c, d in self.boxes]

    def valid(self) -> bool:
        """标题区域必须有限、在客户区内、从左到右且互不重叠；支持 3 或 4 张卡。

        载入存档、整块扫描的候选定位、写盘前都走这里。故意把类型检查写得很宽：
        calibration.json 是玩家机器上的文件，坏字段只能被判无效，不能抛异常
        （上游 1.1.1 记错过一次 339 px 重叠的 4K 校准，就是没查几何）。
        """
        try:
            if not isinstance(self.size, (tuple, list)) or len(self.size) != 2:
                return False
            if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                       and math.isfinite(v) and v > 0 for v in self.size):
                return False
            if not isinstance(self.boxes, (tuple, list)) or len(self.boxes) not in CARD_COUNTS:
                return False
            width, height = int(self.size[0]), int(self.size[1])
            prev_right = None
            for box in self.boxes:
                if not isinstance(box, (tuple, list)) or len(box) != 4:
                    return False
                if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                           and math.isfinite(v) for v in box):
                    return False
                a, b, c, d = (float(v) for v in box)
                if not (0 <= a < c <= 1 and 0 <= b < d <= 1):
                    return False
                # 比例上非空不代表像素上非空：窄窗口里一个极窄的框会截出 0 像素。
                if int(c * width) <= int(a * width) or int(d * height) <= int(b * height):
                    return False
                if prev_right is not None and prev_right > a:
                    return False
                prev_right = c
            return True
        except (TypeError, ValueError, OverflowError):
            return False


@dataclass
class Offer:
    slots: list[str | None]
    texts: list[str]
    scores: list[float]
    boxes: list[tuple[int, int, int, int] | None]  # 屏幕坐标下的标题框
    at: float = field(default_factory=time.time)
    padded: bool = False  # boxes 是否为带上下留白的校准框；原始 OCR 字框不含留白
    source: str = "full"
    observation: int = 0  # 真实 OCR 批次；指纹缓存返回不增加。

    def key(self) -> tuple:
        return tuple(self.slots)

    def matched(self) -> int:
        return sum(1 for s in self.slots if s)


def _resize(img: np.ndarray, scale: float) -> np.ndarray:
    if abs(scale - 1.0) < 1e-3:
        return img
    import cv2
    h, w = img.shape[:2]
    interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
    return cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=interp)


def detect_scale(band_width: int) -> float:
    """扫描带 → 送进 OCR 的缩放。固定宽度，放大缩小都做。

    以前这里只缩小（min(1.0, …)）：4K/2560 缩到 1600，1920 送 1459，1600 送 1216，
    1366 送 1039。同一个卡面在每个分辨率下喂给识别引擎的像素都不一样；1366 下实测
    整张卡都认不出来（issue #22）。现在每个分辨率都得到 DETECT_MAX_W 宽。
    """
    return DETECT_MAX_W / max(1, band_width)


def fit_width(img: np.ndarray, width: int) -> np.ndarray:
    """把图缩放到恰好 width 宽（高度按比例）。缩小时用 AREA 防混叠，放大时用 LANCZOS4。

    放大用 LANCZOS4 是量出来的：在一局真实游戏的 14 张有效卡面截图里，CUBIC / LINEAR
    放大都会让 1600×900 那一档偶发少认出卡，LANCZOS4 四档全对。高度用截断而不是四舍
    五入：4K 下和改动前的小数缩放得到完全相同的 1600×887，本机 4K 的识别像素一个字节
    都没变。
    """
    import cv2
    h, w = img.shape[:2]
    if w == width:
        return img
    interp = cv2.INTER_AREA if width < w else cv2.INTER_LANCZOS4
    return cv2.resize(img, (width, max(1, int(h * width / max(1, w)))), interpolation=interp)


def fingerprint(img: np.ndarray) -> np.ndarray:
    import cv2
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    return cv2.resize(g, (96, 12), interpolation=cv2.INTER_AREA).astype(np.int16)


def fp_changed(a: np.ndarray | None, b: np.ndarray) -> bool:
    """只换了一张卡时整体均值变化很小，所以看局部：任一格子明显变化就算变了。"""
    if a is None or a.shape != b.shape:
        return True
    d = np.abs(a - b)
    return float(d.max()) > 24 or float(d.mean()) > 3


class AugmentDetector:
    def __init__(self, matcher: NameMatcher, calib_path: Path | None = None, ocr=None,
                 rarities: dict[str, str] | None = None, game_lang: str = "en_US"):
        self.matcher = matcher
        self.calib_path = calib_path
        self._ocr = ocr
        self.game_lang = game_lang
        self.rarities = dict(rarities or {})
        self.calibration: Calibration | None = None
        self._last_fp: np.ndarray | None = None
        self._last_result: Offer | None = None
        self._last_window: Rect | None = None
        self._cells: list[dict | None] = [None] * 3
        self._stable: Offer | None = None
        self._pending: list[dict | None] = [None] * 3
        self._low_match_reads = 0  # 已稳定后，有限次数的真实低识别批次；指纹缓存空值不算。
        self._retry_reads = 0      # 无有效结果但画面疑似有卡时，静止画面下已执行的立即重试次数。
        self._retry_wanted = False
        self._garbled_reads = 0    # 连续几次标题条只读到半截名字（三选一/四选一错位时快速切换）
        self._garbled_since = 0.0
        self._non_offer_until = 0.0  # 标题条读到属性碎片界面：这之前不当三选一、不兜底整块扫描
        self._trial_from: Calibration | None = None
        self._trial_at = 0.0
        self._track_lock = threading.RLock()
        # 本机确认过的三张、四张标题位置（calibration.json 的 layouts）：张数 → 位置
        self._layouts: dict[int, Calibration] = {}
        # 上一种窗口大小认出过的位置（calibration.json 的 previous）：(最近那份, 张数 → 位置)
        self._spare: tuple[Calibration, dict[int, Calibration]] | None = None
        self._parked: tuple[Calibration, dict[int, Calibration]] | None = None
        self._alternating = False
        self._derived: Calibration | None = None
        self._observation = 0
        # 最近一次真实读数（缓存命中沿用上次的像素结论）：matched 是原始识别到的标题数，
        # 与能不能发布 Offer 无关；engine 用它判断「一个标题都没认出来」。
        self.last_read: dict = {"matched": 0, "fresh": False, "source": None, "observation": 0}
        # 这局花在认字上的次数和时间（秒），对局结束写进日志，玩家说卡的时候看
        # *_cpu 是本线程实际算了多久（单线程推理在调用线程上跑）；比 *_s（墙钟）小很多说明线程在排队等 CPU
        self.cost = {"strip": 0, "strip_s": 0.0, "strip_cpu": 0.0, "strip_ocr": 0,
                     "full": 0, "full_s": 0.0, "full_cpu": 0.0, "non_offer": 0}
        self.calibration = self._load_calibration()
        self._cells, self._pending = [None] * self._n(), [None] * self._n()

    def _n(self) -> int:
        """当前定位的卡片数（3 或 4）；各列跟踪状态都按它的长度。"""
        return self.calibration.count if self.calibration is not None else 3

    def _layout_changed(self) -> None:
        """换成另一种卡片数：上一组卡的跟踪状态不能按列对到新布局上。"""
        n = self._n()
        self._last_fp = self._last_result = self._last_window = None
        self._cells, self._pending = [None] * n, [None] * n
        self._stable = None
        self._low_match_reads = 0
        self._retry_reads = 0
        self._retry_wanted = False
        self._non_offer_until = 0.0

    def _fit_tracking(self) -> None:
        """保证各列跟踪状态长度与当前定位张数一致。"""
        n = self._n()
        if (len(self._cells) != n or len(self._pending) != n
                or (self._stable is not None and len(self._stable.slots) != n)):
            self._layout_changed()

    @staticmethod
    def _is_polluted_three_of_four(cal: Calibration) -> bool:
        """旧版只支持三张卡时，四选一会被错存成偏左半张的三框（0.132, 0.324, 0.515）。载入时自动丢弃。"""
        if cal.count != 3:
            return False
        w, h = cal.size
        centers = [(b[0] + b[2]) * w / 2 for b in cal.boxes]
        if not AugmentDetector._even(centers, h):
            return False
        spacing = (centers[2] - centers[0]) / 2
        offsets = [(c - w / 2) / spacing for c in centers]
        err3 = max(abs(u - s) for u, s in zip(offsets, (-1.0, 0.0, 1.0)))
        err4 = min(
            max(abs(u - s) for u, s in zip(offsets, (-1.5, -0.5, 0.5))),
            max(abs(u - s) for u, s in zip(offsets, (-0.5, 0.5, 1.5))),
        )
        return err4 < 0.15 and err3 > 0.35

    def _load_calibration(self) -> Calibration | None:
        if not (self.calib_path and self.calib_path.exists()):
            return None
        try:
            d = json.loads(self.calib_path.read_text(encoding="utf-8"))
            calibration = Calibration([tuple(b) for b in d["boxes"]], tuple(d["size"]))
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            log.warning("忽略损坏三选一校准：文件无法解析或尺寸、坐标类型错误")
            return None
        self._layouts = self._saved_layouts(d)
        self._spare = self._saved_spare(d.get("previous"), tuple(calibration.size))
        if not calibration.valid():
            # 文件留着供诊断；先用默认位置，等一次有效的整块扫描再替换。
            log.warning("忽略无效三选一校准：标题区域越界、重叠或顺序错误")
            return None
        if self._is_polluted_three_of_four(calibration):
            log.warning("忽略旧版偏置的三张校准（实际为四选一前/后三列），下次重新定位")
            return None
        self._layouts[calibration.count] = calibration
        return calibration

    @classmethod
    def _saved_layouts(cls, d) -> dict[int, Calibration]:
        raw = d.get("layouts") if isinstance(d, dict) else None
        out: dict[int, Calibration] = {}
        for v in raw.values() if isinstance(raw, dict) else ():
            try:
                c = Calibration([tuple(b) for b in v["boxes"]], tuple(v["size"]))
            except (ValueError, KeyError, TypeError, OverflowError):
                continue
            if c.valid() and not cls._is_polluted_three_of_four(c):
                out[c.count] = c
        return out

    @classmethod
    def _saved_spare(cls, raw, current: tuple) -> tuple[Calibration, dict[int, Calibration]] | None:
        """calibration.json 的 previous：上一种窗口大小的位置。坏了或和现在同一个大小都不用。"""
        if not isinstance(raw, dict):
            return None
        try:
            latest = Calibration([tuple(b) for b in raw["boxes"]], tuple(raw["size"]))
        except (ValueError, KeyError, TypeError, OverflowError):
            return None
        if not latest.valid() or tuple(latest.size) == current or cls._is_polluted_three_of_four(latest):
            return None
        layouts = {n: c for n, c in cls._saved_layouts(raw).items() if tuple(c.size) == tuple(latest.size)}
        layouts[latest.count] = latest
        return latest, layouts

    def _known_here(self) -> tuple[Calibration, dict[int, Calibration]] | None:
        """现在这个窗口大小本机认出过的位置：(最近那份, 张数 → 位置)；只有默认位置时返回 None。"""
        cur = self.calibration
        if cur is None:
            return None
        size = tuple(cur.size)
        layouts = {n: c for n, c in self._layouts.items() if tuple(c.size) == size and not c.guess}
        if not cur.guess:
            layouts[cur.count] = cur
        if not layouts:
            return None
        return (cur if not cur.guess else layouts[min(layouts)]), layouts

    def _use_saved_size(self, w: int, h: int) -> bool:
        """换到本机认出过的另一种窗口大小：直接用那时的位置（_parked 或 previous）。"""
        for slot in ("_parked", "_spare"):
            saved = getattr(self, slot)
            if saved is None or tuple(saved[0].size) != (w, h):
                continue
            latest, layouts = saved
            if slot == "_spare":
                self._spare = self._parked or self._known_here()
            self._parked = None
            self._layouts = dict(layouts)
            self.calibration = latest
            self._derived = None
            self._layout_changed()
            log.info("窗口换成 %dx%d：用本机在这个大小上认出过的位置", w, h)
            self._save_calibration()
            return True
        return False

    def _layout_for(self, count: int, w: int, h: int, base: Calibration) -> Calibration | None:
        """count 张的标题位置：本机这个窗口大小上认出过的那份，没有就按 base 的卡距推算（先不存）。"""
        saved = self._layouts.get(count)
        if saved is not None and tuple(saved.size) == (w, h):
            return saved
        candidate = Calibration(_layout_boxes(base.boxes, count), (w, h), guess=True)
        return candidate if candidate.valid() else None

    def _follow_count(self, count: int, W: int, H: int) -> bool:
        """整块扫描数出的张数和定位不一样，但没认全、不能校准：标题位置马上按新张数排，认全后再存。"""
        base = self.calibration if self.calibrated_for(W, H) else Calibration.default(W, H)
        candidate = self._layout_for(count, W, H, base)
        if candidate is None:
            return False
        self._trial_from = None
        self._derived = None
        self.calibration = candidate
        self._layout_changed()
        log.info("海克斯卡片数改为 %d 张（整块扫描没认全：按现有卡距排，标题条认全后再存）", count)
        return True

    def alternate_count(self, w: int, h: int) -> bool:
        """这局还没认出海克斯、标题条这次没读到卡：下次按另一种张数的位置读（3 ↔ 4）。"""
        with self._track_lock:
            if self._trial_from is not None or not self.calibrated_for(w, h):
                return False
            cur = self.calibration
            home = self._layouts.get(cur.count)
            base = home if home is not None and tuple(home.size) == (w, h) else cur
            other = self._layout_for(4 if cur.count == 3 else 3, w, h, base)
            if other is None:
                return False
            self.calibration = other
            self._layout_changed()
            self._derived = other if other.guess and not base.guess else None
            if not self._alternating:
                self._alternating = True
                log.info("这局还没认出海克斯：标题条在三张、四张的位置之间轮流读%s",
                         "（另一种张数按现有卡距推算）" if other.guess or cur.guess else "")
            return True

    def try_other_count(self, w: int, h: int) -> bool:
        """标题条读到半截名字：先按另一种张数的位置试读，已经在试读则换回并返回 False 交给整块扫描。"""
        with self._track_lock:
            if self._trial_from is not None:
                self._end_trial(revert=True, why="又读到半截名字")
                return False
            if not self.calibrated_for(w, h):
                return False
            other = 4 if self._n() == 3 else 3
            candidate = self._layout_for(other, w, h, self.calibration)
            if candidate is None:
                return False
            self._trial_from, self._trial_at = self.calibration, time.monotonic()
            self._derived = None
            self.calibration = candidate
            self._layout_changed()
            self._garbled_reads = 0
            log.info("标题条读到半截名字：先按 %d 张的位置试读（现为 %d 张）", other, self._trial_from.count)
            return True

    def _end_trial(self, revert: bool, why: str = "") -> None:
        prior, self._trial_from = self._trial_from, None
        if not revert or prior is None:
            return
        if self.calibration is not None and tuple(prior.size) == tuple(self.calibration.size):
            tried = self._n()
            self.calibration = prior
            self._derived = (prior if prior.guess and any(
                tuple(c.size) == tuple(prior.size) and not c.guess for c in self._layouts.values()
            ) else None)
            self._layout_changed()
            log.info("按 %d 张的位置也没认出卡（%s），换回 %d 张", tried, why, prior.count)

    @property
    def layout_suspect(self) -> bool:
        """标题条连续读到多列高置信度但无法匹配的残缺名字（多半是 3/4 张布局错位）。"""
        return self._garbled_reads >= GARBLED_READS or (
            self._garbled_reads > 0 and time.monotonic() - self._garbled_since >= GARBLED_HOLD_S)

    def clear_layout_suspect(self) -> None:
        with self._track_lock:
            self._garbled_reads = 0

    @property
    def non_offer_screen(self) -> bool:
        """标题条刚读到的是属性碎片界面（不是三选一）。"""
        return time.monotonic() < self._non_offer_until

    @property
    def ocr(self):
        if self._ocr is None:
            self._ocr = get_ocr(self.game_lang)
        return self._ocr

    def clear_tracking(self) -> None:
        """离开对局时保留定位校准，丢弃上一局标题与待确认读数。"""
        with self._track_lock:
            self._end_trial(revert=True, why="对局结束")
            n = self._n()
            self._last_fp = self._last_result = self._last_window = None
            self._cells = [None] * n
            self._stable = None
            self._pending = [None] * n
            self._low_match_reads = 0
            self._retry_reads = 0
            self._retry_wanted = False
            self._garbled_reads = 0
            self._non_offer_until = 0.0
            self._alternating = False

    def set_matcher(self, matcher: NameMatcher) -> None:
        with self._track_lock:
            self.matcher = matcher
            self._last_fp = None
            self._cells = [None] * self._n()
            self._low_match_reads = 0
            self._retry_reads = 0
            self._retry_wanted = False

    def set_rarities(self, rarities: dict[str, str] | None) -> None:
        with self._track_lock:
            self.rarities = dict(rarities or {})
            self._last_fp = None
            self._cells = [None] * self._n()
            self._low_match_reads = 0
            self._retry_reads = 0
            self._retry_wanted = False

    def invalidate(self) -> None:
        """手动要求重新识别：清空标题条指纹缓存。"""
        with self._track_lock:
            self._last_fp = None

    def calibrated_for(self, w: int, h: int) -> bool:
        with self._track_lock:
            return self.calibration is not None and tuple(self.calibration.size) == (w, h)

    def confirmed_for(self, w: int, h: int) -> bool:
        with self._track_lock:
            return (self.calibration is not None and tuple(self.calibration.size) == (w, h)
                    and (not self.calibration.guess or self.calibration is self._derived))

    def ensure_calibration(self, w: int, h: int) -> None:
        """这个窗口大小还没校准过：先用本机记住的另一种大小，没有再用默认位置。"""
        with self._track_lock:
            if not self.calibrated_for(w, h):
                if self._trial_from is not None:
                    self.calibration = self._trial_from
                self._trial_from = None
                self._derived = None
                if not self._use_saved_size(w, h):
                    if self._parked is None:
                        here = self._known_here()
                        if here is not None and tuple(here[0].size) != (w, h):
                            self._parked = here
                    self.calibration = Calibration.default(w, h)
                self._layout_changed()

    def reset_calibration(self) -> None:
        with self._track_lock:
            self._trial_from = None
            self._derived = None
            self.calibration = None
            self._layouts = {}
            self._spare = self._parked = None
            self._alternating = False
            self._garbled_reads = 0
            self._non_offer_until = 0.0
            self._layout_changed()
            if self.calib_path:
                try:
                    self.calib_path.unlink(missing_ok=True)
                except OSError as e:
                    log.warning("校准文件删不掉：%s", e)

    def _save_calibration(self) -> None:
        # 写盘前再查一次：任何路径都不该把坏几何留在玩家机器上；原子写防写一半损坏（移植 upstream 1.3.1）。
        with self._track_lock:
            if self.calib_path and self.calibration and self.calibration.valid():
                if self._layouts and any(tuple(c.size) != tuple(self.calibration.size) for c in self._layouts.values()):
                    self._layouts = {}
                if not self.calibration.guess:
                    self._layouts[self.calibration.count] = self.calibration
                layouts = {str(n): {"boxes": c.boxes, "size": c.size} for n, c in sorted(self._layouts.items())}
                data = {"boxes": self.calibration.boxes, "size": self.calibration.size, "layouts": layouts}
                parked = self._parked
                if (parked is not None and not self.calibration.guess
                        and tuple(parked[0].size) != tuple(self.calibration.size)):
                    self._spare, self._parked = parked, None
                spare = self._spare
                if spare is not None and tuple(spare[0].size) != tuple(self.calibration.size):
                    data["previous"] = {
                        "boxes": spare[0].boxes, "size": spare[0].size,
                        "layouts": {str(n): {"boxes": c.boxes, "size": c.size}
                                    for n, c in sorted(spare[1].items())},
                    }
                try:
                    atomic_write_text(self.calib_path, json.dumps(data))
                except OSError as e:
                    log.warning("校准文件写不进去：%s", e)

    # ---------- 1. 全区域扫描 ----------

    def scan_full(self, frame: np.ndarray, origin: tuple[int, int] = (0, 0)) -> Offer | None:
        """frame 为整个游戏客户区。找到 ≥2 张卡返回 Offer；3 张齐全时顺便校准。"""
        t0, c0 = time.perf_counter(), time.thread_time()
        try:
            with self._track_lock:
                return self._scan_full(frame, origin)
        finally:
            self.cost["full"] += 1
            self.cost["full_s"] += time.perf_counter() - t0
            self.cost["full_cpu"] += time.thread_time() - c0

    def _scan_full(self, frame: np.ndarray, origin: tuple[int, int]) -> Offer | None:
        H, W = frame.shape[:2]
        if not self.calibrated_for(W, H):
            self._stable = None
            self._pending = [None] * self._n()
        x0, y0, x1, y1 = _band(W, H)
        band = frame[y0:y1, x0:x1]
        scale = detect_scale(band.shape[1])
        lines = self.ocr.detect(fit_width(band, DETECT_MAX_W))
        hits: list[tuple[TextLine, str, float]] = []
        for ln in lines:
            aid, sc = self.matcher.match(ln.text)
            if aid:
                bx = tuple(int(v / scale) for v in ln.box)
                hits.append((TextLine(ln.text, ln.score, (bx[0] + x0, bx[1] + y0, bx[2] + x0, bx[3] + y0)), aid, sc))
        group = self._pick_row(hits, H)
        # 原始识别计数先记下：即使几何被拒/不足两张，也说明标题文字是认出来的。
        self.last_read = {"matched": len({aid for _, aid, _ in group if aid}),
                          "fresh": True, "source": "full", "observation": self._observation}
        if len(group) < 2:
            return None
        # 同一个海克斯在两处命中不算两张卡（1.1.1 日志里出现过 ['死亡之舞', '', '死亡之舞']）。
        if len({aid for _, aid, _ in group if aid}) < 2:
            now = time.monotonic()
            if now - getattr(self, "_duplicate_rejected_at", float("-inf")) >= 60:
                self._duplicate_rejected_at = now
                log.info("拒绝整块识别：匹配列=%d，但不足两个不同海克斯名", len(group))
            return None
        group.sort(key=lambda t: t[0].cx)
        count, idx = self._layout_columns(group, W, H)
        slots, texts, scores, boxes = self._assign_columns(group, W, count, idx)
        full_row = len(group) == count
        if full_row:
            if not self._calibrate(group, W, H):
                return None  # 不发布错误位置，也不污染已确认的校准。
            boxes = self.calibration.pixel_boxes(W, H)
        else:
            if count != self._n():
                self._follow_count(count, W, H)
            else:
                # 整块扫描已经看到卡片，旧条带的空缓存不能遮住这次恢复。
                self._last_fp = self._last_result = self._last_window = None
                self._cells = [None] * self._n()
        self._low_match_reads = 0
        self._retry_reads = 0
        self._retry_wanted = False
        self._garbled_reads = 0
        self._non_offer_until = 0.0
        ox, oy = origin
        sboxes = [None if b is None else (b[0] + ox, b[1] + oy, b[2] + ox, b[3] + oy) for b in boxes]
        self._observation += 1
        offer = Offer(slots, texts, scores, sboxes, padded=full_row,
                      source="full", observation=self._observation)
        offer = self._stabilize(offer, [True] * count)
        log.debug("海克斯OCR source=full observation=%d raw=%r matches=%r scores=%r",
                  offer.observation, texts, slots, scores)
        return offer

    @staticmethod
    def _pick_row(hits, H):
        """同一水平线上、间距像一组海克斯卡的匹配项；支持三选一和四选一（移植 upstream 1.3.1）。"""
        best: list = []
        for ln, _, _ in hits:
            row = [t for t in hits if abs(t[0].cy - ln.cy) < 0.03 * H]
            row.sort(key=lambda t: -t[2])
            uniq = AugmentDetector._fitting_cards(row, H)
            if len(uniq) > len(best):
                best = uniq
        return best

    @staticmethod
    def _fitting_cards(row, H) -> list:
        """从同一行的匹配里挑间距像一组海克斯卡的几张（4、3 或 2 张、无重复 ID）。"""
        pool = row[:10]  # 已按分数从高到低；同一列的标题和干扰条都在里面
        for n in (4, 3, 2):
            fits = [c for c in itertools.combinations(pool, n)
                    if len({t[1] for t in c}) == n
                    and AugmentDetector._card_spacing([t[0].cx for t in c], H)]
            if fits:
                return list(max(fits, key=lambda c: AugmentDetector._fit_rank(c, H)))
        return []

    @staticmethod
    def _fit_rank(cards, H):
        c = sorted(t[0].cx for t in cards)
        gaps = np.diff(c)
        even = len(c) >= 3 and AugmentDetector._even(c, H)
        unit = float(np.mean(gaps)) if even else float(min(gaps))
        if len(c) == 2:
            unit /= max(1, round(unit / (CARD_SPACING_H * H)))
        off = abs(unit / (CARD_SPACING_H * H) - 1)
        spread = float(np.max(np.abs(gaps - np.mean(gaps)))) / float(np.mean(gaps)) if even else 0.0
        return (even, -round(off * 10), -round(spread * 20), sum(t[2] for t in cards))

    @staticmethod
    def _card_spacing(centers, H) -> bool:
        c = sorted(centers)
        if len(c) >= 3 and AugmentDetector._even(c, H):
            return True
        if len(c) == 3:
            gaps = np.diff(c)
            s = float(min(gaps))
            return 0.2 * H <= s <= 0.5 * H and abs(float(max(gaps)) / s - 2) <= 0.3
        if len(c) == 2:
            gap = c[1] - c[0]
            if 0.2 * H <= gap <= 0.5 * H:
                return True  # 相邻两张：和三/四张齐全时允许的卡距范围一样
            k = gap / (CARD_SPACING_H * H)
            return round(k) in (2, 3) and abs(k - round(k)) <= 0.2
        return False

    @staticmethod
    def _even(centers, H) -> bool:
        """卡片等距、间距像海克斯卡（约 0.34 个窗口高度）。"""
        gaps = np.diff(sorted(centers))
        if not len(gaps):
            return False
        mean = float(np.mean(gaps))
        return 0.2 * H <= mean <= 0.5 * H and float(np.max(np.abs(gaps - mean))) <= 0.15 * mean

    @staticmethod
    def _layout_columns(group, W, H) -> tuple[int, list[int] | None]:
        """判断这一排是三选一还是四选一，以及每张在第几列（移植 upstream 1.1.7）。
        三选一的卡心在中线与中线±1 个卡距，四选一在中线±0.5、±1.5 个卡距。"""
        centers = [t[0].cx for t in group]
        if len(group) == 4:
            return 4, [0, 1, 2, 3]
        spacing = None
        if len(group) == 3 and AugmentDetector._even(centers, H):
            spacing = (centers[2] - centers[0]) / 2
        elif len(group) == 3:
            gaps = np.diff(centers)
            spacing = float(min(gaps))
            if not (0.2 * H <= spacing <= 0.5 * H) or abs(float(max(gaps)) / spacing - 2) > 0.3:
                return 3, None
        elif len(group) == 2:
            spacing = CARD_SPACING_H * H
            k = (centers[1] - centers[0]) / spacing
            if round(k) not in (1, 2, 3) or abs(k - round(k)) > 0.2:
                return 3, None
        if not spacing:
            return 3, None
        offsets = [(c - W / 2) / spacing for c in centers]

        def fit(slots):
            cols = [min(range(len(slots)), key=lambda j: abs(u - slots[j])) for u in offsets]
            worst = max(abs(u - slots[c]) for u, c in zip(offsets, cols))
            return (cols, worst) if len(set(cols)) == len(cols) else (None, math.inf)

        _three, err3 = fit([-1.0, 0.0, 1.0])
        four, err4 = fit([-1.5, -0.5, 0.5, 1.5])
        if four is not None and err4 < 0.25 and err4 < err3:
            return 4, four
        return 3, None

    @staticmethod
    def _assign_columns(group, W, count: int = 3, idx: list[int] | None = None):
        """把识别到的卡片放进各列。三选一只有两张时按左右对称推断缺的是哪张；四选一由 _layout_columns 给出。"""
        slots: list[str | None] = [None] * count
        texts = [""] * count
        scores = [0.0] * count
        boxes: list = [None] * count
        if idx is not None:
            pass
        elif len(group) == 3:
            idx = [0, 1, 2]
        else:
            a, b = group[0][0].cx, group[1][0].cx
            mid = W / 2
            gap = b - a
            if abs((a + b) / 2 - mid) < 0.25 * gap:
                idx = [0, 2]          # 左右两张，中间缺
            elif abs(a - mid) < 0.25 * gap:
                idx = [1, 2]          # 中、右
            else:
                idx = [0, 1]          # 左、中
        for i, (ln, aid, sc) in zip(idx, group):
            slots[i], texts[i], scores[i], boxes[i] = aid, ln.text, sc, ln.box
        return slots, texts, scores, boxes

    @staticmethod
    def _calibration_candidate(group, W, H) -> Calibration:
        centers = [t[0].cx for t in group]
        spacing = (centers[-1] - centers[0]) / (len(centers) - 1)
        th = int(np.median([t[0].h for t in group]))
        cy = float(np.median([t[0].cy for t in group]))
        half_w = min(0.42 * spacing, centers[0], W - centers[-1])
        half_w = max(half_w, 0.25 * spacing) if half_w > 0 else 0.42 * spacing
        half_h = 0.9 * th
        boxes = [((c - half_w) / W, (cy - half_h) / H, (c + half_w) / W, (cy + half_h) / H) for c in centers]
        return Calibration(boxes, (W, H))

    def _calibrate(self, group, W, H) -> bool:
        candidate = self._calibration_candidate(group, W, H)
        if not candidate.valid():
            # 拒绝时不改 self.calibration、不写盘：旧的有效校准继续用。
            now = time.monotonic()
            if now - getattr(self, "_geometry_rejected_at", float("-inf")) >= 60:
                self._geometry_rejected_at = now
                log.warning("拒绝三选一校准：标题区域越界、重叠或顺序错误 boxes=%s @ %dx%d",
                            candidate.boxes, W, H)
            return False
        before = self._n()
        self._trial_from = None
        self._derived = None
        self.calibration = candidate
        if candidate.count != before:
            self._layout_changed()
            log.info("海克斯卡片数改为 %d 张", candidate.count)
        else:
            # 定位框变更后不能用旧条带的近似指纹命中旧坐标。
            self._last_fp = self._last_result = self._last_window = None
            self._cells = [None] * self._n()
            self._low_match_reads = 0
            self._retry_reads = 0
            self._retry_wanted = False
        self._save_calibration()
        log.info("已校准%s标题位置：%s @ %dx%d", "四选一" if candidate.count == 4 else "三选一", candidate.boxes, W, H)
        return True

    # ---------- 2. 已校准的轻量检查 ----------

    def strip_rect(self, win: Rect) -> Rect | None:
        """三个标题框的外接矩形（屏幕坐标），只截这一条。"""
        with self._track_lock:
            if not self.calibrated_for(win.width, win.height):
                return None
            pb = self.calibration.pixel_boxes(win.width, win.height)
            has_rarities = bool(self.rarities)
        x0, y0 = min(b[0] for b in pb), min(b[1] for b in pb)
        x1, y1 = max(b[2] for b in pb), max(b[3] for b in pb)
        if has_rarities:
            from .cardframe import frame_strip_bounds
            bounds = frame_strip_bounds(pb, win.height)
            if bounds:
                x0, y0, x1, y1 = bounds
                x0, x1 = max(0, x0), min(win.width, x1)
        return Rect(win.left + x0, win.top + y0, x1 - x0, y1 - y0)

    RECHECK_SECONDS = 5.0
    PENDING_SECONDS = 0.9
    LOW_MATCH_READS = 3  # 已稳定后，最多容忍三个真实低识别批次；之后才算卡片消失。
    RETRY_MAX = 3        # 无有效结果但画面疑似有卡时，静止画面下最多立即重试的次数。

    def check_strip(self, strip: np.ndarray, win: Rect) -> Offer | None:
        """strip 为 strip_rect 截图。画面没变化时直接复用上次结果（确认失败/立即重试期间除外）。"""
        with self._track_lock:
            if not self.calibrated_for(win.width, win.height):
                return None
            self._fit_tracking()
            fp = fingerprint(strip)
            now = time.monotonic()
            changed = self._last_window != win or fp_changed(self._last_fp, fp)
            if changed:
                self._retry_reads = 0
                self._retry_wanted = False
            active = self._last_result is not None
            confirming = self._stable is not None and 0 < self._low_match_reads < self.LOW_MATCH_READS
            retrying = (not changed and not active and not confirming
                        and self._retry_wanted and self._retry_reads < self.RETRY_MAX
                        and not self.non_offer_screen)
            due = any(c is None for c in self._cells) or (active and any(
                now - c["at"] >= self.RECHECK_SECONDS for c in self._cells))
            if (not changed and not due and not any(self._pending)
                    and not confirming and not retrying):
                if (self._non_offer_until > 0 and now < self._non_offer_until
                        and sum(1 for c in self._cells
                                if c is not None and not c["aid"] and _non_offer_title(c["text"])) >= 2):
                    self._non_offer_until = now + NON_OFFER_HOLD_S  # 画面没变，还是那个碎片界面
                if self._trial_from is not None and now - self._trial_at >= TRIAL_S:
                    self._end_trial(revert=True, why="超时")
                log.debug("海克斯OCR source=cache observation=%d", self._observation)
                return replace(self._last_result, source="cache") if self._last_result else None
            if self._last_window != win:
                self._cells = [None] * self._n()
                self._low_match_reads = 0
            if retrying:
                self._retry_reads += 1
            self._last_fp = fp
            self._last_window = win
            t0, c0 = time.perf_counter(), time.thread_time()
            try:
                return self._read_strip(strip, win, retrying=retrying)
            finally:
                self.cost["strip"] += 1
                self.cost["strip_s"] += time.perf_counter() - t0
                self.cost["strip_cpu"] += time.thread_time() - c0

    def _read_strip(self, strip: np.ndarray, win: Rect, *, retrying: bool = False) -> Offer | None:
        pb = self.calibration.pixel_boxes(win.width, win.height)
        n = len(pb)
        region = self.strip_rect(win)
        if region is None:
            return None
        sx, sy = region.left - win.left, region.top - win.top
        rarities = [None] * n
        if self.rarities:
            from .cardframe import classify_card_frames
            rarities = classify_card_frames(strip, pb, strip_origin=(sx, sy), window_height=win.height)
        slots: list[str | None] = []
        texts, scores, boxes, fresh = [], [], [], []
        now = time.monotonic()
        confirming = self._stable is not None and 0 < self._low_match_reads < self.LOW_MATCH_READS
        prev_counts: dict[str, int] = {}
        if retrying or confirming:
            for c in self._cells:
                if c is not None and c["aid"]:
                    prev_counts[c["aid"]] = prev_counts.get(c["aid"], 0) + 1
        for i, (x0, y0, x1, y1) in enumerate(pb):
            crop = strip[y0 - sy:y1 - sy, x0 - sx:x1 - sx]
            fp = fingerprint(crop)
            old = self._cells[i]
            # 确认或立即重试期间绕开像素缓存，只重读上一批没认出或重复命中的列；其余列沿用读数。
            retry_col = ((confirming or retrying) and old is not None
                         and (old["aid"] is None or prev_counts.get(old["aid"], 0) > 1))
            read = (old is None or fp_changed(old["fp"], fp) or self._pending[i] is not None
                    or (self._last_result is not None and now - old["at"] >= self.RECHECK_SECONDS)
                    or retry_col)
            if read:
                scale = REC_HEIGHT / max(1, crop.shape[0])
                txt, conf = self.ocr.recognize(_resize(crop, scale))
                aid, sc = self.matcher.match(txt)
                if aid and rarities[i] and self.rarities.get(aid) != rarities[i]:
                    log.debug("海克斯颜色冲突 column=%d observed=%s match=%s", i, rarities[i], aid)
                    aid = None
                self._cells[i] = {"fp": fp, "at": now, "text": txt, "conf": conf, "aid": aid, "score": sc}
                self.cost["strip_ocr"] += 1
                log.debug("海克斯OCR source=strip column=%d raw=%r confidence=%.3f match=%r score=%.1f",
                          i, txt, conf, aid, sc)
            else:
                txt, aid, sc = old["text"], old["aid"], old["score"]
            fresh.append(read)
            slots.append(aid)
            texts.append(txt)
            scores.append(sc)
            boxes.append((win.left + x0, win.top + y0, win.left + x1, win.top + y1))
        if any(fresh):
            self._observation += 1
        offer = Offer(slots, texts, scores, boxes, padded=True, source="strip", observation=self._observation)
        distinct = len({aid for aid in slots if aid})
        has_duplicate = distinct < offer.matched()
        valid_offer = distinct >= 2 and not has_duplicate
        self.last_read = {"matched": distinct, "fresh": any(fresh),
                          "source": "strip", "observation": self._observation}
        if has_duplicate and any(fresh):
            if now - getattr(self, "_strip_duplicate_rejected_at", float("-inf")) >= 60:
                self._strip_duplicate_rejected_at = now
                log.info("拒绝标题条识别：出现重复海克斯名 slots=%r（匹配=%d 不同=%d）",
                         slots, offer.matched(), distinct)
            else:
                log.debug("拒绝标题条识别：出现重复海克斯名 slots=%r", slots)
        garbled = sum(1 for i, read in enumerate(fresh) if read and not slots[i]
                      and len(texts[i].strip()) >= 2 and self._cells[i]["conf"] >= GARBLED_CONF)
        shards = sum(1 for i in range(n) if not slots[i] and _non_offer_title(texts[i]))
        if not valid_offer and shards >= 2:
            if any(fresh):
                if not self.non_offer_screen:
                    log.info("标题条读到属性碎片界面 %s：不是三选一，%g 秒内不整块扫描", texts, NON_OFFER_HOLD_S)
                self._non_offer_until = now + NON_OFFER_HOLD_S
                self._garbled_reads = 0
                self.cost["non_offer"] = self.cost.get("non_offer", 0) + 1
            elif self._non_offer_until > 0 and now < self._non_offer_until:
                self._non_offer_until = now + NON_OFFER_HOLD_S
        elif any(fresh):
            self._non_offer_until = 0.0
            if not valid_offer and garbled >= 2:
                self._garbled_reads += 1
                if self._garbled_reads == 1:
                    self._garbled_since = now
                if self._garbled_reads == GARBLED_READS:
                    log.info("标题条连续 %d 次只读到半截名字 %s（当前按 %d 张卡读）",
                             GARBLED_READS, texts, n)
            else:
                self._garbled_reads = 0
        else:
            self._non_offer_until = 0.0
        if valid_offer:
            self._non_offer_until = 0.0
            if self._trial_from is not None:
                log.info("换按 %d 张的位置认出了卡（原为 %d 张）", n, self._trial_from.count)
                self._end_trial(revert=False)
                if not self.calibration.guess:
                    self._save_calibration()
        elif self._trial_from is not None and now - self._trial_at >= TRIAL_S:
            self._end_trial(revert=True, why="超时")
            return None
        if self.calibration.guess and valid_offer and distinct == n:
            self.calibration.guess = False  # 默认/推算位置在本机对上了，存下来
            self._derived = None
            self._save_calibration()
        if valid_offer:
            if self._low_match_reads:
                log.info("三选一跟踪恢复：低命中新观察=%d 本轮重读=%s", self._low_match_reads, fresh)
            self._low_match_reads = 0
            self._retry_reads = 0
            self._retry_wanted = False
            self._last_result = self._stabilize(offer, fresh)
        else:
            had_stable = self._stable is not None
            self._last_result = None
            for i, read in enumerate(fresh):
                if read:
                    self._pending[i] = None  # 本轮不可靠读数中断此前的“连续新观察”。
            # 暂不发布旧卡，只保留内部连续状态供短暂失败恢复。引擎仍按 3 次 None 关闭。
            # 确认期间绕过空缓存，仅重读失败列，三次 None 来自三个真实 OCR 批次。
            if self._stable is not None and any(fresh):
                self._low_match_reads += 1
                log.info("三选一跟踪待确认：低命中新观察=%d/%d 本轮重读=%s 命中=%d",
                         self._low_match_reads, self.LOW_MATCH_READS, fresh, distinct)
            if self._stable is None or self._low_match_reads >= self.LOW_MATCH_READS:
                self._stable = None
                self._pending = [None] * n
            if (not had_stable and self._last_result is None and self._stable is None
                    and not self.non_offer_screen
                    and (distinct == 1 or has_duplicate or sum(1 for r in rarities if r) >= 2)):
                self._retry_wanted = self._retry_reads < self.RETRY_MAX
            else:
                self._retry_wanted = False
                if self.non_offer_screen:
                    self._retry_reads = 0
        return self._last_result

    def _stabilize(self, offer: Offer, fresh: list[bool]) -> Offer:
        """单列只采纳连续的新 OCR 观察，短暂读空不重排整组；不无限保留旧卡。"""
        if self._stable is None or len(self._stable.slots) != len(offer.slots):
            self._stable = offer
            self._pending = [None] * len(offer.slots)
            return offer
        accepted = list(self._stable.slots)
        now = time.monotonic()
        for i, aid in enumerate(offer.slots):
            if not fresh[i]:
                continue
            if aid == accepted[i]:
                self._pending[i] = None
                continue
            prior = self._pending[i]
            first = prior["first"] if prior else now
            count = prior["count"]+1 if prior and prior["aid"] == aid else 1
            if count >= 2:
                accepted[i] = aid
                self._pending[i] = None
            else:
                self._pending[i] = {"aid": aid, "count": count, "first": first}
                if now-first >= self.PENDING_SECONDS:
                    accepted[i] = None
        stable = replace(offer, slots=accepted)
        log.debug("海克斯确认 observation=%d raw_matches=%r published=%r pending=%r",
                  offer.observation, offer.slots, accepted, [p is not None for p in self._pending])
        self._stable = stable
        return stable

    def card_evidence(self, image: np.ndarray, win: Rect, *, full: bool = False,
                      origin: tuple[int, int] | None = None) -> dict:
        """已有像素的保守三卡面板证据；不认字、不截图、不增加捕获或 OCR。

        strip 模式用标题条截图（origin 为它相对客户区的偏移；省略时按尺寸认回）；
        full 模式自己从整帧里截三张标题需要的那一条。几何未知或像素不符时 cards=0，
        调用方必须把 0 当“不确定”，不能当“没有卡”。matched 是最近一次真实读数。
        """
        from .cardframe import card_presence, frame_strip_bounds
        w, h = int(win.width), int(win.height)
        with self._track_lock:
            cal = self.calibration if self.calibrated_for(w, h) else Calibration.default(w, h)
            pb = cal.pixel_boxes(w, h)
            matched = int(self.last_read.get("matched") or 0)
        result = {"cards": 0, "labels": [None] * len(pb),
                  "frame": "full" if full else "strip", "width": w, "height": h,
                  "matched": matched}
        if image is None or getattr(image, "ndim", 0) != 3 or image.shape[2] < 3:
            return result
        bounds = frame_strip_bounds(pb, h)
        if bounds is None:
            return result
        if full:
            x0, y0 = max(0, bounds[0]), max(0, bounds[1])
            x1, y1 = min(image.shape[1], bounds[2]), min(image.shape[0], bounds[3])
            if x1 <= x0 or y1 <= y0:
                return result
            strip, oxy = image[y0:y1, x0:x1], (x0, y0)
        else:
            strip = image
            if origin is None:
                # 标题条是 strip_rect 截出来的：按宽高认回它相对客户区的偏移。
                tight = (min(b[0] for b in pb), min(b[1] for b in pb),
                         max(b[2] for b in pb), max(b[3] for b in pb))
                match = next((b for b in (bounds, tight)
                              if (image.shape[1], image.shape[0]) == (b[2]-b[0], b[3]-b[1])), None)
                if match is None:
                    return result
                oxy = (match[0], match[1])
            else:
                oxy = origin
        labels = card_presence(strip, pb, strip_origin=oxy, window_height=h)
        result["labels"] = list(labels)
        result["cards"] = sum(1 for label in labels if label)
        return result

    def column_of(self, x: int, y: int, win: Rect) -> int | None:
        """屏幕坐标 (x, y) 落在哪张卡的竖列上；用于记录玩家点了哪张。"""
        with self._track_lock:
            if not self.calibrated_for(win.width, win.height):
                return None
            pb = self.calibration.pixel_boxes(win.width, win.height)
        spacing = (pb[-1][0] - pb[0][0]) / max(1, len(pb) - 1)
        title_y = (pb[0][1] + pb[0][3]) / 2 + win.top
        if abs(y - title_y) > 0.35 * win.height:
            return None
        for i, b in enumerate(pb):
            cx = (b[0] + b[2]) / 2 + win.left
            if abs(x - cx) < spacing / 2:
                return i
        return None


def _shard_key(text: str) -> str:
    """比较用：去空白、小写，去掉结尾的「x2」（「ランダムのかけらx2」）。"""
    t = "".join(ch for ch in unicodedata.normalize("NFKC", text or "") if not ch.isspace()).lower()
    return t[:-2] if len(t) > 2 and t[-2] == "x" and t[-1].isdigit() else t


@lru_cache(maxsize=1)
def _shard_keys() -> frozenset[str]:
    from .. import i18n
    return frozenset(k for n in i18n.shard_names() if len(k := _shard_key(n)) >= 3)


@lru_cache(maxsize=1)
def _augment_keys() -> tuple[str, ...]:
    """各语言的海克斯名（比较用写法）：近似认碎片时，读到的字离哪个海克斯名更近或一样近就不算碎片。"""
    from .. import i18n
    keys = {_shard_key(n) for names in (i18n._table().get("augments") or {}).values() for n in names.values()}
    return tuple(sorted(k for k in keys if len(k) >= 2))


def _near(got: str, name: str) -> float:
    """读到的字和某个名字有多像（0–100）。比名字短的按片段比，但至少要有名字的六成长、4 个字。"""
    from rapidfuzz import fuzz
    if len(got) < len(name):
        return fuzz.partial_ratio(got, name) if len(got) >= max(4, 0.6 * len(name)) else 0.0
    return fuzz.ratio(got, name)


@lru_cache(maxsize=256)
def _near_shard(t: str) -> bool:
    best = max((_near(t, k) for k in _shard_keys()), default=0.0)
    return best >= SHARD_NEAR and all(_near(t, k) < best for k in _augment_keys())


def _non_offer_title(text: str) -> bool:
    """标题条读到的是属性碎片这类非海克斯的选择框：至少 3 个字，以「碎片」「Shard」「かけら」结尾，
    或者就是某个碎片名；认错一两个字、比任何海克斯名都像也算（移植 upstream 1.3.1）。"""
    t = _shard_key(text)
    if len(t) < 3:
        return False
    if t.endswith(NON_OFFER_SUFFIXES) or t in _shard_keys():
        return True
    return len(t) >= 4 and _near_shard(t)
