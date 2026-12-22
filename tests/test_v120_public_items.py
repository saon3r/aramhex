"""v1.2.0 装备统计数据层测试：hero_core_builds / hero_destiny_items / hero_item_stats。"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from conftest import make_dataset
from lolhex.data.public import Dataset, PublicStore
from test_public import _add_file

CJK = re.compile("[\u3000\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\uff00-\uffef]")


def _update_meta(folder: Path, patch_meta: dict) -> None:
    p = folder / "meta.json"
    meta = json.loads(p.read_text(encoding="utf-8"))
    meta.update(patch_meta)
    body = json.dumps(meta, ensure_ascii=False).encode("utf-8")
    p.write_bytes(body)
    m = json.loads((folder / "latest.json").read_text(encoding="utf-8"))
    m["files"]["meta.json"] = {"sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}
    (folder / "latest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")


def _reload(store: PublicStore) -> None:
    store.dataset = Dataset(store.dataset.folder, store.dataset.origin)


# ---------- hero_core_builds ----------


def test_core_builds_missing_file_and_no_dataset(store):
    assert store.hero_core_builds("17") == ([], {})
    store.dataset = None
    assert store.hero_core_builds("17") == ([], {})


def test_core_builds_ordered_unordered_band_meta_and_max_three(store):
    _update_meta(
        store.dataset.folder,
        {
            "components": {
                "core": {
                    "default_band": "high",
                    "all_fallback_heroes": ["1"],
                    "end_exclusive": "2026-12-20T00:00:00+08:00",
                }
            }
        },
    )
    _add_file(
        store.dataset.folder,
        "core_builds.json",
        {
            "17": [
                {"items": ["6653", "3115", "3089"], "games": 1000, "wins": 560, "pick": 0.18, "ordered": True},
                {"items": ["3115", "4645", "3135"], "games": 500, "win": 0.54, "pick": 0.09, "ordered": False},
                {"items": ["6653", "4645", "3157"], "games": 400, "wins": 200},
                {"items": ["3089", "3135", "3157"], "games": 300, "wins": 180, "pick": 0.05},
            ],
            "1": [
                {"items": ["6655", "4645", "3089"], "games": 200, "wins": 110, "pick": 0.12},
            ],
        },
    )
    _reload(store)

    builds, meta = store.hero_core_builds("17")
    assert meta == {"band": "high", "date": "2026-12-20"}
    assert len(builds) == 3
    assert builds[0] == {
        "items": ["6653", "3115", "3089"],
        "games": 1000,
        "wins": 560,
        "win": pytest.approx(0.56),
        "pick": pytest.approx(0.18),
        "ordered": True,
    }
    assert builds[1] == {
        "items": ["3115", "4645", "3135"],
        "games": 500,
        "wins": 270,
        "win": pytest.approx(0.54),
        "pick": pytest.approx(0.09),
        "ordered": False,
    }
    # Missing ordered defaults to True; missing pick is None
    assert builds[2] == {
        "items": ["6653", "4645", "3157"],
        "games": 400,
        "wins": 200,
        "win": pytest.approx(0.5),
        "pick": None,
        "ordered": True,
    }

    # Hero in all_fallback_heroes gets band="all"
    builds_1, meta_1 = store.hero_core_builds("1")
    assert meta_1 == {"band": "all", "date": "2026-12-20"}
    assert len(builds_1) == 1 and builds_1[0]["ordered"] is True

    # Unknown hero returns empty builds with meta
    builds_x, meta_x = store.hero_core_builds("999")
    assert builds_x == [] and meta_x == {"band": "high", "date": "2026-12-20"}


def test_core_builds_skips_malformed_entries_and_falls_back_date(store):
    _add_file(
        store.dataset.folder,
        "core_builds.json",
        {
            "17": [
                "not-a-dict",
                {"items": [], "games": 100, "wins": 50},
                {"items": ["3135", "bad"], "games": 100, "wins": 50},
                {"items": ["1234567"], "games": 100, "wins": 50},
                {"items": ["\u0663\u0661\u0663\u0665"], "games": 100, "wins": 50},  # non-ASCII digits
                {"items": [True], "games": 100, "wins": 50},
                {"items": ["3135"], "games": 0, "wins": 0},
                {"items": ["3135"], "games": True, "wins": 1},
                {"items": ["3135"], "games": 100, "wins": 101},
                {"items": ["3135"], "games": 100, "wins": -1},
                {"items": ["3135"], "games": 100, "wins": True},
                {"items": ["3135"], "games": 100},  # missing both wins and win
                {"items": ["3135"], "games": 100, "win": 1.2},
                {"items": ["3135"], "games": 100, "win": -0.1},
                {"items": ["3135"], "games": 100, "win": True},
                {"items": ["3135", "3089"], "games": 200, "wins": 110, "pick": True},
                {"items": ["4645", "3089"], "games": 150, "wins": 75, "pick": 1.5},
            ],
            "1": "not-a-list",
        },
    )
    _reload(store)

    builds, meta = store.hero_core_builds("17")
    assert len(builds) == 2
    assert builds[0]["items"] == ["3135", "3089"] and builds[0]["pick"] is None
    assert builds[1]["items"] == ["4645", "3089"] and builds[1]["pick"] is None
    # Falls back to default_band="high" and dataset.snapshot_at[:10]
    assert meta == {"band": "high", "date": "2026-10-13"}

    builds_1, _ = store.hero_core_builds("1")
    assert builds_1 == []


# ---------- hero_destiny_items ----------


def test_destiny_items_missing_and_invalid_configs(store):
    assert store.hero_destiny_items("17") == []

    _add_file(
        store.dataset.folder,
        "hero_augment_items.json",
        {
            "17": {"3081": {"source": "unknown", "items": [{"item": "3135"}]}},
            "1": {"3081": {"source": "stats", "items": "not-a-list"}},
            "2": {"9999": {"source": "stats", "items": [{"item": "3135"}]}},
        },
    )
    _reload(store)
    assert store.hero_destiny_items("17") == []
    assert store.hero_destiny_items("1") == []
    assert store.hero_destiny_items("2") == []
    assert store.hero_destiny_items("999") == []

    store.dataset = None
    assert store.hero_destiny_items("17") == []


def test_destiny_items_delta_dedup_max3_and_english_fallback(store):
    store.static["items"] = {
        "4645": {"name": "Shadowflame", "icon": "https://ddragon.leagueoflegends.com/cdn/16.24.1/img/item/4645.png"},
        "3135": {"name": "虚空之杖", "icon": "https://ddragon.leagueoflegends.com/cdn/16.24.1/img/item/3135.png"},
    }
    _add_file(
        store.dataset.folder,
        "hero_augment_items.json",
        {
            "17": {
                "3081": {
                    "source": "stats",
                    "baseline": {"games": 1000, "wins": 500},
                    "items": [
                        {"item": "4645", "name": "影焰", "games": 200, "wins": 115},
                        {"item": "4645", "name": "Duplicate", "games": 100, "wins": 80},
                        {"item": "bad", "name": "Bad ID", "games": 100, "wins": 50},
                        {"item": "1234567", "name": "Too Long", "games": 100, "wins": 50},
                        {"item": "3089", "name": "Bad Stats", "games": True, "wins": 1},
                        {"item": "3135", "name": "Void Staff", "games": 400, "wins": 190},
                        {"item": "3115", "name": "纳什之牙", "games": 300, "wins": 150},
                        {"item": "3157", "name": "Zhonya's Hourglass", "games": 100, "wins": 60},
                    ],
                }
            }
        },
    )
    _reload(store)

    rows = store.hero_destiny_items("17")
    assert len(rows) == 3
    assert [r["item"] for r in rows] == ["4645", "3135", "3115"]
    # English fallback hierarchy: Data Dragon EN > entry EN > "Item {id}" (zero CJK)
    assert rows[0]["name"] == "Shadowflame"
    assert rows[0]["icon"] == "https://ddragon.leagueoflegends.com/cdn/16.24.1/img/item/4645.png"
    assert rows[0]["games"] == 200
    assert rows[0]["win"] == pytest.approx(0.575)
    assert rows[0]["delta"] == 7.5

    # Data Dragon name was CJK -> falls back to entry English name
    assert rows[1]["name"] == "Void Staff"
    assert rows[1]["icon"] == "https://ddragon.leagueoflegends.com/cdn/16.24.1/img/item/3135.png"
    assert rows[1]["win"] == pytest.approx(0.475)
    assert rows[1]["delta"] == -2.5

    # Missing in Data Dragon and CJK in entry -> "Item 3115"
    assert rows[2]["name"] == "Item 3115"
    assert rows[2]["icon"] is None
    assert rows[2]["win"] == pytest.approx(0.5)
    assert rows[2]["delta"] == 0.0
    assert not any(CJK.search(r["name"]) for r in rows)


def test_destiny_items_show_winrate_and_optional_stats(store):
    store.static["items"] = {}
    _add_file(
        store.dataset.folder,
        "hero_augment_items.json",
        {
            "17": {
                "3081": {
                    "source": "community",
                    "show_winrate": True,
                    "baseline": {"games": 500, "wins": 250},
                    "items": [
                        {"item": "4645", "name": "Shadowflame", "games": 200, "wins": 120, "show_winrate": False},
                        {"item": "3135", "name": "ARAM_Internal_Key"},
                        {"item": "3115", "name": "Nashor's Tooth", "games": 100, "wins": 55},
                    ],
                }
            },
            "1": {
                "3081": {
                    "source": "manual",
                    "show_winrate": False,
                    "baseline": {"games": 500, "wins": 250},
                    "items": [
                        {"item": "4645", "name": "Shadowflame", "games": 200, "wins": 120},
                    ],
                }
            },
        },
    )
    _reload(store)

    rows = store.hero_destiny_items("17")
    assert len(rows) == 3
    # Item-level show_winrate=False hides win & delta
    assert rows[0]["win"] is None and rows[0]["delta"] is None and rows[0]["games"] == 200
    # Internal key suppressed -> Item 3135; absent games/wins -> None
    assert rows[1] == {"item": "3135", "name": "Item 3135", "icon": None, "games": None, "win": None, "delta": None}
    assert rows[2]["win"] == pytest.approx(0.55) and rows[2]["delta"] == 5.0

    # Config-level show_winrate=False hides win & delta
    rows_1 = store.hero_destiny_items("1")
    assert len(rows_1) == 1
    assert rows_1[0]["win"] is None and rows_1[0]["delta"] is None


# ---------- hero_item_stats ----------


def test_item_stats_no_dataset_returns_empty_shape(store):
    store.dataset = None
    assert store.hero_item_stats("17") == {
        "legendary": [],
        "boots": [],
        "holdings": [],
        "baseline_win": None,
        "baseline_games": 0,
        "holdings_baseline_win": None,
        "holdings_baseline_games": 0,
        "date": None,
    }


def test_item_stats_legendary_boots_holdings_baselines_and_categories(store):
    _update_meta(
        store.dataset.folder,
        {
            "low_sample_threshold": 500,
            "components": {
                "equipment_holdings": {"end_exclusive": "2026-12-21T00:00:00+08:00"},
            },
        },
    )
    _add_file(
        store.dataset.folder,
        "item_metadata.json",
        {
            "1001": {"types": ["Boots"], "category": "basic"},
            "3020": {"types": ["Boots", "MagicPenetration"], "category": "complete_equipment"},
            "3158": {"types": ["Boots"], "category": "boots"},
            "6653": {"types": ["SpellDamage"], "category": "complete_equipment"},
            "3115": {"types": ["AttackSpeed"], "category": "complete_equipment"},
            "1056": {"types": ["Lane"], "category": "starter"},
        },
    )
    _add_file(
        store.dataset.folder,
        "equipment_recommendation_heroes.json",
        {"17": {"games": 10000, "wins": 5000}},
    )
    _add_file(
        store.dataset.folder,
        "equipment_heroes.json",
        {"17": {"games": 20000, "wins": 10400}},  # 52.0%
    )
    _add_file(
        store.dataset.folder,
        "hero_item_recommendations.json",
        {
            "17": {
                "6653": {"games": 4000, "wins": 2200},
                "3115": {"games": 4000, "wins": 2080, "low_sample": False},
                "3089": {"games": 300, "wins": 180},  # < 500 threshold -> low_sample True
                "4645": {"games": 600, "wins": 330, "low_sample": True},  # explicit override True
                "bad": {"games": 100, "wins": 50},
                "3157": {"games": 0, "wins": 0},
                "3135": {"games": 100, "wins": 101},
                "3165": {"games": True, "wins": 1},
            }
        },
    )
    _add_file(
        store.dataset.folder,
        "hero_item_holdings.json",
        {
            "17": {
                "6653": {"games": 12000, "wins": 6480},  # 54% -> +2.0pp vs 52%
                "3020": {"games": 8000, "wins": 4240},   # 53% -> +1.0pp, upgraded boot
                "3158": {"games": 2000, "wins": 1000},   # 50% -> -2.0pp, upgraded boot
                "1001": {"games": 1000, "wins": 450},    # basic boots -> "other", NOT "boots"
                "1056": {"games": 400, "wins": 180},     # starter -> "other", low_sample True
            }
        },
    )
    _reload(store)

    res = store.hero_item_stats("17")
    assert res["date"] == "2026-12-21"
    assert res["baseline_win"] == pytest.approx(0.5)
    assert res["baseline_games"] == 10000
    assert res["holdings_baseline_win"] == pytest.approx(0.52)
    assert res["holdings_baseline_games"] == 20000

    # Legendary sorted by (-games, item): tie 4000 -> "3115" before "6653"
    leg = res["legendary"]
    assert [r["item"] for r in leg] == ["3115", "6653", "4645", "3089"]
    assert all(r["category"] == "legendary" for r in leg)
    assert leg[0]["pick"] == pytest.approx(0.4)
    assert leg[0]["delta"] == 2.0
    assert leg[0]["low_sample"] is False
    assert leg[1]["delta"] == 5.0
    assert leg[1]["low_sample"] is False
    assert leg[2]["low_sample"] is True  # explicit low_sample=True respected
    assert leg[3]["low_sample"] is True  # 300 < 500 threshold

    # Holdings categories & sort order
    hold = res["holdings"]
    assert [r["item"] for r in hold] == ["6653", "3020", "3158", "1001", "1056"]
    assert [r["category"] for r in hold] == ["legendary", "boots", "boots", "other", "other"]
    assert hold[0]["pick"] == pytest.approx(0.6)
    assert hold[0]["delta"] == 2.0
    assert hold[4]["low_sample"] is True

    # Boots slice matches holdings boots in order, excludes basic boots 1001
    assert [r["item"] for r in res["boots"]] == ["3020", "3158"]
    assert res["boots"][0]["pick"] == pytest.approx(0.4)
    assert res["boots"][0]["delta"] == 1.0
    assert res["boots"][1]["delta"] == -2.0


def test_item_stats_fallbacks_when_optional_files_missing(store):
    # Only legacy hero_items.json and hero_item_holdings.json (no item_metadata, no rec/eq hero tables)
    _update_meta(store.dataset.folder, {"low_sample_threshold": True})  # invalid -> default 3000
    _add_file(
        store.dataset.folder,
        "hero_items.json",
        {
            "17": {
                "3115": {"games": 4000, "wins": 2200},  # >= 3000 -> low_sample False
                "4645": {"games": 2999, "wins": 1500},  # < 3000 -> low_sample True
            }
        },
    )
    _add_file(
        store.dataset.folder,
        "hero_item_holdings.json",
        {
            "17": {
                "3020": {"games": 5000, "wins": 2700},  # in _UPGRADED_BOOTS_FALLBACK
                "1001": {"games": 1000, "wins": 480},   # basic boots -> "other"
                "3115": {"games": 4000, "wins": 2200},  # no item_metadata -> "other"
            }
        },
    )
    _reload(store)

    res = store.hero_item_stats("17")
    # Baselines fall back to all-ranks heroes.json (Teemo: 400000 games, 212000 wins -> 0.53)
    assert res["baseline_games"] == 400000
    assert res["baseline_win"] == pytest.approx(0.53)
    assert res["holdings_baseline_games"] == 400000
    assert res["holdings_baseline_win"] == pytest.approx(0.53)
    assert res["date"] == "2026-10-13"

    # Legendary fell back to hero_items.json
    assert [r["item"] for r in res["legendary"]] == ["3115", "4645"]
    assert res["legendary"][0]["low_sample"] is False
    assert res["legendary"][1]["low_sample"] is True
    assert res["legendary"][0]["delta"] == 2.0  # 55% - 53% = +2.0pp

    # Boots fell back to _UPGRADED_BOOTS_FALLBACK
    assert [r["item"] for r in res["boots"]] == ["3020"]
    assert [r["category"] for r in res["holdings"]] == ["boots", "other", "other"]

    # Existing hero_items() remains untouched and backward-compatible
    legacy_rows, label = store.hero_items("17")
    assert [r["item"] for r in legacy_rows] == ["3115", "4645"] and label == store.label()


def test_item_stats_baseline_fallback_rec_to_eq_and_unknown_hero(store):
    _add_file(
        store.dataset.folder,
        "equipment_heroes.json",
        {"17": {"games": 5000, "wins": 2500}},
    )
    _add_file(
        store.dataset.folder,
        "hero_item_recommendations.json",
        {
            "17": {"3115": {"games": 500, "wins": 300}},
            "999": {"3115": {"games": 500, "wins": 300}},
        },
    )
    _reload(store)

    # rec_heroes missing -> baseline falls back to eq_heroes (5000, 0.5)
    res_17 = store.hero_item_stats("17")
    assert res_17["baseline_games"] == 5000
    assert res_17["baseline_win"] == pytest.approx(0.5)
    assert res_17["legendary"][0]["pick"] == pytest.approx(0.1)
    assert res_17["legendary"][0]["delta"] == 10.0

    # Unknown hero 999 not in rec_heroes, eq_heroes, or heroes.json -> None/0 baseline
    res_999 = store.hero_item_stats("999")
    assert res_999["baseline_games"] == 0
    assert res_999["baseline_win"] is None
    assert res_999["holdings_baseline_games"] == 0
    assert res_999["holdings_baseline_win"] is None
    assert res_999["legendary"][0]["pick"] is None
    assert res_999["legendary"][0]["delta"] is None


def test_item_stats_older_dataset_without_any_optional_files(tmp_path, no_network):
    bundled = tmp_path / "bundled"
    make_dataset(bundled, bands=False)
    ps = PublicStore(tmp_path / "data", bundled=bundled, check_updates=False)
    res = ps.hero_item_stats("17")
    assert res["legendary"] == []
    assert res["boots"] == []
    assert res["holdings"] == []
    assert res["baseline_games"] == 400000
    assert res["baseline_win"] == pytest.approx(0.53)
    assert res["holdings_baseline_games"] == 400000
    assert res["holdings_baseline_win"] == pytest.approx(0.53)
    assert res["date"] == "2026-10-13"
    assert ps.hero_core_builds("17") == ([], {})
    assert ps.hero_destiny_items("17") == []
