"""v1.1.11 回归测试：数据集结构校验（1.6）、离线英文名兜底（2.4）、残缺识别建议提示（2.1）。"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from conftest import make_dataset
from lolhex import recommend
from lolhex.data import http, metadata, public
from lolhex.data.public import Dataset, DatasetError, PublicStore, load_best
from test_public import _add_file

CJK = re.compile("[\u3000\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\uff00-\uffef]")


def _write_signed_dataset(
    folder: Path,
    *,
    heroes=None,
    hero_augments=None,
    meta=None,
    extra_files: dict[str, bytes] | None = None,
    snapshot_at: str = "2026-12-22T10:00:00+08:00",
    patch: str = "16.24",
) -> tuple[dict, dict[str, bytes]]:
    """构造一份 SHA-256 清单完全合法的数据集，便于测试表结构和数值范围校验。"""
    default_heroes = {"17": {"games": 1000, "wins": 530, "win_rate": 0.53}}
    default_augs = {"17": {"1029": {"games": 500, "wins": 300, "win_rate": 0.6}}}
    default_meta = {"schema_version": 1, "patch": patch, "mode": "normal"}
    raw_files: dict[str, bytes] = {
        "meta.json": json.dumps(default_meta if meta is None else meta, ensure_ascii=False).encode("utf-8"),
        "heroes.json": json.dumps(default_heroes if heroes is None else heroes, ensure_ascii=False).encode("utf-8"),
        "hero_augments.json": json.dumps(
            default_augs if hero_augments is None else hero_augments, ensure_ascii=False
        ).encode("utf-8"),
    }
    if extra_files:
        raw_files.update(extra_files)
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "patch": patch,
        "path": f"patches/{patch}/normal",
        "snapshot_at": snapshot_at,
        "files": {},
    }
    for name, body in raw_files.items():
        p = folder / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)
        manifest["files"][name] = {"sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}
    (folder / "latest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return manifest, raw_files


# ---------- Audit 1.6: Validate essential dataset tables ----------


@pytest.mark.parametrize(
    "heroes_payload,augs_payload",
    [
        # heroes.json 缺 win_rate
        ({"17": {"games": 1000, "wins": 500}}, None),
        # win_rate 超出 [0, 1]
        ({"17": {"games": 1000, "wins": 500, "win_rate": 1.5}}, None),
        ({"17": {"games": 1000, "wins": 500, "win_rate": -0.01}}, None),
        # 负数 games / wins 大于 games
        ({"17": {"games": -1, "wins": 0, "win_rate": 0.0}}, None),
        ({"17": {"games": 10, "wins": 11, "win_rate": 0.5}}, None),
        # bool 伪装成 int / float
        ({"17": {"games": True, "wins": 1, "win_rate": 1.0}}, None),
        ({"17": {"games": 10, "wins": False, "win_rate": 0.0}}, None),
        ({"17": {"games": 10, "wins": 5, "win_rate": True}}, None),
        # heroes.json 非对象或为空
        (["17"], None),
        ({}, None),
        # hero_augments.json 结构坏或行缺字段
        (None, ["bad"]),
        (None, {"17": "not-a-dict"}),
        (None, {"17": {"1029": {"games": 500, "wins": 300}}}),
        (None, {"17": {"1029": {"games": 500, "wins": 300, "win_rate": 1.2}}}),
    ],
)
def test_dataset_rejects_malformed_tables_even_with_valid_checksums(tmp_path, heroes_payload, augs_payload):
    folder = tmp_path / "bad_ds"
    _write_signed_dataset(folder, heroes=heroes_payload, hero_augments=augs_payload)
    with pytest.raises(DatasetError):
        Dataset(folder, "downloaded")


def test_dataset_rejects_malformed_band_table_with_valid_checksums(tmp_path):
    folder = tmp_path / "bad_band"
    good_h = json.dumps({"17": {"games": 100, "wins": 50, "win_rate": 0.5}}).encode("utf-8")
    good_a = json.dumps({"17": {"1029": {"games": 50, "wins": 25, "win_rate": 0.5}}}).encode("utf-8")
    bad_h = json.dumps({"17": {"games": 100, "wins": 50}}).encode("utf-8")  # 缺 win_rate
    extra = {
        "bands/casual/heroes.json": good_h,
        "bands/casual/hero_augments.json": good_a,
        "bands/mid/heroes.json": good_h,
        "bands/mid/hero_augments.json": good_a,
        "bands/high/heroes.json": bad_h,
        "bands/high/hero_augments.json": good_a,
    }
    _write_signed_dataset(folder, extra_files=extra)
    with pytest.raises(DatasetError):
        Dataset(folder, "downloaded")


def test_download_rejects_malformed_dataset_without_touching_working_copy(tmp_path, monkeypatch):
    dest = tmp_path / "public"
    make_dataset(dest, snapshot_at="2026-12-10T00:00:00+08:00", patch="16.23")
    before = (dest / "latest.json").read_text(encoding="utf-8")

    # 远端发来 SHA-256 全部正确但 heroes.json 缺 win_rate 的坏更新
    manifest, raw_files = _write_signed_dataset(
        tmp_path / "remote_stage",
        heroes={"17": {"games": 1000, "wins": 500}},
        snapshot_at="2026-12-22T00:00:00+08:00",
        patch="16.24",
    )

    def fake_fetch(url, **_kw):
        if url.endswith(".pack.xz"):
            raise RuntimeError("no pack")
        name = url.rsplit("/", 1)[-1]
        return raw_files[name]

    monkeypatch.setattr(http, "fetch", fake_fetch)
    with pytest.raises(DatasetError):
        public.download("https://aramhex.com/u/data", manifest, dest)

    # 原工作目录丝毫未动，临时目录已清理
    assert (dest / "latest.json").read_text(encoding="utf-8") == before
    assert Dataset(dest, "downloaded").patch == "16.23"
    assert not dest.with_name("public.new").exists()


def test_load_best_and_store_skip_malformed_newer_dataset_and_fall_back(tmp_path, no_network):
    bundled = tmp_path / "bundled"
    make_dataset(bundled, snapshot_at="2026-12-10T00:00:00+08:00", patch="16.23")

    bad_newer = tmp_path / "data" / "public"
    _write_signed_dataset(
        bad_newer,
        heroes={"17": {"games": 1000, "wins": 500}},  # 缺 win_rate，但 SHA-256 合法
        snapshot_at="2026-12-22T00:00:00+08:00",
        patch="16.24",
    )

    chosen = load_best([(bad_newer, "downloaded"), (bundled, "bundled")])
    assert chosen is not None and chosen.origin == "bundled" and chosen.patch == "16.23"

    ps = PublicStore(tmp_path / "data", bundled=bundled, check_updates=False)
    assert ps.dataset is not None and ps.dataset.origin == "bundled" and ps.dataset.patch == "16.23"
    assert ps.ranks["heroes"]["17"]["rank"] == 1


# ---------- Audit 2.4: English item fallback & downloaded English display names ----------


def test_augment_items_offline_never_leaks_chinese_names(store):
    store.static["items"] = {}
    cfg = {
        "17": {
            "3081": {
                "source": "stats",
                "items": [
                    {"item": "4645", "name": "影焰", "games": 500, "wins": 270},
                    {"item": "3135", "name": "Void Staff", "games": 400, "wins": 220},
                    {"item": "3089", "name": "", "games": 300, "wins": 160},
                ],
            }
        }
    }
    _add_file(store.dataset.folder, "hero_augment_items.json", cfg)
    store.dataset = Dataset(store.dataset.folder, store.dataset.origin)

    got = store.augment_items("17", "3081")
    assert got is not None
    names = [r["name"] for r in got["items"]]
    assert names == ["Item 4645", "Void Staff", "Item 3089"]
    assert not any(CJK.search(n) for n in names)

    # 一旦本地有 Data Dragon 英文元数据，优先用英文名
    store.static["items"] = {"4645": {"name": "Shadowflame", "icon": ""}}
    got_en = store.augment_items("17", "3081")
    assert [r["name"] for r in got_en["items"]] == ["Shadowflame", "Void Staff", "Item 3089"]


def test_display_name_helpers_accept_english_fallback_and_reject_cjk():
    assert metadata.display_augment_name("99999", fallback="New English Aug") == "New English Aug"
    assert metadata.display_augment_name("99999", fallback="新海克斯") == "Augment 99999"
    assert metadata.display_augment_name("99999", fallback="ARAM_Internal") == "Augment 99999"
    assert metadata.display_augment_name("1029", fallback="Override Attempt") == "Ethereal Weapon"

    assert metadata.display_hero_name("99999", fallback="New Champion") == "New Champion"
    assert metadata.display_hero_name("99999", fallback="新英雄") == "Champion 99999"
    assert metadata.display_hero_name("17", fallback="Override Attempt") == "Teemo"

    assert metadata.display_hero_title("99999", fallback="the Newcomer") == "the Newcomer"
    assert metadata.display_hero_title("99999", fallback="新称号") == ""


# ---------- Audit 2.1: Show incomplete recognition clearly in advice ----------


def test_partial_recognition_appends_suffix_for_3_and_4_card_offers(store):
    ev3 = recommend.evaluate(store, "17", ["1029", None, "2128"])
    assert "(2 of 3 cards recognised)" in ev3["advice"]

    # 4 选 1 缺一张
    ev4 = recommend.evaluate(store, "17", ["1029", None, "2128", "1373"])
    assert "(3 of 4 cards recognised)" in ev4["advice"]

    # 未识别英雄且缺卡：两个提示都在
    ev_no_hero = recommend.evaluate(store, None, ["1029", None, "2128"])
    assert "no champion recognised" in ev_no_hero["advice"]
    assert "(2 of 3 cards recognised)" in ev_no_hero["advice"]

    # 全部识别的 3 选 1 / 4 选 1 不应出现残缺提示
    ev3_full = recommend.evaluate(store, "17", ["1029", "2128", "1373"])
    assert "cards recognised" not in ev3_full["advice"]

    store.ranks["augments"]["1001"] = {"win": 0.52, "games": 5000}
    ev4_full = recommend.evaluate(store, "17", ["1029", "2128", "1373", "1001"])
    assert "cards recognised" not in ev4_full["advice"]

    # 全部未识别（无 best）：不附加残缺后缀
    ev_none = recommend.evaluate(store, "17", [None, None, None])
    assert ev_none["best_index"] is None
    assert "cards recognised" not in ev_none["advice"]
