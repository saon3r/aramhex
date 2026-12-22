"""Unit tests for v1.2.0 champion panel item-stats aggregation."""

from __future__ import annotations

import re

from lolhex.panel import hero_panel, top_boots

CJK = re.compile(r"[\u3000\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\uff00-\uffef]")


class _MinimalStore:
    """Older/minimal store implementing only legacy hero_spells/hero_items."""

    def __init__(self, *, items=None, hero_items_rows=None, hero_spells_rows=None):
        self.heroes = {
            "17": {"id": "17", "alias": "Teemo", "name_en": "Teemo", "nick_en": "the Swift Scout"},
        }
        self.augments = {
            "1029": {"id": "1029", "name_en": "Ethereal Weapon", "rarity": "gold", "desc": "Applies on-hit."},
        }
        self.items = {} if items is None else dict(items)
        self.spells = {
            "4": {"id": "4", "name": "Flash", "icon": "https://cdn.example/4.png"},
            "32": {"id": "32", "name": "Mark", "icon": "https://cdn.example/32.png"},
        }
        self.ranks = {"heroes": {"17": {"rank": 1, "win": 0.53}}}
        self.static = {"patch": "16.24"}
        self.dataset = type("DS", (), {"snapshot_at": "2026-12-22T10:00:00+08:00"})()
        self._hero_items_rows = list(hero_items_rows or [])
        self._hero_spells_rows = list(hero_spells_rows or [])

    def resolve_hero(self, key):
        return "17" if str(key) in ("17", "Teemo") else None

    def hero(self, hid):
        return {"date": "2026-12-22", "augments": [{"id": "1029", "rarity": "gold"}]}

    def win_data(self, hid):
        return {
            "patch": "16.24",
            "label": "Self-collected stats · patch 16.24",
            "sample_win": 0.52,
            "augments": {"1029": {"win": 0.58, "games": 5000}},
        }

    def status(self):
        return {"dataset_revision": "rev-28"}

    def hero_spells(self, hid):
        return list(self._hero_spells_rows), "Self-collected stats · patch 16.24"

    def hero_items(self, hid):
        return list(self._hero_items_rows), "Self-collected stats · patch 16.24"


class _FullStore(_MinimalStore):
    """Store implementing the v1.2.0 PublicStore item/build contract."""

    def __init__(self, *, core_builds=None, core_builds_meta=None, destiny_items=None, item_stats=None, **kw):
        super().__init__(**kw)
        self._core_builds = list(core_builds or [])
        self._core_builds_meta = dict(core_builds_meta) if core_builds_meta is not None else {}
        self._destiny_items = list(destiny_items or [])
        self._item_stats = dict(item_stats or {})

    def hero_core_builds(self, hid):
        return list(self._core_builds), dict(self._core_builds_meta)

    def hero_destiny_items(self, hid):
        return list(self._destiny_items)

    def hero_item_stats(self, hid):
        return dict(self._item_stats)


class _BareStore(_MinimalStore):
    """Store with neither legacy nor v1.2.0 spell/item methods."""

    hero_spells = None  # shadowed below via __getattribute__

    def __getattribute__(self, name):
        if name in ("hero_spells", "hero_items"):
            raise AttributeError(name)
        return super().__getattribute__(name)


def _sample_items():
    return {
        "3115": {"id": "3115", "name": "Nashor's Tooth", "icon": "https://cdn.example/3115.png"},
        "6653": {"id": "6653", "name": "Liandry's Torment", "icon": "https://cdn.example/6653.png"},
        "3089": {"id": "3089", "name": "Rabadon's Deathcap", "icon": "https://cdn.example/3089.png"},
        "3118": {"id": "3118", "name": "Malignance", "icon": "https://cdn.example/3118.png"},
        "4645": {"id": "4645", "name": "Shadowflame", "icon": "https://cdn.example/4645.png"},
        "3135": {"id": "3135", "name": "Void Staff", "icon": "https://cdn.example/3135.png"},
        "3157": {"id": "3157", "name": "Zhonya's Hourglass", "icon": "https://cdn.example/3157.png"},
        "3020": {"id": "3020", "name": "Sorcerer's Shoes", "icon": "https://cdn.example/3020.png"},
        "3006": {"id": "3006", "name": "Berserker's Greaves", "icon": "https://cdn.example/3006.png"},
        "3112": {"id": "3112", "name": "Guardian's Orb", "icon": "https://cdn.example/3112.png"},
    }


