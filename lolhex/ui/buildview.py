"""自采统计的出装与召唤师技能富文本（主窗口和浮窗共用）。
图标还没下载好时先显示名字，下载完 IconCache.version 变化后界面重新渲染。
腾讯官方出装、加点已移除；lines 渲染核心三件套、命运之武器、鞋子、召唤师技能与常出装备。
文案走 messages 目录（默认英文）；不可信的值先 escape() 再交给 tr()，目录里只放固定文字。
"""

from __future__ import annotations
from html import escape

from ..messages import tr

GRAY = "#8b93a7"
# 富文本里的间距用 &nbsp;：普通空格在 QLabel 里会被折叠，全角空格是中文排版痕迹。
GAP = "&nbsp;&nbsp;"


def _pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def _text(value) -> str:
    """外部文字（图标没下载好时的名字）：先转义再拼进 HTML。"""
    return escape(str(value or ""), quote=False)


def _img(path: str, size: int) -> str:
    return f'<img src="{escape(str(path), quote=True)}" width="{size}" height="{size}" align="middle">'


def _win_color(win: float | None, compact: bool) -> str:
    """胜率配色：compact=True 用于深色浮窗，False 用于浅色主窗口。"""
    if win is None:
        return GRAY
    if win >= 0.53:
        return "#5fd38d" if compact else "#208a4c"
    if win >= 0.50:
        return "#62a8ff" if compact else "#2563eb"
    if win < 0.48:
        return "#ff7a6b" if compact else "#c94132"
    return "#d7dae2" if compact else "#333333"


def _win_span(win: float | None, compact: bool) -> str:
    return f"<span style='color:{_win_color(win, compact)}'>{_pct(win)}</span>"


def _delta_html(delta: float | None, compact: bool) -> str:
    """胜率差 HTML（如 +3.2pp / -1.9pp），正绿负红零灰。"""
    if delta is None:
        return ""
    rounded = round(float(delta), 1)
    if rounded > 0:
        color = "#5fd38d" if compact else "#208a4c"
        text = f"+{rounded:.1f}pp"
    elif rounded < 0:
        color = "#ff7a6b" if compact else "#c94132"
        text = f"{rounded:.1f}pp"
    else:
        color = GRAY
        text = "0.0pp"
    return f"<span style='color:{color}'>{text}</span>"


def _top_boots(boots: list[dict], limit: int = 3) -> list[dict]:
    """优先选非低样本且出场率 ≥2% 的鞋子（按胜率降序），全部不达标时按局数降序回退。"""
    if not boots or limit <= 0:
        return []
    good = sorted(
        (b for b in boots if not b.get("low_sample") and (b.get("pick") or 0) >= 0.02),
        key=lambda b: (-(b.get("win") if b.get("win") is not None else -1.0), -(b.get("games") or 0)),
    )
    if good:
        return good[:limit]
    return sorted(boots, key=lambda b: -(b.get("games") or 0))[:limit]


def item(icons, it: dict, size: int) -> str:
    """装备：只放图标（还没下载好时临时用名字）。"""
    p = icons.local("item", it.get("id"), it.get("icon")) if icons else None
    return _img(p, size) if p else _text(it.get("name") or it.get("id"))


def spell_pair(icons, row: dict, size: int) -> str:
    """召唤师技能组合：只放图标（没下载好时临时用名字）。"""
    out = []
    for s in row.get("spells") or []:
        p = icons.local("spell", s.get("id"), s.get("icon")) if icons and s.get("id") else None
        out.append(_img(p, size) if p else _text(s.get("name")))
    return "&nbsp;".join(out)


