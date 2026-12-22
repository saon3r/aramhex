"""Unit and MainWindow integration tests for v1.2.0 StatsExplorer widget."""

from __future__ import annotations

import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtGui = pytest.importorskip("PySide6.QtGui")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

CJK = re.compile("[\u3000\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\uff00-\uffef]")


@pytest.fixture
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _write_tiny_png(path: Path) -> Path:
    img = QtGui.QImage(24, 24, QtGui.QImage.Format_ARGB32)
    img.fill(QtGui.QColor("#3b82f6"))
    assert img.save(str(path), "PNG")
    return path


class _MockIcons:
    def __init__(self, paths: dict[str, Path] | None = None):
        self.paths = dict(paths or {})
        self.calls: list[tuple[str, str, str | None]] = []
        self.version = 0

    def local(self, kind: str, key: str, url: str | None) -> str | None:
        self.calls.append((kind, str(key), url))
        p = self.paths.get(str(key))
        return str(p) if p else None


def _sample_panel() -> dict:
    return {
        "hero": {"id": "17", "name_en": "Teemo", "nick_en": "the Swift Scout"},
        "rank": {"win": 0.53, "pick": 0.04, "rank": 1, "total": 2},
        "items_legendary": [
            {"id": "6653", "name": "Liandry's Torment", "icon": "https://cdn/6653.png",
             "win": 0.562, "delta": 3.2, "pick": 0.42, "games": 52300, "low_sample": False},
            {"id": "3157", "name": "Zhonya's Hourglass", "icon": "https://cdn/3157.png",
             "win": 0.541, "delta": 1.1, "pick": 0.18, "games": 24100, "low_sample": False},
            {"item": {"id": "3089", "name": "Rabadon's Deathcap", "icon": "https://cdn/3089.png"},
             "win": 0.585, "delta": 5.5, "pick": 0.12, "games": 15400, "low_sample": False},
            {"id": "4645", "name": "Shadowflame", "icon": "https://cdn/4645.png",
             "win": 0.610, "delta": 8.0, "pick": 0.01, "games": 120, "low_sample": True},
        ],
        "items_boots": [
            {"id": "3020", "name": "Sorcerer's Shoes", "icon": "https://cdn/3020.png",
             "win": 0.548, "delta": 1.8, "pick": 0.65, "games": 81000, "low_sample": False},
            {"id": "3111", "name": "Mercury's Treads", "icon": "https://cdn/3111.png",
             "win": 0.512, "delta": -1.8, "pick": 0.15, "games": 19000, "low_sample": False},
        ],
        "items_holdings": [
            {"id": "6653", "name": "Liandry's Torment", "icon": "https://cdn/6653.png",
             "win": 0.562, "delta": 3.2, "pick": 0.42, "games": 52300, "low_sample": False},
            {"id": "3020", "name": "Sorcerer's Shoes", "icon": "https://cdn/3020.png",
             "win": 0.548, "delta": 1.8, "pick": 0.65, "games": 81000, "low_sample": False},
            {"id": "3157", "name": "Zhonya's Hourglass", "icon": "https://cdn/3157.png",
             "win": 0.541, "delta": 1.1, "pick": 0.18, "games": 24100, "low_sample": False},
            {"id": "9991", "name": "中文装备名", "icon": None,
             "win": 0.450, "delta": -8.0, "pick": 0.02, "games": 2000, "low_sample": False},
        ],
        "augments": [
            {"id": "1029", "name": "虚幻武器", "rarity": "gold",
             "win": 0.600, "delta": 6.4, "pick": 0.10, "games": 40000, "sample": "high"},
            {"id": "2128", "name": "炽燃利息", "rarity": "prismatic",
             "win": 0.520, "delta": -0.9, "pick": 0.08, "games": 30000, "sample": "high"},
            {"id": "1373", "name": "fallback ignored", "rarity": "silver",
             "win": 0.550, "delta": 2.1, "pick": 0.05, "games": 20000, "sample": "high"},
            {"id": "99998", "name": "Solar Surge", "rarity": "prismatic",
             "win": 0.620, "delta": 7.5, "pick": 0.005, "games": 180, "sample": "low"},
            {"id": "99997", "name": "纯中文新海克斯", "rarity": "silver",
             "win": 0.500, "delta": 0.0, "pick": 0.001, "games": 0, "sample": "none"},
        ],
        "summoners": [],
        "item_stats": [],
        "date": "2026-12-22",
        "data_revision": "rev1",
    }


