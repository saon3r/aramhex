"""v1.1.10 四选一完整支持、3↔4 自动切换、旧偏置校准自愈及属性碎片误报抑制测试。"""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from lolhex.vision.detector import (
    AugmentDetector,
    Calibration,
    GARBLED_READS,
    TRIAL_S,
    _band,
    detect_scale,
)
from lolhex.vision.matcher import NameMatcher
from lolhex.vision.ocr import TextLine
from lolhex.vision.window import Rect


NAMES4 = {
    "2016": "Juiced",
    "2138": "Adaptive Ward",
    "2088": "Snowday",
    "3081": "Weapon of Destiny",
}

# 2026-12-18 22:29:06 实机 4K 日志里记录下来的四选一前三张偏置框（旧版错当成三选一保存）
POLLUTED_3_OF_4 = [
    (0.13265755208333335, 0.39666666666666667, 0.29338411458333336, 0.4241666666666667),
    (0.32393359374999997, 0.39666666666666667, 0.48466015625000003, 0.4241666666666667),
    (0.51533984375, 0.39666666666666667, 0.6760664062499999, 0.4241666666666667),
]


def _make_full_detector(centers, names, path=None, W=3840, H=2160):
    x0, y0, x1, _y1 = _band(W, H)
    scale = detect_scale(x1 - x0)

    class OCR:
        def detect(self, _img):
            return [
                TextLine(name, 0.99, tuple(int(v * scale) for v in (cx - 100 - x0, 860 - y0, cx + 100 - x0, 900 - y0)))
                for name, cx in zip(names, centers)
            ]

    return AugmentDetector(NameMatcher(NAMES4), calib_path=path, ocr=OCR())


def test_four_card_full_scan_calibrates_four_without_overwriting_three(tmp_path):
    path = tmp_path / "calibration.json"
    cal3 = Calibration.default(3840, 2160, count=3)
    cal3.guess = False
    path.write_text(json.dumps({"boxes": cal3.boxes, "size": cal3.size}), encoding="utf-8")

    # 四选一实机 4K 卡心：约 0.213, 0.404, 0.596, 0.787 * 3840
    centers4 = [int(f * 3840) for f in (0.213, 0.404, 0.596, 0.787)]
    det = _make_full_detector(centers4, ["Juiced", "Adaptive Ward", "Snowday", "Weapon of Destiny"], path)
    assert det.confirmed_for(3840, 2160) and det.calibration.count == 3

    offer = det.scan_full(np.zeros((2160, 3840, 3), np.uint8))
    assert offer is not None
    assert offer.slots == ["2016", "2138", "2088", "3081"]
    assert offer.padded is True
    assert det.calibration.count == 4

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert len(saved["boxes"]) == 4
    assert set(saved["layouts"].keys()) == {"3", "4"}
    assert saved["layouts"]["3"]["boxes"] == [list(b) for b in cal3.boxes]


def test_three_of_four_cards_detected_as_four_layout_and_preserves_saved_three(tmp_path):
    """复现 12-18/12-19/12-20 实机故障：四选一里只认出前三张（0.132, 0.324, 0.515），不能覆写三选一校准。"""
    path = tmp_path / "calibration.json"
    cal3 = Calibration.default(3840, 2160, count=3)
    cal3.guess = False
    path.write_text(json.dumps({"boxes": cal3.boxes, "size": cal3.size}), encoding="utf-8")
    before = path.read_bytes()

    centers3of4 = [int((b[0] + b[2]) * 3840 / 2) for b in POLLUTED_3_OF_4]
    det = _make_full_detector(centers3of4, ["Juiced", "Adaptive Ward", "Snowday"], path)
    offer = det.scan_full(np.zeros((2160, 3840, 3), np.uint8))

    assert offer is not None
    assert offer.slots == ["2016", "2138", "2088", None]
    assert offer.padded is False
    # 立即切到 4 张卡的布局，但不覆写硬盘上已确认的 3 张校准
    assert det.calibration.count == 4
    assert path.read_bytes() == before
    assert 3 in det._layouts


def test_polluted_legacy_three_of_four_calibration_is_ignored_on_load(tmp_path, caplog):
    path = tmp_path / "calibration.json"
    path.write_text(json.dumps({"boxes": POLLUTED_3_OF_4, "size": [3840, 2160]}), encoding="utf-8")
    det = AugmentDetector(NameMatcher(NAMES4), calib_path=path)
    assert det.calibration is None
    assert "忽略旧版偏置的三张校准" in caplog.text


