"""v1.1.11 UI, AutoShot privacy guard, overlay warning latch reset, and manual-refresh/display tests."""

from __future__ import annotations

import os
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


# ---------- Audit 1.7: AutoShot privacy recheck & Overlay._tick gating ----------


def _make_autoshot_env(tmp_path, monkeypatch):
    from lolhex.ui import autoshot
    from lolhex.vision import capture, window

    monkeypatch.setenv("ARAMHEX_HOME", str(tmp_path))
    later = []
    monkeypatch.setattr(autoshot.QTimer, "singleShot", lambda _ms, fn: later.append(fn))
    grab_calls = []

    def fake_grab(rect, mask=True):
        grab_calls.append((rect, mask))
        return np.full((40, 60, 3), 128, np.uint8) + np.arange(60, dtype=np.uint8)[None, :, None]

    monkeypatch.setattr(capture, "grab", fake_grab)
    state = {"fg": True, "rect": window.Rect(10, 20, 1600, 900)}
    monkeypatch.setattr(window, "is_foreground", lambda hwnd: state["fg"] and bool(hwnd))
    monkeypatch.setattr(window, "client_rect", lambda hwnd: state["rect"] if hwnd else None)
    engine = SimpleNamespace(settings=SimpleNamespace(debug_mode=True))
    return autoshot.AutoShot(engine), later, grab_calls, engine, state, window


def test_autoshot_grab_cancels_when_debug_mode_turned_off(tmp_path, monkeypatch):
    shot, later, grabs, engine, state, _win = _make_autoshot_env(tmp_path, monkeypatch)
    snap = {"evaluation": {"x": 1}, "offer": {"slots": ["1", "2", "3"]}}
    shot.tick(snap, state["rect"], None, game_hwnd=555)
    assert len(later) == 1
    engine.settings.debug_mode = False
    later.pop(0)()
    assert grabs == []
    assert shot._busy is False


def test_autoshot_grab_cancels_when_window_no_longer_foreground(tmp_path, monkeypatch):
    shot, later, grabs, _engine, state, _win = _make_autoshot_env(tmp_path, monkeypatch)
    snap = {"evaluation": {"x": 1}, "offer": {"slots": ["1", "2", "3"]}}
    shot.tick(snap, state["rect"], None, game_hwnd=555)
    assert len(later) == 1
    state["fg"] = False
    later.pop(0)()
    assert grabs == []
    assert shot._busy is False


def test_autoshot_grab_cancels_when_window_geometry_changed(tmp_path, monkeypatch):
    shot, later, grabs, _engine, state, win = _make_autoshot_env(tmp_path, monkeypatch)
    snap = {"evaluation": {"x": 1}, "offer": {"slots": ["1", "2", "3"]}}
    shot.tick(snap, state["rect"], None, game_hwnd=555)
    assert len(later) == 1
    state["rect"] = win.Rect(100, 200, 1600, 900)
    later.pop(0)()
    assert grabs == []
    assert shot._busy is False


def test_autoshot_grab_captures_when_all_guards_pass(tmp_path, monkeypatch):
    shot, later, grabs, _engine, state, _win = _make_autoshot_env(tmp_path, monkeypatch)
    snap = {"evaluation": {"x": 1}, "offer": {"slots": ["1", "2", "3"]}}
    shot.tick(snap, state["rect"], None, game_hwnd=555)
    assert len(later) == 1
    later.pop(0)()
    assert grabs == [(state["rect"], False)]
    assert shot._busy is False


