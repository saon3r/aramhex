"""v1.2.0 build HTML renderer (buildview) and in-game overlay (ControlPanel) tests."""

from __future__ import annotations

import os
import re
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from lolhex.messages import DEFAULT_UI_LANG, set_language  # noqa: E402
from lolhex.ui import buildview, overlay  # noqa: E402
from lolhex.vision import window as win  # noqa: E402

CJK = re.compile("[\u3000\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\uff00-\uffef]")


@pytest.fixture(autouse=True)
def _english():
    set_language(DEFAULT_UI_LANG)
    yield
    set_language(DEFAULT_UI_LANG)


@pytest.fixture
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class _Icons:
    def __init__(self, known=()):
        self.known = set(known)

    def local(self, kind, ident, icon):
        return f"/icons/{kind}/{ident}.png" if (kind, str(ident)) in self.known else None


def _rich_panel(**extra) -> dict:
    d = {
        "core_builds": [
            {
                "items": [
                    {"id": "6655", "name": "Luden's Companion", "icon": "6655.png"},
                    {"id": "4645", "name": "Shadowflame", "icon": "4645.png"},
                    {"id": "3089", "name": "Rabadon's Deathcap", "icon": "3089.png"},
                ],
                "win": 0.562,
                "pick": 0.145,
                "games": 4200,
                "ordered": True,
            },
            {
                "items": [
                    {"id": "3118", "name": "Malignance", "icon": "3118.png"},
                    {"id": "4645", "name": "Shadowflame", "icon": "4645.png"},
                    {"id": "3157", "name": "Zhonya's Hourglass", "icon": "3157.png"},
                ],
                "win": 0.514,
                "pick": 0.082,
                "games": 2100,
                "ordered": False,
            },
            {
                "items": [
                    {"id": "6653", "name": "Liandry's Torment", "icon": "6653.png"},
                    {"id": "4628", "name": "Horizon Focus", "icon": "4628.png"},
                    {"id": "3135", "name": "Void Staff", "icon": "3135.png"},
                ],
                "win": 0.465,
                "pick": 0.041,
                "games": 950,
                "ordered": True,
            },
            {
                "items": [
                    {"id": "3003", "name": "Archangel's Staff", "icon": "3003.png"},
                    {"id": "3089", "name": "Rabadon's Deathcap", "icon": "3089.png"},
                    {"id": "3135", "name": "Void Staff", "icon": "3135.png"},
                ],
                "win": 0.491,
                "pick": 0.020,
                "games": 400,
                "ordered": True,
            },
        ],
        "core_builds_meta": {"band": "high", "date": "2026-12-22"},
        "destiny_items": [
            {"item": {"id": "6655", "name": "Luden's Companion", "icon": "6655.png"},
             "win": 0.558, "delta": 3.2, "games": 18000},
            {"item": {"id": "3118", "name": "Malignance", "icon": "3118.png"},
             "win": 0.502, "delta": -1.9, "games": 12000},
            {"item": {"id": "6653", "name": "Liandry's Torment", "icon": "6653.png"},
             "win": 0.490, "delta": 0.0, "games": 6000},
            {"item": {"id": "3003", "name": "Archangel's Staff", "icon": "3003.png"},
             "win": 0.470, "delta": -3.5, "games": 3000},
        ],
        "boots": [
            {"item": {"id": "3020", "name": "Sorcerer's Shoes", "icon": "3020.png"},
             "win": 0.535, "delta": 1.1, "pick": 0.62, "games": 20000, "low_sample": False},
            {"item": {"id": "3158", "name": "Ionian Boots", "icon": "3158.png"},
             "win": 0.518, "delta": 0.2, "pick": 0.21, "games": 7000, "low_sample": False},
            {"item": {"id": "3111", "name": "Mercury's Treads", "icon": "3111.png"},
             "win": 0.548, "delta": 2.4, "pick": 0.05, "games": 1600, "low_sample": False},
            {"item": {"id": "3009", "name": "Boots of Swiftness", "icon": "3009.png"},
             "win": 0.680, "delta": 9.9, "pick": 0.04, "games": 35, "low_sample": True},
            {"item": {"id": "3047", "name": "Plated Steelcaps", "icon": "3047.png"},
             "win": 0.640, "delta": 7.5, "pick": 0.01, "games": 500, "low_sample": False},
        ],
        "summoners": [
            {"spells": [{"id": "4", "name": "Flash"}, {"id": "32", "name": "Mark"}],
             "win": 0.534, "pick": 0.88, "games": 15000},
        ],
        "summoner_source": "self-collected",
        "summoner_source_date": "2026-12-22",
        "item_stats": [
            {"item": {"id": "4645", "name": "Shadowflame", "icon": "4645.png"},
             "win": 0.561, "delta": 2.8, "pick": 0.42, "low_sample": False},
            {"item": {"id": "3089", "name": "Rabadon's Deathcap", "icon": "3089.png"},
             "win": 0.578, "delta": 4.1, "pick": 0.35, "low_sample": False},
            {"item": {"id": "3157", "name": "Zhonya's Hourglass", "icon": "3157.png"},
             "win": 0.505, "delta": -0.8, "pick": 0.24, "low_sample": False},
            {"item": {"id": "3135", "name": "Void Staff", "icon": "3135.png"},
             "win": 0.520, "delta": None, "pick": 0.19, "low_sample": False},
            {"item": {"id": "3165", "name": "Morellonomicon", "icon": "3165.png"},
             "win": 0.470, "delta": -2.5, "pick": 0.10, "low_sample": False},
        ],
    }
    d.update(extra)
    return d


