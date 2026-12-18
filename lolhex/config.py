"""运行配置与本地目录。

配置文件：%APPDATA%\\AramHex\\config.json（可用环境变量 ARAMHEX_HOME 改目录）。
便携版：程序目录里有 portable.txt 时，配置、日志和数据都放在程序目录的 userdata 下，不写 %APPDATA%。
首次运行会写出默认值，之后手改即可；未知键保留不动。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def atomic_write_text(path: Path, text: str) -> None:
    """在同一目录写入并同步临时文件，再原子替换目标（移植 upstream 1.3.0）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(4):
            try:
                os.replace(temp, path)
                return
            except PermissionError:
                if sys.platform != "win32" or attempt == 3:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


APP_DIR_NAME = "AramHex"
# 详情的背景（移植 upstream 1.2.0，只在详情里点按钮换）：透明 = 原来的样子 / 半透明 / 不透明
OVERLAY_BGS = ("standard", "dark", "solid")
# 去掉的设置项：老设置文件里有也不再写回（1.1.1 删了 2999 接口；浮窗不再对截图隐身，录屏开关也删了；
# 自动截图只是调试用，设置页去掉，只在调试模式（debug.txt）下截）。
# 1.1.1 去掉了安装编号、匿名使用统计、上传日志记录、云控强制值和查分：老文件里的这些键读到时丢弃，不再生成、保存或发出去。
REMOVED = {"use_liveclient", "allow_capture", "auto_screenshot",
           "install_id", "send_usage", "user_set", "seen_notice", "riot_id", "my_rank",
           "seen_force", "rank_rechecked", "logs_tries", "logs_sent"}
# 识别频率：各种扫描间隔乘以这个倍数。电脑配置低时放慢，省 CPU
SPEEDS = {
    "standard": ("标准（推荐）", 1.0),
    "saver": ("省电：识别稍慢", 2.0),
    "low": ("低配电脑：识别更慢，最省 CPU", 4.0),
}