def _row(iid, games, win, *, pick=0.1, delta=0.02, low_sample=False, category="legendary"):
    return {
        "item": iid,
        "games": games,
        "wins": round(games * win),
        "win": win,
        "pick": pick,
        "delta": delta,
        "low_sample": low_sample,
        "category": category,
    }


def test_full_store_populates_all_v120_panel_fields():
    legendary = [
        _row("3115", 8000, 0.56, pick=0.40, delta=0.04),
        _row("6653", 7500, 0.55, pick=0.38, delta=0.03),
        _row("3089", 5000, 0.58, pick=0.25, delta=0.06),
        _row("3118", 4500, 0.54, pick=0.22, delta=0.02),
        _row("4645", 3000, 0.53, pick=0.15, delta=0.01),
        _row("3135", 2000, 0.52, pick=0.10, delta=0.0),
        _row("3157", 1200, 0.51, pick=0.06, delta=-0.01, low_sample=1),
    ]
    boots = [
        _row("3020", 9000, 0.54, pick=0.60, delta=0.02, category="boots"),
        _row("3006", 2000, 0.55, pick=0.12, delta=0.03, category="boots"),
    ]
    holdings = [
        _row("3112", 4000, 0.50, pick=0.20, delta=-0.02, category="starter"),
        {"item": "9999", "games": 500, "wins": 250, "win": 0.50, "pick": 0.02, "delta": None, "low_sample": True},
    ]
    store = _FullStore(
        items=_sample_items(),
        hero_spells_rows=[{"spells": ["4", "32"], "games": 9000, "win": 0.54, "pick": 0.90}],
        hero_items_rows=[{"item": "3112", "games": 9999, "win": 0.49, "pick": 0.5}],
        core_builds=[
            {"items": ["3115", "6653", "3089"], "games": 3200, "wins": 1856, "win": 0.58, "pick": 0.16, "ordered": True},
            {"items": ["3118", "6653", "4645"], "games": 1500, "wins": 810, "win": 0.54, "pick": None, "ordered": False},
            {"items": ["3115", "4645", "3135"], "games": 900, "wins": 495, "win": 0.55},
        ],
        core_builds_meta={"band": "high", "date": "2026-12-21"},
        destiny_items=[
            {"item": "3115", "name": "Nashor's Tooth", "icon": "https://cdn.example/3115.png",
             "games": 4200, "win": 0.57, "delta": 0.05},
            {"item": "9001", "name": "Hextech Gunblade", "icon": None,
             "games": 300, "win": 0.52, "delta": None},
        ],
        item_stats={
            "legendary": legendary,
            "boots": boots,
            "holdings": holdings,
            "baseline_win": 0.52,
            "baseline_games": 20000,
            "holdings_baseline_win": 0.52,
            "holdings_baseline_games": 20000,
            "date": "2026-12-22",
        },
    )

    panel = hero_panel(store, "17")
    assert panel is not None

    # All existing and new top-level keys are present
    expected_keys = {
        "hero", "rank", "augments", "date", "patch", "data_patch", "data_revision",
        "win_source", "summoners", "summoner_source", "summoner_source_date", "item_stats",
        "core_builds", "core_builds_meta", "destiny_items", "boots",
        "items_legendary", "items_holdings", "item_stats_date",
    }
    assert expected_keys.issubset(panel.keys())

    # core_builds & meta
    assert panel["core_builds_meta"] == {"band": "high", "date": "2026-12-21"}
    assert len(panel["core_builds"]) == 3
    cb0 = panel["core_builds"][0]
    assert [x["id"] for x in cb0["items"]] == ["3115", "6653", "3089"]
    assert [x["name"] for x in cb0["items"]] == ["Nashor's Tooth", "Liandry's Torment", "Rabadon's Deathcap"]
    assert cb0["items"][0]["icon"] == "https://cdn.example/3115.png"
    assert cb0["win"] == 0.58 and cb0["pick"] == 0.16 and cb0["games"] == 3200 and cb0["ordered"] is True
    assert panel["core_builds"][1]["ordered"] is False and panel["core_builds"][1]["pick"] is None
    assert panel["core_builds"][2]["ordered"] is True  # default when omitted

    # destiny_items
    assert len(panel["destiny_items"]) == 2
    assert panel["destiny_items"][0] == {
        "item": {"id": "3115", "name": "Nashor's Tooth", "icon": "https://cdn.example/3115.png"},
        "win": 0.57,
        "delta": 0.05,
        "games": 4200,
    }
    # Falls back to row's English name when missing from store.items
    assert panel["destiny_items"][1]["item"] == {"id": "9001", "name": "Hextech Gunblade", "icon": None}

    # items_legendary, boots, items_holdings, item_stats_date
    assert len(panel["items_legendary"]) == 7
    assert panel["items_legendary"][0]["category"] == "legendary"
    assert panel["items_legendary"][0]["item"]["name"] == "Nashor's Tooth"
    assert panel["items_legendary"][6]["low_sample"] is True

    assert len(panel["boots"]) == 2
    assert [b["item"]["id"] for b in panel["boots"]] == ["3020", "3006"]
    assert all(b["category"] == "boots" for b in panel["boots"])

    assert len(panel["items_holdings"]) == 2
    assert panel["items_holdings"][0]["category"] == "starter"
    assert panel["items_holdings"][1]["category"] == "other"
    assert panel["items_holdings"][1]["item"] == {"id": "9999", "name": "Item 9999", "icon": None}

    assert panel["item_stats_date"] == "2026-12-22"

    # item_stats prefers top 6 of items_legendary over legacy hero_items
    assert len(panel["item_stats"]) == 6
    assert [r["item"]["id"] for r in panel["item_stats"]] == ["3115", "6653", "3089", "3118", "4645", "3135"]


