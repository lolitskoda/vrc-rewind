from dataclasses import dataclass
from string import Template

from PySide6.QtGui import QColor, QPalette


@dataclass(frozen=True)
class Theme:
    name: str
    text: str
    muted: str
    surface: str
    rail: str
    panel: str
    input: str
    alternate: str
    border: str
    control: str
    hover: str
    selected: str
    accent: str
    accent_hover: str
    on_accent: str
    emphasis: str
    hero_start: str
    hero_end: str
    chart_empty: str


DEFAULT_THEME = "purple"
THEMES = {
    "purple": Theme(
        name="Purple (default)", text="#f2f3ff", muted="#b2afc6", surface="#11111c", rail="#171727",
        panel="#1c1b2d", input="#161622", alternate="#222136", border="#3b3855", control="#302c47",
        hover="#40385d", selected="#514074", accent="#c8b5ff", accent_hover="#ded0ff", on_accent="#191328", emphasis="#c8b5ff",
        hero_start="#3c2b65", hero_end="#222847", chart_empty="#42385b",
    ),
    "black-red": Theme(
        name="Black and Red", text="#f7eff0", muted="#c4aeb1", surface="#100b0c", rail="#1a1113",
        panel="#1d1416", input="#120d0e", alternate="#24171a", border="#583239", control="#352126",
        hover="#4d2930", selected="#5d2c35", accent="#ff8791", accent_hover="#ffacb3", on_accent="#280e13", emphasis="#ff9da5",
        hero_start="#59202a", hero_end="#281418", chart_empty="#48292e",
    ),
    "frosty": Theme(
        name="Frosty", text="#1b3247", muted="#4e6375", surface="#edf4fa", rail="#dfeaf3",
        panel="#ffffff", input="#f8fbff", alternate="#f0f5fb", border="#aec2d4", control="#e1ebf5",
        hover="#d2e2f0", selected="#c3dbee", accent="#23618b", accent_hover="#195173", on_accent="#ffffff", emphasis="#23618b",
        hero_start="#d5eafa", hero_end="#f7fbff", chart_empty="#cedfea",
    ),
    "blinding": Theme(
        name="Blinding", text="#4b4e54", muted="#61646c", surface="#ffffff", rail="#ffffff",
        panel="#ffffff", input="#ffffff", alternate="#ffffff", border="#cdd0d5", control="#ffffff",
        hover="#f6f6f7", selected="#eeeef0", accent="#ffffff", accent_hover="#f6f6f7", on_accent="#4b4e54", emphasis="#4b4e54",
        hero_start="#ffffff", hero_end="#ffffff", chart_empty="#e4e5e7",
    ),
}


def theme_key(value):
    return value if isinstance(value, str) and value in THEMES else DEFAULT_THEME


_STYLE = Template("""
QWidget { color: $text; font: 14px 'Segoe UI'; }
QMainWindow, QWidget#surface, QWidget#page, QDialog { background: $surface; }
QWidget#rail { background: $rail; border-right: 1px solid $border; }
QFrame#panel { background: $panel; border: 1px solid $border; border-radius: 14px; }
QFrame#hero { background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 $hero_start,stop:1 $hero_end);
              border: 1px solid $border; border-radius: 18px; }
QLabel#title { font-size: 35px; font-weight: 700; }
QLabel#heading { font-size: 19px; font-weight: 650; }
QLabel#metric { color: $emphasis; font-size: 29px; font-weight: 700; }
QLabel#muted { color: $muted; }
QLabel#brand { color: $emphasis; font-size: 22px; font-weight: 750; }
QPushButton { background: $control; border: 1px solid $border; border-radius: 8px;
              padding: 8px 13px; text-align: center; }
QPushButton:hover { background: $hover; }
QPushButton:checked { color: $text; background: $selected; border-color: $border; }
QPushButton:disabled { color: $muted; }
QPushButton#accent { color: $on_accent; background: $accent; font-weight: 700; }
QPushButton#accent:hover { background: $accent_hover; }
QPushButton#nav { text-align: left; padding: 12px 15px; }
QLineEdit,QComboBox { background: $input; border: 1px solid $border; border-radius: 7px;
                      min-height: 25px; padding: 6px 10px; selection-background-color: $selected; selection-color: $text; }
QComboBox QAbstractItemView, QMenu { background: $panel; color: $text; selection-background-color: $selected; }
QTableWidget { background: $panel; alternate-background-color: $alternate; border: none;
               gridline-color: $border; selection-background-color: $selected; selection-color: $text; }
QHeaderView::section { background: $control; border: none; padding: 8px; color: $muted; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: $rail; width: 10px; }
QScrollBar::handle:vertical { background: $border; min-height: 30px; border-radius: 4px; }
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical { height: 0; }
QToolTip { color: $text; background: $control; padding: 4px; }
""")


def stylesheet(theme):
    return _STYLE.substitute(vars(theme))


def apply_theme(application, theme):
    roles = QPalette.ColorRole
    palette = QPalette()
    for role, color in {
        roles.Window: theme.surface, roles.WindowText: theme.text, roles.Base: theme.input,
        roles.AlternateBase: theme.alternate, roles.Text: theme.text, roles.Button: theme.control,
        roles.ButtonText: theme.text, roles.Highlight: theme.selected, roles.HighlightedText: theme.text,
        roles.ToolTipBase: theme.control, roles.ToolTipText: theme.text, roles.PlaceholderText: theme.muted,
    }.items():
        palette.setColor(role, QColor(color))
    application.setPalette(palette)
    application.setStyleSheet(stylesheet(theme))
