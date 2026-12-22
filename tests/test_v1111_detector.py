"""v1.1.11 标题条识别可靠性修复测试（Audit 1.3 / 1.4 / 1.5 / 2.3）。"""

from __future__ import annotations

import numpy as np
import pytest

from lolhex.vision import cardframe
from lolhex.vision import detector as detector_mod
from lolhex.vision.detector import AugmentDetector, Calibration, NON_OFFER_HOLD_S
from lolhex.vision.matcher import NameMatcher
from lolhex.vision.window import Rect


NAMES = {
    "2016": "Juiced",
    "2138": "Adaptive Ward",
    "2088": "Snowday",
    "3081": "Weapon of Destiny",
    "9998": "Starlight Surge",
    "9999": "Nova Pulse",
}


class QueueOCR:
    """按次返回预设 (text, conf) 列表的轻量 OCR 替身，记录总调用次数。"""

    def __init__(self, responses: list[tuple[str, float]]):
        self._responses = list(responses)
        self.calls = 0

    def recognize(self, _crop):
        self.calls += 1
        if not self._responses:
            return ("", 0.0)
        return self._responses.pop(0)


def _calibrated_detector(ocr, *, count: int = 3, guess: bool = False,
                         calib_path=None, rarities=None, size=(2560, 1440)):
    det = AugmentDetector(NameMatcher(NAMES), calib_path=calib_path, ocr=ocr, rarities=rarities)
    cal = Calibration.default(*size, count=count)
    cal.guess = guess
    det.calibration = cal
    return det


def _solid_strip(det: AugmentDetector, win: Rect, value: int) -> np.ndarray:
    sr = det.strip_rect(win)
    assert sr is not None
    return np.full((sr.height, sr.width, 3), value, np.uint8)


# ---------- Audit 1.3: 属性碎片界面切走后不再粘滞 ----------


@pytest.mark.parametrize("unreadable_row", [
    [("", 0.0), ("", 0.0), ("", 0.0)],
    [("Jui", 0.95), ("Adap", 0.95), ("Sno", 0.95)],
])
def test_stat_shard_pause_clears_when_screen_changes_to_unreadable(monkeypatch, unreadable_row):
    now = [100.0]
    monkeypatch.setattr(detector_mod.time, "monotonic", lambda: now[0])

    ocr = QueueOCR([
        ("Tenacity Shard", 0.95), ("Ability Haste Shard", 0.95), ("Armor Shard", 0.95),
        *unreadable_row,
    ])
    det = _calibrated_detector(ocr)
    win = Rect(0, 0, 2560, 1440)
    shard_strip = _solid_strip(det, win, 30)

    assert det.check_strip(shard_strip, win) is None
    assert det.non_offer_screen is True

    # 画面静止仍是碎片：缓存命中继续延长暂停
    now[0] = 103.0
    assert det.check_strip(shard_strip, win) is None
    assert det.non_offer_screen is True
    assert det._non_offer_until == pytest.approx(103.0 + NON_OFFER_HOLD_S)

    # 画面换成不可读的新画面：立刻解除碎片暂停
    now[0] = 104.0
    other_strip = _solid_strip(det, win, 200)
    assert det.check_strip(other_strip, win) is None
    assert det.non_offer_screen is False
    assert det._non_offer_until == 0.0

    # 后续在不可读的静止画面上命中缓存：绝不重新延长碎片暂停
    for t in (105.0, 110.0, 145.0):
        now[0] = t
        assert det.check_strip(other_strip, win) is None
        assert det.non_offer_screen is False
        assert det._non_offer_until == 0.0


# ---------- Audit 1.4: 静止画面首次误漏及时重试，正常空屏保持缓存 ----------