def test_item_stats_falls_back_to_hero_items_when_legendary_empty():
    legacy_rows = [
        {"item": iid, "games": 1000 - i * 50, "win": 0.55 - i * 0.01, "pick": 0.2}
        for i, iid in enumerate(["3115", "6653", "3089", "3118", "4645", "3135", "3157"])
    ]
    store = _FullStore(
        items=_sample_items(),
        hero_items_rows=legacy_rows,
        item_stats={"legendary": [], "boots": [], "holdings": [], "date": None},
    )
    panel = hero_panel(store, "17")
    assert panel["items_legendary"] == []
    assert len(panel["item_stats"]) == 6
    assert [r["item"]["id"] for r in panel["item_stats"]] == ["3115", "6653", "3089", "3118", "4645", "3135"]
    assert panel["item_stats"][0]["item"]["name"] == "Nashor's Tooth"


def test_minimal_store_backward_compatibility():
    store = _MinimalStore(
        items=_sample_items(),
        hero_spells_rows=[{"spells": ["4", "32"], "games": 5000, "win": 0.53, "pick": 0.85}],
        hero_items_rows=[{"item": "3115", "games": 800, "win": 0.56, "pick": 0.30}],
    )
    panel = hero_panel(store, "17")
    assert panel is not None
    assert panel["core_builds"] == []
    assert panel["core_builds_meta"] == {}
    assert panel["destiny_items"] == []
    assert panel["boots"] == []
    assert panel["items_legendary"] == []
    assert panel["items_holdings"] == []
    assert panel["item_stats_date"] is None
    assert len(panel["summoners"]) == 1
    assert len(panel["item_stats"]) == 1
    assert panel["item_stats"][0]["item"] == {
        "id": "3115",
        "name": "Nashor's Tooth",
        "icon": "https://cdn.example/3115.png",
    }


def test_bare_store_without_spell_or_item_methods():
    store = _BareStore(items=_sample_items())
    panel = hero_panel(store, "17")
    assert panel is not None
    assert panel["summoners"] == []
    assert panel["summoner_source"] == ""
    assert panel["item_stats"] == []
    assert panel["core_builds"] == []
    assert panel["core_builds_meta"] == {}
    assert panel["destiny_items"] == []
    assert panel["boots"] == []
    assert panel["items_legendary"] == []
    assert panel["items_holdings"] == []
    assert panel["item_stats_date"] is None


