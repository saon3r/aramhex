"""游戏机端核心调度：英雄识别、海克斯识别与推荐。**不接入 LCU**。

线程：
- data：启动时及定期刷新数据（腾讯官方资料；自采统计数据有新版本时下载）；
- observer：只看窗口是否存在——客户端在前台且游戏没开时，截图识别选英雄界面：
  头像比对认出预选栏和我方的英雄（标胜率），OCR 认出自己的英雄名；
- vision：游戏窗口在前台时截屏识别海克斯三选一。
浮窗只读 snapshot()，并通过 set_hero / rescan / reset_calibration 操作。
"""

from __future__ import annotations

import copy
import logging
import random
import threading
import time
from pathlib import Path

from . import i18n, recommend
from .config import Settings, app_home
from .data.metadata import real_augment_name
from .data.public import PublicStore
from .data.store import DataStore
from .messages import tr
from .panel import hero_panel
from .vision import window as win
from .vision.matcher import NameMatcher, normalize

log = logging.getLogger(__name__)


def augment_matcher(store, settings) -> NameMatcher:
    """三选一认字用的名字表：中文用腾讯的名字，再加繁中（台服等）的名字；外服用那种语言的名字（ID 一样）。
    外服名字表里没有的（刚上线、名字表还没更新），退回中文名。"""
    augs = store.mayhem_augments()
    names: dict[str, str | list[str]] = {aid: a["name"] for aid, a in augs.items()}
    foreign = i18n.augment_names(settings.game_lang)
    if foreign and i18n.normalize_lang(settings.game_lang) == "en_US":
        # 内置名字表还没有的新海克斯：用 CommunityDragon 下载的英文名（占位名「Augment 1234」不算），
        # 不然要等发新版才认得出（16.22 的 One Hit Wonder 就是这样）。
        foreign = {**{aid: a["name_en"] for aid, a in augs.items() if real_augment_name(a.get("name_en"))},
                   **foreign}
    if foreign:
        names = {aid: foreign.get(aid) or n for aid, n in names.items()}
        names.update({aid: n for aid, n in foreign.items() if aid not in names})
    else:
        tw = i18n.traditional_augment_names()
        names = {aid: [n, tw[aid]] if tw.get(aid) and tw[aid] != n else n for aid, n in names.items()}
    return NameMatcher(names, settings.match_threshold, min_margin=6.0)


def pick_my_hero(found: list[tuple[str, float, int]]) -> tuple[str | None, list[str]]:
    """选英雄界面 OCR 到的英雄名 → (本人英雄, 候选)。
    found: [(heroId, 匹配分, 文字高度)]。界面上自己的英雄名字号最大；
    最大字号明显大于其他（≥1.3 倍）才自动认定，否则只给候选让玩家点选。"""
    best: dict[str, tuple[float, int]] = {}
    for hid, sc, h in found:
        if hid not in best or h > best[hid][1]:
            best[hid] = (sc, h)
    order = sorted(best, key=lambda k: (-best[k][1], -best[k][0]))
    if not order:
        return None, []
    if len(order) == 1 or best[order[0]][1] >= 1.3 * best[order[1]][1]:
        return order[0], order[:6]
    return None, order[:6]


# 国服胜率排名 → 评级：前 10% S，30% A，60% B，85% C，其余 D
GRADES = ((0.10, "S"), (0.30, "A"), (0.60, "B"), (0.85, "C"), (1.01, "D"))
# 统计数据刷新间隔：原来云控 update.data_minutes 的默认值 360 分钟，现在固定成本地常量，不再读远程配置。
DATA_SYNC_SECONDS = 6 * 3600
# 错开一点，避免每次都在同一秒发请求（原来的云控默认值也是这样用的）。
DATA_SYNC_JITTER = 0.1


def rank_grade(rank, total) -> str | None:
    if not rank or not total:
        return None
    q = rank / total
    return next(g for lim, g in GRADES if q <= lim)


class CardFailureTracker:
    """「三张卡在、但一个标题都没认出来」的纯计数器：不读像素、不认字。

    每次 observe 代表一次真实捕获的观察。要同时满足 ≥3 次观察和 ≥1.5 秒，
    中间任何一次识别到标题或证据不足都会清零重来；每局最多触发一次（fired），
    离开对局/下一局用 new_game 重新武装。后台、暂停、缺识别器用 reset 丢弃候选，
    但已发出的托盘事件保持锁存（它记录事实，不是常驻状态）。
    """

    MIN_OBSERVATIONS = 3
    MIN_SECONDS = 1.5
    MAX_OBSERVATIONS = 1000  # 报数上界：持续失败也停在这个数，计数器不无界增长

    def __init__(self) -> None:
        self.fired = False
        self.observations = 0
        self.since: float | None = None
        self._miss_streak = 0

    def new_game(self) -> None:
        self.fired = False
        self.reset()

    def reset(self) -> None:
        self.observations = 0
        self.since = None
        self._miss_streak = 0

    def unfire(self) -> None:
        """相位已经结束，这次触发没发布出去：不占用本局唯一的一次提示。"""
        self.fired = False

    def observe(self, now: float, *, cards: int, matched: int, alternating: bool = False) -> dict:
        if matched > 0:
            self.reset()
            return {"active": False, "fired": False, "observations": 0, "elapsed": 0.0}
        if cards < 3:
            self._miss_streak += 1
            if alternating and self.since is not None and self._miss_streak < 2:
                # 3↔4 轮流读时，隔一轮切到另一种张数看不到卡框；等两轮都没看到才清零。
                return {"active": False, "fired": False,
                        "observations": self.observations, "elapsed": max(0.0, now - self.since)}
            self.reset()
            return {"active": False, "fired": False, "observations": 0, "elapsed": 0.0}
        self._miss_streak = 0
        if self.since is None:
            self.since = now
        self.observations = min(self.observations + 1, self.MAX_OBSERVATIONS)
        elapsed = max(0.0, now - self.since)
        # 浮点累加的 1.5 秒会变成 1.4999999999999998：容差远小于一次扫描间隔。
        active = (self.observations >= self.MIN_OBSERVATIONS
                  and elapsed >= self.MIN_SECONDS - 1e-6)
        fired = active and not self.fired
        if fired:
            self.fired = True
        return {"active": active, "fired": fired,
                "observations": self.observations, "elapsed": elapsed}