def _col_texts(table, col: int) -> list[str]:
    return [table.item(r, col).text() for r in range(table.rowCount())]


def _all_explorer_texts(explorer) -> list[str]:
    texts = [
        explorer.btn_items.text(),
        explorer.btn_augments.text(),
        explorer.chk_hide_low.text(),
        explorer.search_input.placeholderText(),
        explorer.footer.text(),
    ]
    for box in (explorer.filter_box, explorer.sort_box):
        texts.extend(box.itemText(i) for i in range(box.count()))
    for c in range(explorer.table.columnCount()):
        hdr = explorer.table.horizontalHeaderItem(c)
        if hdr:
            texts.append(hdr.text())
    for r in range(explorer.table.rowCount()):
        for c in range(explorer.table.columnCount()):
            it = explorer.table.item(r, c)
            if it:
                texts.append(it.text())
    return texts


# ---------- Items mode tests ----------


def test_items_mode_filters_search_sort_low_sample_and_icons(app, tmp_path):
    from lolhex.ui.itemexplorer import StatsExplorer

    png_6653 = _write_tiny_png(tmp_path / "6653.png")
    icons = _MockIcons({"6653": png_6653})
    explorer = StatsExplorer()
    try:
        explorer.set_data(_sample_panel(), icons, show_win=True)

        assert explorer.mode == "items"
        assert not explorer.isHidden()
        assert explorer.btn_items.text() == "Items (4)"
        assert explorer.btn_augments.text() == "Augments (5)"
        assert explorer.chk_hide_low.isChecked()
        assert explorer.table.columnCount() == 5

        # Default: Legendary, hide_low=True (3 of 4 shown), sorted by win rate desc
        assert explorer.visible_row_count() == 3
        assert _col_texts(explorer.table, 0) == [
            "Rabadon's Deathcap",
            "Liandry's Torment",
            "Zhonya's Hourglass",
        ]
        assert explorer.footer.text() == "Showing 3 of 4"

        # Icon loaded for 6653 (row 1), missing for 3089/3157; local() called for all items
        assert not explorer.table.item(1, 0).icon().isNull()
        assert explorer.table.item(0, 0).icon().isNull()
        assert ("item", "6653", "https://cdn/6653.png") in icons.calls
        assert ("item", "3089", "https://cdn/3089.png") in icons.calls

        # Uncheck Hide low sample -> reveals Shadowflame with [Low sample] tag (top win rate)
        explorer.chk_hide_low.setChecked(False)
        assert explorer.visible_row_count() == 4
        assert explorer.table.item(0, 0).text() == "Shadowflame [Low sample]"
        assert explorer.footer.text() == "Showing 4 of 4"
        explorer.chk_hide_low.setChecked(True)

        # Sort by Pick rate, Delta, Games (via sort_box and header click)
        explorer.sort_box.setCurrentIndex(explorer.sort_box.findData("pick"))
        assert _col_texts(explorer.table, 0) == [
            "Liandry's Torment",
            "Zhonya's Hourglass",
            "Rabadon's Deathcap",
        ]
        explorer.table.horizontalHeader().sectionClicked.emit(2)  # Delta column
        assert explorer.sort_box.currentData() == "delta"
        assert _col_texts(explorer.table, 0)[0] == "Rabadon's Deathcap"
        explorer.table.horizontalHeader().sectionClicked.emit(4)  # Games column
        assert explorer.sort_box.currentData() == "games"
        assert _col_texts(explorer.table, 0)[0] == "Liandry's Torment"
        assert explorer.table.item(0, 4).text() == "52.3K"

        # Search filtering (case-insensitive) + empty match message
        explorer.search_input.setText("zhonya")
        assert _col_texts(explorer.table, 0) == ["Zhonya's Hourglass"]
        assert explorer.footer.text() == "Showing 1 of 4"
        explorer.search_input.setText("no-such-item")
        assert explorer.visible_row_count() == 0
        assert explorer.footer.text() == "No matching entries"
        explorer.search_input.clear()

        # Filter switching: Boots -> All holdings (with CJK item name suppressed)
        explorer.filter_box.setCurrentIndex(explorer.filter_box.findData("boots"))
        assert explorer.visible_row_count() == 2
        assert set(_col_texts(explorer.table, 0)) == {"Sorcerer's Shoes", "Mercury's Treads"}
        explorer.filter_box.setCurrentIndex(explorer.filter_box.findData("holdings"))
        assert explorer.visible_row_count() == 4
        assert "Item 9991" in _col_texts(explorer.table, 0)
        assert not any(CJK.search(t) for t in _all_explorer_texts(explorer))
    finally:
        explorer.deleteLater()


