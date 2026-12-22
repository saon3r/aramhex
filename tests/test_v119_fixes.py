"""v1.1.9 移植 upstream v1.3.1 的修复与性能改进回归测试。"""

from __future__ import annotations

import json
import re
import threading
from types import SimpleNamespace

import numpy as np
import pytest

CJK = re.compile(r"[\u4e00-\u9fff]")


# ---------- 1. ChampSelectLayer.paintEvent 空数据不再 UnboundLocalError ----------


def test_champ_select_layer_paint_empty_clears_drawn_without_error(monkeypatch):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from lolhex.ui import overlay

    recorded = []
    monkeypatch.setattr(overlay.win, "set_drawn", lambda name, rects: recorded.append((name, list(rects))))
    layer = overlay.ChampSelectLayer()
    layer.cs = None
    layer.paintEvent(None)
    assert recorded == [("ChampSelectLayer", [])]


# ---------- 2. capture._bgra_to_bgr 与 release ----------


def test_capture_bgra_to_bgr_matches_slice_and_release_closes():
    from lolhex.vision import capture

    rng = np.random.default_rng(7)
    arr = rng.integers(0, 256, size=(64, 96, 4), dtype=np.uint8)
    fast = capture._bgra_to_bgr(arr)
    slow = np.ascontiguousarray(arr[:, :, :3])
    assert fast.shape == (64, 96, 3)
    assert fast.flags["C_CONTIGUOUS"]
    assert np.array_equal(fast, slow)

    closed = []

    class FakeMss:
        def close(self):
            closed.append(True)

    capture._local.mss = FakeMss()
    capture.release()
    assert closed == [True]
    assert getattr(capture._local, "mss", None) is None


# ---------- 3. 整屏扫描同排几何：描述里的干扰名不挤掉真卡 ----------


def test_pick_row_prefers_card_spacing_over_high_score_distractor():
    from lolhex.vision.detector import AugmentDetector
    from lolhex.vision.ocr import TextLine

    H = 1440
    # 真实三张卡中心间距约 0.34 * H ≈ 490 px
    real = [
        (TextLine("Juiced", 0.99, (700, 560, 860, 600)), "2016", 92.0),
        (TextLine("Adaptive Ward", 0.99, (1190, 560, 1350, 600)), "2138", 91.0),
        (TextLine("Snowday", 0.99, (1680, 560, 1840, 600)), "2088", 90.0),
    ]
    # 同排左卡旁边多读到一条描述里的高分海克斯名（偏离真实间距）
    distractor = (TextLine("Infernal Conduit", 0.99, (930, 562, 1080, 598)), "1001", 100.0)
    picked = AugmentDetector._pick_row([distractor] + real, H)
    assert {aid for _, aid, _ in picked} == {"2016", "2138", "2088"}


# ---------- 4. 属性碎片界面识别 ----------


def test_stat_shard_titles_recognized_and_real_augments_not_flagged():
    from lolhex import i18n
    from lolhex.vision.detector import _non_offer_title

    shards = i18n.shard_names()
    assert "Tenacity Shard" in shards
    assert "Care Package" in shards
    assert _non_offer_title("Tenacity Shard")
    assert _non_offer_title("Ability Haste Shard")
    assert _non_offer_title("Care Package")
    assert _non_offer_title("Tenacit Sharo")  # OCR 认错一两个字母
    assert _non_offer_title("韧性碎片")
    assert not _non_offer_title("Juiced")
    assert not _non_offer_title("Adaptive Ward")
    assert not _non_offer_title("Snowday")
    assert not _non_offer_title("")


