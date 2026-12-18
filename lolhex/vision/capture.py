"""屏幕截取：只截需要的矩形区域，返回 BGR numpy 数组。

使用 mss（GDI BitBlt）：无边框/窗口化下可用；独占全屏可能截到黑屏，界面会提示改无边框。
"""

from __future__ import annotations

import threading

import numpy as np

from . import window
from .window import Rect

_local = threading.local()


def _mss():
    inst = getattr(_local, "mss", None)
    if inst is None:
        import mss
        inst = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
        _local.mss = inst
    return inst


def grab(rect: Rect, mask: bool = True) -> np.ndarray:
    """截 rect 这块屏幕。mask=True（识别用）时把本程序浮窗画着的地方涂黑，不认自己画的字；
    自动截图要看浮窗摆得对不对，用 mask=False。"""
    shot = _mss().grab({"left": rect.left, "top": rect.top, "width": rect.width, "height": rect.height})
    arr = np.asarray(shot)  # BGRA
    # 移植 upstream 1.3.1：cvtColor 去掉透明通道，比跨步拷贝快得多（1080p 12 → 0.2 毫秒，4K 42 → 2.6 毫秒），结果逐字节相同
    img = _bgra_to_bgr(arr)
    if mask:
        mask_drawn(img, rect, window.drawn_rects())
    return img


def _bgra_to_bgr(arr: np.ndarray) -> np.ndarray:
    try:
        import cv2
        return cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)
    except Exception:  # 没装 cv2、数组形状怪：老做法
        return np.ascontiguousarray(arr[:, :, :3])


def release() -> None:
    """释放本线程持有的 mss 截屏句柄和缓存位图（不在局内时调用，避免 4K 位图常驻内存）。"""
    inst = getattr(_local, "mss", None)
    if inst is not None:
        _local.mss = None
        try:
            inst.close()
        except Exception:
            pass


def mask_drawn(img: np.ndarray, rect: Rect, drawn) -> int:
    """把 drawn（屏幕物理像素）和截图 rect 重叠的部分涂黑，返回涂了几块。"""
    n = 0
    h, w = img.shape[:2]
    for d in drawn:
        x0, y0 = max(0, d.left - rect.left), max(0, d.top - rect.top)
        x1, y1 = min(w, d.left + d.width - rect.left), min(h, d.top + d.height - rect.top)
        if x0 < x1 and y0 < y1:
            img[y0:y1, x0:x1] = 0
            n += 1
    return n


def is_blank(img: np.ndarray) -> bool:
    """全黑/几乎纯色：多半是独占全屏截不到。"""
    return img.size == 0 or float(img.std()) < 2.0