def test_items_show_win_false_hides_win_and_delta_columns(app):
    from lolhex.ui.itemexplorer import StatsExplorer

    explorer = StatsExplorer()
    try:
        explorer.set_data(_sample_panel(), _MockIcons(), show_win=False)
        assert explorer.mode == "items"
        assert not explorer.table.isColumnHidden(0)
        assert explorer.table.isColumnHidden(1)
        assert explorer.table.isColumnHidden(2)
        assert not explorer.table.isColumnHidden(3)
        assert not explorer.table.isColumnHidden(4)

        # Switching to Augments keeps Tier (col 1) visible and hides Win (2) & Delta (3)
        explorer.set_mode("augments")
        assert not explorer.table.isColumnHidden(0)
        assert not explorer.table.isColumnHidden(1)
        assert explorer.table.isColumnHidden(2)
        assert explorer.table.isColumnHidden(3)
        assert not explorer.table.isColumnHidden(4)
        assert not explorer.table.isColumnHidden(5)

        # Turning show_win back on unhides Win & Delta
        explorer.set_data(_sample_panel(), _MockIcons(), show_win=True)
        assert not explorer.table.isColumnHidden(2)
        assert not explorer.table.isColumnHidden(3)
    finally:
        explorer.deleteLater()


def test_empty_dataset_messages(app):
    from lolhex.ui.itemexplorer import StatsExplorer

    explorer = StatsExplorer()
    try:
        empty_panel = {
            "items_legendary": [],
            "items_boots": [],
            "items_holdings": [],
            "augments": [],
        }
        explorer.set_data(empty_panel, _MockIcons(), show_win=True)
        # No items -> defaults to augments mode
        assert explorer.mode == "augments"
        assert explorer.visible_row_count() == 0
        assert explorer.footer.text() == "No augment stats available in this dataset"

        explorer.set_mode("items")
        assert explorer.visible_row_count() == 0
        assert explorer.footer.text() == "No item stats available in this dataset"
    finally:
        explorer.deleteLater()


# ---------- Augments mode tests ----------