def test_detector_marks_non_offer_screen_on_shard_strip_and_clears_on_offer():
    from lolhex.vision.detector import AugmentDetector, Calibration
    from lolhex.vision.matcher import NameMatcher
    from lolhex.vision.window import Rect

    reads = iter([
        ("Tenacity Shard", 0.95), ("Ability Haste Shard", 0.95), ("Armor Shard", 0.95),
        ("Juiced", 0.99), ("Adaptive Ward", 0.99), ("Snowday", 0.99),
    ])

    class FakeOCR:
        def recognize(self, _crop):
            return next(reads)

    matcher = NameMatcher({"2016": "Juiced", "2138": "Adaptive Ward", "2088": "Snowday"})
    det = AugmentDetector(matcher, ocr=FakeOCR())
    det.calibration = Calibration.default(2560, 1440)
    det.calibration.guess = False
    win = Rect(0, 0, 2560, 1440)
    sr = det.strip_rect(win)
    strip1 = np.full((sr.height, sr.width, 3), 20, np.uint8)
    assert det.check_strip(strip1, win) is None
    assert det.non_offer_screen is True
    assert det.cost["non_offer"] == 1

    # 画面换成真实三选一后立刻解除碎片标记
    strip2 = np.full((sr.height, sr.width, 3), 220, np.uint8)
    offer = det.check_strip(strip2, win)
    assert offer is not None and offer.matched() == 3
    assert det.non_offer_screen is False


# ---------- 5. 两档窗口分辨率校准记忆与原子写入 ----------


def test_calibration_remembers_previous_window_size_and_persists(tmp_path):
    from lolhex.vision.detector import AugmentDetector, Calibration

    path = tmp_path / "calibration.json"
    cal_4k = Calibration.default(3840, 2160)
    cal_4k.guess = False
    cal_1440 = Calibration.default(2560, 1440)
    cal_1440.guess = False

    det = AugmentDetector(matcher=None, calib_path=path)
    det.calibration = cal_4k
    det._save_calibration()

    # 切到 1440p（未认出前 4K 暂存在 _parked），认出后写盘进入 previous
    det.ensure_calibration(2560, 1440)
    assert det.calibration.guess is True
    det.calibration = cal_1440
    det._save_calibration()

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["size"] == [2560, 1440]
    assert saved["previous"]["size"] == [3840, 2160]

    # 重启加载后切回 4K，直接复用本机确认过的 4K 校准，不需要重新整块扫描
    det2 = AugmentDetector(matcher=None, calib_path=path)
    assert det2.confirmed_for(2560, 1440)
    det2.ensure_calibration(3840, 2160)
    assert det2.confirmed_for(3840, 2160)
    assert det2.calibration.boxes == cal_4k.boxes


# ---------- 6. NameMatcher 容错 ----------


def test_name_matcher_handles_rapidfuzz_exception_gracefully(monkeypatch):
    from lolhex.vision import matcher

    m = matcher.NameMatcher({"2016": "Juiced"})
    monkeypatch.setattr(matcher.process, "extractOne", lambda *_a, **_kw: (_ for _ in ()).throw(TypeError("boom")))
    assert m.match("Juicex") == (None, 0.0)


# ---------- 7. Settings._check_fields 拦截怪值和超大整数 ----------


def test_settings_load_guards_huge_numbers_and_bad_types(tmp_path):
    from lolhex.config import Settings

    cfg = tmp_path / "config.json"
    huge = "9" * 400
    cfg.write_text(
        '{"scan_interval_ms": ' + huge + ', "bootstrap_interval_s": -5, '
        '"match_threshold": 999, "smoothing_games": "bad", "overlay": "nope", "game_lang": "en_US"}',
        encoding="utf-8",
    )
    s = Settings.load(cfg)
    assert s.scan_interval_ms == 5000
    assert s.bootstrap_interval_s == 0.5
    assert s.match_threshold == 100.0
    assert s.smoothing_games == 300
    assert s.overlay is True
    assert s.game_lang == "en_US"


# ---------- 8. 命运之武器（3081）支持同流派多件与 style_max ----------