def test_color_helpers_dark_and_light():
    assert buildview._win_color(0.55, compact=True) == "#5fd38d"
    assert buildview._win_color(0.55, compact=False) == "#208a4c"
    assert buildview._win_color(0.50, compact=True) == "#62a8ff"
    assert buildview._win_color(0.50, compact=False) == "#2563eb"
    assert buildview._win_color(0.49, compact=True) == "#d7dae2"
    assert buildview._win_color(0.49, compact=False) == "#333333"
    assert buildview._win_color(0.47, compact=True) == "#ff7a6b"
    assert buildview._win_color(0.47, compact=False) == "#c94132"
    assert buildview._win_color(None, compact=True) == buildview.GRAY

    assert buildview._delta_html(3.2, compact=True) == "<span style='color:#5fd38d'>+3.2pp</span>"
    assert buildview._delta_html(3.2, compact=False) == "<span style='color:#208a4c'>+3.2pp</span>"
    assert buildview._delta_html(-1.9, compact=True) == "<span style='color:#ff7a6b'>-1.9pp</span>"
    assert buildview._delta_html(-1.9, compact=False) == "<span style='color:#c94132'>-1.9pp</span>"
    assert buildview._delta_html(0.0, compact=True) == f"<span style='color:{buildview.GRAY}'>0.0pp</span>"
    assert buildview._delta_html(None, compact=False) == ""


def test_top_boots_filters_low_sample_and_low_pick_with_games_fallback():
    boots = _rich_panel()["boots"]
    top = buildview._top_boots(boots, 3)
    # Excludes low_sample (3009) and pick < 0.02 (3047), sorted by -win
    assert [b["item"]["id"] for b in top] == ["3111", "3020", "3158"]

    # When none qualify, fall back to top by -games
    sparse = [
        {"item": {"id": "a"}, "win": 0.70, "pick": 0.01, "games": 50, "low_sample": False},
        {"item": {"id": "b"}, "win": 0.50, "pick": 0.40, "games": 300, "low_sample": True},
        {"item": {"id": "c"}, "win": 0.52, "pick": 0.30, "games": 120, "low_sample": True},
    ]
    assert [b["item"]["id"] for b in buildview._top_boots(sparse, 2)] == ["b", "c"]
    assert buildview._top_boots([], 3) == []


