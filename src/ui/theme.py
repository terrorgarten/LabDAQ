"""Modern UI theme for LabDAQ application."""

from __future__ import annotations

from PyQt5.QtWidgets import QApplication, QStyleFactory
from PyQt5.QtGui import QFont, QPalette, QColor
from PyQt5 import QtCore


# Modern color palette (Dark theme - inspired by Visual Studio Code / Windows 11 Dark)
COLORS = {
    # Primary colors
    "primary": "#0E639C",
    "primary_hover": "#1177BB",
    "primary_pressed": "#005A9E",
    "primary_light": "#094771",

    # Accent colors
    "accent": "#0E639C",
    "success": "#107C10",
    "warning": "#FFC83D",
    "danger": "#D13438",

    # Neutral colors
    "background": "#1E1E1E",
    "surface": "#252526",
    "surface_secondary": "#2D2D30",
    "surface_elevated": "#2D2D30",
    "border": "#3E3E42",
    "border_focus": "#007ACC",
    "divider": "#3E3E42",

    # Text colors
    "text_primary": "#CCCCCC",
    "text_secondary": "#9D9D9D",
    "text_disabled": "#6E6E6E",
    "text_on_primary": "#FFFFFF",

    # Table colors
    "table_header": "#2D2D30",
    "table_alternate": "#2A2A2D",
    "table_grid": "#3E3E42",
    "table_selection": "#094771",
    "table_selection_inactive": "#37373D",

    # Status colors
    "status_info": "#0E639C",
    "status_success": "#107C10",
    "status_warning": "#CA5010",
    "status_error": "#D13438",

    # Input colors
    "input_background": "#3C3C3C",
    "input_border": "#3E3E42",
}


