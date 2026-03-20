from __future__ import annotations

from typing import Any, Callable

try:
    import pyqtgraph as pg
    from PyQt5 import QtCore, QtWidgets
except ImportError as exc:  # pragma: no cover - optional dependency
    raise RuntimeError(
        "PyQtGraph UI sink requires the 'ui' extra (pip install labdaq[ui])."
    ) from exc


class PlotAutoCenterController(QtCore.QObject):
    """Shared per-plot auto-center behavior for live and debug windows."""

    def __init__(
        self,
        *,
        widget: pg.PlotWidget,
        auto_center_callback: Callable[[], None],
        theme: dict[str, str],
        parent: QtCore.QObject | None = None,
        hook_scene_right_click: bool = True,
        show_button: bool = True,
    ) -> None:
        super().__init__(parent)
        self._widget = widget
        self._auto_center_callback = auto_center_callback
        self._click_proxy: pg.SignalProxy | None = None
        self._show_button = bool(show_button)

        plot_item = self._widget.getPlotItem()
        auto_btn = getattr(plot_item, "autoBtn", None)
        if auto_btn is not None:
            # Reuse native per-plot button to avoid duplicate/leftover controls.
            # In pyqtgraph this is typically a ButtonItem (not QWidget), so only
            # use methods guaranteed across versions.
            self.button = auto_btn
            self.button.setToolTip("Auto-center this plot")
            if hasattr(self.button, "setCursor"):
                self.button.setCursor(QtCore.Qt.PointingHandCursor)
            if hasattr(self.button, "setText"):
                self.button.setText("A")
            if hasattr(self.button, "setFixedSize"):
                self.button.setFixedSize(22, 22)
            if hasattr(self.button, "setStyleSheet"):
                self.button.setStyleSheet(
                    f"QToolButton {{ background-color: {theme['surface_bg']}; color: {theme['text']}; "
                    f"border: 1px solid {theme['border']}; border-radius: 4px; font-weight: 700; padding: 0px 4px; }}"
                    f"QToolButton:hover {{ background-color: {theme['window_bg']}; }}"
                )
            self.button.clicked.connect(self.auto_center)
        else:
            # Fallback for pyqtgraph variants that do not expose autoBtn.
            self.button = QtWidgets.QToolButton(widget)
            self.button.setText("A")
            self.button.setToolTip("Auto-center this plot")
            self.button.setCursor(QtCore.Qt.PointingHandCursor)
            self.button.setFixedSize(22, 22)
            self.button.setStyleSheet(
                f"QToolButton {{ background-color: {theme['surface_bg']}; color: {theme['text']}; "
                f"border: 1px solid {theme['border']}; border-radius: 4px; font-weight: 700; }}"
                f"QToolButton:hover {{ background-color: {theme['window_bg']}; }}"
            )
            self.button.clicked.connect(self.auto_center)
            self.button.move(8, 8)
            self.button.raise_()

        view_box = plot_item.getViewBox()
        if self._show_button:
            view_box.sigStateChanged.connect(self.update_button_visibility)

        if hook_scene_right_click:
            self._click_proxy = pg.SignalProxy(
                self._widget.scene().sigMouseClicked, slot=self._on_scene_click
            )

        self.update_button_visibility()

    def auto_center(self) -> None:
        self._auto_center_callback()
        if self._show_button:
            self.update_button_visibility()

    def handle_mouse_event(self, mouse_evt: Any) -> bool:
        button = getattr(mouse_evt, "button", None)
        if callable(button) and button() == QtCore.Qt.RightButton:
            self.auto_center()
            accept = getattr(mouse_evt, "accept", None)
            if callable(accept):
                accept()
            return True
        return False

    def update_button_visibility(self, *_args: Any) -> None:
        if not self._show_button:
            self.button.setVisible(False)
            return
        self.button.setVisible(self._show_button and not self._is_auto_centered())

    def _is_auto_centered(self) -> bool:
        auto_state = self._widget.getPlotItem().getViewBox().state.get("autoRange")
        if isinstance(auto_state, (list, tuple)):
            if len(auto_state) >= 2:
                return bool(auto_state[0]) and bool(auto_state[1])
            if len(auto_state) == 1:
                return bool(auto_state[0])
            return False
        return bool(auto_state)

    def _on_scene_click(self, evt: tuple[Any, ...] | Any) -> None:
        mouse_evt = evt[0] if isinstance(evt, tuple) and evt else evt
        self.handle_mouse_event(mouse_evt)