def test_stationary_single_match_retries_promptly_and_recovers():
    ocr = QueueOCR([
        ("Juiced", 0.99), ("", 0.0), ("", 0.0),          # 第 1 次只认出左卡
        ("Adaptive Ward", 0.99), ("Snowday", 0.99),      # 静止重试只重读未匹配的 2 列
    ])
    det = _calibrated_detector(ocr)
    win = Rect(0, 0, 2560, 1440)
    strip = _solid_strip(det, win, 90)

    assert det.check_strip(strip, win) is None
    assert ocr.calls == 3

    offer = det.check_strip(strip, win)
    assert offer is not None
    assert offer.slots == ["2016", "2138", "2088"]
    assert ocr.calls == 5
    assert det._retry_reads == 0


def test_stationary_card_frames_retry_promptly_and_recover(monkeypatch):
    monkeypatch.setattr(cardframe, "classify_card_frames", lambda *_a, **_kw: ["silver", "silver", "silver"])
    ocr = QueueOCR([
        ("", 0.0), ("", 0.0), ("", 0.0),
        ("Juiced", 0.99), ("Adaptive Ward", 0.99), ("Snowday", 0.99),
    ])
    rarities = {"2016": "silver", "2138": "silver", "2088": "silver"}
    det = _calibrated_detector(ocr, rarities=rarities)
    win = Rect(0, 0, 2560, 1440)
    strip = _solid_strip(det, win, 110)

    assert det.check_strip(strip, win) is None
    assert ocr.calls == 3

    offer = det.check_strip(strip, win)
    assert offer is not None
    assert offer.slots == ["2016", "2138", "2088"]
    assert ocr.calls == 6


def test_stationary_retry_stops_after_retry_max():
    # 首次 3 列读到 1 张卡，随后 RETRY_MAX 次重试每次重读 2 个空列，之后完全走缓存
    responses = [("Juiced", 0.99), ("", 0.0), ("", 0.0)]
    responses += [("", 0.0), ("", 0.0)] * AugmentDetector.RETRY_MAX
    ocr = QueueOCR(responses)
    det = _calibrated_detector(ocr)
    win = Rect(0, 0, 2560, 1440)
    strip = _solid_strip(det, win, 75)

    for _ in range(1 + AugmentDetector.RETRY_MAX):
        assert det.check_strip(strip, win) is None

    expected_ocr = 3 + 2 * AugmentDetector.RETRY_MAX
    assert ocr.calls == expected_ocr
    assert det.cost["strip"] == 1 + AugmentDetector.RETRY_MAX

    # 达到上限后继续静止：全部命中缓存，零额外 OCR
    for _ in range(5):
        assert det.check_strip(strip, win) is None
    assert ocr.calls == expected_ocr
    assert det.cost["strip"] == 1 + AugmentDetector.RETRY_MAX


def test_idle_empty_screen_hits_cache_with_zero_extra_ocr():
    ocr = QueueOCR([("", 0.0), ("", 0.0), ("", 0.0)])
    det = _calibrated_detector(ocr)
    win = Rect(0, 0, 2560, 1440)
    strip = _solid_strip(det, win, 40)

    assert det.check_strip(strip, win) is None
    assert ocr.calls == 3
    assert det.cost["strip"] == 1

    for _ in range(5):
        assert det.check_strip(strip, win) is None
    assert ocr.calls == 3
    assert det.cost["strip"] == 1


def test_stat_shard_screen_does_not_retry_even_with_card_frames(monkeypatch):
    monkeypatch.setattr(cardframe, "classify_card_frames", lambda *_a, **_kw: ["silver", "silver", "silver"])
    ocr = QueueOCR([
        ("Tenacity Shard", 0.95), ("Ability Haste Shard", 0.95), ("Armor Shard", 0.95),
    ])
    rarities = {"2016": "silver", "2138": "silver", "2088": "silver"}
    det = _calibrated_detector(ocr, rarities=rarities)
    win = Rect(0, 0, 2560, 1440)
    strip = _solid_strip(det, win, 55)

    assert det.check_strip(strip, win) is None
    assert det.non_offer_screen is True
    assert ocr.calls == 3

    for _ in range(3):
        assert det.check_strip(strip, win) is None
    assert ocr.calls == 3
    assert det.cost["strip"] == 1