def test_alternate_count_switches_between_three_and_four_and_saves_both(tmp_path):
    path = tmp_path / "calibration.json"
    cal3 = Calibration.default(3840, 2160, count=3)
    cal3.guess = False
    path.write_text(json.dumps({"boxes": cal3.boxes, "size": cal3.size}), encoding="utf-8")

    reads = iter([
        ("Juiced", 0.99), ("Adaptive Ward", 0.99), ("Snowday", 0.99), ("Weapon of Destiny", 0.99),
    ])

    class FakeOCR:
        def recognize(self, _crop):
            return next(reads)

    det = AugmentDetector(NameMatcher(NAMES4), calib_path=path, ocr=FakeOCR())
    assert det.calibration.count == 3 and det.confirmed_for(3840, 2160)

    # 轮流切到推算的四张卡布局：confirmed_for 保持 True（不会退回高频整块扫描）
    assert det.alternate_count(3840, 2160) is True
    assert det.calibration.count == 4 and det.calibration.guess is True
    assert det.confirmed_for(3840, 2160) is True

    # 在四张卡布局上认全四张后自动保存 layouts["4"]，同时保留 layouts["3"]
    win = Rect(0, 0, 3840, 2160)
    sr = det.strip_rect(win)
    strip = np.full((sr.height, sr.width, 3), 80, np.uint8)
    offer = det.check_strip(strip, win)
    assert offer is not None and offer.slots == ["2016", "2138", "2088", "3081"]
    assert det.calibration.guess is False

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert set(saved["layouts"].keys()) == {"3", "4"}

    # 再轮流切回三张卡：直接复用已保存的确认三张布局
    assert det.alternate_count(3840, 2160) is True
    assert det.calibration.count == 3 and det.calibration.guess is False


def test_garbled_titles_trigger_try_other_count_and_revert_on_timeout():
    win = Rect(0, 0, 2560, 1440)
    reads = iter([
        ("Jui", 0.95), ("Adap", 0.95), ("Sno", 0.95),
        ("Jui", 0.95), ("Adap", 0.95), ("Sno", 0.95),
        ("", 0.0), ("", 0.0), ("", 0.0), ("", 0.0),
    ])

    class FakeOCR:
        def recognize(self, _crop):
            return next(reads)

    det = AugmentDetector(NameMatcher(NAMES4), ocr=FakeOCR())
    det.calibration = Calibration.default(2560, 1440, count=3)
    det.calibration.guess = False
    sr = det.strip_rect(win)

    for v in (40, 120):
        assert det.check_strip(np.full((sr.height, sr.width, 3), v, np.uint8), win) is None
    assert det.layout_suspect is True

    det.clear_layout_suspect()
    assert det.try_other_count(2560, 1440) is True
    assert det.calibration.count == 4

    # 试读超时后自动换回原来的 3 张卡布局
    det._trial_at = time.monotonic() - TRIAL_S - 1.0
    sr4 = det.strip_rect(win)
    assert det.check_strip(np.full((sr4.height, sr4.width, 3), 200, np.uint8), win) is None
    assert det.calibration.count == 3


def test_cardframe_supports_four_cards():
    from lolhex.vision import cardframe

    cal4 = Calibration.default(1920, 1080, count=4)
    pb = cal4.pixel_boxes(1920, 1080)
    bounds = cardframe.frame_strip_bounds(pb, 1080)
    assert bounds is not None
    w = bounds[2] - bounds[0]
    h = bounds[3] - bounds[1]
    strip = np.zeros((h, w, 3), np.uint8)
    labels = cardframe.card_presence(strip, pb, strip_origin=(bounds[0], bounds[1]), window_height=1080)
    assert len(labels) == 4