def test_destiny_style_v1_allows_multiple_same_style_and_honors_style_max(store):
    from lolhex.data.public import Dataset
    from test_public import _add_file

    store.static["items"] = {
        "4645": {"name": "Shadowflame", "icon": ""},
        "4646": {"name": "Stormsurge", "icon": ""},
        "3089": {"name": "Rabadon's Deathcap", "icon": ""},
        "2517": {"name": "Unending Hunger", "icon": ""},
    }
    cfg = {
        "103": {"3081": {
            "source": "stats",
            "recommendation_style": "destiny_style_v1",
            "style_max": 2,
            "show_winrate": True,
            "items": [
                {"item": "4646", "name": "风暴狂涌", "style": "AP", "games": 5000, "wins": 2700},
                {"item": "4645", "name": "影焰", "style": "AP", "games": 3300, "wins": 1700},
                {"item": "3089", "name": "灭世者的死亡之帽", "style": "AP", "games": 2000, "wins": 1020},
                {"item": "2517", "name": "无穷饥渴", "style": "新流派", "games": 1200, "wins": 620},
            ],
        }},
    }
    _add_file(store.dataset.folder, "hero_augment_items.json", cfg)
    store.dataset = Dataset(store.dataset.folder, store.dataset.origin)

    got = store.augment_items("103", "3081")
    assert got is not None
    # style_max=2：AP 最多两件，第三件（Deathcap）跳过，未知流派仍按装备列出补满第三行
    assert [r["item"] for r in got["items"]] == ["4646", "4645", "2517"]
    assert all("style" not in r for r in got["items"])


# ---------- 9. PublicStore 复用 bundled Dataset ----------


def test_public_store_reuses_cached_bundled_dataset(store):
    ds1 = store._bundled_dataset()
    ds2 = store._bundled_dataset()
    assert ds1 is ds2


# ---------- 10. ChampSelect Memo 静止大厅缓存 ----------


def test_memo_still_screen_cache_reuses_empty_result_until_hold_expires():
    from lolhex.vision import champselect

    now = [10.0]
    memo = champselect.Memo(clock=lambda: now[0])
    calls = []

    def fn(_crop):
        calls.append(1)
        return ("", 0.0)

    img = np.full((40, 40, 3), 80, np.uint8)
    assert memo("marker", img, fn, lambda r: bool(r[0])) == ("", 0.0)
    assert memo("marker", img.copy(), fn, lambda r: bool(r[0])) == ("", 0.0)
    assert len(calls) == 2

    # 第三次像素完全静止且在 STILL_HOLD_S 内：命中静止缓存，不调用 OCR
    now[0] = 11.0
    assert memo("marker", img.copy(), fn, lambda r: bool(r[0])) == ("", 0.0)
    assert len(calls) == 2
    assert memo.still_hits == 1

    # 超过 STILL_HOLD_S 后重新检查一次
    now[0] = 13.0
    assert memo("marker", img.copy(), fn, lambda r: bool(r[0])) == ("", 0.0)
    assert len(calls) == 3


# ---------- 11. 识别循环反复出错重启并提醒一次 ----------


def test_vision_restart_marks_failing_and_overlay_notifies_once(monkeypatch):
    from lolhex.engine import Engine
    from lolhex.ui import overlay

    monkeypatch.setattr(overlay.win, "find_game_window", lambda: None)
    monkeypatch.setattr(overlay.win, "find_client_window", lambda: None)

    eng = Engine.__new__(Engine)
    eng._lock = threading.RLock()
    eng.state = {"vision": {}}

    eng._note_vision_restart()
    eng._note_vision_restart()
    assert not eng.state["vision"].get("failing")
    eng._note_vision_restart()
    assert eng.state["vision"].get("failing") is True

    notes = []
    ov = overlay.Overlay.__new__(overlay.Overlay)
    ov.visible = True
    ov.notify = notes.append
    ov.engine = SimpleNamespace(snapshot=lambda: {"vision": {"failing": True}, "settings": {}, "phase": "idle"})
    ov.badges = SimpleNamespace(update_from=lambda *_a: None)
    ov.champ = SimpleNamespace(update_from=lambda *_a: None)
    ov.autoshot = SimpleNamespace(tick=lambda *_a: None)
    ov.panel = SimpleNamespace(
        update_from=lambda *_a: None,
        auto_hide=lambda *_a: None,
        isVisible=lambda: False,
        hide=lambda: None,
        typing_source=lambda: None,
    )
    ov._notify_vision_warnings = lambda _s: None
    ov._tick()
    ov._tick()
    assert len(notes) == 1
    assert "retrying" in notes[0].lower()
    assert not CJK.search(notes[0])