# ---------- Audit 1.5: 快速标题条拒绝重复海克斯 ID，不确认猜测校准 ----------


@pytest.mark.parametrize("count,dup_titles,distinct_titles,expected_slots", [
    (3, ["Juiced", "Juiced", "Juiced"],
     ["Juiced", "Adaptive Ward", "Snowday"],
     ["2016", "2138", "2088"]),
    (3, ["Juiced", "Juiced", "Adaptive Ward"],
     ["Juiced", "Adaptive Ward", "Snowday"],
     ["2016", "2138", "2088"]),
    (4, ["Juiced", "Juiced", "Juiced", "Juiced"],
     ["Juiced", "Adaptive Ward", "Snowday", "Weapon of Destiny"],
     ["2016", "2138", "2088", "3081"]),
    (4, ["Juiced", "Juiced", "Adaptive Ward", "Snowday"],
     ["Juiced", "Adaptive Ward", "Snowday", "Weapon of Destiny"],
     ["2016", "2138", "2088", "3081"]),
])
def test_strip_rejects_duplicate_augments_and_does_not_confirm_calibration(
    tmp_path, count, dup_titles, distinct_titles, expected_slots
):
    calib_path = tmp_path / "calibration.json"
    ocr = QueueOCR([(t, 0.99) for t in dup_titles] + [(t, 0.99) for t in distinct_titles])
    det = _calibrated_detector(ocr, count=count, guess=True, calib_path=calib_path, size=(3840, 2160))
    win = Rect(0, 0, 3840, 2160)

    # 重复 ID：不发 Offer、不确认猜测校准、不写盘
    strip_dup = _solid_strip(det, win, 60)
    assert det.check_strip(strip_dup, win) is None
    assert det.calibration.guess is True
    assert not calib_path.exists()

    # 画面变成不同 ID 且认全：正常发 Offer 并确认保存校准
    strip_ok = _solid_strip(det, win, 180)
    offer = det.check_strip(strip_ok, win)
    assert offer is not None
    assert offer.slots == expected_slots
    assert det.calibration.guess is False
    assert calib_path.exists()


# ---------- Audit 2.3: set_rarities 更新稀有度表并清空条带缓存 ----------


def test_set_rarities_updates_table_and_invalidates_cached_strip(monkeypatch):
    monkeypatch.setattr(cardframe, "classify_card_frames", lambda *_a, **_kw: ["silver", "silver", "silver"])
    ocr = QueueOCR([
        ("Juiced", 0.99), ("Starlight Surge", 0.99), ("Nova Pulse", 0.99),
        ("Juiced", 0.99), ("Starlight Surge", 0.99), ("Nova Pulse", 0.99),
    ])
    # 初始稀有度表缺少新增海克斯 9998 / 9999，颜色校验会把它们误判剔除
    det = _calibrated_detector(ocr, rarities={"2016": "silver"})
    win = Rect(0, 0, 2560, 1440)
    strip = _solid_strip(det, win, 130)

    assert det.check_strip(strip, win) is None
    assert det._last_fp is not None
    assert det._cells[0] is not None

    # 刷新稀有度表：应立即清空缓存与重试状态，并不受调用方后续修改影响
    updated = {"2016": "silver", "9998": "silver", "9999": "silver"}
    det._low_match_reads = 2
    det._retry_reads = 2
    det.set_rarities(updated)
    updated["9999"] = "gold"

    assert det.rarities["9999"] == "silver"
    assert det._last_fp is None
    assert det._cells == [None, None, None]
    assert det._low_match_reads == 0
    assert det._retry_reads == 0

    # 同一静止画面再次检查时不再命中旧缓存，直接识别出新增海克斯
    offer = det.check_strip(strip, win)
    assert offer is not None
    assert offer.slots == ["2016", "9998", "9999"]
    assert ocr.calls == 6