def lines(d: dict, icons, show_win: bool, size: int = 24, compact: bool = False) -> list[str]:
    """统计口径的几行：核心三件套、命运之武器（主窗口）、鞋子、召唤师技能、常出装备。
    compact=浮窗（图标小一号、行更紧凑）。"""
    out: list[str] = []

    # 1. 核心三件套
    core_builds = [b for b in (d.get("core_builds") or []) if b.get("items")][:3]
    if core_builds:
        meta = d.get("core_builds_meta") or {}
        head = f"<b>{tr('build.core_title')}</b>"
        if meta.get("date"):
            note_key = "build.core_note_all" if meta.get("band") == "all" else "build.core_note_high"
            note = tr(note_key, date=escape(str(meta["date"])))
            head += f" <span style='color:{GRAY}'>{note}</span>"
        out.append(head)
        for b in core_builds:
            b_items = b["items"]
            sep = " &rarr; " if b.get("ordered", True) else " + "
            icon_parts = [item(icons, it, size) for it in b_items]
            chain = sep.join(icon_parts)
            if not compact:
                names = sep.join(_text(it.get("name") or it.get("id")) for it in b_items)
                if all("<img " in part for part in icon_parts):
                    row_body = f"{chain} <span style='color:#444'>{names}</span>"
                else:
                    row_body = f"<span style='color:#444'>{names}</span>"
                prefix = GAP
            else:
                row_body = chain
                prefix = ""
            stats = []
            if show_win and b.get("win") is not None:
                stats.append(_win_span(b["win"], compact))
            if b.get("pick") is not None:
                stats.append(f"<span style='color:{GRAY}'>{tr('build.pick_short', pick=_pct(b['pick']))}</span>")
            stat_html = f" <span style='color:{GRAY}'>·</span> ".join(stats)
            out.append(prefix + row_body + (f" {stat_html}" if stat_html else ""))

    # 2. 命运之武器（仅主窗口）
    destiny_items = [x for x in (d.get("destiny_items") or []) if x.get("item")][:3]
    if not compact and destiny_items:
        out.append(f"<b>{tr('build.destiny_title')}</b> <span style='color:{GRAY}'>{tr('build.destiny_note')}</span>")
        for x in destiny_items:
            it = x["item"]
            icon_html = item(icons, it, size)
            name_html = _text(it.get("name") or it.get("id"))
            row = GAP + (f"{icon_html} {name_html}" if "<img " in icon_html else name_html)
            if show_win:
                if x.get("win") is not None:
                    row += " " + _win_span(x["win"], compact)
                if x.get("delta") is not None:
                    row += " " + _delta_html(x["delta"], compact)
            out.append(row)

    # 3. 鞋子
    boots = _top_boots([b for b in (d.get("boots") or []) if b.get("item")], 3)
    if boots:
        boot_parts = []
        for x in boots:
            part = item(icons, x["item"], size)
            if show_win and x.get("win") is not None:
                part += " " + _win_span(x["win"], compact)
            if not compact and x.get("pick") is not None:
                part += f" <span style='color:{GRAY}'>{tr('build.pick_short', pick=_pct(x['pick']))}</span>"
            boot_parts.append(part)
        out.append(f"<b>{tr('build.boots_title')}</b>" + GAP + tr("common.list_separator").join(boot_parts))

    # 4. 召唤师技能（保持原逻辑）
    sums = d.get("summoners") or []  # panel.sort_summoners 已经筛好（出场 ≥3% 且 ≥1000 局、按胜率、最多三组）
    if sums and d.get("summoner_source"):
        date = d.get("summoner_source_date") or tr("build.date_unknown")
        out.append("<span style='color:" + GRAY + "'>"
                   + tr("build.summoner_source", source=escape(str(d["summoner_source"])),
                        date=escape(str(date)))
                   + "</span>")

    def stat(s):  # 胜率在前（按胜率排的），排得下就带上出场；关了显示胜率只写出场
        pick = _pct(s.get("pick"))
        return tr("build.stat", win=_pct(s.get("win")), pick=pick) if show_win else tr("build.stat_pick", pick=pick)

    title = "<b>" + tr("build.summoner_title") + "</b>"
    if sums and compact:  # 浮窗：一组一行，第一行带标题，第二行对齐
        for i, s in enumerate(sums):
            head = title + GAP if i == 0 else "<span style='color:transparent'>" + title + "</span>" + GAP
            out.append(head + spell_pair(icons, s, size) + f" <span style='color:{GRAY}'>{stat(s)}</span>")
    elif sums:
        out.append(title)
        out.extend(GAP + f"{spell_pair(icons, s, size)} <span style='color:{GRAY}'>{stat(s)}</span>" for s in sums)

    # 5. 常出装备（浮窗常驻前 4；主窗口仅在无核心三件套时显示前 6，避免与下方装备表重复）
    if compact or not core_builds:
        its = (d.get("item_stats") or [])[: 4 if compact else 6]
        if its:  # 自采统计的装备（数据里有 hero_items.json 才有）
            item_parts = []
            for x in its:
                part = item(icons, x["item"], size)
                if show_win:
                    part += " " + _win_span(x.get("win"), compact)
                    if x.get("delta") is not None:
                        part += " " + _delta_html(x["delta"], compact)
                item_parts.append(part)
            out.append("<b>" + tr("build.items_title") + "</b>" + GAP
                       + tr("common.list_separator").join(item_parts))
    return out