def test_settings_guards_bool_int_confusion_and_huge_float_overflow(tmp_path):
    from lolhex.config import Settings

    cfg = tmp_path / "config.json"
    huge = "9" * 400
    cfg.write_text(
        '{"scan_interval_ms": true, "match_threshold": ' + huge + ', '
        '"refresh_hours": false, "overlay": 1, "game_lang": "en_US"}',
        encoding="utf-8",
    )
    s = Settings.load(cfg)
    assert s.scan_interval_ms == 300
    assert s.match_threshold == 100.0
    assert s.refresh_hours == 6.0
    assert s.overlay is True


def test_calibration_parked_return_without_confirming_new_size(tmp_path):
    from lolhex.vision.detector import AugmentDetector, Calibration

    path = tmp_path / "calibration.json"
    cal_4k = Calibration.default(3840, 2160)
    cal_4k.guess = False
    det = AugmentDetector(matcher=None, calib_path=path)
    det.calibration = cal_4k
    det._save_calibration()

    # 切到未确认的 1440p 再切回 4K，不应丢失原有 4K 校准
    det.ensure_calibration(2560, 1440)
    assert det.calibration.guess is True
    det.ensure_calibration(3840, 2160)
    assert det.confirmed_for(3840, 2160)
    assert det.calibration.boxes == cal_4k.boxes


def test_destiny_unsplit_not_capped_by_style_max_and_invalid_style_max_ignored(store):
    from lolhex.data.public import Dataset
    from test_public import _add_file

    store.static["items"] = {
        "4645": {"name": "Shadowflame", "icon": ""},
        "4646": {"name": "Stormsurge", "icon": ""},
        "3089": {"name": "Rabadon's Deathcap", "icon": ""},
    }
    cfg = {
        "103": {"3081": {
            "source": "stats",
            "recommendation_style": "destiny_style_v1",
            "style_max": 1,
            "items": [
                {"item": "4646", "name": "风暴狂涌", "style": "不拆", "games": 5000, "wins": 2700},
                {"item": "4645", "name": "影焰", "style": "不拆", "games": 3300, "wins": 1700},
            ],
        }},
        "1": {"3081": {
            "source": "stats",
            "recommendation_style": "destiny_style_v1",
            "style_max": True,  # 非法布尔应忽略
            "items": [
                {"item": "4646", "name": "风暴狂涌", "style": "AP", "games": 5000, "wins": 2700},
                {"item": "4645", "name": "影焰", "style": "AP", "games": 3300, "wins": 1700},
                {"item": "3089", "name": "大帽", "style": "AP", "games": 2000, "wins": 1000},
            ],
        }},
    }
    _add_file(store.dataset.folder, "hero_augment_items.json", cfg)
    store.dataset = Dataset(store.dataset.folder, store.dataset.origin)

    assert [r["item"] for r in store.augment_items("103", "3081")["items"]] == ["4646", "4645"]
    assert [r["item"] for r in store.augment_items("1", "3081")["items"]] == ["4646", "4645", "3089"]


def test_vision_loop_restarts_on_crash_and_releases_capture(monkeypatch):
    from lolhex.engine import Engine
    from lolhex.vision import capture

    eng = Engine.__new__(Engine)
    eng._lock = threading.RLock()
    eng._stop = threading.Event()
    eng._vision_error = None
    eng.state = {"vision": {}}

    waits, releases, calls = [], [], [0]
    monkeypatch.setattr(capture, "release", lambda: releases.append(True))
    eng._stop.wait = lambda t=None: (waits.append(t), False)[1]

    def flaky_run():
        calls[0] += 1
        if calls[0] == 1:
            raise MemoryError("bad allocation")
        if calls[0] <= 3:
            raise RuntimeError("transient")
        eng._stop.set()

    eng._vision_run = flaky_run
    eng._vision_loop()
    assert calls[0] == 4
    assert waits[0] == eng.MEMORY_BACKOFF_S[0]
    assert waits[1] == 1.0
    assert len(releases) == 4
    assert eng.state["vision"].get("failing") is True

