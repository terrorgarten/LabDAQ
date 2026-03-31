"""UI dialog for LabDAQ configuration."""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, Iterable

from PyQt5 import QtCore, QtWidgets

from src.ui.common_controls import (
    FormattedDoubleSpinBox,
    FormattedSpinBox,
)

logger = logging.getLogger(__name__)


def infer_plot_group_id(name: str, *, fallback: str = "group") -> str:
    normalized = re.sub(r"[^a-zA-Z0-9]+", "_", str(name or "").strip().lower()).strip("_")
    return normalized or fallback


def infer_unnamed_group_name(
    existing_groups: Iterable[Dict[str, Any]],
    *,
    current_group_id: str = "",
) -> str:
    pattern = re.compile(r"^unnamed group (\d+)$", re.IGNORECASE)
    used_indices: set[int] = set()
    current_group_id = str(current_group_id or "").strip()

    for group in existing_groups:
        if not isinstance(group, dict):
            continue
        if current_group_id and str(group.get("id", "") or "").strip() == current_group_id:
            continue
        match = pattern.match(str(group.get("name", "") or "").strip())
        if match:
            used_indices.add(int(match.group(1)))

    index = 1
    while index in used_indices:
        index += 1
    return f"Unnamed Group {index}"


def _plot_signature(plot: Dict[str, Any]) -> tuple[Any, ...]:
    curves = tuple(str(curve.get("signal_id", "")).strip() for curve in plot.get("curves", []))
    return (
        str(plot.get("title", "")).strip(),
        str(plot.get("x_axis_label", "")).strip(),
        str(plot.get("y_axis_label", "")).strip(),
        curves,
    )


def _summarize_names(values: Iterable[str], *, limit: int = 4) -> str:
    items = [str(value).strip() for value in values if str(value).strip()]
    if not items:
        return "-"
    if len(items) <= limit:
        return ", ".join(items)
    remaining = len(items) - limit
    return f"{', '.join(items[:limit])}, +{remaining} more"


class PlotSelectionRow(QtWidgets.QFrame):
    """Compact, full-row toggle widget for selecting plots into a group."""

    def __init__(
        self,
        *,
        title: str,
        signal_summary: str,
        group_summary: str,
        tooltip: str,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("plotSelectionRow")
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)

        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(8)

        self.checkbox = QtWidgets.QCheckBox(self)
        self.checkbox.setStyleSheet(
            "QCheckBox::indicator { width: 16px; height: 16px; }"
            "QCheckBox { background: transparent; }"
        )
        self.checkbox.toggled.connect(self._refresh_state)
        layout.addWidget(self.checkbox, alignment=QtCore.Qt.AlignTop)

        text_layout = QtWidgets.QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(1)

        self.title_label = QtWidgets.QLabel(title, self)
        self.title_label.setStyleSheet("font-weight: 600; color: #E6EDF7;")
        text_layout.addWidget(self.title_label)

        self.signals_label = QtWidgets.QLabel(f"Signals: {signal_summary}", self)
        self.signals_label.setStyleSheet("color: #AAB6C8;")
        self.signals_label.setWordWrap(True)
        text_layout.addWidget(self.signals_label)

        self.groups_label = QtWidgets.QLabel(group_summary, self)
        self.groups_label.setStyleSheet("color: #7FC8A9;")
        self.groups_label.setWordWrap(True)
        self.groups_label.setVisible(bool(group_summary))
        text_layout.addWidget(self.groups_label)

        layout.addLayout(text_layout, stretch=1)

        self.setToolTip(tooltip)
        for widget in (self, self.title_label, self.signals_label, self.groups_label):
            widget.installEventFilter(self)

        self.setStyleSheet(
            """
            QFrame#plotSelectionRow {
                background: #182130;
                border: 1px solid #273247;
                border-radius: 7px;
            }
            QFrame#plotSelectionRow:hover {
                border-color: #4A6788;
                background: #1D2A3D;
            }
            """
        )
        self._refresh_state(self.checkbox.isChecked())

    def is_checked(self) -> bool:
        return self.checkbox.isChecked()

    def set_checked(self, checked: bool) -> None:
        self.checkbox.setChecked(checked)

    def _toggle(self) -> None:
        self.checkbox.setChecked(not self.checkbox.isChecked())

    def _refresh_state(self, checked: bool) -> None:
        if checked:
            self.setStyleSheet(
                """
                QFrame#plotSelectionRow {
                    background: #233348;
                    border: 1px solid #6EA8D9;
                    border-radius: 7px;
                }
                QFrame#plotSelectionRow:hover {
                    background: #28405A;
                    border-color: #8DC4F2;
                }
                """
            )
        else:
            self.setStyleSheet(
                """
                QFrame#plotSelectionRow {
                    background: #182130;
                    border: 1px solid #273247;
                    border-radius: 7px;
                }
                QFrame#plotSelectionRow:hover {
                    border-color: #4A6788;
                    background: #1D2A3D;
                }
                """
            )

    def mousePressEvent(self, event) -> None:
        if event.button() == QtCore.Qt.LeftButton:
            self._toggle()
            event.accept()
            return
        super().mousePressEvent(event)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if (
            watched is not self.checkbox
            and event.type() == QtCore.QEvent.MouseButtonPress
            and getattr(event, "button", lambda: None)() == QtCore.Qt.LeftButton
        ):
            self._toggle()
            event.accept()
            return True
        return super().eventFilter(watched, event)


