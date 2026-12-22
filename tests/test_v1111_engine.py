"""v1.1.11 Engine recovery & data-sync regression tests (Audit 1.2, 2.2, 2.3, 2.5)."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from lolhex.config import Settings
from lolhex.engine import Engine
from lolhex.vision.detector import Offer
from lolhex.vision.window import Rect


def _non_blank_strip(h: int = 45, w: int = 600) -> np.ndarray:
    """High-contrast non-blank BGR frame (std >> 2.0)."""
    img = np.zeros((h, w, 3), np.uint8)
    img[:, ::2] = 200
    return img


def _blank_strip(h: int = 45, w: int = 600) -> np.ndarray:
    return np.zeros((h, w, 3), np.uint8)


class _StepStop:
    def __init__(self, limit: int, clock: list[float], dt: float = 0.3, on_step=None):
        self.steps = 0
        self.limit = limit
        self.clock = clock
        self.dt = dt
        self.on_step = on_step

    def is_set(self) -> bool:
        return self.steps >= self.limit

    def wait(self, _delay=None) -> bool:
        self.steps += 1
        self.clock[0] += self.dt
        if self.on_step is not None:
            self.on_step(self.steps)
        return self.is_set()


class _FakeDetector:
    def __init__(self, offer: Offer | None = None, raise_ocr: bool = False):
        self.offer = offer
        self.raise_ocr = raise_ocr
        self.check_calls = 0
        self.evidence_calls = 0
        self.full_calls = 0
        self.cost = {
            "strip": 0, "strip_s": 0.0, "strip_cpu": 0.0, "strip_ocr": 0,
            "full": 0, "full_s": 0.0, "full_cpu": 0.0,
        }
        self.last_read = {"matched": 0}
        self.rarities: dict[str, str | None] = {}
        self.matcher = None

    def ensure_calibration(self, _w: int, _h: int) -> None:
        return None

    def calibrated_for(self, _w: int, _h: int) -> bool:
        return True

    def confirmed_for(self, _w: int, _h: int) -> bool:
        return True

    def strip_rect(self, rect: Rect) -> Rect:
        return Rect(rect.left + 100, rect.top + 400, 600, 45)

    def check_strip(self, _strip, _rect: Rect):
        self.check_calls += 1
        if self.raise_ocr:
            from lolhex.vision.ocr_win import OcrUnavailable
            raise OcrUnavailable("en-GB")
        return self.offer

    def scan_full(self, _frame, _origin=(0, 0)):
        self.full_calls += 1
        return None

    def card_evidence(self, _image, _rect, full=False, origin=None):
        self.evidence_calls += 1
        return {"cards": 0, "matched": 0, "frame": "full" if full else "strip"}

    def clear_tracking(self) -> None:
        return None

    def set_matcher(self, matcher) -> None:
        self.matcher = matcher


def _sample_offer() -> Offer:
    return Offer(
        slots=["1029", "2128", "1053"],
        texts=["A", "B", "C"],
        scores=[100.0, 100.0, 100.0],
        boxes=[(100, 400, 260, 445), (300, 400, 460, 445), (500, 400, 660, 445)],
        padded=True,
        source="strip",
        observation=1,
    )


# ---------- Audit 1.2: in-loop capture failures clear stale badges & recover ----------

def test_repeated_grab_failures_clear_stale_badges_mark_failing_and_recover(store, tmp_path, monkeypatch):
    import lolhex.engine as engine_module
    from lolhex.vision import capture, window

    eng = Engine(Settings(scan_interval_ms=250, speed="standard"), home=tmp_path, store=store)
    eng.state["phase"] = "ingame"
    eng.state["hero_id"] = "17"
    det = _FakeDetector(offer=_sample_offer())
    eng._detector = det

    rect = Rect(0, 0, 1920, 1080)
    clock = [10.0]
    releases = []
    grab_calls = [0]
    fail_until_grab = [10]  # grab 1 succeeds, grabs 2..10 fail (9 errors = 3 recovery cycles), grab 11+ succeeds
    observed_after_3_errors = {}
    observed_at_failing = {}

    def fake_grab(_rect, mask=True):
        grab_calls[0] += 1
        if 2 <= grab_calls[0] <= fail_until_grab[0]:
            raise RuntimeError("GDI BitBlt failed")
        if grab_calls[0] == 1:
            return _non_blank_strip()
        det.offer = None
        return _non_blank_strip()

    def on_step(_step):
        # Capture state right after the 3rd failure (grab 4) and after 9th failure (grab 10)
        if grab_calls[0] == 4 and not observed_after_3_errors:
            observed_after_3_errors["offer"] = eng.state["offer"]
            observed_after_3_errors["evaluation"] = eng.state["evaluation"]
            observed_after_3_errors["releases"] = len(releases)
        if grab_calls[0] == 10 and not observed_at_failing:
            observed_at_failing["failing"] = eng.state["vision"].get("failing")
            observed_at_failing["releases"] = len(releases)

    # Use 0.1s ticks (< 0.25s scan_interval_ms) so idle sleep ticks occur between scans
    # and prove they do NOT reset consec_errors prematurely.
    eng._stop = _StepStop(limit=40, clock=clock, dt=0.1, on_step=on_step)
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(window, "lower_thread_priority", lambda: None)
    monkeypatch.setattr(window, "find_game_window", lambda: 1)
    monkeypatch.setattr(window, "client_rect", lambda _h: rect)
    monkeypatch.setattr(window, "is_foreground", lambda _h: True)
    monkeypatch.setattr(capture, "grab", fake_grab)
    monkeypatch.setattr(capture, "release", lambda: releases.append(clock[0]))

    eng._vision_run()

    # After 3 consecutive capture failures: stale offer/evaluation cleared and handle released.
    assert observed_after_3_errors["offer"] is None
    assert observed_after_3_errors["evaluation"] is None
    assert observed_after_3_errors["releases"] >= 1

    # After 9 consecutive capture failures (3 recovery cycles): failing flag raised.
    assert observed_at_failing["failing"] is True
    assert observed_at_failing["releases"] >= 3

    # After subsequent successful scan: failing cleared and restart history reset.
    assert grab_calls[0] >= 11
    assert eng.state["vision"].get("failing") is False
    assert eng._vision_restarts == []


def test_ocr_unavailable_does_not_trip_vision_failing_or_release(store, tmp_path, monkeypatch):
    import lolhex.engine as engine_module
    from lolhex.vision import capture, window

    eng = Engine(Settings(scan_interval_ms=250, speed="standard"), home=tmp_path, store=store)
    eng.state["phase"] = "ingame"
    eng._detector = _FakeDetector(raise_ocr=True)

    rect = Rect(0, 0, 1920, 1080)
    clock = [10.0]
    releases = []

    eng._stop = _StepStop(limit=12, clock=clock, dt=0.3)
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(window, "lower_thread_priority", lambda: None)
    monkeypatch.setattr(window, "find_game_window", lambda: 1)
    monkeypatch.setattr(window, "client_rect", lambda _h: rect)
    monkeypatch.setattr(window, "is_foreground", lambda _h: True)
    monkeypatch.setattr(capture, "grab", lambda _r, mask=True: _non_blank_strip())
    monkeypatch.setattr(capture, "release", lambda: releases.append(True))

    eng._vision_run()

    assert eng.state["vision"]["error"]["code"] == "ocr_unavailable"
    assert not eng.state["vision"].get("failing")
    assert releases == []


# ---------- Audit 2.5: sustained blank captures on calibrated strip path ----------

def test_calibrated_strip_blank_streak_sets_blank_clears_offer_and_recovers(store, tmp_path, monkeypatch):
    import lolhex.engine as engine_module
    from lolhex.vision import capture, window

    eng = Engine(Settings(scan_interval_ms=250, speed="standard"), home=tmp_path, store=store)
    eng.state["phase"] = "ingame"
    eng.state["hero_id"] = "17"
    det = _FakeDetector(offer=_sample_offer())
    eng._detector = det

    rect = Rect(0, 0, 1920, 1080)
    clock = [10.0]
    grab_n = [0]
    snap_after_1 = {}
    snap_after_4_blank = {}
    snap_after_5_blank = {}

    # Grab 1: non-blank (publishes offer)
    # Grabs 2..6: 5 consecutive blank strips
    # Grab 7+: non-blank again (recovers)
    def fake_grab(_rect, mask=True):
        grab_n[0] += 1
        if grab_n[0] == 1:
            return _non_blank_strip()
        if 2 <= grab_n[0] <= 6:
            return _blank_strip()
        det.offer = None
        return _non_blank_strip()

    def on_step(_step):
        if grab_n[0] == 1 and not snap_after_1:
            snap_after_1["offer"] = eng.state["offer"]
            snap_after_1["blank"] = eng.state["vision"]["blank"]
        elif grab_n[0] == 5 and not snap_after_4_blank:
            # 4 blank grabs (grabs 2, 3, 4, 5) — below threshold of 5
            snap_after_4_blank["blank"] = eng.state["vision"]["blank"]
            snap_after_4_blank["check_calls"] = det.check_calls
            snap_after_4_blank["evidence_calls"] = det.evidence_calls
        elif grab_n[0] == 6 and not snap_after_5_blank:
            # 5th consecutive blank grab
            snap_after_5_blank["blank"] = eng.state["vision"]["blank"]
            snap_after_5_blank["offer"] = eng.state["offer"]
            snap_after_5_blank["evaluation"] = eng.state["evaluation"]
            snap_after_5_blank["check_calls"] = det.check_calls
            snap_after_5_blank["evidence_calls"] = det.evidence_calls

    eng._stop = _StepStop(limit=8, clock=clock, dt=0.3, on_step=on_step)
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(window, "lower_thread_priority", lambda: None)
    monkeypatch.setattr(window, "find_game_window", lambda: 1)
    monkeypatch.setattr(window, "client_rect", lambda _h: rect)
    monkeypatch.setattr(window, "is_foreground", lambda _h: True)
    monkeypatch.setattr(capture, "grab", fake_grab)
    monkeypatch.setattr(capture, "release", lambda: None)

    eng._vision_run()

    # Initial non-blank frame published the offer.
    assert snap_after_1["offer"] is not None
    assert snap_after_1["blank"] is False

    # During brief blank streak (< 5): blank still False (tolerates brief dark flashes).
    assert snap_after_4_blank["blank"] is False

    # At 5th consecutive blank strip: blank=True, stale offer/evaluation cleared, and detector skipped.
    assert snap_after_5_blank["blank"] is True
    assert snap_after_5_blank["offer"] is None
    assert snap_after_5_blank["evaluation"] is None
    assert snap_after_5_blank["check_calls"] == snap_after_4_blank["check_calls"]
    assert snap_after_5_blank["evidence_calls"] == snap_after_4_blank["evidence_calls"]

    # After non-blank frames return: blank cleared back to False and detector resumed.
    assert eng.state["vision"]["blank"] is False
    assert det.check_calls > snap_after_5_blank["check_calls"]


# ---------- Audit 2.3: on_data_updated refreshes matcher, rarities, caches & re-evaluates ----------

def test_on_data_updated_refreshes_matcher_rarities_caches_and_reevaluates(store, tmp_path, monkeypatch):
    eng = Engine(Settings(game_lang="en_US"), home=tmp_path, store=store)
    eng.state["phase"] = "ingame"
    eng.state["hero_id"] = "17"

    # Detector supporting set_rarities()
    seen_rarities = []
    seen_matchers = []

    class DetectorWithSetter:
        rarities = {}

        def set_matcher(self, m):
            seen_matchers.append(m)

        def set_rarities(self, r):
            seen_rarities.append(dict(r))
            self.rarities = dict(r)

    eng._detector = DetectorWithSetter()
    eng._hm = (store.heroes, object())
    eng._panel_cache = ("17", {"stale": True})

    # Seed an active offer so _reevaluate() has work to do
    eng._on_offer(_sample_offer())
    old_eval = eng.state["evaluation"]
    assert old_eval is not None

    # Add a brand-new augment with rarity + English name, and tweak stats for an active offer slot
    store.augments["99999"] = {
        "id": "99999",
        "name": "新海克斯",
        "name_en": "Brand New Augment",
        "rarity": "prismatic",
        "modes": ["KIWI"],
    }
    rows = store.dataset.table(None)[1]["17"]
    rows["1029"] = {"games": 5000, "wins": 3500, "win_rate": 0.70}

    load_icons_calls = []
    monkeypatch.setattr(eng, "_load_icons", lambda download=True: load_icons_calls.append(download))

    eng.on_data_updated()

    assert len(load_icons_calls) == 1
    assert len(seen_matchers) == 1
    assert seen_matchers[0].match("Brand New Augment")[0] == "99999"
    assert len(seen_rarities) == 1
    assert seen_rarities[0]["99999"] == "prismatic"
    assert eng._hm is None
    assert eng._panel_cache == (None, None)
    assert eng.state["evaluation"] is not old_eval
    slot0 = eng.state["evaluation"]["slots"][0]
    assert slot0["augment_id"] == "1029" and slot0["win"] == pytest.approx(0.70, abs=0.01)


def test_on_data_updated_falls_back_to_rarities_attribute_without_setter(store, tmp_path, monkeypatch):
    eng = Engine(Settings(game_lang="en_US"), home=tmp_path, store=store)
    det = _FakeDetector()
    eng._detector = det
    store.augments["99998"] = {
        "id": "99998",
        "name": "测试海克斯",
        "name_en": "Fallback Rarity Augment",
        "rarity": "gold",
        "modes": ["KIWI"],
    }
    monkeypatch.setattr(eng, "_load_icons", lambda download=True: None)

    eng.on_data_updated()

    assert det.matcher is not None
    assert det.matcher.match("Fallback Rarity Augment")[0] == "99998"
    assert det.rarities["99998"] == "gold"


def test_data_loop_calls_on_data_updated(store, tmp_path, monkeypatch):
    eng = Engine(Settings(game_lang="en_US"), home=tmp_path, store=store)
    events = []
    monkeypatch.setattr(eng, "_warm_up", lambda: events.append("warm_up"))
    monkeypatch.setattr(store, "refresh", lambda: events.append("refresh"))
    monkeypatch.setattr(eng, "on_data_updated", lambda: events.append("on_data_updated"))
    monkeypatch.setattr(eng._data_wake, "wait", lambda _t=None: eng._stop.set())

    eng._data_loop()

    assert events == ["warm_up", "refresh", "on_data_updated"]


# ---------- Audit 2.2: newly released champions recognised via downloaded English names ----------

def test_build_hero_matcher_uses_downloaded_english_names_for_new_champions(store, tmp_path):
    eng = Engine(Settings(game_lang="en_US"), home=tmp_path, store=store)
    # Inject a brand-new champion ID absent from bundled i18n.json
    store.heroes["9999"] = {
        "id": "9999",
        "name": "新英雄名",
        "nick": "新英雄称号",
        "name_en": "Vaelor",
        "nick_en": "the Astral Weaver",
    }
    # And one missing both i18n and English metadata (must not leak Chinese in en_US mode)
    store.heroes["9998"] = {
        "id": "9998",
        "name": "纯中文英雄",
        "nick": "纯中文称号",
    }

    matcher = eng._build_hero_matcher()

    # Newly released champion matches by both downloaded English name and title
    assert matcher.match("Vaelor")[0] == "9999"
    assert matcher.match("the Astral Weaver")[0] == "9999"
    # Existing bundled champion still matches
    assert matcher.match("Ahri")[0] == "103"
    # Champion without English name does not leak Chinese name in en_US mode
    assert matcher.match("纯中文英雄")[0] is None


def test_build_hero_matcher_zh_cn_still_matches_chinese_names(store, tmp_path):
    eng = Engine(Settings(game_lang="zh_CN"), home=tmp_path, store=store)
    store.heroes["9999"] = {
        "id": "9999",
        "name": "云阿娜",
        "nick": "不屈之信",
        "name_en": "Yunara",
        "nick_en": "the Unbroken Faith",
    }

    matcher = eng._build_hero_matcher()

    assert matcher.match("云阿娜")[0] == "9999"
    assert matcher.match("不屈之信")[0].split("#")[0] == "9999"