def get_modern_stylesheet() -> str:
    """Return modern QSS stylesheet for the application."""

    return f"""
    /* Global Styling */
    * {{
        selection-background-color: {COLORS["primary"]};
        selection-color: {COLORS["text_on_primary"]};
    }}
    
    QWidget {{
        font-family: "Segoe UI", "Roboto", "Arial", sans-serif;
        font-size: 9pt;
        color: {COLORS["text_primary"]};
        background-color: {COLORS["background"]};
    }}
    
    /* Main Window */
    QMainWindow {{
        background-color: {COLORS["background"]};
    }}
    
    QMainWindow::separator {{
        background: {COLORS["divider"]};
        width: 1px;
        height: 1px;
    }}
    
    /* Push Buttons */
    QPushButton {{
        padding: 10px 20px;
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        background-color: {COLORS["surface"]};
        color: {COLORS["text_primary"]};
        min-height: 24px;
        font-weight: 500;
    }}
    
    QPushButton:hover {{
        background-color: {COLORS["surface_secondary"]};
        border-color: {COLORS["border_focus"]};
    }}
    
    QPushButton:pressed {{
        background-color: {COLORS["primary_light"]};
    }}
    
    QPushButton:disabled {{
        color: {COLORS["text_disabled"]};
        border-color: {COLORS["border"]};
        background-color: {COLORS["surface"]};
    }}
    
    /* Primary Button */
    QPushButton[class="primary"] {{
        background-color: {COLORS["primary"]};
        color: {COLORS["text_on_primary"]};
        border: none;
        font-weight: 600;
    }}
    
    QPushButton[class="primary"]:hover {{
        background-color: {COLORS["primary_hover"]};
    }}
    
    QPushButton[class="primary"]:pressed {{
        background-color: {COLORS["primary_pressed"]};
    }}
    
    QPushButton[class="primary"]:disabled {{
        background-color: {COLORS["surface_secondary"]};
        color: {COLORS["text_disabled"]};
    }}
    
    /* Success Button */
    QPushButton[class="success"] {{
        background-color: {COLORS["success"]};
        color: {COLORS["text_on_primary"]};
        border: none;
        font-weight: 600;
    }}
    
    QPushButton[class="success"]:hover {{
        background-color: #0E6A0E;
    }}
    
    QPushButton[class="success"]:disabled {{
        background-color: {COLORS["surface_secondary"]};
        color: {COLORS["text_disabled"]};
    }}
    
    /* Danger Button */
    QPushButton[class="danger"] {{
        background-color: {COLORS["danger"]};
        color: {COLORS["text_on_primary"]};
        border: none;
        font-weight: 600;
    }}
    
    QPushButton[class="danger"]:hover {{
        background-color: #A72D2D;
    }}
    
    QPushButton[class="danger"]:disabled {{
        background-color: {COLORS["surface_secondary"]};
        color: {COLORS["text_disabled"]};
    }}
    
    /* Tool Buttons */
    QToolButton {{
        padding: 8px;
        border: 1px solid transparent;
        border-radius: 4px;
        background-color: transparent;
        min-width: 32px;
        min-height: 32px;
        color: {COLORS["text_primary"]};
    }}
    
    QToolButton:hover {{
        background-color: {COLORS["surface_secondary"]};
        border-color: {COLORS["border"]};
    }}
    
    QToolButton:pressed {{
        background-color: {COLORS["primary_light"]};
    }}
    
    /* Tab Widget */
    QTabWidget::pane {{
        border: 1px solid {COLORS["border"]};
        background-color: {COLORS["surface"]};
        border-radius: 0px;
        top: 0px;
    }}
    
    QTabBar {{
        background-color: {COLORS["background"]};
        qproperty-drawBase: 0;
    }}
    
    QTabBar::tab {{
        padding: 12px 32px;
        margin-right: 2px;
        border: none;
        border-bottom: 3px solid transparent;
        background-color: transparent;
        color: {COLORS["text_secondary"]};
        min-width: 110px;
        font-weight: 500;
    }}
    
    QTabBar::tab:selected {{
        background-color: {COLORS["surface"]};
        color: {COLORS["text_primary"]};
        border-bottom: 3px solid {COLORS["primary"]};
        font-weight: 600;
    }}
    
    QTabBar::tab:hover:!selected {{
        background-color: {COLORS["surface_secondary"]};
        color: {COLORS["text_primary"]};
        border-bottom: 3px solid {COLORS["border"]};
    }}
    
    /* Group Box */
    QGroupBox {{
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        margin-top: 16px;
        padding-top: 16px;
        background-color: {COLORS["surface"]};
        font-weight: 600;
        color: {COLORS["text_primary"]};
    }}
    
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 12px;
        padding: 0 8px;
        color: {COLORS["text_primary"]};
        background-color: {COLORS["surface"]};
    }}
    
    /* Table Widget */
    QTableWidget {{
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        gridline-color: {COLORS["table_grid"]};
        selection-background-color: {COLORS["table_selection"]};
        selection-color: {COLORS["text_primary"]};
        background-color: {COLORS["surface"]};
        alternate-background-color: {COLORS["table_alternate"]};
    }}
    
    QTableWidget::item {{
        padding: 8px 12px;
        border: none;
        color: {COLORS["text_primary"]};
    }}
    
    QTableWidget::item:selected {{
        background-color: {COLORS["table_selection"]};
        color: {COLORS["text_primary"]};
    }}
    
    QTableWidget::item:selected:!active {{
        background-color: {COLORS["table_selection_inactive"]};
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
    
    /* Line Edit */
    QLineEdit {{
        padding: 8px 12px;
        border: 1px solid {COLORS["input_border"]};
        border-radius: 4px;
        background-color: {COLORS["input_background"]};
        selection-background-color: {COLORS["primary"]};
        selection-color: {COLORS["text_on_primary"]};
        color: {COLORS["text_primary"]};
    }}
    
    QLineEdit:focus {{
        border: 1px solid {COLORS["border_focus"]};
        background-color: {COLORS["input_background"]};
    }}
    
    QLineEdit:disabled {{
        background-color: {COLORS["surface"]};
        color: {COLORS["text_disabled"]};
    }}
    
    /* Text Edit */
    QTextEdit {{
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        background-color: {COLORS["input_background"]};
        padding: 8px;
        selection-background-color: {COLORS["primary"]};
        selection-color: {COLORS["text_on_primary"]};
        color: {COLORS["text_primary"]};
    }}
    
    QPlainTextEdit {{
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        background-color: {COLORS["input_background"]};
        padding: 8px;
        selection-background-color: {COLORS["primary"]};
        selection-color: {COLORS["text_on_primary"]};
        color: {COLORS["text_primary"]};
    }}
    
    /* Combo Box */
    QComboBox {{
        padding: 8px 12px;
        border: 1px solid {COLORS["input_border"]};
        border-radius: 4px;
        background-color: {COLORS["input_background"]};
        min-height: 24px;
        color: {COLORS["text_primary"]};
    }}
    
    QComboBox:hover {{
        border-color: {COLORS["border_focus"]};
    }}
    
    QComboBox:focus {{
        border: 1px solid {COLORS["border_focus"]};
    }}
    
    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}
    
    QComboBox::down-arrow {{
        image: none;
        border-left: 4px solid transparent;
        border-right: 4px solid transparent;
        border-top: 5px solid {COLORS["text_secondary"]};
        margin-right: 8px;
    }}
    
    QComboBox QAbstractItemView {{
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        background-color: {COLORS["surface_elevated"]};
        selection-background-color: {COLORS["table_selection"]};
        outline: none;
        color: {COLORS["text_primary"]};
    }}
    
    /* Spin Box */
    QSpinBox, QDoubleSpinBox {{
        padding: 8px 12px;
        border: 1px solid {COLORS["input_border"]};
        border-radius: 4px;
        background-color: {COLORS["input_background"]};
        min-height: 24px;
        color: {COLORS["text_primary"]};
    }}
    
    QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 1px solid {COLORS["border_focus"]};
    }}
    
    QSpinBox::up-button, QDoubleSpinBox::up-button {{
        border: none;
        background-color: transparent;
        width: 16px;
    }}
    
    QSpinBox::down-button, QDoubleSpinBox::down-button {{
        border: none;
        background-color: transparent;
        width: 16px;
    }}
    
    /* Check Box */
    QCheckBox {{
        spacing: 8px;
        color: {COLORS["text_primary"]};
    }}
    
    QCheckBox::indicator {{
        width: 20px;
        height: 20px;
        border: 2px solid {COLORS["border"]};
        border-radius: 3px;
        background-color: {COLORS["input_background"]};
    }}
    
    QCheckBox::indicator:hover {{
        border-color: {COLORS["border_focus"]};
        background-color: {COLORS["surface_secondary"]};
    }}
    
    QCheckBox::indicator:checked {{
        background-color: {COLORS["primary"]};
        border: 2px solid {COLORS["primary"]};
        /* Use checkmark character */
        font-family: "Segoe UI Symbol", "Arial Unicode MS";
        font-size: 16px;
        color: white;
    }}
    
    QCheckBox::indicator:checked:hover {{
        background-color: {COLORS["primary_hover"]};
        border-color: {COLORS["primary_hover"]};
    }}
    
    QCheckBox::indicator:disabled {{
        background-color: {COLORS["surface"]};
        border-color: {COLORS["border"]};
        opacity: 0.5;
    }}
    
    /* Radio Button */
    QRadioButton {{
        spacing: 8px;
        color: {COLORS["text_primary"]};
    }}
    
    QRadioButton::indicator {{
        width: 18px;
        height: 18px;
        border: 1px solid {COLORS["border"]};
        border-radius: 9px;
        background-color: {COLORS["input_background"]};
    }}
    
    QRadioButton::indicator:hover {{
        border-color: {COLORS["border_focus"]};
    }}
    
    QRadioButton::indicator:checked {{
        background-color: {COLORS["primary"]};
        border-color: {COLORS["primary"]};
    }}
    
    /* Scroll Bar */
    QScrollBar:vertical {{
        border: none;
        background-color: {COLORS["surface"]};
        width: 14px;
        margin: 0px;
    }}
    
    QScrollBar::handle:vertical {{
        background-color: {COLORS["text_disabled"]};
        border-radius: 7px;
        min-height: 30px;
    }}
    
    QScrollBar::handle:vertical:hover {{
        background-color: {COLORS["text_secondary"]};
    }}
    
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    
    QScrollBar:horizontal {{
        border: none;
        background-color: {COLORS["surface"]};
        height: 14px;
        margin: 0px;
    }}
    
    QScrollBar::handle:horizontal {{
        background-color: {COLORS["text_disabled"]};
        border-radius: 7px;
        min-width: 30px;
    }}
    
    QScrollBar::handle:horizontal:hover {{
        background-color: {COLORS["text_secondary"]};
    }}
    
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
    }}
    
    /* Status Bar */
    QStatusBar {{
        background-color: {COLORS["surface_elevated"]};
        color: {COLORS["text_secondary"]};
        border-top: 1px solid {COLORS["border"]};
    }}
    
    /* Menu Bar */
    QMenuBar {{
        background-color: {COLORS["surface"]};
        border-bottom: 1px solid {COLORS["border"]};
        padding: 4px;
        color: {COLORS["text_primary"]};
    }}
    
    QMenuBar::item {{
        padding: 6px 12px;
        border-radius: 4px;
        background-color: transparent;
    }}
    
    QMenuBar::item:selected {{
        background-color: {COLORS["surface_secondary"]};
    }}
    
    QMenuBar::item:pressed {{
        background-color: {COLORS["primary_light"]};
    }}
    
    /* Menu */
    QMenu {{
        background-color: {COLORS["surface_elevated"]};
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        padding: 4px;
        color: {COLORS["text_primary"]};
    }}
    
    QMenu::item {{
        padding: 8px 32px 8px 12px;
        border-radius: 4px;
    }}
    
    QMenu::item:selected {{
        background-color: {COLORS["primary_light"]};
    }}
    
    /* Progress Bar */
    QProgressBar {{
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        text-align: center;
        background-color: {COLORS["surface"]};
        color: {COLORS["text_primary"]};
    }}
    
    QProgressBar::chunk {{
        background-color: {COLORS["primary"]};
        border-radius: 3px;
    }}
    
    /* Dialog */
    QDialog {{
        background-color: {COLORS["surface"]};
        color: {COLORS["text_primary"]};
    }}
    
    /* Message Box */
    QMessageBox {{
        background-color: {COLORS["surface"]};
        color: {COLORS["text_primary"]};
    }}
    
    QMessageBox QLabel {{
        color: {COLORS["text_primary"]};
    }}
    
    QMessageBox QPushButton {{
        min-width: 80px;
    }}
    
    /* Dialog Button Box */
    QDialogButtonBox {{
        background-color: {COLORS["surface"]};
    }}
    
    /* Progress Dialog */
    QProgressDialog {{
        background-color: {COLORS["surface"]};
        color: {COLORS["text_primary"]};
    }}
    
    /* Toolbar */
    QToolBar {{
        background-color: {COLORS["surface"]};
        border: none;
        padding: 4px;
        spacing: 4px;
    }}
    
    QToolBar::separator {{
        background-color: {COLORS["divider"]};
        width: 1px;
        margin: 4px 8px;
    }}
    
    /* Label */
    QLabel {{
        color: {COLORS["text_primary"]};
        background-color: transparent;
    }}
    
    QLabel[class="secondary"] {{
        color: {COLORS["text_secondary"]};
    }}
    
    /* Form Labels */
    QFormLayout QLabel {{
        background-color: transparent;
    }}
    """


