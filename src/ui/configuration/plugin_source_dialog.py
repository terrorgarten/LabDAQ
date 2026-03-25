from __future__ import annotations

from pathlib import Path
from typing import Iterable

from PyQt5 import QtCore, QtGui, QtWidgets

from src.plugins.registry import describe_plugin_sources, get_default_plugin_dir
from src.ui.theme import COLORS


class PluginSourceDialog(QtWidgets.QDialog):
    def __init__(
        self,
        parent=None,
        *,
        plugin_search_paths: Iterable[str] | None = None,
        config_base_dir: Path | None = None,
        editable: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.setModal(True)
        self.setWindowTitle("Plugin Sources")
        self.resize(860, 560)

        self._editable = bool(editable)
        self._config_base_dir = Path(config_base_dir) if config_base_dir else None
        self._plugin_search_paths = [
            str(path).strip() for path in (plugin_search_paths or []) if str(path).strip()
        ]

        self._setup_ui()
        self._refresh_sources_view()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(10)

        header = QtWidgets.QHBoxLayout()
        header.setSpacing(10)
        title = QtWidgets.QLabel("Plugin Sources")
        title.setStyleSheet("font-size: 13pt; font-weight: 600; color: #E6EDF7;")
        header.addWidget(title)
        header.addStretch(1)
        layout.addLayout(header)

        self.summary_label = QtWidgets.QLabel()
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextFormat(QtCore.Qt.RichText)
        self.summary_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.summary_label.setStyleSheet(
            "padding: 8px 12px; color: #D7E0EF; background-color: #252526; border: 1px solid #3E3E42; border-radius: 4px;"
        )
        layout.addWidget(self.summary_label)

        self.source_tree = QtWidgets.QTreeWidget()
        self.source_tree.setColumnCount(3)
        self.source_tree.setHeaderLabels(["Source", "Path", "Plugins"])
        self.source_tree.setRootIsDecorated(True)
        self.source_tree.setAlternatingRowColors(False)
        self.source_tree.setUniformRowHeights(True)
        self.source_tree.setStyleSheet(
            f"""
            QTreeWidget {{
                border: 1px solid {COLORS["border"]};
                border-radius: 4px;
                background-color: {COLORS["surface"]};
                alternate-background-color: {COLORS["table_alternate"]};
                color: {COLORS["text_primary"]};
                outline: none;
            }}
            QTreeWidget::item {{
                padding: 6px 10px;
                border: none;
                min-height: 28px;
            }}
            QTreeWidget::item:hover {{
                background-color: {COLORS["surface_secondary"]};
            }}
            QTreeWidget::item:selected {{
                background-color: {COLORS["table_selection"]};
                color: {COLORS["text_primary"]};
            }}
            QTreeWidget::item:selected:!active {{
                background-color: {COLORS["table_selection_inactive"]};
                color: {COLORS["text_primary"]};
            }}
            QHeaderView::section {{
                background-color: {COLORS["table_header"]};
                padding: 10px 12px;
                border: none;
                border-bottom: 1px solid {COLORS["border"]};
                border-right: 1px solid {COLORS["table_grid"]};
                color: {COLORS["text_primary"]};
                font-weight: 600;
            }}
            QHeaderView::section:last {{
                border-right: none;
            }}
            """
        )
        self.source_tree.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.source_tree.itemSelectionChanged.connect(self._update_button_state)
        self.source_tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.source_tree.header().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        self.source_tree.header().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        layout.addWidget(self.source_tree, 1)

        actions = QtWidgets.QHBoxLayout()
        actions.setSpacing(8)
        self.btn_add_folder = QtWidgets.QPushButton("Add Source...")
        self.btn_add_folder.clicked.connect(self._add_folder)
        self.btn_remove_folder = QtWidgets.QPushButton("Remove Source")
        self.btn_remove_folder.clicked.connect(self._remove_selected_folder)
        actions.addStretch(1)
        actions.addWidget(self.btn_remove_folder)
        actions.addWidget(self.btn_add_folder)
        layout.addLayout(actions)

        if self._editable:
            buttons = QtWidgets.QDialogButtonBox(
                QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
            )
            buttons.accepted.connect(self.accept)
            buttons.rejected.connect(self.reject)
        else:
            buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
            buttons.rejected.connect(self.reject)
            buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

    def get_search_paths(self) -> list[str]:
        return list(self._plugin_search_paths)

    def _resolved_search_paths(self) -> list[str]:
        resolved: list[str] = []
        seen: set[str] = set()
        for raw_path in self._plugin_search_paths:
            candidate = self._resolve_display_path(raw_path)
            key = str(candidate.resolve(strict=False)).casefold()
            if key in seen:
                continue
            seen.add(key)
            resolved.append(str(candidate))
        return resolved

    def _resolve_display_path(self, raw_path: str) -> Path:
        candidate = Path(raw_path).expanduser()
        if not candidate.is_absolute() and self._config_base_dir is not None:
            candidate = (self._config_base_dir / candidate).resolve(strict=False)
        return candidate

    def _top_level_item(self, item: QtWidgets.QTreeWidgetItem | None) -> QtWidgets.QTreeWidgetItem | None:
        if item is None:
            return None
        while item.parent() is not None:
            item = item.parent()
        return item

    def _refresh_sources_view(self) -> None:
        self.source_tree.clear()
        source_infos = describe_plugin_sources(self._resolved_search_paths())
        total_plugin_types = len({plugin for info in source_infos for plugin in info.plugin_types})
        self.summary_label.setText(
            "<b>Sources</b> &nbsp; "
            f"<span style='color:#9D9D9D;'>types</span> <b>{total_plugin_types}</b> &nbsp; "
            f"<span style='color:#9D9D9D;'>extra sources</span> <b>{len(self._plugin_search_paths)}</b><br>"
            f"<span style='color:#9D9D9D;'>system</span> "
            f"<span style=\"font-family:'Consolas','Courier New',monospace; color:#DCDCAA;\">{get_default_plugin_dir()}</span>"
        )

        default_path_key = str(get_default_plugin_dir().resolve(strict=False)).casefold()
        custom_path_to_raw = {
            str(self._resolve_display_path(raw).resolve(strict=False)).casefold(): raw
            for raw in self._plugin_search_paths
        }
        path_font = QtGui.QFont("Consolas")
        if not path_font.exactMatch():
            path_font = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont)

        for info in source_infos:
            path_key = str(info.path.resolve(strict=False)).casefold()
            is_default = path_key == default_path_key
            role_text = "System" if is_default else "Extra"
            display_path = str(info.path) if is_default else custom_path_to_raw.get(path_key, str(info.path))
            plugin_count = len(info.plugin_types)
            plugin_label = f"{plugin_count} type{'s' if plugin_count != 1 else ''}"
            if not info.exists:
                plugin_label = "Missing"

            item = QtWidgets.QTreeWidgetItem(
                [
                    role_text,
                    display_path,
                    plugin_label,
                ]
            )
            item.setData(0, QtCore.Qt.UserRole, None if is_default else display_path)
            item.setData(0, QtCore.Qt.UserRole + 1, is_default)
            item.setFont(1, path_font)
            item.setExpanded(False)
            item.setToolTip(1, str(info.path))
            if is_default:
                item.setForeground(0, QtGui.QBrush(QtGui.QColor("#4FC1FF")))
            elif info.exists:
                item.setForeground(0, QtGui.QBrush(QtGui.QColor("#B5CEA8")))
            else:
                item.setForeground(0, QtGui.QBrush(QtGui.QColor("#F48771")))
            if not info.exists:
                item.setToolTip(2, "This source is configured, but the folder is currently missing.")

            if info.plugin_types:
                for plugin_type in info.plugin_types:
                    child = QtWidgets.QTreeWidgetItem(["Plugin", plugin_type, ""])
                    child.setForeground(0, QtGui.QBrush(QtGui.QColor("#9D9D9D")))
                    child.setFont(1, path_font)
                    item.addChild(child)
            else:
                child_text = "No plugin files found." if info.exists else "Folder not found."
                child = QtWidgets.QTreeWidgetItem(["Info", child_text, ""])
                child.setForeground(0, QtGui.QBrush(QtGui.QColor("#9D9D9D")))
                item.addChild(child)

            self.source_tree.addTopLevelItem(item)

        self._update_button_state()

    def _update_button_state(self) -> None:
        selected = self._top_level_item(self.source_tree.currentItem())
        is_default = bool(selected.data(0, QtCore.Qt.UserRole + 1)) if selected else False
        can_remove = (
            self._editable
            and selected is not None
            and not is_default
        )
        self.btn_add_folder.setEnabled(self._editable)
        self.btn_remove_folder.setEnabled(can_remove)

    def _add_folder(self) -> None:
        start_dir = str(self._config_base_dir or get_default_plugin_dir())
        selected = QtWidgets.QFileDialog.getExistingDirectory(
            self,
            "Select Plugin Folder",
            start_dir,
            QtWidgets.QFileDialog.ShowDirsOnly | QtWidgets.QFileDialog.DontResolveSymlinks,
        )
        normalized = str(selected).strip()
        if not normalized:
            return
        if normalized in self._plugin_search_paths:
            return
        self._plugin_search_paths.append(normalized)
        self._refresh_sources_view()

    def _remove_selected_folder(self) -> None:
        item = self._top_level_item(self.source_tree.currentItem())
        if item is None:
            return
        raw_path = item.data(0, QtCore.Qt.UserRole)
        if not raw_path:
            return
        try:
            self._plugin_search_paths.remove(str(raw_path))
        except ValueError:
            return
        self._refresh_sources_view()
