"""Shared color tokens and Qt widget styles for the monitor and its dialogs."""

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPalette


def native_windows():
    return sys.platform == "win32" and QGuiApplication.platformName() == "windows"


def system_theme():
    if QGuiApplication.instance() is None:
        return "light"
    if native_windows():
        from .win_theme import apps_theme

        value = apps_theme()
        if value:
            return value
    scheme = QGuiApplication.styleHints().colorScheme()
    return "dark" if scheme == Qt.ColorScheme.Dark else "light"


def resolve_theme(preference):
    return system_theme() if preference == "system" else preference


def title_bar(window, theme):
    """Theme Qt's existing HWND only, retaining native snap and window controls."""
    if not native_windows() or window is None or window.windowHandle() is None:
        return
    from .win_theme import caption

    effective = resolve_theme(theme)
    c = colors(effective)
    caption(int(window.windowHandle().winId()), effective == "dark", c["bg"], c["ink"])


def colors(theme):
    if resolve_theme(theme) == "dark":
        return dict(
            bg="#141c20",
            card="#1d282d",
            ink="#edf5f3",
            dim="#a1b4b8",
            line="#314046",
            hover="#26353b",
            pale="#1b403b",
            strong="#64dec3",
            green="#40bea0",
            warn="#ffc270",
            soft="#433423",
            blue="#8fb8ff",
            info="#24374d",
            bad="#ff9088",
            blush="#422e31",
            track="#354449",
            nav="#192328",
        )
    return dict(
        bg="#f5f7f9",
        card="#ffffff",
        ink="#1a2c35",
        dim="#637582",
        line="#e2e9ed",
        hover="#eff3f6",
        pale="#dcf5ed",
        strong="#087860",
        green="#1aab8a",
        warn="#b55e16",
        soft="#fef1db",
        blue="#467bd4",
        info="#eaf1ff",
        bad="#bc403c",
        blush="#fcebea",
        track="#eaf0f3",
        nav="#ffffff",
    )


def apply_theme(app, theme):
    c = colors(theme)
    font = QFont()
    font.setFamilies(["Segoe UI", "Microsoft YaHei UI", "Noto Sans CJK SC"])
    font.setPixelSize(14)
    app.setFont(font)
    pal = QPalette()
    for role, val in {
        "Window": "bg",
        "WindowText": "ink",
        "Text": "ink",
        "Base": "card",
        "Button": "card",
        "ButtonText": "ink",
        "AlternateBase": "hover",
        "PlaceholderText": "dim",
        "Highlight": "pale",
        "HighlightedText": "strong",
        "ToolTipBase": "card",
        "ToolTipText": "ink",
    }.items():
        pal.setColor(getattr(QPalette.ColorRole, role), QColor(c[val]))
    app.setPalette(pal)
    app.setStyleSheet(
        """
        QMainWindow, QWidget#canvas, QDialog { background:%(bg)s; }
        QDialog, QLabel, QCheckBox, QAbstractButton, QMenu, QLineEdit, QSpinBox, QComboBox,
        QTableWidget, QPlainTextEdit, QToolTip, QComboBox QAbstractItemView { color:%(ink)s; }
        QLabel, QCheckBox { background:transparent; border:none; }
        QLabel[muted="true"] { color:%(dim)s; }
        QWidget#serverForm, QScrollArea, QScrollArea > QWidget > QWidget { background:transparent; border:none; }
        QFrame#panel {background:%(card)s; border:1px solid %(line)s; border-radius:15px;}
        QFrame#nav {background:%(nav)s; border:none; border-right:1px solid %(line)s;}
        QFrame#hairline {background:%(line)s; border:none;}
        QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
            background:%(card)s; border:1px solid %(line)s; border-radius:8px; padding:6px 10px;
            selection-background-color:%(pale)s; selection-color:%(strong)s; min-height:21px;}
        QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {border-color:%(green)s;}
        QComboBox QAbstractItemView {background:%(card)s; selection-background-color:%(pale)s;
                                    selection-color:%(strong)s; outline:none;}
        QPushButton { background:%(card)s; border:1px solid %(line)s; border-radius:9px;
                      padding:7px 13px; min-height:20px; font-weight:500; }
        QPushButton:hover {background:%(hover)s; border-color:%(dim)s;}
        QPushButton:pressed { background:%(pale)s; }
        QPushButton:focus { border-color:%(green)s; }
        QPushButton[kind="primary"] {color:#fff; background:#09846d; border-color:#09846d; font-weight:600;}
        QPushButton[kind="primary"]:hover {background:#086b59;}
        QPushButton[kind="flat"], QPushButton[kind="nav"] {background:transparent; border:0; padding:7px;}
        QPushButton[kind="nav"] {text-align:left; padding:10px 12px;}
        QPushButton[kind="flat"]:hover, QPushButton[kind="nav"]:hover {background:%(hover)s;}
        QPushButton[kind="nav"]:checked, QPushButton[kind="flat"]:checked {
            background:%(pale)s; color:%(strong)s; font-weight:600;}
        QPushButton[kind="danger"] {color:%(bad)s;}
        QPushButton[kind="danger"]:hover {background:%(blush)s; border-color:%(bad)s;}
        QPushButton:disabled, QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {
            color:%(dim)s; background:%(hover)s; border-color:%(line)s; }
        QCheckBox {spacing:8px;}
        QCheckBox::indicator {width:14px; height:14px; border:1px solid %(dim)s;
                                border-radius:4px; background:%(card)s;}
        QCheckBox::indicator:checked {background:%(green)s; border-color:%(strong)s;}
        QMenu, QToolTip {background:%(card)s; border:1px solid %(line)s; padding:6px; border-radius:8px;}
        QMenu::item {padding:8px 24px 8px 14px; border-radius:5px;}
        QMenu::item:selected {background:%(pale)s; color:%(strong)s;}
        QMenu::separator {height:1px; background:%(line)s; margin:5px;}
        QScrollBar:vertical { width:9px; background:transparent; margin:0; }
        QScrollBar:horizontal { height:9px; background:transparent; margin:0; }
        QScrollBar::handle { background:%(line)s; border-radius:4px; min-height:24px; min-width:24px; }
        QScrollBar::handle:hover { background:%(dim)s; }
        QScrollBar::add-line, QScrollBar::sub-line {width:0; height:0;}
        QScrollBar::add-page, QScrollBar::sub-page {background:transparent;}
    """
        % c
    )