def test_mainwindow_lines_core_destiny_boots_summoners_and_skips_common_items():
    icons = _Icons({("item", i) for i in ("6655", "4645", "3089", "3118", "3157", "6653", "4628",
                                          "3135", "3020", "3158", "3111")})
    rows = buildview.lines(_rich_panel(), icons, show_win=True, size=24, compact=False)
    html = "<br>".join(rows)

    assert not CJK.search(html)
    # Core builds header + Top 5% meta
    assert "<b>Core 3-item builds</b>" in rows[0]
    assert "Top 5% · as of 2026-12-22" in rows[0]
    # Ordered uses &rarr;, unordered uses +, capped at 3 builds (Archangel's excluded)
    assert "&rarr;" in rows[1] and "Luden's Companion &rarr; Shadowflame &rarr; Rabadon's Deathcap" in rows[1]
    assert "/icons/item/6655.png" in rows[1]
    assert "56.2%" in rows[1] and "Pick 14.5%" in rows[1] and "#208a4c" in rows[1]
    assert " + " in rows[2] and "Malignance + Shadowflame + Zhonya's Hourglass" in rows[2]
    assert "#2563eb" in rows[2]
    assert "#c94132" in rows[3]
    assert "Archangel's Staff" not in html
    # Weapon of Destiny shown in MainWindow (capped at 3) with win% and colored delta
    assert "<b>Weapon of Destiny</b>" in html and "First legendary item" in html
    assert "+3.2pp" in html and "-1.9pp" in html and "0.0pp" in html
    # Boots line includes top 3 non-low-sample boots with win% and pick%
    boots_row = next(r for r in rows if "<b>Boots</b>" in r)
    assert "/icons/item/3111.png" in boots_row and "/icons/item/3020.png" in boots_row and "/icons/item/3158.png" in boots_row
    assert "3009" not in boots_row and "3047" not in boots_row
    assert "Pick 62.0%" in boots_row
    # Summoners present
    assert "<b>Summoner spells</b>" in html
    # Common items skipped in MainWindow when core_builds is present
    assert "<b>Common items</b>" not in html


def test_core_builds_meta_all_band_and_missing_date():
    d_all = _rich_panel(core_builds_meta={"band": "all", "date": "2026-12-20"})
    rows_all = buildview.lines(d_all, None, show_win=True, compact=False)
    assert "All players · as of 2026-12-20" in rows_all[0]

    d_nodate = _rich_panel(core_builds_meta={"band": "high", "date": None})
    rows_nodate = buildview.lines(d_nodate, None, show_win=True, compact=False)
    assert rows_nodate[0] == "<b>Core 3-item builds</b>"


def test_compact_overlay_lines_shows_core_boots_summoners_and_top4_items_without_destiny():
    icons = _Icons({("item", i) for i in ("6655", "4645", "3089", "3118", "3157", "6653", "4628",
                                          "3135", "3020", "3158", "3111", "3165")})
    rows = buildview.lines(_rich_panel(), icons, show_win=True, size=20, compact=True)
    html = "<br>".join(rows)

    assert not CJK.search(html)
    # Core builds are single-line icon chains (no redundant name list in compact mode)
    assert "<b>Core 3-item builds</b>" in rows[0]
    assert 'width="20" height="20"' in rows[1]
    assert "Luden's Companion" not in rows[1]
    assert "#5fd38d" in rows[1] and "56.2%" in rows[1] and "Pick 14.5%" in rows[1]
    assert " + " in rows[2]
    # Weapon of Destiny omitted in compact overlay
    assert "Weapon of Destiny" not in html
    # Boots omits pick rate in compact mode
    boots_row = next(r for r in rows if "<b>Boots</b>" in r)
    assert "54.8%" in boots_row and "Pick " not in boots_row
    # Common items STILL shown in compact mode (top 4, with delta when present)
    items_row = next(r for r in rows if "<b>Common items</b>" in r)
    assert "/icons/item/4645.png" in items_row and "+2.8pp" in items_row
    assert "/icons/item/3089.png" in items_row and "+4.1pp" in items_row
    assert "/icons/item/3157.png" in items_row and "-0.8pp" in items_row
    assert "/icons/item/3135.png" in items_row and "52.0%" in items_row
    assert "/icons/item/3165.png" not in items_row  # capped at 4


def test_mainwindow_falls_back_to_common_items_when_core_builds_empty():
    d = _rich_panel(core_builds=[], destiny_items=[], boots=[])
    rows = buildview.lines(d, None, show_win=True, compact=False)
    html = "<br>".join(rows)
    assert "<b>Core 3-item builds</b>" not in html
    assert "<b>Common items</b>" in html
    assert "Morellonomicon" in html  # 5th item shown in non-compact (cap is 6)
    assert "+2.8pp" in html and "-2.5pp" in html