def test_augments_mode_rarity_search_sort_low_sample_and_per_mode_memory(app):
    from lolhex.ui.itemexplorer import StatsExplorer

    explorer = StatsExplorer()
    try:
        explorer.set_data(_sample_panel(), _MockIcons(), show_win=True)
        # Change items sort to pick before switching
        explorer.sort_box.setCurrentIndex(explorer.sort_box.findData("pick"))
        assert explorer.sort_box.currentData() == "pick"

        explorer.set_mode("augments")
        assert explorer.mode == "augments"
        assert explorer.table.columnCount() == 6
        assert explorer.search_input.placeholderText() == "Search augments..."
        # Default sort in augments mode is delta
        assert explorer.sort_box.currentData() == "delta"

        # Hide low sample is checked by default: 3 of 5 augments shown, sorted by delta desc
        assert explorer.visible_row_count() == 3
        names = _col_texts(explorer.table, 0)
        assert names[0] == "Ethereal Weapon"
        assert explorer.footer.text() == "Showing 3 of 5"
        assert not any(CJK.search(t) for t in _all_explorer_texts(explorer))

        # Uncheck Hide low sample -> reveals low-sample Solar Surge (top delta) & 0-game Augment 99997
        explorer.chk_hide_low.setChecked(False)
        assert explorer.visible_row_count() == 5
        names_all = _col_texts(explorer.table, 0)
        assert names_all[0] == "Solar Surge [Low sample]"
        assert "Augment 99997 [Low sample]" in names_all
        assert not any(CJK.search(t) for t in _all_explorer_texts(explorer))

        # Rarity filter: Prismatic -> 2 augments (Solar Surge + Burning Interest / 2128)
        explorer.filter_box.setCurrentIndex(explorer.filter_box.findData("prismatic"))
        assert explorer.visible_row_count() == 2
        assert set(_col_texts(explorer.table, 1)) == {"Prismatic"}

        # Rarity filter: Gold -> Ethereal Weapon
        explorer.filter_box.setCurrentIndex(explorer.filter_box.findData("gold"))
        assert _col_texts(explorer.table, 0) == ["Ethereal Weapon"]
        assert _col_texts(explorer.table, 1) == ["Gold"]

        # Rarity filter: Silver
        explorer.filter_box.setCurrentIndex(explorer.filter_box.findData("silver"))
        assert explorer.visible_row_count() == 2
        assert set(_col_texts(explorer.table, 1)) == {"Silver"}

        # Search filtering in augments mode
        explorer.filter_box.setCurrentIndex(explorer.filter_box.findData("all"))
        explorer.search_input.setText("ethereal")
        assert _col_texts(explorer.table, 0) == ["Ethereal Weapon"]
        explorer.search_input.clear()

        # Header click sorting in augments mode (col 5 = Games)
        explorer.table.horizontalHeader().sectionClicked.emit(5)
        assert explorer.sort_box.currentData() == "games"
        assert _col_texts(explorer.table, 0)[0] == "Ethereal Weapon"

        # Clicking Tier header (col 1) does not change sort
        explorer.table.horizontalHeader().sectionClicked.emit(1)
        assert explorer.sort_box.currentData() == "games"

        # Toggle back to items -> restores per-mode sort ("pick"), then back to augments -> "games"
        explorer.btn_items.click()
        assert explorer.mode == "items" and explorer.btn_items.isChecked() and not explorer.btn_augments.isChecked()
        assert explorer.sort_box.currentData() == "pick"
        # Clicking the already-active tab keeps it checked
        explorer.btn_items.click()
        assert explorer.mode == "items" and explorer.btn_items.isChecked()
        explorer.btn_augments.click()
        assert explorer.mode == "augments" and explorer.btn_augments.isChecked()
        assert explorer.sort_box.currentData() == "games"
    finally:
        explorer.deleteLater()


def test_set_data_refresh_preserves_user_state_and_scroll(app, tmp_path):
    from lolhex.ui.itemexplorer import StatsExplorer

    panel = _sample_panel()
    # Add extra legendary items so scrollbar has a non-zero range
    for i in range(25):
        panel["items_legendary"].append({
            "id": str(5000 + i),
            "name": f"Test Blade {i:02d}",
            "icon": f"https://cdn/{5000 + i}.png",
            "win": 0.50 + i * 0.001,
            "delta": i * 0.1,
            "pick": 0.05,
            "games": 1000 + i * 10,
            "low_sample": False,
        })

    icons = _MockIcons()
    explorer = StatsExplorer()
    explorer.resize(680, 360)
    explorer.show()
    try:
        explorer.set_data(panel, icons, show_win=True)
        explorer.set_mode("items")
        explorer.filter_box.setCurrentIndex(explorer.filter_box.findData("legendary"))
        explorer.sort_box.setCurrentIndex(explorer.sort_box.findData("games"))
        explorer.chk_hide_low.setChecked(False)
        explorer.search_input.setText("Blade")
        app.processEvents()

        bar = explorer.table.verticalScrollBar()
        if bar.maximum() > 0:
            bar.setValue(min(5, bar.maximum()))
        saved_scroll = bar.value()

        # Simulate icons.version bump refresh with a new icon now available on disk
        png_5000 = _write_tiny_png(tmp_path / "5000.png")
        icons.paths["5000"] = png_5000
        icons.version += 1
        explorer.set_data(panel, icons, show_win=True)
        app.processEvents()

        assert explorer.mode == "items"
        assert explorer.filter_box.currentData() == "legendary"
        assert explorer.sort_box.currentData() == "games"
        assert not explorer.chk_hide_low.isChecked()
        assert explorer.search_input.text() == "Blade"
        assert explorer.table.verticalScrollBar().value() == saved_scroll
    finally:
        explorer.hide()
        explorer.deleteLater()