def test_stat_shard_screen_suppresses_cards_unrecognised_warning(store, tmp_path, monkeypatch):
    """复现 12-22 实机误报：属性碎片界面出现时不能触发「Cards are on screen, but no augment could be recognised」。"""
    from lolhex.config import Settings
    from lolhex.engine import Engine
    from lolhex.vision import capture, window

    eng = Engine(Settings(), home=tmp_path, store=store)
    eng.state["phase"] = "ingame"
    rect = Rect(0, 0, 2560, 1440)

    class ShardDetector:
        non_offer_screen = True
        layout_suspect = False
        cost = {"strip": 0, "strip_s": 0.0, "strip_cpu": 0.0, "strip_ocr": 0, "full": 0, "full_s": 0.0, "full_cpu": 0.0}

        def ensure_calibration(self, _w, _h):
            pass

        def calibrated_for(self, _w, _h):
            return True

        def confirmed_for(self, _w, _h):
            return True

        def strip_rect(self, _r):
            return Rect(0, 0, 100, 40)

        def check_strip(self, _strip, _r):
            return None

        def card_evidence(self, *_a, **_kw):
            raise AssertionError("card_evidence must not run when non_offer_screen is True")

    eng._detector = ShardDetector()
    ticks = [0]
    monkeypatch.setattr(window, "lower_thread_priority", lambda: None)
    monkeypatch.setattr(window, "find_game_window", lambda: 1234)
    monkeypatch.setattr(window, "client_rect", lambda _h: rect)
    monkeypatch.setattr(window, "is_foreground", lambda _h: True)
    monkeypatch.setattr(capture, "grab", lambda _r, mask=True: np.zeros((40, 100, 3), np.uint8))
    monkeypatch.setattr(capture, "release", lambda: None)

    def stop_after_one(_t=None):
        ticks[0] += 1
        if ticks[0] >= 1:
            eng._stop.set()
        return eng._stop.is_set()

    eng._stop.wait = stop_after_one
    eng._vision_run()
    assert eng.state["vision"]["cards_unrecognised"] is None
    assert eng.state["vision"]["cards_unrecognised_event"] is None


def test_mainwindow_and_engine_support_four_card_offers(store, tmp_path):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from lolhex.config import Settings
    from lolhex.engine import Engine
    from lolhex.ui.mainwindow import MainWindow
    from lolhex.vision.detector import Offer

    eng = Engine(Settings(), home=tmp_path, store=store)
    eng.state["phase"] = "ingame"
    eng.state["hero_id"] = "17"
    offer4 = Offer(
        slots=["1029", "2128", "1053", None],
        texts=["A", "B", "C", ""],
        scores=[100.0, 100.0, 100.0, 0.0],
        boxes=[(0, 0, 10, 10)] * 4,
    )
    eng._on_offer(offer4)
    assert len(eng.state["offer"]["slots"]) == 4
    assert len(eng.state["evaluation"]["slots"]) == 4

    # correct_slot 支持第 4 格（index=3）
    eng.correct_slot(3, "1029")
    assert eng.state["offer"]["slots"][3] == "1029"

    # 主界面：四张卡时显示全部 4 格，三张卡时隐藏第 4 格
    ov = SimpleNamespace(set_visible=lambda _on: None, apply_corner=lambda: None)
    mw = MainWindow(eng, ov)
    try:
        mw._render_offer(eng.state["evaluation"], show_win=True)
        assert len(mw.offer_cards) == 4
        assert not mw._offer_frames[3].isHidden()

        ev3 = dict(eng.state["evaluation"], slots=eng.state["evaluation"]["slots"][:3])
        mw._render_offer(ev3, show_win=True)
        assert mw._offer_frames[3].isHidden()
    finally:
        mw.timer.stop()
        mw.close()


def test_card_failure_tracker_survives_single_alternating_miss():
    from lolhex.engine import CardFailureTracker

    tracker = CardFailureTracker()
    assert not tracker.observe(0.0, cards=3, matched=0, alternating=True)["active"]
    # 轮流切到另一种张数的一次 cards=0 不清零累计
    assert tracker.observe(0.3, cards=0, matched=0, alternating=True)["observations"] == 1
    assert not tracker.observe(0.6, cards=3, matched=0, alternating=True)["active"]
    assert tracker.observe(1.6, cards=3, matched=0, alternating=True)["fired"] is True
    # 连续两次都没看到卡框则正常清零
    tracker.observe(2.0, cards=0, matched=0, alternating=True)
    assert tracker.observe(2.3, cards=0, matched=0, alternating=True)["observations"] == 0


def test_four_card_all_bad_advice_uses_four_wording(store):
    from lolhex import recommend

    rows = store.dataset.table(None)[1]["17"]
    for aid in ("1029", "2128", "1053", "1373"):
        rows[aid] = {"games": 2000, "wins": 800, "win_rate": 0.40}
    ev = recommend.evaluate(store, "17", ["1029", "2128", "1053", "1373"])
    assert "None of the four is good" in ev["advice"]