def test_show_win_false_hides_win_rates_and_deltas_everywhere():
    d = _rich_panel()
    for compact in (False, True):
        html = "<br>".join(buildview.lines(d, None, show_win=False, compact=compact))
        assert "56.2%" not in html
        assert "55.8%" not in html
        assert "53.5%" not in html
        assert "56.1%" not in html
        assert "+3.2pp" not in html
        assert "-1.9pp" not in html
        assert "+2.8pp" not in html
        assert "Win rate" not in html
        # Pick rates remain visible
        assert "Pick 14.5%" in html
        assert "Pick rate 88.0%" in html


def test_html_escaping_of_untrusted_names_and_meta():
    d = {
        "core_builds": [
            {
                "items": [
                    {"id": "1", "name": "<script>alert(1)</script>"},
                    {"id": "2", "name": "A & B <img src=x>"},
                ],
                "win": 0.55,
                "pick": 0.1,
                "games": 100,
                "ordered": True,
            }
        ],
        "core_builds_meta": {"band": "high", "date": "<b>2026-12-22</b>"},
        "destiny_items": [
            {"item": {"id": "3", "name": "<b onmouseover=x>Sword & Shield</b>"},
             "win": 0.54, "delta": 1.5, "games": 500}
        ],
        "boots": [
            {"item": {"id": "4", "name": "<i onclick=y>Boots & Co</i>"},
             "win": 0.52, "pick": 0.5, "games": 500, "low_sample": False}
        ],
    }
    html = "<br>".join(buildview.lines(d, None, show_win=True, compact=False))
    assert "<script>" not in html
    assert "<img src=x>" not in html
    assert "<b onmouseover=x>" not in html
    assert "<i onclick=y>" not in html
    assert "<b>2026-12-22</b>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "A &amp; B &lt;img src=x&gt;" in html
    assert "&lt;b onmouseover=x&gt;Sword &amp; Shield&lt;/b&gt;" in html
    assert "&lt;i onclick=y&gt;Boots &amp; Co&lt;/i&gt;" in html
    assert "&lt;b&gt;2026-12-22&lt;/b&gt;" in html


def test_control_panel_update_from_renders_core_builds_and_boots(app, monkeypatch):
    monkeypatch.setattr(win, "IS_WINDOWS", False)
    icons = _Icons({("item", i) for i in ("6655", "4645", "3089", "3118", "3157", "6653", "4628",
                                          "3135", "3020", "3158", "3111")})
    panel_data = _rich_panel(
        rank={"win": 0.523, "pick": 0.084},
        augments=[{"id": "2016", "name_en": "Jeweled Gauntlet", "delta": 3.4, "sample": "high"}],
    )
    engine = SimpleNamespace(
        icons=icons,
        store=SimpleNamespace(heroes={}, augments={}),
        hero_panel=lambda _hid: panel_data,
        hero_brief=lambda _hid: {"grade": "A", "rank": 12, "total": 170},
        set_hero=lambda _hid: None,
        rescan=lambda: None,
    )
    cp = overlay.ControlPanel(engine)
    try:
        assert cp.body.width() == 360
        cp.expanded = True
        snap = {
            "phase": "ingame",
            "hero_id": "103",
            "hero": {"name_en": "Ahri", "nick_en": "the Nine-Tailed Fox"},
            "settings": {"show_winrate": True},
            "data": {},
        }
        cp.update_from(snap)
        html = cp.info.text()
        assert not CJK.search(html)
        assert "<b>Core 3-item builds</b>" in html
        assert 'width="20" height="20"' in html
        assert "<b>Boots</b>" in html
        assert "<b>Summoner spells</b>" in html
        assert "<b>Common items</b>" in html
        assert "Weapon of Destiny" not in html
        assert "Recommended augments:" in html

        # Respects show_winrate=False
        snap["settings"]["show_winrate"] = False
        cp.update_from(snap)
        html_off = cp.info.text()
        assert "56.2%" not in html_off
        assert "+2.8pp" not in html_off
        assert "Pick 14.5%" in html_off
    finally:
        cp.close()
        app.processEvents()