# ---------- MainWindow integration tests ----------


def test_mainwindow_explorer_lifecycle_and_zero_cjk(app, store, tmp_path):
    from lolhex.config import Settings
    from lolhex.engine import Engine
    from lolhex.ui.mainwindow import MainWindow

    eng = Engine(Settings(), home=tmp_path, store=store)
    window = MainWindow(eng, SimpleNamespace(set_visible=lambda *a: None))
    window.show()
    window.refresh()
    app.processEvents()
    try:
        # Tab contract intact & explorer hidden before hero selection
        assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == [
            "Items & spells", "Augment pick", "Settings"
        ]
        assert window.explorer.isHidden()
        assert "No champion selected yet" in window.tab_hero.text()

        # Select Teemo -> explorer becomes visible and populated (defaults to augments since fixture has no items)
        eng.set_hero("17")
        window.refresh()
        app.processEvents()

        assert not window.explorer.isHidden()
        assert "Recommended augments" in window.tab_hero.text()
        assert "Ethereal Weapon" in window.tab_hero.text()
        assert window.explorer.mode == "augments"
        assert window.explorer.visible_row_count() >= 1
        assert "Ethereal Weapon" in _col_texts(window.explorer.table, 0)
        assert not any(CJK.search(t) for t in _all_explorer_texts(window.explorer))

        # Refresh on icons.version bump preserves explorer state
        window.explorer.search_input.setText("ethereal")
        eng.icons.version += 1
        window.refresh()
        app.processEvents()
        assert window.explorer.search_input.text() == "ethereal"
        assert _col_texts(window.explorer.table, 0) == ["Ethereal Weapon"]

        # Toggling show_winrate invalidates panel key and hides win/delta columns
        eng.settings.show_winrate = False
        window.refresh()
        app.processEvents()
        assert window.explorer.table.isColumnHidden(2)
        assert window.explorer.table.isColumnHidden(3)
        eng.settings.show_winrate = True
        window.refresh()
        app.processEvents()
        assert not window.explorer.table.isColumnHidden(2)
        assert not window.explorer.table.isColumnHidden(3)

        # Clear hero -> explorer hidden again and tab_hero reset
        eng.set_hero(None)
        window.refresh()
        app.processEvents()
        assert window.explorer.isHidden()
        assert window.explorer.visible_row_count() == 0
        assert "No champion selected yet" in window.tab_hero.text()
    finally:
        window.hide()
        window.deleteLater()
        app.processEvents()


