"""Interactive Items & Augments stats explorer widget for MainWindow Tab 0.

Displays filterable, searchable, sortable tables of per-champion item stats
(Legendary, Boots, All holdings) and augment stats (All, Prismatic, Gold, Silver),
with low-sample filtering, on-demand item icons, and win-rate visibility support.
"""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .. import recommend
from ..data.metadata import display_augment_name
from ..messages import quantity, tr

_MODES = ("items", "augments")
_ITEM_FILTERS = ("legendary", "boots", "holdings")
_AUGMENT_FILTERS = ("all", "prismatic", "gold", "silver")
_SORT_KEYS = ("win", "delta", "pick", "games")

_COLOR_TEXT = QColor("#1e2430")
_COLOR_SUBTLE = QColor("#4a5568")
_COLOR_MUTED = QColor("#7c8698")
_COLOR_POSITIVE = QColor("#1f8a4c")
_COLOR_NEGATIVE = QColor("#c94132")
_RARITY_COLORS = {
    "prismatic": QColor("#8b5cf6"),
    "gold": QColor("#b7791f"),
    "silver": QColor("#64748b"),
}

_STYLE = """
QFrame#statsExplorer {
    border: 1px solid #d7dbe3;
    border-radius: 6px;
    background: #fbfcfe;
}
QPushButton#explorerTab {
    border: 1px solid #cfd6e2;
    border-radius: 4px;
    background: #ffffff;
    color: #3a4354;
    padding: 4px 12px;
    font-weight: 600;
}
QPushButton#explorerTab:hover {
    background: #f1f4f9;
}
QPushButton#explorerTab:checked {
    border: 1px solid #1b2130;
    background: #1b2130;
    color: #e7c35a;
}
QTableWidget#explorerTable {
    border: 1px solid #dfe4ec;
    border-radius: 4px;
    background: #ffffff;
    alternate-background-color: #f7f9fc;
    color: #1e2430;
    selection-background-color: #e6f0fc;
    selection-color: #1e2430;
    outline: 0;
}
QTableWidget#explorerTable::item {
    padding: 2px 6px;
    border-bottom: 1px solid #eef1f6;
}
QTableWidget#explorerTable::item:hover {
    background: #eef4fc;
}
QHeaderView::section {
    background: #f1f4f9;
    color: #505a6e;
    font-weight: 600;
    padding: 5px 8px;
    border: none;
    border-bottom: 1px solid #d7dbe3;
}
QHeaderView::section:hover {
    background: #e6ebf4;
}
QLabel#explorerFooter {
    color: #636e82;
    font-size: 12px;
}
"""