def test_zero_cjk_leaks_when_items_missing_or_chinese_or_internal():
    dirty_items = {
        "3115": {"id": "3115", "name": "纳什之牙", "icon": "https://cdn.example/3115.png"},
        "6653": {"id": "6653", "name": "game_item_displayname_6653", "icon": None},
        "3089": {"id": "3089", "name": "ARAM_Deathcap", "icon": None},
        "3020": {"id": "3020", "name": "法师之靴", "icon": "https://cdn.example/3020.png"},
    }
    store = _FullStore(
        items=dirty_items,
        core_builds=[
            {"items": ["3115", "6653", "9999"], "games": 2000, "wins": 1100, "win": 0.55, "pick": 0.1, "ordered": True},
        ],
        core_builds_meta={"band": "all", "date": "2026-12-22"},
        destiny_items=[
            {"item": "3115", "name": "纳什之牙", "icon": None, "games": 1000, "win": 0.55, "delta": 0.03},
            {"item": "6653", "name": "Liandry's Torment", "icon": None, "games": 900, "win": 0.54, "delta": 0.02},
            {"item": "3089", "name": "lol_internal_name", "icon": None, "games": 500, "win": 0.56, "delta": 0.04},
        ],
        item_stats={
            "legendary": [_row("3115", 1000, 0.55), _row("6653", 900, 0.54), _row("9999", 800, 0.52)],
            "boots": [_row("3020", 1200, 0.53, category="boots")],
            "holdings": [_row("3089", 600, 0.56, category="legendary")],
            "date": "2026-12-22",
        },
    )
    panel = hero_panel(store, "17")

    # Exact fallback assertions
    assert [it["name"] for it in panel["core_builds"][0]["items"]] == ["Item 3115", "Item 6653", "Item 9999"]
    assert panel["destiny_items"][0]["item"]["name"] == "Item 3115"
    assert panel["destiny_items"][1]["item"]["name"] == "Liandry's Torment"
    assert panel["destiny_items"][2]["item"]["name"] == "Item 3089"
    assert [r["item"]["name"] for r in panel["items_legendary"]] == ["Item 3115", "Item 6653", "Item 9999"]
    assert panel["boots"][0]["item"]["name"] == "Item 3020"
    assert panel["boots"][0]["item"]["icon"] == "https://cdn.example/3020.png"
    assert panel["items_holdings"][0]["item"]["name"] == "Item 3089"

    # Legacy hero_items fallback with empty/Chinese store.items also leaks no CJK
    legacy_store = _MinimalStore(items=dirty_items, hero_items_rows=[{"item": "3115", "games": 500, "win": 0.54}])
    legacy_panel = hero_panel(legacy_store, "17")
    assert legacy_panel["item_stats"][0]["item"]["name"] == "Item 3115"

    # Collect every rendered item name across all sections and assert zero CJK
    all_names = (
        [it["name"] for b in panel["core_builds"] for it in b["items"]]
        + [r["item"]["name"] for r in panel["destiny_items"]]
        + [r["item"]["name"] for r in panel["items_legendary"]]
        + [r["item"]["name"] for r in panel["boots"]]
        + [r["item"]["name"] for r in panel["items_holdings"]]
        + [r["item"]["name"] for r in panel["item_stats"]]
        + [r["item"]["name"] for r in legacy_panel["item_stats"]]
    )
    assert all_names
    assert not [n for n in all_names if CJK.search(n)]


def test_top_boots_filters_sorts_and_limits():
    rows = [
        {"item": {"id": "a"}, "games": 5000, "win": 0.52, "pick": 0.40, "low_sample": False},
        {"item": {"id": "b"}, "games": 2000, "win": 0.56, "pick": 0.15, "low_sample": False},
        {"item": {"id": "c"}, "games": 1500, "win": 0.54, "pick": 0.02, "low_sample": False},  # exact boundary
        {"item": {"id": "d"}, "games": 3000, "win": 0.54, "pick": 0.20, "low_sample": False},  # ties win with c, more games
        {"item": {"id": "low_pick"}, "games": 400, "win": 0.65, "pick": 0.019, "low_sample": False},
        {"item": {"id": "low_samp"}, "games": 150, "win": 0.70, "pick": 0.10, "low_sample": True},
    ]
    res = top_boots(rows)
    assert [r["item"]["id"] for r in res] == ["b", "d", "c"]
    assert [r["item"]["id"] for r in top_boots(rows, limit=2)] == ["b", "d"]


def test_top_boots_falls_back_to_games_when_none_qualify():
    rows = [
        {"item": {"id": "small_hi_win"}, "games": 80, "win": 0.72, "pick": 0.01, "low_sample": True},
        {"item": {"id": "most_played"}, "games": 500, "win": 0.50, "pick": 0.015, "low_sample": False},
        {"item": {"id": "second_played"}, "games": 300, "win": 0.51, "pick": None, "low_sample": True},
        {"item": {"id": "third_played"}, "games": 120, "win": 0.53, "pick": 0.005, "low_sample": False},
    ]
    res = top_boots(rows, limit=2)
    assert [r["item"]["id"] for r in res] == ["most_played", "second_played"]
    assert [r["item"]["id"] for r in top_boots(rows)] == ["most_played", "second_played", "third_played"]


def test_top_boots_empty_and_non_positive_limit():
    rows = [{"item": {"id": "a"}, "games": 1000, "win": 0.55, "pick": 0.5, "low_sample": False}]
    assert top_boots([]) == []
    assert top_boots(rows, limit=0) == []
    assert top_boots(rows, limit=-2) == []


def test_hero_panel_unknown_hero_returns_none():
    store = _FullStore()
    assert hero_panel(store, "NonExistentHero") is None
