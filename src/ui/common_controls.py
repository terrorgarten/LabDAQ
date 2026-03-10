from __future__ import annotations

import re
from typing import Any

from PyQt5 import QtCore, QtGui, QtWidgets


def setup_table_shortcuts(table: QtWidgets.QTableWidget, edit_slot=None, delete_slot=None) -> None:
    """Attach Enter and Delete keyboard shortcuts to a table."""
    if edit_slot:
        QtWidgets.QShortcut(
            QtGui.QKeySequence(QtCore.Qt.Key_Return),
            table,
            context=QtCore.Qt.WidgetShortcut,
        ).activated.connect(edit_slot)
        QtWidgets.QShortcut(
            QtGui.QKeySequence(QtCore.Qt.Key_Enter),
            table,
            context=QtCore.Qt.WidgetShortcut,
        ).activated.connect(edit_slot)

    if delete_slot:
        QtWidgets.QShortcut(
            QtGui.QKeySequence(QtCore.Qt.Key_Delete),
            table,
            context=QtCore.Qt.WidgetShortcut,
        ).activated.connect(delete_slot)


def format_number_with_spaces(value: Any) -> str:
    """Format numeric values with space thousands separators for readability."""
    if isinstance(value, str):
        if not value.replace(".", "").replace("-", "").isdigit():
            return value
        try:
            value = float(value)
        except ValueError:
            return value

    if isinstance(value, (int, float)):
        text = f"{value:.10f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
        if "." in text:
            int_part, dec_part = text.split(".", maxsplit=1)
            int_fmt = f"{int(int_part):,}".replace(",", " ")
            dec_fmt = " ".join(dec_part[i : i + 3] for i in range(0, len(dec_part), 3))
            return f"{int_fmt}.{dec_fmt}"
        return f"{int(value):,}".replace(",", " ")

    return str(value)


class FormattedSpinBox(QtWidgets.QSpinBox):
    """SpinBox with space-separated thousands and robust parsing."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setGroupSeparatorShown(True)

    def textFromValue(self, value):  # noqa: N802
        return format_number_with_spaces(value)

    def valueFromText(self, text):  # noqa: N802
        if text == self.specialValueText():
            return self.minimum()

        clean = re.sub(r"[^\d-]", "", text)
        try:
            return int(clean)
        except ValueError:
            return self.minimum()

    def validate(self, text, pos):  # noqa: N802
        if not text:
            return QtGui.QValidator.Intermediate, text, pos

        if self.specialValueText() and text == self.specialValueText():
            return QtGui.QValidator.Acceptable, text, pos

        clean = re.sub(r"[^\d-]", "", text)
        if clean in {"", "-"}:
            return QtGui.QValidator.Intermediate, text, pos

        try:
            int(clean)
            return QtGui.QValidator.Acceptable, text, pos
        except ValueError:
            return QtGui.QValidator.Invalid, text, pos


class FormattedDoubleSpinBox(QtWidgets.QDoubleSpinBox):
    """DoubleSpinBox with space-separated thousands and robust parsing."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setGroupSeparatorShown(True)

    def textFromValue(self, value):  # noqa: N802
        return format_number_with_spaces(value)

    def valueFromText(self, text):  # noqa: N802
        if text == self.specialValueText():
            return self.minimum()

        clean = re.sub(r"[^\d.,-]", "", text).replace(",", ".")
        try:
            return float(clean)
        except ValueError:
            return self.minimum()

    def validate(self, text, pos):  # noqa: N802
        if not text:
            return QtGui.QValidator.Intermediate, text, pos

        if self.specialValueText() and text == self.specialValueText():
            return QtGui.QValidator.Acceptable, text, pos

        clean = re.sub(r"[^\d.,-]", "", text)
        if clean in {"", "-", ".", ",", "-.", "-,"}:
            return QtGui.QValidator.Intermediate, text, pos

        try:
            float(clean.replace(",", "."))
            return QtGui.QValidator.Acceptable, text, pos
        except ValueError:
            return QtGui.QValidator.Invalid, text, pos


def create_help_label(text: str) -> QtWidgets.QLabel:
    """Create a compact, consistently styled help caption."""
    label = QtWidgets.QLabel(text)
    label.setStyleSheet("color: #9AA6B8; font-style: italic; font-size: 9pt;")
    label.setWordWrap(True)
    label.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
    label.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Minimum)
    return label