def apply_modern_theme(app: QApplication):
    """Apply modern theme to the application."""
    import logging
    logger = logging.getLogger(__name__)

    # Set application style - Fusion works best for dark themes
    available_styles = {s.lower() for s in QStyleFactory.keys()}

    if "fusion" in available_styles:
        app.setStyle("Fusion")
        logger.info("Applied Fusion style")
    elif "windowsvista" in available_styles:
        app.setStyle("windowsvista")
        logger.info("Applied WindowsVista style")
    else:
        logger.info("Using default style")

    # Set modern font - slightly smaller for production use
    font = QFont("Segoe UI", 9)
    app.setFont(font)

    # Apply stylesheet
    app.setStyleSheet(get_modern_stylesheet())

    # Enable high DPI scaling (for Qt5)
    try:
        app.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling, True)
        app.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps, True)
    except AttributeError:
        # Already set or not needed in this Qt version
        pass


def configure_table_modern(table_widget):
    """Apply modern styling configuration to a QTableWidget."""

    # Enable alternating row colors
    table_widget.setAlternatingRowColors(True)

    # Hide vertical header (row numbers) for cleaner look
    table_widget.verticalHeader().setVisible(False)

    # Set selection behavior
    from PyQt5.QtWidgets import QAbstractItemView
    table_widget.setSelectionBehavior(QAbstractItemView.SelectRows)
    table_widget.setSelectionMode(QAbstractItemView.SingleSelection)

    # Disable grid for cleaner look (borders handled by stylesheet)
    table_widget.setShowGrid(False)

    # Set consistent row height - more compact for production
    table_widget.verticalHeader().setDefaultSectionSize(32)

    # Enable sorting
    table_widget.setSortingEnabled(False)  # Enable after populating

    # Stretch last section
    from PyQt5.QtWidgets import QHeaderView
    header = table_widget.horizontalHeader()
    header.setStretchLastSection(True)

    # Set minimum column widths for better proportions
    for i in range(table_widget.columnCount()):
        header.setSectionResizeMode(i, QHeaderView.Interactive)