def test_explorer_reads_hero_panel_boots_key_and_item_stats_fallback(app):
    from lolhex.ui.itemexplorer import StatsExplorer

    # 1. hero_panel() emits "boots" (not "items_boots") — Boots filter must populate!
    panel_with_boots = {
        "items_legendary": [
            {"item": {"id": "3031", "name": "Infinity Edge"}, "win": 0.58, "delta": -0.02, "pick": 0.40, "games": 9000, "low_sample": False},
        ],
        "boots": [
            {"item": {"id": "3006", "name": "Berserker's Greaves"}, "win": 0.593, "delta": 0.1, "pick": 0.427, "games": 19000, "low_sample": False},
            {"item": {"id": "3111", "name": "Mercury's Treads"}, "win": 0.580, "delta": -1.2, "pick": 0.119, "games": 5300, "low_sample": False},
        ],
        "items_holdings": [],
        "augments": [],
    }
    explorer = StatsExplorer()
    try:
        explorer.set_data(panel_with_boots, _MockIcons(), show_win=True)
        # Tiny negative delta (-0.02) rounds to neutral "0.0" rather than "-0.0"
        assert _col_texts(explorer.table, 2) == ["0.0"]

        explorer.filter_box.setCurrentIndex(explorer.filter_box.findData("boots"))
        assert explorer.visible_row_count() == 2
        assert _col_texts(explorer.table, 0) == ["Berserker's Greaves", "Mercury's Treads"]

        # show_win=False sorts by pick rate instead of hidden win/delta columns
        panel_two = {
            "items_legendary": [
                {"item": {"id": "1", "name": "High Win Low Pick"}, "win": 0.70, "delta": 5.0, "pick": 0.05, "games": 4000, "low_sample": False},
                {"item": {"id": "2", "name": "Lower Win High Pick"}, "win": 0.55, "delta": 1.0, "pick": 0.60, "games": 40000, "low_sample": False},
            ],
            "boots": [], "items_holdings": [], "augments": [],
        }
        explorer.filter_box.setCurrentIndex(explorer.filter_box.findData("legendary"))
        explorer.set_data(panel_two, _MockIcons(), show_win=False)
        assert _col_texts(explorer.table, 0)[0] == "Lower Win High Pick"

        # 2. Older dataset: hero_panel() sets items_legendary=[] & items_holdings=[], populates item_stats
        legacy_panel = {
            "items_legendary": [],
            "boots": [],
            "items_holdings": [],
            "item_stats": [
                {"item": {"id": "3157", "name": "Zhonya's Hourglass"}, "win": 0.56, "games": 8000, "low_sample": False},
            ],
            "augments": [],
        }
        explorer.set_data(legacy_panel, _MockIcons(), show_win=True)
        assert explorer.visible_row_count() == 1
        assert _col_texts(explorer.table, 0) == ["Zhonya's Hourglass"]
    finally:
        explorer.deleteLater()


def test_mainwindow_refreshes_explorer_when_static_metadata_arrives(app, store, tmp_path):
    from lolhex.config import Settings
    from lolhex.engine import Engine
    from lolhex.ui.mainwindow import MainWindow

    eng = Engine(Settings(), home=tmp_path, store=store)
    eng.set_hero("17")

    panel_before = {
        "date": None, "data_revision": "rev1", "augments": [],
        "items_legendary": [{"item": {"id": "3031", "name": "Item 3031"}, "win": 0.58, "delta": 1.0, "pick": 0.4, "games": 5000, "low_sample": False}],
        "boots": [], "items_holdings": [], "item_stats": [], "summoners": [],
    }
    panel_after = {
        "date": None, "data_revision": "rev1", "augments": [],
        "items_legendary": [{"item": {"id": "3031", "name": "Infinity Edge"}, "win": 0.58, "delta": 1.0, "pick": 0.4, "games": 5000, "low_sample": False}],
        "boots": [], "items_holdings": [], "item_stats": [], "summoners": [],
    }
    current = [panel_before]
    eng.hero_panel = lambda _hid: current[0]

    window = MainWindow(eng, SimpleNamespace(set_visible=lambda *a: None))
    window.show()
    try:
        window.refresh()
        app.processEvents()
        assert _col_texts(window.explorer.table, 0) == ["Item 3031"]

        # Simulate static.json finishing background load (new panel object, same data_revision)
        current[0] = panel_after
        window.refresh()
        app.processEvents()
        assert _col_texts(window.explorer.table, 0) == ["Infinity Edge"]
    finally:
        window.hide()
        window.deleteLater()
        app.processEvents()