def program_dir() -> Path:
    """程序所在目录（打包后是 exe 旁边，源码运行时是仓库根目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def is_portable() -> bool:
    return (program_dir() / "portable.txt").is_file()


def app_home() -> Path:
    env = os.environ.get("ARAMHEX_HOME")
    if env:
        home = Path(env)
    elif is_portable():
        home = program_dir() / "userdata"
    else:
        base = os.environ.get("APPDATA") or str(Path.home())
        home = Path(base) / APP_DIR_NAME
    home.mkdir(parents=True, exist_ok=True)
    return home


def _parse_config(raw: bytes) -> dict:
    """读设置文件。手改后常见的几种写法也认：带 BOM 的 UTF-8、GBK（老记事本存成 ANSI）、末尾多一个逗号。"""
    for enc in ("utf-8-sig", "gbk"):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        for candidate in (text, re.sub(r",\s*([}\]])", r"\1", text)):
            try:
                data = json.loads(candidate)
            except ValueError:
                continue
            if isinstance(data, dict):
                return data
            raise ValueError("不是 JSON 对象")
    raise ValueError("不是合法的 JSON")


# 手改设置文件时常见的怪值（负数、0、超大）：时间间隔类的项读设置时收回到这个范围（移植 upstream 1.3.1）
_RANGES = {
    "refresh_hours": (0.5, 720),
    "scan_interval_ms": (50, 5000),
    "bootstrap_interval_s": (0.5, 60),
    "match_threshold": (30, 100),
    "smoothing_games": (0, 100000),
}


def _check_fields(s, log) -> None:
    """读设置时逐项按默认值的类型检查：类型不对、不是有限数的回到默认值，间隔类的收回到 _RANGES。"""
    dflt = type(s)()
    bad = []
    for f in fields(s):
        name, base, v = f.name, getattr(dflt, f.name), getattr(s, f.name)
        if not isinstance(base, (bool, int, float, str)):
            continue
        if isinstance(base, bool):
            ok = isinstance(v, bool)
        elif isinstance(base, (int, float)):
            # 先在原值上比较、夹范围，再换类型：几百位的 JSON 整数转 float 会 OverflowError
            ok = (type(v) is int or (type(v) is float and math.isfinite(v)
                                     and (isinstance(base, float) or v.is_integer())))
            if ok:
                lo, hi = _RANGES.get(name, (None, None))
                if lo is not None and not lo <= v <= hi:
                    bad.append(f"{name}={v}"[:60])
                    v = min(max(v, lo), hi)
                try:
                    v = type(base)(v)
                except OverflowError:
                    ok = False
                else:
                    setattr(s, name, v)
        else:
            ok = isinstance(v, str)
        if not ok:
            bad.append(f"{name}={v!r}"[:60])
            setattr(s, name, base)
    if bad:
        log.warning("设置文件里有怪值，已改回默认或收回范围：%s", "，".join(bad))


@dataclass
class Settings:
    # 在悬浮层与主界面显示胜率数值。关掉后只显示评级与排名。
    show_winrate: bool = True
    # 腾讯官方资料（英雄、海克斯字典、出装、加点）的刷新间隔（小时）。
    refresh_hours: float = 6.0
    # 启动时检查数据仓库有没有新的统计数据，有就下载（按 SHA-256 校验）。
    check_data_updates: bool = True
    # 已校准时，检查三张卡标题区域的间隔（毫秒）。
    scan_interval_ms: int = 300
    # 未校准时，整块中部区域检测+识别的间隔（秒）。单次约 1 秒（单线程）。
    bootstrap_interval_s: float = 3.0
    # 海克斯名称模糊匹配的最低分（0–100）。
    match_threshold: float = 72.0
    # 模式未知时是否也扫描。
    scan_when_mode_unknown: bool = True
    # 小样本平滑强度：先验场次 k。
    smoothing_games: int = 300
    # 悬浮层开关（--headless 也会关闭）。
    overlay: bool = True
    # 悬浮按钮的位置：top-right / top-left。
    overlay_corner: str = "top-right"
    # 详情的背景（见 OVERLAY_BGS）：standard / dark / solid。只改右上角详情，三选一标签不变。
    overlay_bg: str = "standard"
    # 三选一标签放在卡片哪里：top=标题上方（压在图标下半，默认）/ bottom=描述下面的空白处。
    badge_position: str = "top"
    # 参考数据的分数段：""=全体（默认），casual/mid/high=娱乐/中分/前 5%（1.1.0 以前的 top 读到当 high）。
    data_band: str = ""
    # 识别频率（见 SPEEDS）：standard / saver / low。
    speed: str = "standard"
    # 上次运行的版本：变了说明刚更新过，提示一次「已更新到 x」
    last_version: str = ""
    # 第一次打开时的「请把游戏设成无边框」提示，看过就不再弹
    seen_welcome: bool = False
    # 游戏客户端的语言（外服）：zh_CN 中文（国服，繁中台服也认）/ en_US / ja_JP，见 i18n.py。
    # 韩服选项已移除（没有韩文识别模型），老设置文件里的 ko_KR 读到时按 en_US 处理。
    # 新鲜的设置默认按英文客户端识别；游戏里显式选过的语言保留。
    game_lang: str = "en_US"
    extra: dict = field(default_factory=dict)

    def __post_init__(self):
        self.debug_mode = False  # 调试模式（debug.txt / --debug / 测试版）：详细日志 + 自动截图；不存进设置文件
        self._lock = threading.RLock()  # 界面线程和后台线程都会存设置

    def set_by_user(self, key: str, value) -> None:
        """玩家自己改了某一项（设置页、托盘、分段下拉框）后直接生效。"""
        with self._lock:
            setattr(self, key, value)

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or app_home() / "config.json"
        log = logging.getLogger(__name__)
        data: dict = {}
        broken = False
        if path.exists():
            try:
                data = _parse_config(path.read_bytes())
            except (OSError, ValueError) as e:
                broken = True
                log.warning("设置文件读不了：%s", e)
        known = {f.name for f in fields(cls)}
        s = cls(**{k: v for k, v in data.items() if k in known and k != "extra"})
        _check_fields(s, log)
        s.extra = {k: v for k, v in data.items() if k not in known and k not in REMOVED}
        s.fresh_install = not data and not broken  # 没有设置文件：第一次装（用来区分「刚安装」和「刚更新」）
        from .i18n import normalize_lang
        s.game_lang = normalize_lang(s.game_lang)  # 以前的繁中选项 zh_TW、手改的怪值都当中文
        # 1.1.1：设置页去掉「显示胜率数字」（用这个软件就是要看胜率），以前关掉的也打开
        s.show_winrate = True
        if s.data_band == "top":
            s.data_band = "high"  # 1.1.1 去掉「顶尖」，和「高分」合成「前 5%」
        if s.overlay_bg not in OVERLAY_BGS:
            s.overlay_bg = "standard"  # 手改坏了：回到默认透明
        if broken:
            # 实在读不懂：原文件留个备份，后面照常写新的
            s.seen_welcome = True  # 不是新装，别再弹欢迎框
            backup = path.with_name(path.name + ".broken")
            if backup.exists():  # 以前也坏过：不覆盖上一次的备份
                backup = path.with_name(f"{path.name}.broken-{time.strftime('%Y%m%d-%H%M%S')}")
            try:
                path.replace(backup)
                log.warning("坏的设置文件改名为 %s，这次用默认设置", backup.name)
            except OSError as e:
                log.warning("坏的设置文件没法改名：%s", e)
        if not path.exists():
            s.save(path)  # 第一次装 / 刚备份完坏文件：写出默认值，方便手改
        return s

    @property
    def speed_factor(self) -> float:
        return SPEEDS.get(self.speed, SPEEDS["standard"])[1]

    def save(self, path: Path | None = None) -> bool:
        """写设置文件；写不进去（只读、权限、磁盘满）只记日志，返回 False，程序照常用。"""
        path = path or app_home() / "config.json"
        with self._lock:
            data = asdict(self)
            extra = data.pop("extra", {}) or {}
            data.update(extra)
            text = json.dumps(data, ensure_ascii=False, indent=2)
            try:
                atomic_write_text(path, text)
                return True
            except OSError as e:
                logging.getLogger(__name__).warning("设置文件写不进去：%s", e)
                return False