class Engine:
    def __init__(self, settings: Settings, home: Path | None = None, store: DataStore | None = None,
                 transport=None):
        self.settings = settings
        self.home = home or app_home()
        self.transport = transport
        if store is not None:
            self.store = store
        else:
            self.store = PublicStore(self.home / "data", settings.refresh_hours,
                                     check_updates=settings.check_data_updates,
                                     transport=transport)
        if hasattr(self.store, "set_band"):
            self.store.set_band(settings.data_band or None)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._data_wake = threading.Event()  # 对局结束时叫醒数据线程：对局中推迟的数据更新马上补上
        if hasattr(self.store, "hold"):
            self.store.hold = lambda: self.state["phase"] == "ingame"
        self._rescan = threading.Event()
        self._vision_error: str | None = None  # 上一次识别异常（同一原因只记一次堆栈）
        self._evidence_error: str | None = None  # 上一次卡面证据异常（同一原因只记一次堆栈）
        self._observer_error: str | None = None  # 上一次观察异常（同一原因只记一次堆栈）
        self._ocr_warned: tuple[str, str] | None = None  # 已警告过的「识别器缺失」条件
        self._detector = None  # 延迟创建，避免没进游戏就加载 OCR 模型
        self._icon_bank = None  # 英雄头像库，头像下载好后创建
        from .data.icons import IconCache
        self.icons = IconCache(self.home / "data" / "img", transport=transport)  # 装备、召唤师技能小图标
        self._cs_memo = None    # 选人界面各位置的识别结果缓存（champselect.Memo）
        self._manual_hero = False
        self._cs_last_seen = 0.0  # 上次在选英雄界面里的时刻（time.monotonic）
        self._cs_gone_since = None  # 扫描确认离开选英雄界面的时刻；客户端不在前台（没扫描）不算离开
        self._last_eval_log = None  # 同一个三选一只记一次评估结果
        self._evaluation_revision = 0
        self._panel_cache: tuple[str | None, dict | None] = (None, None)
        self._card_failure = CardFailureTracker()  # 三卡在、零识别的持续观察；每局一次提示
        self._cards_event_seq = 0                  # 提示事件编号：托盘按 id 去重/重新武装
        self._last_vision_rect: tuple[int, int] | None = None  # 分辨率变了要重新计数
        self.state: dict = {
            "phase": None,  # None / client / ingame
            "hero_id": None, "hero_source": None, "hero_candidates": [],
            "game_window": False, "client_window": False,
            "vision": {"status": "idle", "calibrated": False, "last_scan": None, "blank": False,
                       "error": None,  # {"code": "ocr_unavailable", "language": "zh_CN"}；界面照这个提示
                       "cards_unrecognised": None,        # 当前仍持续的「有卡没认出来」；恢复即清
                       "cards_unrecognised_event": None},  # 本局已发出的提示事件（锁存，不是常驻状态）
            "offer": None, "evaluation": None,
            "champ_select": None,  # {"bench": [...], "team": [...]}，每项带胜率和排名
        }

    # ---------- 生命周期 ----------

    def start(self) -> None:
        for name, fn in (("data", self._data_loop), ("observer", self._observer_loop),
                         ("vision", self._vision_loop)):
            threading.Thread(target=fn, name=name, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._data_wake.set()

    def snapshot(self) -> dict:
        with self._lock:
            s = copy.deepcopy(self.state)
        s["data"] = self.store.status()
        s["settings"] = {"show_winrate": self.settings.show_winrate, "badge_position": self.settings.badge_position}
        s["hero"] = self.store.heroes.get(s["hero_id"] or "")
        s["candidates"] = [self.store.heroes.get(h, {"id": h}) for h in s["hero_candidates"]]
        return s

    def _set(self, **kw) -> None:
        with self._lock:
            self.state.update(kw)

    # ---------- 识别器状态 ----------

    def _note_ocr_unavailable(self, error: Exception) -> bool:
        """识别器缺失（observer / vision / 启动预热共用）：状态给界面看，同一条件只警告一次。
        返回 True 表示这就是「缺识别包」这个预期情况——调用方不要再打一份堆栈。"""
        from .vision.ocr_win import OcrUnavailable
        if not isinstance(error, OcrUnavailable):
            return False
        language = self.settings.game_lang
        condition = (language, str(error))
        with self._lock:
            self.state["vision"]["error"] = {"code": "ocr_unavailable", "language": language}
            first = condition != self._ocr_warned
            self._ocr_warned = condition
        if first:
            log.warning("Windows OCR unavailable for game language %s: %s", language, error)
        return True

    def _clear_ocr_error(self) -> None:
        """识别恢复（成功取到识别器 / 换语言）：清掉界面提示，下次再缺语言包重新警告一次。"""
        with self._lock:
            if self.state["vision"].get("error"):
                self.state["vision"]["error"] = None
            self._ocr_warned = None

    def _ocr(self):
        """当前界面语言的识别器；缺语言包时记进状态再抛给调用方。"""
        from .vision.ocr import get_ocr
        from .vision.ocr_win import OcrUnavailable
        try:
            engine = get_ocr(self.settings.game_lang)
        except OcrUnavailable as e:
            self._note_ocr_unavailable(e)
            raise
        self._clear_ocr_error()
        return engine

    # ---------- 玩家操作 ----------

    def set_hero(self, hero_key) -> None:
        hid = self.store.resolve_hero(hero_key) if hero_key else None
        self._manual_hero = hid is not None
        self._set(hero_id=hid, hero_source="manual" if hid else None, hero_candidates=[])
        self._reevaluate()

    def set_band(self, band: str | None) -> None:
        """切换参考分数段（None/"" = 全体），记住选择，并按新数据重算面板和三选一推荐。"""
        self.settings.set_by_user("data_band", band or "")
        band = self.settings.data_band or None
        self.settings.save()
        if hasattr(self.store, "set_band"):
            self.store.set_band(band or None)
        self._panel_cache = (None, None)
        self._reevaluate()

    def correct_slot(self, index: int, augment_id: str | None) -> None:
        with self._lock:
            offer = self.state.get("offer")
            if not offer or not 0 <= index < len(offer["slots"]):
                return
            offer["slots"][index] = augment_id
            offer["corrected"] = True
        self._reevaluate()

    def rescan(self) -> None:
        det = self._detector
        if det:
            if hasattr(det, "invalidate"):
                det.invalidate()
            else:
                det._last_fp = None
        self._rescan.set()

    def set_game_lang(self, lang: str) -> None:
        """设置里换了游戏语言：换认字用的名字表和识别语言，选人界面的缓存作废。"""
        self.settings.game_lang = i18n.normalize_lang(lang)
        self._clear_ocr_error()  # 旧语言缺识别包的提示不能留给新语言
        self._hm = None
        self._cs_memo = None
        from .vision.ocr import reset_engines
        reset_engines()  # 换语言要重新挑识别器，别复用旧语言的缓存
        with self._lock:   # 和识别线程建检测器串行，避免建出带旧语言的那一个
            if self._detector:
                # 检测器自己记着语言：只清 _ocr 会让它用旧语言的引擎重建
                self._detector.game_lang = self.settings.game_lang
                self._detector._ocr = None
                self._detector.set_matcher(self._augment_matcher())
        self.rescan()
        log.info("游戏语言：%s", self.settings.game_lang)

    def reset_calibration(self) -> None:
        if self._detector:
            self._detector.reset_calibration()
        self.state["vision"]["calibrated"] = False
        self._rescan.set()

    def hero_panel(self, hero_key) -> dict | None:
        hid = self.store.resolve_hero(hero_key)
        if self._panel_cache[0] == hid and self._panel_cache[1]:
            return self._panel_cache[1]
        p = hero_panel(self.store, hid, self.settings.smoothing_games) if hid else None
        self._panel_cache = (hid, p)
        return p

    # ---------- 数据 ----------

    def on_data_updated(self) -> None:
        """数据刷新后统一同步头像库、海克斯名字/稀有度、英雄名字表、面板缓存和当前推荐。"""
        self._load_icons()
        with self._lock:
            det = self._detector
            if det is not None:
                det.set_matcher(self._augment_matcher())
                rarities = {aid: a.get("rarity") for aid, a in self.store.augments.items()}
                if hasattr(det, "set_rarities"):
                    det.set_rarities(rarities)
                else:
                    det.rarities = rarities
            self._hm = None
            self._win_rank = None
            self._panel_cache = (None, None)
        self._reevaluate()

    def _data_loop(self) -> None:
        self._warm_up()
        while not self._stop.is_set():
            try:
                self.store.refresh()
                self.on_data_updated()
            except Exception:
                log.exception("数据刷新异常")
            try:
                every = DATA_SYNC_SECONDS * random.uniform(1 - DATA_SYNC_JITTER, 1 + DATA_SYNC_JITTER)
            except Exception:  # 随机数出怪值也不能让数据线程退出
                log.exception("计算数据检查间隔失败，按 6 小时")
                every = float(DATA_SYNC_SECONDS)
            if hasattr(self.store, "sync_every_s"):
                self.store.sync_every_s = every
            self._data_wake.wait(max(600.0, min(self.settings.refresh_hours * 3600 / 4, every / 2)))
            self._data_wake.clear()

    def _warm_up(self) -> None:
        """启动时先用本地缓存加载头像库、预热 OCR，第一次进选人界面不用等网络和模型加载。"""
        try:
            self._load_icons(download=False)
            import numpy as np
            import cv2
            sample = np.full((64, 256, 3), 255, np.uint8)
            cv2.putText(sample, "LolHex 123", (8, 44), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
            self._ocr().recognize(sample)  # 首次推理最慢，两边都先各跑一次
            self._ocr().detect(sample)
        except Exception as e:
            if self._note_ocr_unavailable(e):
                # 缺识别包是预期情况：界面已经提示过，日志里只留一行，不当崩溃
                log.debug("预热跳过：识别器不可用")
            else:
                log.exception("预热失败")

    def _augment_matcher(self) -> NameMatcher:
        return augment_matcher(self.store, self.settings)

    def _hero_matcher(self) -> NameMatcher:
        heroes = self.store.heroes
        cached = getattr(self, "_hm", None)
        if cached and cached[0] is heroes:
            return cached[1]
        m = self._build_hero_matcher()
        self._hm = (heroes, m)
        return m

    def _build_hero_matcher(self) -> NameMatcher:
        names: dict[str, str | list[str]] = {}
        lang = i18n.normalize_lang(self.settings.game_lang)
        foreign = i18n.hero_names(lang)
        tw = {} if lang != "zh_CN" else i18n.traditional_hero_names()
        for hid, h in self.store.heroes.items():
            if lang != "zh_CN":  # 外服：只认那种语言的名字和称号（选人界面写的是名字，开局卡片可能是称号）
                entry = foreign.get(hid)
                if not entry:
                    entry = list(dict.fromkeys(
                        v.strip() for v in (h.get("name_en"), h.get("nick_en"))
                        if isinstance(v, str) and v.strip()
                    ))
                names[hid] = entry or []
                continue
            names[hid] = h.get("name") or ""
            names[hid + "#nick"] = h.get("nick") or ""
            names[hid + "#full"] = f"{h.get('nick', '')} {h.get('name', '')}"
            names[hid + "#tw"] = tw.get(hid) or []  # 繁中（台服等）
        return NameMatcher(names, 86.0)

    def _load_icons(self, download: bool = True) -> None:
        from .vision.champselect import Memo
        from .vision.portraits import IconBank, client_icons, ensure_icons
        folder = self.home / "data" / "icons"
        heroes = self.store.heroes
        if not heroes:
            return
        new = ensure_icons(folder, heroes, transport=self.transport) if download else 0
        if new or self._icon_bank is None:
            bank = IconBank.from_dir(folder, heroes, client_icons())
            if len(bank):
                self._icon_bank = bank
                self._cs_memo = Memo()  # 头像库变了，缓存的识别结果作废
                log.info("英雄头像库：%d 个", len(bank))

    def hero_brief(self, hid: str) -> dict:
        """选人界面标注用：国服胜率、按胜率的排名，以及由排名换算的评级。
        腾讯英雄榜自带的排名掺了出场率，这里只按胜率排。"""
        ranks = self.store.ranks.get("heroes") or {}
        cached = getattr(self, "_win_rank", None)
        if not cached or cached[0] is not ranks:
            order = sorted((k for k, v in ranks.items() if v.get("win") is not None),
                           key=lambda k: -ranks[k]["win"])
            cached = (ranks, {k: i + 1 for i, k in enumerate(order)})
            self._win_rank = cached
        pos = cached[1]
        h = self.store.heroes.get(hid) or {}
        rank, total = pos.get(hid), len(pos) or None
        return {"hero_id": hid, "name": h.get("name"), "nick": h.get("nick"),
                "name_en": h.get("name_en"), "nick_en": h.get("nick_en"),
                "win": (ranks.get(hid) or {}).get("win"), "rank": rank, "total": total,
                "grade": rank_grade(rank, total)}

    # ---------- 窗口状态与英雄识别 ----------

    def _observer_loop(self) -> None:
        while not self._stop.is_set():
            self._stop.wait(self._observe_tick())

    def _observe_tick(self) -> float:
        """一次观察；异常按原因去重（识别器缺失另记进状态，界面据此提示）。"""
        try:
            interval = self._observe_once()
        except Exception as e:
            if self._note_ocr_unavailable(e):
                # 缺识别包：状态里已经记了、界面已经提示过；这不是状态读取故障
                log.debug("状态读取跳过：识别器不可用")
                return 3.0
            if repr(e) != self._observer_error:
                self._observer_error = repr(e)
                log.exception("状态读取异常")
            else:
                log.debug("状态读取异常（同一原因，已记录）：%s", e)
            return 3.0
        self._observer_error = None
        return interval

    def _observe_once(self) -> float:
        game = win.find_game_window()
        client = win.find_client_window()
        prev = self.state["phase"]
        phase = "ingame" if game else ("client" if client else None)
        self._set(phase=phase, game_window=bool(game), client_window=bool(client))

        if prev == "ingame" and phase != "ingame":
            self._on_game_end()
        if phase != "client" and self.state["champ_select"]:
            self._set(champ_select=None)

        if phase == "ingame":
            return 2.0
        if phase == "client" and win.is_foreground(client):
            self._champ_select_scan(client)
            # 画面没变的位置直接复用上次结果，所以可以扫得很勤
            return (0.5 if self.state["champ_select"] else 1.0) * self.settings.speed_factor
        if phase == "client":
            return 1.0  # 客户端切到后台：只查窗口不截图，切回来 1 秒内恢复
        return 3.0

    def _set_hero_auto(self, hid: str, source: str) -> None:
        if self.state["hero_id"] != hid:
            self._set(hero_id=hid, hero_source=source)
            self._reevaluate()

    def _champ_select_scan(self, hwnd: int) -> None:
        """截取客户端窗口：头像比对认出预选栏/我方英雄，OCR 认出自己的英雄名。
        只读屏幕像素，不读客户端进程。"""
        rect = win.client_rect(hwnd)
        if not rect:
            return
        from .vision import capture
        img = capture.grab(rect)
        if capture.is_blank(img):
            return
        t0 = time.monotonic()
        cs = self.analyze_champ_select(img, (rect.left, rect.top))
        dt = time.monotonic() - t0
        if dt > 0.8:
            log.info("选英雄：这次识别用了 %.1f 秒", dt)
        self._apply_champ_select(cs, img)

    CS_NEW_AFTER = 8.0   # 扫描确认离开选英雄界面超过这么多秒再进来，算新的一把（中途偶尔一次没认出界面不算）
    CS_NEW_GAP = 90.0    # 这么久完全没看到选英雄界面（切到别的窗口、排队）再看到，也算新的一把：大乱斗选英雄不会这么长

    def _apply_champ_select(self, cs, img=None) -> None:
        now = time.monotonic()
        if cs is False:
            if self._cs_gone_since is None and self._cs_last_seen:
                self._cs_gone_since = now
            # 同一画面也可能是选人结束、游戏窗口还没出现；仅凭离开选人不能判定秒退。
            # 先保留身份，下一次进入选人时再判新局；实际对局结束仍由 _on_game_end 清理。
        else:
            left = self._cs_gone_since is not None and now - self._cs_gone_since > self.CS_NEW_AFTER
            gap = self._cs_last_seen and now - self._cs_last_seen > self.CS_NEW_GAP
            if (left or gap) and (self.state["hero_id"] or self._manual_hero):
                # 新的一把：清掉上一把的英雄。只在对局结束时清的话，选英雄阶段有人秒退（没进游戏），
                # 下一把在认出新英雄之前一直挂着上一把的（GitHub 玩家反馈，10-21）。
                # 选英雄时切到浏览器、主窗口去手动选英雄，客户端不在前台不扫描，不能当成离开（复核 10-22）
                log.info("选英雄：新的一把，清掉上一把的英雄")
                self._clear_selection()
            self._cs_last_seen, self._cs_gone_since = now, None
        self._set(champ_select=cs or None)
        if cs is False:  # 不在选英雄界面
            return
        if self._manual_hero:
            return
        if cs and cs.get("mine"):
            self._set_hero_auto(cs["mine"], "ocr")
            self._set(hero_candidates=[])
        elif not cs and self._icon_bank is None and img is not None:
            self._champ_select_ocr(img)  # 头像库还没下载好时，退回整屏文字识别

    def analyze_champ_select(self, img, origin: tuple[int, int] = (0, 0)):
        """客户端截图 → 标注数据 {"bench", "team", "mine", "cards"?}；
        不在选英雄界面返回 False，在界面但什么都没认出返回 None。"""
        from .vision import champselect
        ocr = self._ocr()
        if self._cs_memo is None:
            self._cs_memo = champselect.Memo()
        memo = self._cs_memo
        lang = self.settings.game_lang
        self._cs_tick = getattr(self, "_cs_tick", 0) + 1
        in_cs = self._try_texts(i18n.ui_texts("bench", lang),
                                lambda t: champselect.is_champ_select(img, ocr.recognize, memo, t))
        # 开局选卡时顶部预选栏被盖住、没有"可用"两个字，所以卡片按"选择你的英雄"单独判断，
        # 否则要等点完卡、回到正常选人界面才有标注
        cards = self._try_texts(i18n.ui_texts("pick", lang), lambda t: champselect.read_cards(
            img, ocr.recognize, ocr.detect, self._hero_by_name, origin, memo, t))
        got = None
        if not in_cs and not cards and lang != "zh_CN" and self._icon_bank is not None:
            # 外服的字放在哪还没有实机截图核对过：读不到时看预选栏，认出 3 个以上英雄头像也算在选英雄界面
            got = champselect.read(img, self._icon_bank, origin, self._read_hero_name, memo)
            in_cs = len(got["bench"]) >= 3
        if not in_cs and not cards:
            return False  # 大厅、房间、商城等界面：不标注、不识别
        cs = None
        if in_cs and self._icon_bank is not None:
            got = got or champselect.read(img, self._icon_bank, origin, self._read_hero_name, memo)
            if got["bench"] or got["team"]:
                cs = {k: [{**s, **self.hero_brief(s["hero_id"])} for s in got[k]] for k in ("bench", "team")}
                cs["mine"] = got["mine"]
        if cards:
            cs = cs or {"bench": [], "team": [], "mine": None}
            cs["cards"] = [{**c, **self.hero_brief(c["hero_id"])} for c in cards]
        return cs

    def _try_texts(self, texts: list[str], fn):
        """界面上的字有几种写法时（中文：简体、繁中）挨个试。上次认到的那种先试，简体每次都试；
        别的写法每 4 次才试一次，国服玩家在大厅里几乎不多花时间。"""
        pref = getattr(self, "_cs_pref", {})
        self._cs_pref = pref
        first = pref.get(texts[0], texts[0])
        got = None
        for i, t in enumerate([first] + [t for t in texts if t != first]):
            if i and t != texts[0] and self._cs_tick % 4:
                continue
            if got := fn(t):
                pref[texts[0]] = t
                return got
        return got

    def _read_hero_name(self, crop) -> str | None:
        txt, sc = self._ocr().recognize(crop)
        return self._hero_by_name(txt) if sc >= 0.6 else None

    def _hero_by_name(self, txt: str) -> str | None:
        if not txt:
            return None
        key, _ = self._hero_matcher().match(txt)
        return key.split("#")[0] if key else None

    def _champ_select_ocr(self, img) -> None:
        from .vision.detector import _resize
        scale = min(1.0, 1600 / max(1, img.shape[1]))
        m = self._hero_matcher()
        found = []
        for ln in self._ocr().detect(_resize(img, scale)):
            if len(normalize(ln.text)) < 2:  # 整屏什么字都有：单独一个字（聊天、名字里的）不当英雄名，「慎」「劫」靠头像认
                continue
            key, sc = m.match(ln.text)
            if key:
                found.append((key.split("#")[0], sc, ln.h))
        mine, cands = pick_my_hero(found)
        if mine:
            self._set_hero_auto(mine, "ocr")
            self._set(hero_candidates=[c for c in cands if c != mine])
        elif cands:
            self._set(hero_candidates=cands)

    def _clear_selection(self) -> None:
        with self._lock:
            self._manual_hero = False
            self._last_eval_log = None
            self._evaluation_revision += 1
            self.state.update(hero_id=None, hero_source=None, hero_candidates=[],
                              offer=None, evaluation=None)

    def _on_game_end(self) -> None:
        self._clear_selection()
        if self._detector is not None:
            self._detector.clear_tracking()
        # 新的一局重新武装提示；上一局的托盘事件与当前提示都不该再显示。
        self._card_failure.new_game()
        self._last_vision_rect = None
        with self._lock:
            self.state["vision"]["cards_unrecognised"] = None
            self.state["vision"]["cards_unrecognised_event"] = None
        log.info("对局结束")
        self._data_wake.set()

    # ---------- 海克斯识别 ----------

    def _suppress_cards_notice(self) -> None:
        """后台/暂停/缺识别器/窗口几何变化：丢掉候选并撤掉当前提示。

        本局已经发出的托盘事件保持锁存——它记录一次事实，不是「仍然坏了」的常驻状态。
        """
        self._card_failure.reset()
        with self._lock:
            if self.state["vision"].get("cards_unrecognised"):
                self.state["vision"]["cards_unrecognised"] = None

    def _on_card_evidence(self, evidence: dict, rect, now: float, *, alternating: bool = False) -> None:
        """一次真实捕获的面板证据 → 当前提示与每局一次的托盘事件；不认字、不截图。"""
        size = (rect.width, rect.height)
        if self._last_vision_rect is not None and self._last_vision_rect != size:
            self._card_failure.reset()   # 分辨率/窗口几何变了：旧观察不再连续
        self._last_vision_rect = size
        matched = max(0, int(evidence.get("matched") or 0))
        cards = max(0, int(evidence.get("cards") or 0))
        status = self._card_failure.observe(now, cards=cards, matched=matched, alternating=alternating)
        notice = None
        if status["active"]:
            notice = {"observations": status["observations"],
                      "elapsed": round(status["elapsed"], 2),
                      "cards": cards, "matched": matched,
                      "frame": evidence.get("frame") or "strip",
                      "width": size[0], "height": size[1]}
        event = None
        with self._lock:
            if self.state["phase"] != "ingame":
                # 扫描途中已退出对局：丢弃这次候选，不能发布过期提示。
                if status["fired"]:
                    self._card_failure.unfire()
                self._card_failure.reset()
                self.state["vision"]["cards_unrecognised"] = None
                return
            self.state["vision"]["cards_unrecognised"] = notice
            if status["fired"]:
                self._cards_event_seq += 1
                event = {"id": self._cards_event_seq, **notice}
                self.state["vision"]["cards_unrecognised_event"] = event
        if event is not None:
            # 目录里的同一句提示 + 有界结构化上下文；不记 OCR 原文、不截图。
            log.warning("%s observations=%d elapsed=%.1fs cards=%d matched=%d frame=%s geometry=%dx%d",
                        tr("warning.cards_unrecognised"), event["observations"], event["elapsed"],
                        event["cards"], event["matched"], event["frame"],
                        event["width"], event["height"])

    def _publish_card_evidence(self, det, image, rect, hwnd, now: float, *,
                               full: bool, origin: tuple[int, int] | None,
                               alternating: bool = False) -> None:
        """扫描完成后的面板证据：先重查前台/几何，再算像素，最后才允许提示。

        证据只是诊断：任何异常都按“未知”处理并撤掉候选，绝不影响已经识别成功的
        offer 发布，也不吞掉真正的 OCR 异常（那些发生在识别 try 里）。
        """
        try:
            fresh = win.client_rect(hwnd)
        except Exception:
            fresh = None
        # Alt-Tab / 移动 / 改分辨率发生在慢扫描途中：旧证据作废，不能在后台提示一次。
        if fresh != rect:
            self._suppress_cards_notice()
            return
        if not win.is_foreground(hwnd):
            self._suppress_cards_notice()
            return
        try:
            evidence = det.card_evidence(image, rect, full=full, origin=origin)
        except Exception as e:  # 证据自身的故障：只记一次，按未知处理
            self._suppress_cards_notice()
            if repr(e) != self._evidence_error:
                self._evidence_error = repr(e)
                log.exception("卡面证据异常")
            return
        try:
            self._on_card_evidence(evidence, rect, now, alternating=alternating)
        except Exception:  # 提示逻辑坏掉不能拖垮识别线程
            log.exception("卡面证据处理异常")

    MEMORY_BACKOFF_S = (2.0, 5.0, 10.0, 30.0)  # 连续内存不够时识别线程歇这么久（逐次加长）
    VISION_RESTART_WINDOW_S = 600.0
    VISION_RESTART_NOTICE = 3

    @staticmethod
    def _is_memory_error(e: BaseException) -> bool:
        text = str(e).lower()
        return isinstance(e, MemoryError) or any(
            t in text for t in ("bad allocation", "bad_alloc", "unable to allocate", "failed to allocate", "out of memory")
        )

    def _note_vision_restart(self) -> None:
        """识别线程整轮出错重来。短时间反复出错时在状态里标出来，浮窗据此提醒玩家一次（移植 upstream 1.3.1）。"""
        now = time.monotonic()
        recent = [t for t in getattr(self, "_vision_restarts", []) if now - t < self.VISION_RESTART_WINDOW_S]
        self._vision_restarts = recent + [now]
        if len(self._vision_restarts) < self.VISION_RESTART_NOTICE:
            return
        with self._lock:
            if self.state["vision"].get("failing"):
                return
            self.state["vision"]["failing"] = True
        log.warning("识别线程 %d 分钟内出错重来 %d 次",
                    int(self.VISION_RESTART_WINDOW_S // 60), len(self._vision_restarts))

    def _vision_loop(self) -> None:
        """识别线程（移植 upstream 1.3.1）：外层兜底，循环里任何未预期错误都不让线程静默退出。"""
        from .vision import capture

        mem_streak = 0
        while not self._stop.is_set():
            try:
                self._vision_run()
                return
            except Exception as e:
                if self._is_memory_error(e):
                    mem_streak += 1
                    backoff = self.MEMORY_BACKOFF_S[min(mem_streak, len(self.MEMORY_BACKOFF_S)) - 1]
                else:
                    mem_streak = 0
                    backoff = 1.0
                if repr(e) != self._vision_error:
                    self._vision_error = repr(e)
                    log.exception("识别线程意外中断，将自动重试")
                self._note_vision_restart()
                self._stop.wait(backoff)
            finally:
                capture.release()

    def _vision_run(self) -> None:
        from .vision import capture
        from .vision.detector import AugmentDetector

        win.lower_thread_priority()  # 认字和游戏抢 CPU 时让游戏先
        try:
            import cv2
            cv2.setNumThreads(1)  # OpenCV 缩图也默认开满核的线程池
        except Exception:
            pass
        last_full = last_strip = 0.0
        last_garbled = float("-inf")
        garbled_n = 0
        proven = None  # 这局在当前窗口尺寸上已认出过三选一/四选一
        visible = bool(self.state.get("offer"))
        misses = 0  # 刷新动画会短暂缺卡，连续 3 次识别不到才算关闭
        mem_streak = 0
        consec_errors = 0
        blank_streak = 0
        while not self._stop.is_set():
            if self.state["phase"] != "ingame":
                proven = None
                garbled_n = 0
                consec_errors = 0
                blank_streak = 0
                with self._lock:
                    if self.state["vision"].get("blank"):
                        self.state["vision"]["blank"] = False
                if visible:
                    self._on_offer(None)
                    visible = False
                    misses = 0
                if self._detector is not None:
                    self._log_vision_cost(self._detector)
                capture.release()  # 不在局内就关掉截屏实例：避免 4K 位图常驻内存
                self._suppress_cards_notice()
                self.state["vision"]["status"] = "idle"
                self._rescan.wait(1.0)
                self._rescan.clear()
                continue
            hwnd = win.find_game_window()
            rect = win.client_rect(hwnd)
            if not rect or not win.is_foreground(hwnd):
                consec_errors = 0
                blank_streak = 0
                self._suppress_cards_notice()
                self.state["vision"]["status"] = "paused"
                self._stop.wait(0.5)
                continue
            if self._detector is None:
                with self._lock:   # 和 set_game_lang 串行：换语言时不会建出一个带旧语言的检测器
                    if self._detector is None:
                        self._detector = AugmentDetector(self._augment_matcher(), self.home / "calibration.json",
                            rarities={aid: a.get("rarity") for aid, a in self.store.augments.items()},
                            game_lang=self.settings.game_lang)
            det = self._detector
            det.ensure_calibration(rect.width, rect.height)
            if proven is not None and proven != (rect.width, rect.height):
                proven = None  # 换过窗口尺寸：换回来也要等重新认出才停止轮流试读
            now = time.monotonic()
            forced = self._rescan.is_set()
            self._rescan.clear()
            offer, ran = None, False
            evidence_image, evidence_full, evidence_origin = None, False, None
            want_alternate = False
            want_try_other = False
            try:
                if det.calibrated_for(rect.width, rect.height) and not forced:
                    if now - last_strip >= self.settings.scan_interval_ms / 1000 * self.settings.speed_factor:
                        last_strip = now
                        sr = det.strip_rect(rect)
                        if sr is None:
                            continue
                        strip = capture.grab(sr)
                        strip_blank = capture.is_blank(strip)
                        if strip_blank:
                            blank_streak += 1
                        else:
                            blank_streak = 0
                            with self._lock:
                                self.state["vision"]["blank"] = False
                        if strip_blank and blank_streak >= 5:
                            offer = None
                            ran = True
                            self._suppress_cards_notice()
                            with self._lock:
                                self.state["vision"]["blank"] = True
                            if visible:
                                visible = False
                                misses = 0
                                self._on_offer(None)
                        else:
                            offer = det.check_strip(strip, rect)
                            # 面板证据稍后用这张已有截图算（失败不影响 offer）。
                            evidence_image, evidence_full = strip, False
                            evidence_origin = (sr.left - rect.left, sr.top - rect.top)
                            ran = True
                            if offer is not None:
                                proven = (rect.width, rect.height)
                            # 一直识别不到：整块扫描兜底；这局还没认出过第一次时按 5 秒兜底并在三/四张布局间轮流读，
                            # 读到半截名字时立刻切另一种张数试读或整块重扫，避免三选一/四选一错位卡住整局。
                            confirmed = det.confirmed_for(rect.width, rect.height)
                            if not confirmed:
                                every = self.settings.bootstrap_interval_s * self.settings.speed_factor
                            elif proven is not None:
                                every = 30.0
                            else:
                                every = 5.0
                            idle = offer is None and not visible
                            suspect = getattr(det, "layout_suspect", False)
                            if suspect:
                                det.clear_layout_suspect()
                            if (idle and suspect and hasattr(det, "try_other_count")
                                    and getattr(det, "_trial_from", None) is None):
                                want_try_other = True  # 等面板证据算完再切布局，下一轮 300ms 按新张数试读
                            elif (idle and suspect and hasattr(det, "try_other_count")
                                  and det.try_other_count(rect.width, rect.height)):
                                pass
                            elif idle and suspect and proven is None and garbled_n < 10 and now - last_garbled >= 3.0:
                                last_full = last_garbled = now
                                garbled_n += 1
                                frame = capture.grab(rect)
                                if not capture.is_blank(frame):
                                    offer = det.scan_full(frame, (rect.left, rect.top))
                                    evidence_image, evidence_full, evidence_origin = frame, True, None
                            elif idle and getattr(det, "non_offer_screen", False):
                                pass  # 属性碎片界面：不是海克斯三选一，不整块扫描
                            elif idle and now - last_full > every:
                                last_full = now
                                frame = capture.grab(rect)
                                if not capture.is_blank(frame):
                                    offer = det.scan_full(frame, (rect.left, rect.top))
                                    evidence_image, evidence_full, evidence_origin = frame, True, None
                            elif idle and proven is None and hasattr(det, "alternate_count"):
                                want_alternate = True
                elif forced or now - last_full >= self.settings.bootstrap_interval_s * self.settings.speed_factor:
                    last_full = now
                    frame = capture.grab(rect)
                    blank = capture.is_blank(frame)
                    if blank:
                        blank_streak += 1
                        with self._lock:
                            self.state["vision"]["blank"] = True
                        if visible and blank_streak >= 5:
                            visible = False
                            misses = 0
                            self._on_offer(None)
                        offer = None
                    else:
                        blank_streak = 0
                        with self._lock:
                            self.state["vision"]["blank"] = False
                        offer = det.scan_full(frame, (rect.left, rect.top))
                        evidence_image, evidence_full, evidence_origin = frame, True, None
                    ran = True
            except Exception as e:
                ran = False
                # 缺识别包：状态给界面，同一语言只警告一次（这是预期情况，不打堆栈）
                # 后端持续坏掉时别每 300ms 刷一次堆栈：同一原因每局只记一次完整的
                self._suppress_cards_notice()
                if self._note_ocr_unavailable(e):
                    log.debug("识别跳过：识别器不可用")
                else:
                    if repr(e) != self._vision_error:
                        self._vision_error = repr(e)
                        log.exception("识别异常")
                    else:
                        log.debug("识别异常（同一原因，已记录）：%s", e)
                    consec_errors += 1
                    if consec_errors >= 3:
                        if visible:
                            visible = False
                            misses = 0
                            self._on_offer(None)
                        capture.release()
                        self._note_vision_restart()
                        consec_errors = 0
                if self._is_memory_error(e):
                    mem_streak += 1
                    self._stop.wait(self.MEMORY_BACKOFF_S[min(mem_streak, len(self.MEMORY_BACKOFF_S)) - 1])
            else:
                mem_streak = 0
                if ran:
                    consec_errors = 0
                    self._clear_ocr_error()  # 能正常扫就说明识别器可用
                    with self._lock:
                        if self.state["vision"].get("failing"):
                            self.state["vision"]["failing"] = False
                            self._vision_restarts = []
                if getattr(det, "non_offer_screen", False):
                    # 属性碎片界面同样有三张带金属框的卡：不是布局坏了，不能触发「无法识别」警告
                    self._suppress_cards_notice()
                elif evidence_image is not None:
                    self._publish_card_evidence(det, evidence_image, rect, hwnd, now,
                                                full=evidence_full, origin=evidence_origin,
                                                alternating=bool(getattr(det, "_alternating", False)))
                if want_try_other:
                    det.try_other_count(rect.width, rect.height)
                elif want_alternate:
                    det.alternate_count(rect.width, rect.height)
            self.state["vision"].update(status="scanning", calibrated=det.confirmed_for(rect.width, rect.height))
            if ran:
                self.state["vision"]["last_scan"] = time.time()
                try:  # 评估出错（数据有怪值等）只记日志，识别线程照常跑，不能整局停掉
                    if offer is not None:
                        misses = 0
                        proven = (rect.width, rect.height)
                        if not visible:
                            self._save_offer_shot(rect)  # 趁浮窗还没画上去
                        visible = True
                        self._on_offer(offer)
                    elif visible:
                        misses += 1
                        if misses >= 3:
                            visible = False
                            self._on_offer(None)
                except Exception:
                    log.exception("三选一评估异常")
            self._stop.wait(0.1)

    @staticmethod
    def _log_vision_cost(det) -> None:
        c = det.cost
        if c["strip"] or c["full"]:
            def avg(k, n):
                return c[k] * 1000 / max(1, c[n])
            log.info("这局认字：标题条 %d 次（平均 %.0f 毫秒，CPU %.0f），整块扫描 %d 次（平均 %.0f 毫秒，CPU %.0f），标题OCR %d 次",
                     c["strip"], avg("strip_s", "strip"), avg("strip_cpu", "strip"),
                     c["full"], avg("full_s", "full"), avg("full_cpu", "full"), c.get("strip_ocr", 0))
        det.cost = dict.fromkeys(c, 0)

    SHOTS_KEEP = 3

    def _save_offer_shot(self, rect) -> None:
        """前几次出现三选一时存一张全屏截图（缩到 1920 宽），用来核对浮窗位置；存够就不再截。
        只在调试模式（--debug / debug.txt）下保存：普通运行连屏幕都不截，也不动已有截图。"""
        if not getattr(self.settings, "debug_mode", False):
            return
        folder = self.home / "shots"
        try:
            if folder.is_dir() and len(list(folder.glob("offer_*.jpg"))) >= self.SHOTS_KEEP:
                return
            from .vision import capture
            frame = capture.grab(rect, mask=False)  # 核对浮窗位置用：要原样
        except Exception:
            log.exception("截图失败")
            return

        def save():
            try:
                import cv2
                from .vision.detector import _resize
                img = _resize(frame, min(1.0, 1920 / max(1, frame.shape[1])))
                ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
                if ok:
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / time.strftime("offer_%Y%m%d_%H%M%S.jpg")).write_bytes(buf.tobytes())
            except Exception:
                log.exception("截图保存失败")
        threading.Thread(target=save, daemon=True).start()

    def _on_offer(self, offer) -> None:
        with self._lock:
            prev = self.state.get("offer")
            if offer is None:
                self.state.update(offer=None, evaluation=None)
                return
            if self.state["phase"] != "ingame":
                return  # 这帧识别完成时已经退出对局，不再发布旧卡片。
            slots = list(offer.slots)
            if prev and prev.get("corrected") and len(prev["slots"]) == len(slots):
                slots = [s or p for s, p in zip(slots, prev["slots"])]
            if prev and prev["slots"] == slots:
                # 卡片内容不变也可能移动或切换分辨率：保留评分，更新绘制坐标。
                prev.update(texts=offer.texts, scores=offer.scores, boxes=offer.boxes, at=offer.at,
                            padded=offer.padded, source=offer.source, observation=offer.observation)
                return
            self.state["offer"] = {"slots": slots, "texts": offer.texts, "scores": offer.scores,
                                   "boxes": offer.boxes, "at": offer.at, "padded": offer.padded,
                                   "source": offer.source, "observation": offer.observation}
        self._reevaluate()

    def _reevaluate(self) -> dict | None:
        with self._lock:
            self._evaluation_revision += 1
            revision = self._evaluation_revision
            offer = self.state.get("offer")
            hid = self.state.get("hero_id")
            slots = list(offer["slots"]) if offer else None
        if not offer:
            return None
        ev = recommend.evaluate(self.store, hid, slots, self.settings.smoothing_games)
        with self._lock:
            # 后台重算期间可能已结束对局、换英雄或刷新卡片，不能覆盖新状态。
            if (revision != self._evaluation_revision
                    or self.state.get("offer") is not offer or self.state.get("hero_id") != hid
                    or offer["slots"] != slots):
                return None
            self.state["evaluation"] = ev
        key = (hid, tuple(slots))
        if key != self._last_eval_log:
            self._last_eval_log = key
            log.info("三选一（%s）：%s｜%s", (self.store.heroes.get(str(hid)) or {}).get("name") or "未识别英雄",
                     "；".join(f"{s.get('name') or '未识别'} {s['verdict']}"
                              + (f" {s['score']:+.1f}" if s.get("score") is not None else "")
                              + (f"（{s['basis']}）" if s.get("basis") else "") for s in ev["slots"]),
                     ev["advice"])
        return ev