class PlotGroupDialog(QtWidgets.QDialog):
    """Dialog for creating/editing plot groups."""

    def __init__(
        self,
        parent=None,
        group_data=None,
        available_plots=None,
        global_ui_defaults=None,
        existing_groups=None,
    ):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.group_data = group_data or {}
        self.available_plots = available_plots or []
        self.global_ui_defaults = global_ui_defaults or {}
        self.existing_groups = existing_groups or []
        self._legacy_group_id = str(self.group_data.get("id", "") or "").strip()
        self._plot_row_widgets: list[tuple[QtWidgets.QListWidgetItem, PlotSelectionRow, Dict[str, Any]]] = []
        self.setWindowTitle("Configure Plot Group")
        self.resize(700, 600)
        self._setup_ui()
        self._load_data()

    def _setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        # Basic info
        info_layout = QtWidgets.QFormLayout()

        self.name_edit = QtWidgets.QLineEdit()
        self.name_edit.setPlaceholderText("e.g., DMM Measurements")
        self.name_edit.textChanged.connect(self._update_id_preview)
        info_layout.addRow("Window Name:", self.name_edit)

        self.id_preview = QtWidgets.QLabel()
        self.id_preview.setStyleSheet("color: #9D9D9D;")
        self.id_preview.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        info_layout.addRow("Group ID:", self.id_preview)

        self.enabled_cb = QtWidgets.QCheckBox("Enabled")
        self.enabled_cb.setStyleSheet(
            "QCheckBox { background: transparent; }"
        )  # Fix dark background
        self.enabled_cb.setChecked(True)
        info_layout.addRow("", self.enabled_cb)

        layout.addLayout(info_layout)

        # Plot selection
        plots_group = QtWidgets.QGroupBox("Plots in this Group")
        plots_layout = QtWidgets.QVBoxLayout(plots_group)

        help_label = QtWidgets.QLabel(
            "Select which plots to display in this window. "
            "Each plot can contain multiple signals as curves."
        )
        help_label.setStyleSheet("color: #9D9D9D; font-style: italic; font-size: 9pt;")
        help_label.setWordWrap(True)
        plots_layout.addWidget(help_label)

        self.plot_list = QtWidgets.QListWidget()
        self.plot_list.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.plot_list.setSpacing(2)
        self.plot_list.setMinimumHeight(400)
        self.plot_list.setStyleSheet(
            "QListWidget { background: #101722; border: 1px solid #273247; border-radius: 10px; padding: 4px; }"
            "QListWidget::item { padding: 0px; margin: 0px; border: none; }"
        )
        for plot in self.available_plots:
            title = plot.get("title", "Untitled Plot")
            signal_ids = [
                str(curve.get("signal_id", "")).strip()
                for curve in plot.get("curves", [])
                if str(curve.get("signal_id", "")).strip()
            ]
            group_names = self._groups_for_plot_signals(signal_ids)
            group_summary = (
                f"Already used in: {_summarize_names(group_names)}"
                if group_names
                else ""
            )
            signal_summary = _summarize_names(signal_ids, limit=5)
            item = QtWidgets.QListWidgetItem()
            item.setData(QtCore.Qt.UserRole, plot)
            tooltip = [title, f"Signals: {', '.join(signal_ids) if signal_ids else '-'}"]
            if group_names:
                tooltip.append(f"Already used in groups: {', '.join(group_names)}")
            self.plot_list.addItem(item)
            row_widget = PlotSelectionRow(
                title=title,
                signal_summary=signal_summary,
                group_summary=group_summary,
                tooltip="\n".join(tooltip),
                parent=self.plot_list,
            )
            item.setSizeHint(row_widget.sizeHint())
            item.setToolTip("\n".join(tooltip))
            self.plot_list.setItemWidget(item, row_widget)
            self._plot_row_widgets.append((item, row_widget, plot))
        plots_layout.addWidget(self.plot_list)

        layout.addWidget(plots_group)

        # Advanced settings (optional overrides)
        advanced_group = QtWidgets.QGroupBox("Advanced Settings (Optional Overrides)")
        advanced_layout = QtWidgets.QFormLayout(advanced_group)

        # Refresh rate override
        refresh_layout = QtWidgets.QHBoxLayout()
        self.refresh_override_cb = QtWidgets.QCheckBox("Override Global")
        self.refresh_override_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.refresh_hz_spin = FormattedDoubleSpinBox()
        self.refresh_hz_spin.setRange(0.1, 120.0)
        self.refresh_hz_spin.setValue(float(self.global_ui_defaults.get("refresh_hz", 30.0)))
        self.refresh_hz_spin.setSuffix(" Hz")
        self.refresh_hz_spin.setEnabled(False)
        self.refresh_override_cb.toggled.connect(self.refresh_hz_spin.setEnabled)
        refresh_layout.addWidget(self.refresh_hz_spin)
        refresh_layout.addWidget(self.refresh_override_cb)
        advanced_layout.addRow("Refresh Rate:", refresh_layout)

        # Window size override
        window_layout = QtWidgets.QHBoxLayout()
        self.window_override_cb = QtWidgets.QCheckBox("Override Global")
        self.window_override_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.window_seconds_spin = FormattedSpinBox()
        self.window_seconds_spin.setRange(60, 172800)
        self.window_seconds_spin.setValue(int(self.global_ui_defaults.get("window_seconds", 60)))
        self.window_seconds_spin.setSuffix(" s")
        self.window_seconds_spin.setEnabled(False)
        self.window_override_cb.toggled.connect(self.window_seconds_spin.setEnabled)
        window_layout.addWidget(self.window_seconds_spin)
        window_layout.addWidget(self.window_override_cb)
        advanced_layout.addRow("Window Size:", window_layout)

        # Max Points with inherit option
        max_points_layout = QtWidgets.QHBoxLayout()
        self.max_points_spin = FormattedSpinBox()
        self.max_points_spin.setRange(100, 100000)
        self.max_points_spin.setValue(int(self.global_ui_defaults.get("max_points", 10000)))
        max_points_layout.addWidget(self.max_points_spin)

        self.max_points_auto_cb = QtWidgets.QCheckBox("Inherit Global")
        self.max_points_auto_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.max_points_auto_cb.setToolTip("Use the global max points setting for this group.")
        self.max_points_auto_cb.setChecked(True)
        self.max_points_auto_cb.toggled.connect(self._on_max_points_auto_toggled)
        max_points_layout.addWidget(self.max_points_auto_cb)
        advanced_layout.addRow("Max Points:", max_points_layout)

        # Queue Size with inherit option
        queue_size_layout = QtWidgets.QHBoxLayout()
        self.queue_size_spin = FormattedSpinBox()
        self.queue_size_spin.setRange(1, 64)
        self.queue_size_spin.setValue(int(self.global_ui_defaults.get("queue_size", 2)))
        queue_size_layout.addWidget(self.queue_size_spin)

        self.queue_size_auto_cb = QtWidgets.QCheckBox("Inherit Global")
        self.queue_size_auto_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.queue_size_auto_cb.setToolTip("Use the global queue size setting for this group.")
        self.queue_size_auto_cb.setChecked(True)
        self.queue_size_auto_cb.toggled.connect(self._on_queue_size_auto_toggled)
        queue_size_layout.addWidget(self.queue_size_auto_cb)
        advanced_layout.addRow("Queue Size:", queue_size_layout)

        layout.addWidget(advanced_group)
        self.advanced_group = advanced_group

        # Initialize auto states
        self._on_max_points_auto_toggled(True)
        self._on_queue_size_auto_toggled(True)

        # Buttons
        btn_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        btn_box.accepted.connect(self.accept)
        btn_box.rejected.connect(self.reject)
        layout.addWidget(btn_box)

    def _on_max_points_auto_toggled(self, checked):
        """Handle max points inherit checkbox toggle."""
        self.max_points_spin.setEnabled(not checked)

    def _on_queue_size_auto_toggled(self, checked):
        """Handle queue size inherit checkbox toggle."""
        self.queue_size_spin.setEnabled(not checked)

    def _current_group_id(self) -> str:
        effective_name = self._effective_group_name()
        return infer_plot_group_id(effective_name, fallback=self._legacy_group_id or "group")

    def _effective_group_name(self) -> str:
        provided = self.name_edit.text().strip()
        if provided:
            return provided
        return infer_unnamed_group_name(
            self.existing_groups,
            current_group_id=str(self.group_data.get("id", "") or "").strip(),
        )

    def _update_id_preview(self, *_args) -> None:
        self.id_preview.setText(self._current_group_id())

    def _groups_for_plot_signals(self, signal_ids: list[str]) -> list[str]:
        current_group_id = str(self.group_data.get("id", "") or "").strip()
        matching_groups: list[str] = []
        seen: set[str] = set()
        wanted = {signal_id for signal_id in signal_ids if signal_id}
        if not wanted:
            return matching_groups

        for group in self.existing_groups:
            if not isinstance(group, dict):
                continue
            group_id = str(group.get("id", "") or "").strip()
            if current_group_id and group_id == current_group_id:
                continue
            if not current_group_id and group is self.group_data:
                continue

            group_signal_ids = {
                str(curve.get("signal_id", "")).strip()
                for plot in group.get("plots", [])
                for curve in plot.get("curves", [])
                if str(curve.get("signal_id", "")).strip()
            }
            if not (wanted & group_signal_ids):
                continue

            display_name = str(group.get("name", "") or group_id or "Unnamed Group").strip()
            if display_name and display_name not in seen:
                matching_groups.append(display_name)
                seen.add(display_name)
        return matching_groups

    def _load_data(self):
        self._update_id_preview()
        if not self.group_data:
            return

        self.name_edit.setText(self.group_data.get("name", ""))
        self.enabled_cb.setChecked(self.group_data.get("enabled", True))

        # Select plots that are in this group
        selected_plots = self.group_data.get("plots", [])
        selected_signatures = {_plot_signature(plot) for plot in selected_plots}

        for _item, row_widget, plot_data in self._plot_row_widgets:
            if _plot_signature(plot_data) in selected_signatures:
                row_widget.set_checked(True)

        # Advanced settings
        if "refresh_hz" in self.group_data:
            self.refresh_override_cb.setChecked(True)
            self.refresh_hz_spin.setValue(self.group_data["refresh_hz"])
        else:
            self.refresh_override_cb.setChecked(False)
            self.refresh_hz_spin.setValue(float(self.global_ui_defaults.get("refresh_hz", 30.0)))

        if "window_seconds" in self.group_data:
            self.window_override_cb.setChecked(True)
            self.window_seconds_spin.setValue(self.group_data["window_seconds"])
        else:
            self.window_override_cb.setChecked(False)
            self.window_seconds_spin.setValue(
                int(self.global_ui_defaults.get("window_seconds", 60))
            )

        # Max points with inherit detection
        if "max_points" in self.group_data:
            self.max_points_auto_cb.setChecked(False)
            self.max_points_spin.setValue(self.group_data["max_points"])
        else:
            self.max_points_auto_cb.setChecked(True)
            self.max_points_spin.setValue(int(self.global_ui_defaults.get("max_points", 10000)))

        # Queue size with inherit detection
        if "queue_size" in self.group_data:
            self.queue_size_auto_cb.setChecked(False)
            self.queue_size_spin.setValue(self.group_data["queue_size"])
        else:
            self.queue_size_auto_cb.setChecked(True)
            self.queue_size_spin.setValue(int(self.global_ui_defaults.get("queue_size", 2)))

    def get_config(self) -> Dict[str, Any]:
        plots = []
        for _item, row_widget, plot_data in self._plot_row_widgets:
            if row_widget.is_checked():
                plots.append(plot_data)

        group_name = self._effective_group_name()
        fallback_id = self._legacy_group_id or f"group_{int(time.time())}"
        group_id = infer_plot_group_id(group_name, fallback=fallback_id)

        config = {
            "id": group_id,
            "name": group_name,
            "plots": plots,
            "enabled": self.enabled_cb.isChecked(),
        }

        if self.refresh_override_cb.isChecked():
            config["refresh_hz"] = self.refresh_hz_spin.value()
        if self.window_override_cb.isChecked():
            config["window_seconds"] = self.window_seconds_spin.value()

        # Only include max_points if not using auto
        if not self.max_points_auto_cb.isChecked():
            config["max_points"] = self.max_points_spin.value()

        # Only include queue_size if not using auto
        if not self.queue_size_auto_cb.isChecked():
            config["queue_size"] = self.queue_size_spin.value()

        return config