def _clean_english(value) -> str:
    """Return a clean English label; reject empty, internal keys, or CJK/fullwidth text."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or text.lower().startswith(("aram_", "game_", "lol_", "kiwi_")):
        return ""
    for ch in text:
        o = ord(ch)
        if (0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF
                or 0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7AF
                or o == 0x3000 or 0xFF00 <= o <= 0xFFEF):
            return ""
    return text


def _num(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _int_num(value) -> int | None:
    n = _num(value)
    return int(round(n)) if n is not None else None


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def _delta_text(value: float | None) -> str:
    if value is None:
        return "—"
    rounded = round(value, 1)
    if rounded == 0.0:
        return "0.0"
    return f"{rounded:+.1f}"


def _games_text(value: int | None) -> str:
    return "—" if value is None else quantity(value)


def _item_identity(row: dict) -> tuple[str, str, str | None]:
    """Extract (item_id, clean_english_name, icon_url) from either flat or nested item rows."""
    it = row.get("item")
    if isinstance(it, dict):
        iid = str(it.get("id") or row.get("id") or row.get("item_id") or "").strip()
        raw_name = it.get("name_en") or it.get("name") or row.get("name_en") or row.get("name")
        icon = it.get("icon") or row.get("icon")
    else:
        raw_id = row.get("id") or row.get("item_id") or (it if isinstance(it, (str, int)) else "")
        iid = str(raw_id or "").strip()
        raw_name = row.get("name_en") or row.get("name")
        icon = row.get("icon")
    name = _clean_english(raw_name)
    if not name:
        name = tr("overlay.item_hint.unknown_item", id=iid) if iid else "—"
    return iid, name, icon if isinstance(icon, str) and icon else None


def _augment_display_name(row: dict) -> str:
    """Resolve clean English augment name via bundled metadata + safe fallback."""
    aid = str(row.get("id") or "").strip()
    fallback = _clean_english(row.get("name_en")) or _clean_english(row.get("name"))
    name = display_augment_name(aid, fallback=fallback)
    if aid in recommend.PENTAKILL:
        key = recommend.PENTAKILL[aid]
        if f"empowers {key}" not in name:
            decorated = recommend.display_name(aid, name)
            if decorated:
                return decorated
    return name


class StatsExplorer(QFrame):
    """Interactive filterable/searchable/sortable table for champion items and augments."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("statsExplorer")
        self.setStyleSheet(_STYLE)

        self._panel: dict | None = None
        self._icons = None
        self._show_win = True
        self._mode = "items"
        self._has_loaded = False
        self._mode_pinned = False
        self._filter_by_mode = {"items": "legendary", "augments": "all"}
        self._sort_by_mode = {"items": "win", "augments": "delta"}
        self._search_by_mode = {"items": "", "augments": ""}

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 8)
        root.setSpacing(8)

        # Row 1: Mode toggle + Hide low sample
        row1 = QHBoxLayout()
        row1.setSpacing(6)
        self.btn_items = QPushButton(tr("explorer.tab.items", count=0))
        self.btn_items.setObjectName("explorerTab")
        self.btn_items.setCheckable(True)
        self.btn_items.setChecked(True)
        self.btn_items.clicked.connect(lambda _=False: self.set_mode("items"))

        self.btn_augments = QPushButton(tr("explorer.tab.augments", count=0))
        self.btn_augments.setObjectName("explorerTab")
        self.btn_augments.setCheckable(True)
        self.btn_augments.setChecked(False)
        self.btn_augments.clicked.connect(lambda _=False: self.set_mode("augments"))

        self.chk_hide_low = QCheckBox(tr("explorer.hide_low_sample"))
        self.chk_hide_low.setChecked(True)
        self.chk_hide_low.toggled.connect(lambda _=False: self._render(preserve_scroll=False))

        row1.addWidget(self.btn_items)
        row1.addWidget(self.btn_augments)
        row1.addStretch(1)
        row1.addWidget(self.chk_hide_low)
        root.addLayout(row1)

        # Row 2: Filter + Search + Sort
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.filter_box = QComboBox()
        self.filter_box.currentIndexChanged.connect(self._on_filter_changed)

        self.search_input = QLineEdit()
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText(tr("explorer.search.items"))
        self.search_input.textChanged.connect(self._on_search_changed)

        self._sort_label = QLabel(tr("explorer.sort.label"))
        self.sort_box = QComboBox()
        for code in _SORT_KEYS:
            self.sort_box.addItem(tr(f"explorer.sort.{code}"), code)
        self.sort_box.currentIndexChanged.connect(self._on_sort_changed)

        row2.addWidget(self.filter_box)
        row2.addWidget(self.search_input, 1)
        row2.addWidget(self._sort_label)
        row2.addWidget(self.sort_box)
        root.addLayout(row2)

        # Table
        self.table = QTableWidget()
        self.table.setObjectName("explorerTable")
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSortingEnabled(False)
        self.table.setIconSize(QSize(24, 24))
        self.table.setMinimumHeight(260)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.horizontalHeader().setSectionsClickable(True)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        root.addWidget(self.table, 1)

        # Footer
        self.footer = QLabel()
        self.footer.setObjectName("explorerFooter")
        root.addWidget(self.footer)

        self._sync_mode_controls(sync_search=False)

    # ---------- Public API ----------

    @property
    def mode(self) -> str:
        return self._mode

    def visible_row_count(self) -> int:
        return self.table.rowCount()

    def set_mode(self, mode: str) -> None:
        if mode not in _MODES:
            return
        self._mode_pinned = True
        changed = mode != self._mode
        if changed:
            self._search_by_mode[self._mode] = self.search_input.text()
            self._mode = mode
        self._sync_mode_controls(sync_search=changed)
        self._render(preserve_scroll=False)

    def set_data(self, panel: dict | None, icons, show_win: bool = True) -> None:
        self._panel = panel
        self._icons = icons
        self._show_win = bool(show_win)

        if panel is None:
            self.table.setRowCount(0)
            self.footer.setText("")
            self._update_tab_counts(0, 0)
            if not self._mode_pinned:
                self._has_loaded = False
            self.hide()
            return

        items_count = len(self._items_for_filter("legendary"))
        augs_count = len(self._augment_rows())
        self._update_tab_counts(items_count, augs_count)

        if not self._has_loaded:
            self._has_loaded = True
            if not self._mode_pinned:
                default_mode = "items" if items_count > 0 else "augments"
                if default_mode != self._mode:
                    self._mode = default_mode
                    self._sync_mode_controls(sync_search=False)

        self.show()
        self._render(preserve_scroll=True)

    # ---------- Control synchronization ----------

    def _update_tab_counts(self, items_count: int, augs_count: int) -> None:
        self.btn_items.setText(tr("explorer.tab.items", count=items_count))
        self.btn_augments.setText(tr("explorer.tab.augments", count=augs_count))

    def _sync_mode_controls(self, *, sync_search: bool) -> None:
        old_i = self.btn_items.blockSignals(True)
        old_a = self.btn_augments.blockSignals(True)
        try:
            self.btn_items.setChecked(self._mode == "items")
            self.btn_augments.setChecked(self._mode == "augments")
        finally:
            self.btn_items.blockSignals(old_i)
            self.btn_augments.blockSignals(old_a)

        old_f = self.filter_box.blockSignals(True)
        try:
            self.filter_box.clear()
            if self._mode == "items":
                for code in _ITEM_FILTERS:
                    self.filter_box.addItem(tr(f"explorer.filter.{code}"), code)
            else:
                self.filter_box.addItem(tr("explorer.filter.all"), "all")
                for code in ("prismatic", "gold", "silver"):
                    self.filter_box.addItem(tr(f"rarity.{code}"), code)
            wanted_filter = self._filter_by_mode.get(self._mode)
            idx = self.filter_box.findData(wanted_filter)
            self.filter_box.setCurrentIndex(max(0, idx))
        finally:
            self.filter_box.blockSignals(old_f)

        self.search_input.setPlaceholderText(
            tr("explorer.search.items" if self._mode == "items" else "explorer.search.augments")
        )
        if sync_search:
            old_q = self.search_input.blockSignals(True)
            try:
                self.search_input.setText(self._search_by_mode.get(self._mode, ""))
            finally:
                self.search_input.blockSignals(old_q)

        old_s = self.sort_box.blockSignals(True)
        try:
            wanted_sort = self._sort_by_mode.get(self._mode, "win" if self._mode == "items" else "delta")
            idx = self.sort_box.findData(wanted_sort)
            self.sort_box.setCurrentIndex(max(0, idx))
        finally:
            self.sort_box.blockSignals(old_s)

    def _on_filter_changed(self, index: int) -> None:
        code = self.filter_box.itemData(index)
        if code:
            self._filter_by_mode[self._mode] = code
        self._render(preserve_scroll=False)

    def _on_search_changed(self, text: str) -> None:
        self._search_by_mode[self._mode] = text
        self._render(preserve_scroll=False)

    def _on_sort_changed(self, index: int) -> None:
        code = self.sort_box.itemData(index)
        if code in _SORT_KEYS:
            self._sort_by_mode[self._mode] = code
        self._render(preserve_scroll=False)

    def _on_header_clicked(self, col: int) -> None:
        if self._mode == "items":
            mapping = {1: "win", 2: "delta", 3: "pick", 4: "games"}
        else:
            mapping = {2: "win", 3: "delta", 4: "pick", 5: "games"}
        sort_key = mapping.get(col)
        if not sort_key:
            return
        idx = self.sort_box.findData(sort_key)
        if idx >= 0:
            self.sort_box.setCurrentIndex(idx)

    # ---------- Data extraction ----------

    def _has_categorised_items(self) -> bool:
        if not isinstance(self._panel, dict):
            return False
        for key in ("items_legendary", "boots", "items_boots", "items_holdings"):
            val = self._panel.get(key)
            if isinstance(val, list) and val:
                return True
        return False

    def _items_for_filter(self, flt: str) -> list[dict]:
        if not isinstance(self._panel, dict):
            return []
        if self._has_categorised_items():
            if flt == "boots":
                rows = self._panel.get("boots")
                if not isinstance(rows, list) or not rows:
                    rows = self._panel.get("items_boots")
            else:
                rows = self._panel.get(f"items_{flt}")
            return list(rows) if isinstance(rows, list) else []
        if flt in ("legendary", "holdings"):
            rows = self._panel.get("item_stats")
            return list(rows) if isinstance(rows, list) else []
        return []

    def _total_item_entries(self) -> int:
        return sum(len(self._items_for_filter(f)) for f in _ITEM_FILTERS)

    def _augment_rows(self) -> list[dict]:
        if not isinstance(self._panel, dict):
            return []
        rows = self._panel.get("augments")
        return list(rows) if isinstance(rows, list) else []

    # ---------- Rendering ----------

    def _configure_columns(self) -> None:
        if self._mode == "items":
            headers = [
                tr("explorer.col.name"),
                tr("explorer.col.win"),
                tr("explorer.col.delta"),
                tr("explorer.col.pick"),
                tr("explorer.col.games"),
            ]
            hidden = {1, 2} if not self._show_win else set()
        else:
            headers = [
                tr("explorer.col.name"),
                tr("explorer.col.rarity"),
                tr("explorer.col.win"),
                tr("explorer.col.delta"),
                tr("explorer.col.pick"),
                tr("explorer.col.games"),
            ]
            hidden = {2, 3} if not self._show_win else set()

        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, len(headers)):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        for col in range(len(headers)):
            self.table.setColumnHidden(col, col in hidden)

    def _render(self, *, preserve_scroll: bool) -> None:
        scroll_bar = self.table.verticalScrollBar()
        prev_scroll = scroll_bar.value() if preserve_scroll else 0

        self._configure_columns()

        if self._panel is None:
            self.table.setRowCount(0)
            self.footer.setText("")
            return

        query = self.search_input.text().strip().lower()
        hide_low = self.chk_hide_low.isChecked()
        sort_field = self.sort_box.currentData() or ("win" if self._mode == "items" else "delta")
        if not self._show_win and sort_field in ("win", "delta"):
            sort_field = "pick"

        if self._mode == "items":
            flt = self.filter_box.currentData() or "legendary"
            raw_rows = self._items_for_filter(flt)
            dataset_empty = self._total_item_entries() == 0
            entries = self._prepare_items(raw_rows)
        else:
            flt = self.filter_box.currentData() or "all"
            all_augs = self._augment_rows()
            dataset_empty = len(all_augs) == 0
            raw_rows = [
                r for r in all_augs
                if flt == "all" or str(r.get("rarity") or "").lower() == flt
            ]
            entries = self._prepare_augments(raw_rows)

        total_in_category = len(entries)
        if hide_low:
            entries = [e for e in entries if not e["low_sample"]]
        if query:
            entries = [e for e in entries if query in e["name"].lower()]

        entries.sort(key=lambda e: (
            e[sort_field] is None,
            0.0 if e[sort_field] is None else -float(e[sort_field]),
            0.0 if e["games"] is None else -float(e["games"]),
            e["name"].lower(),
        ))

        self.table.setRowCount(len(entries))
        low_tag = tr("explorer.low_sample_tag")
        bold_font = QFont(self.table.font())
        bold_font.setBold(True)

        for r_idx, entry in enumerate(entries):
            label = f"{entry['name']} [{low_tag}]" if entry["low_sample"] else entry["name"]
            name_cell = QTableWidgetItem(label)
            name_cell.setToolTip(entry["name"])
            if entry["low_sample"]:
                name_cell.setForeground(_COLOR_MUTED)
            else:
                name_cell.setForeground(_COLOR_TEXT)
            if self._mode == "items" and entry.get("icon_path"):
                name_cell.setIcon(QIcon(entry["icon_path"]))
            self.table.setItem(r_idx, 0, name_cell)

            col = 1
            if self._mode == "augments":
                rarity = entry["rarity"]
                tier_text = tr(f"rarity.{rarity}") if rarity in _RARITY_COLORS else "—"
                tier_cell = QTableWidgetItem(tier_text)
                tier_cell.setTextAlignment(Qt.AlignCenter)
                tier_cell.setForeground(_RARITY_COLORS.get(rarity, _COLOR_MUTED))
                tier_cell.setFont(bold_font)
                self.table.setItem(r_idx, col, tier_cell)
                col += 1

            win = entry["win"]
            win_cell = QTableWidgetItem(_pct(win))
            win_cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if win is None:
                win_cell.setForeground(_COLOR_MUTED)
            elif win >= 0.53:
                win_cell.setForeground(_COLOR_POSITIVE)
            elif win <= 0.47:
                win_cell.setForeground(_COLOR_NEGATIVE)
            else:
                win_cell.setForeground(_COLOR_TEXT)
            self.table.setItem(r_idx, col, win_cell)
            col += 1

            delta = entry["delta"]
            delta_cell = QTableWidgetItem(_delta_text(delta))
            delta_cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            rounded_delta = None if delta is None else round(delta, 1)
            if rounded_delta is None or rounded_delta == 0.0:
                delta_cell.setForeground(_COLOR_MUTED)
            elif rounded_delta > 0:
                delta_cell.setForeground(_COLOR_POSITIVE)
                delta_cell.setFont(bold_font)
            else:
                delta_cell.setForeground(_COLOR_NEGATIVE)
                delta_cell.setFont(bold_font)
            self.table.setItem(r_idx, col, delta_cell)
            col += 1

            pick_cell = QTableWidgetItem(_pct(entry["pick"]))
            pick_cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            pick_cell.setForeground(_COLOR_SUBTLE if entry["pick"] is not None else _COLOR_MUTED)
            self.table.setItem(r_idx, col, pick_cell)
            col += 1

            games_cell = QTableWidgetItem(_games_text(entry["games"]))
            games_cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            games_cell.setForeground(_COLOR_SUBTLE if entry["games"] is not None else _COLOR_MUTED)
            self.table.setItem(r_idx, col, games_cell)

        if dataset_empty:
            self.footer.setText(tr("explorer.no_items" if self._mode == "items" else "explorer.no_augments"))
        elif not entries:
            self.footer.setText(tr("explorer.empty"))
        else:
            self.footer.setText(tr("explorer.count_shown", shown=len(entries), total=total_in_category))

        if preserve_scroll:
            scroll_bar.setValue(min(prev_scroll, scroll_bar.maximum()))
        else:
            scroll_bar.setValue(0)

    def _prepare_items(self, rows: list[dict]) -> list[dict]:
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            iid, name, icon_url = _item_identity(row)
            icon_path = None
            if self._icons is not None and iid:
                local_path = self._icons.local("item", iid, icon_url)
                if local_path and Path(local_path).is_file():
                    icon_path = str(local_path)
            out.append({
                "id": iid,
                "name": name,
                "icon_path": icon_path,
                "win": _num(row.get("win")),
                "delta": _num(row.get("delta")),
                "pick": _num(row.get("pick")),
                "games": _int_num(row.get("games")),
                "low_sample": bool(row.get("low_sample")),
            })
        return out

    def _prepare_augments(self, rows: list[dict]) -> list[dict]:
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            games = _int_num(row.get("games"))
            low = bool(row.get("low_sample")) or row.get("sample") == "low" or not games
            out.append({
                "id": str(row.get("id") or "").strip(),
                "name": _augment_display_name(row),
                "rarity": str(row.get("rarity") or "").lower(),
                "win": _num(row.get("win")),
                "delta": _num(row.get("delta")),
                "pick": _num(row.get("pick")),
                "games": games,
                "low_sample": low,
            })
        return out