def test_overlay_tick_gates_autoshot_game_rect_and_hwnd_on_over_game(app, monkeypatch):
    from lolhex.ui import overlay
    from lolhex.vision import window as win

    rect = win.Rect(0, 0, 1920, 1080)
    state = {"fg": 111, "game": 111}
    user32 = SimpleNamespace(GetForegroundWindow=lambda: state["fg"], IsIconic=lambda _h: 0)
    monkeypatch.setattr(win, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "ctypes", SimpleNamespace(windll=SimpleNamespace(user32=user32)))
    monkeypatch.setattr(win, "_companions", set())
    monkeypatch.setattr(win, "find_game_window", lambda: state["game"])
    monkeypatch.setattr(win, "find_client_window", lambda: 0)
    monkeypatch.setattr(win, "client_rect", lambda h: rect if h else None)

    recorded = []

    class RecordingAutoShot(overlay.AutoShot):
        def __init__(self):
            pass

        def tick(self, snap, game_rect, client_rect, *, game_hwnd=0, client_hwnd=0):
            recorded.append((game_rect, client_rect, game_hwnd, client_hwnd))

    snap = {"phase": "ingame", "offer": {"slots": ["1", "2", "3"], "boxes": []},
            "evaluation": {"slots": [], "advice": "x", "best_index": None}}
    ov = overlay.Overlay.__new__(overlay.Overlay)
    ov.visible = True
    ov.engine = SimpleNamespace(snapshot=lambda: snap)
    ov.badges = SimpleNamespace(update_from=lambda *_a: None)
    ov.champ = SimpleNamespace(update_from=lambda *_a: None)
    ov.autoshot = RecordingAutoShot()
    ov.panel = SimpleNamespace(
        update_from=lambda *_a: None,
        auto_hide=lambda *_a: None,
        isVisible=lambda: False,
        show=lambda: None,
        hide=lambda: None,
        place=lambda *_a, **_kw: None,
        typing_source=lambda: None,
        target_hwnd=0,
    )

    # Game in foreground: game_rect and game_hwnd are forwarded
    ov._tick()
    assert recorded[-1] == (rect, None, 111, 0)

    # Another app covers League: game_rect must be None and game_hwnd must be 0
    state["fg"] = 999
    ov._tick()
    assert recorded[-1] == (None, None, 0, 0)


# ---------- Audit 1.2 & 2.5 UI: Warning latch reset on recovery ----------


@pytest.mark.parametrize("field,attr", [("blank", "_blank_warned"), ("failing", "_failing_warned")])
def test_overlay_warning_latches_reset_on_recovery_and_retrigger(monkeypatch, field, attr):
    from lolhex.ui import overlay
    from lolhex.vision import window as win

    monkeypatch.setattr(win, "find_game_window", lambda: 0)
    monkeypatch.setattr(win, "find_client_window", lambda: 0)

    vision_state = {field: True}
    notes = []
    ov = overlay.Overlay.__new__(overlay.Overlay)
    ov.visible = True
    ov.notify = notes.append
    ov.engine = SimpleNamespace(snapshot=lambda: {"vision": dict(vision_state), "settings": {}, "phase": "idle"})
    ov.badges = SimpleNamespace(update_from=lambda *_a: None)
    ov.champ = SimpleNamespace(update_from=lambda *_a: None)
    ov.autoshot = SimpleNamespace(tick=lambda *_a, **_kw: None)
    ov.panel = SimpleNamespace(
        update_from=lambda *_a: None,
        auto_hide=lambda *_a: None,
        isVisible=lambda: False,
        hide=lambda: None,
        typing_source=lambda: None,
        target_hwnd=0,
    )

    # Outage 1: notifies once even across multiple ticks
    ov._tick()
    ov._tick()
    assert len(notes) == 1
    assert getattr(ov, attr) is True

    # Recovery: resets latch without notifying
    vision_state[field] = False
    ov._tick()
    assert getattr(ov, attr) is False
    assert len(notes) == 1

    # Outage 2: notifies again once
    vision_state[field] = True
    ov._tick()
    ov._tick()
    assert len(notes) == 2
    assert getattr(ov, attr) is True


# ---------- Audit 2.3 UI: Manual stats update refreshes engine state ----------


def test_manual_stats_offer_acceptance_refreshes_engine(app, monkeypatch):
    from lolhex.ui import mainwindow

    calls = []

    class FakeStore:
        def sync_data(self, force=False, manual=False):
            calls.append(("sync_data", force, manual))
            return True

        def fill_augment_names(self):
            calls.append(("fill_augment_names",))

    class FakeEngine:
        def __init__(self):
            self.store = FakeStore()

        def snapshot(self):
            return {
                "phase": "idle",
                "champ_select": None,
                "data": {"data_offer": {"id": "16.25|2026-12-23", "text": "patch 16.25"}},
            }

        def on_data_updated(self):
            calls.append(("on_data_updated",))

    class SyncThread:
        def __init__(self, target=None, daemon=None):
            self._target = target

        def start(self):
            self._target()

    monkeypatch.setattr(mainwindow.QMessageBox, "question", lambda *_a, **_kw: mainwindow.QMessageBox.Yes)
    monkeypatch.setattr(mainwindow.threading, "Thread", SyncThread)

    win = mainwindow.MainWindow.__new__(mainwindow.MainWindow)
    win.engine = FakeEngine()
    win._popup_open = False
    win._shown_note = None
    win._asked_offers = set()
    win._notify_tick()

    assert calls == [
        ("sync_data", True, True),
        ("fill_augment_names",),
        ("on_data_updated",),
    ]


# ---------- Audit 2.4 UI: Downloaded English augment/hero names & HELP_PAGE ----------


def test_augment_name_uses_clean_downloaded_english_and_rejects_cjk():
    from lolhex import HELP_PAGE
    from lolhex.ui.mainwindow import augment_name, hero_name

    assert augment_name("99999", {"name_en": "Brand New Augment", "name": "中文名"}) == "Brand New Augment"
    assert augment_name("99999", {"name_en": "纯中文名字"}) == "Augment 99999"
    assert augment_name("99999", {"name_en": "Mixed 中文"}) == "Augment 99999"
    assert augment_name("99999", {"name_en": "ARAM_Internal_Key"}) == "Augment 99999"
    assert augment_name("99999", None) == "Augment 99999"
    # Backward-compatible 1-arg call still works
    assert augment_name("99999") == "Augment 99999"

    assert hero_name("9999", {"name_en": "Mel", "name": "梅尔"}) == "Mel"
    assert hero_name("9999", {"name_en": "梅尔"}) == "Champion 9999"

    assert HELP_PAGE == "https://github.com/saon3r/aramhex#readme"


def test_mainwindow_renders_downloaded_english_names_and_help_button(app, store, tmp_path, monkeypatch):
    from lolhex import HELP_PAGE
    from lolhex.config import Settings
    from lolhex.engine import Engine
    from lolhex.ui.mainwindow import MainWindow

    opened = []
    monkeypatch.setattr("lolhex.ui.mainwindow.webbrowser.open", opened.append)

    eng = Engine(Settings(), home=tmp_path, store=store)
    store.augments["99999"] = {"id": "99999", "name": "新海克斯", "name_en": "Solar Flare", "rarity": "gold"}
    store.heroes["9999"] = {"id": "9999", "name": "新英雄", "name_en": "Aurora New", "nick_en": "the Dawn"}

    win = MainWindow(eng, SimpleNamespace(set_visible=lambda *_a: None))
    try:
        win.btn_dash.click()
        assert opened == [HELP_PAGE]

        html = win._hero_html(
            {"augments": [{"id": "99999", "rarity": "gold", "delta": 3.5, "sample": "ok"}],
             "items": [], "spells": [], "skills": []},
            show_win=True,
        )
        assert "Solar Flare" in html
        assert "Augment 99999" not in html

        win._render_offer(
            {"advice": "Pick Solar Flare",
             "slots": [{"augment_id": "99999", "verdict": "best", "rarity": "gold", "score": 3.5}]},
            show_win=True,
        )
        assert "Solar Flare" in win.offer_cards[0].text()
        assert "Augment 99999" not in win.offer_cards[0].text()

        # Hero display in refresh() uses downloaded name_en / nick_en for unknown IDs
        eng.snapshot = lambda: {
            "phase": "client",
            "hero_id": "9999",
            "hero": store.heroes["9999"],
            "candidates": [store.heroes["9999"]],
            "data": {},
            "vision": {},
            "settings": {"show_winrate": True},
        }
        eng.hero_panel = lambda _hid: None
        eng.hero_brief = lambda _hid: {}
        win.show()
        win.refresh()
        app.processEvents()
        assert "Aurora New" in win.hero_label.text()
        assert "the Dawn" in win.hero_label.text()
        assert "Champion 9999" not in win.hero_label.text()
    finally:
        win.hide()
        win.deleteLater()
        app.processEvents()


def test_overlay_and_herosearch_use_downloaded_english_names(app, store):
    from lolhex.ui.herosearch import hero_completer
    from lolhex.ui.overlay import champ_select_summary

    store.heroes["9999"] = {"id": "9999", "name": "新英雄", "name_en": "Aurora New", "nick_en": "the Dawn"}
    summary = champ_select_summary({
        "mine": "9999",
        "team": [{"hero_id": "9999", "name_en": "Aurora New", "win": 0.52, "grade": "A"}],
        "bench": [{"hero_id": "9998", "name_en": "Mel New", "win": 0.55, "grade": "S"}],
    })
    assert "Aurora New" in summary and "Mel New" in summary
    assert "Champion 9999" not in summary and "Champion 9998" not in summary

    comp, _names = hero_completer(store)
    model = comp.model()
    labels = [model.item(i).text() for i in range(model.rowCount())]
    assert any("Aurora New the Dawn" in text for text in labels)
