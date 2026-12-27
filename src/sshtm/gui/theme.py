"""Theme for the Qt Quick Controls FluentWinUI3 desktop UI.

Qt 6.12's built-in ``FluentWinUI3`` Qt Quick Controls style paints the native controls
(buttons, inputs, switches, combos, dialogs, tab bars). It follows
``Application.styleHints.colorScheme`` for light/dark and ``QPalette.Accent`` for the
accent colour. This module drives both and exposes a small semantic palette to QML for
the application shell (surfaces, borders, status badges and toast cards) that the style
does not define.
"""

from __future__ import annotations

from PySide6.QtCore import Property, QObject, Qt, Signal
from PySide6.QtGui import QColor, QFontDatabase, QGuiApplication, QPalette

DEFAULT_ACCENT = "#5E6AD2"


def _mix(a: str, b: str, amount: float) -> str:
    """Blend colour ``b`` into ``a`` by ``amount`` (0..1) and return #RRGGBB."""
    ca, cb = QColor(a), QColor(b)
    return "#%02x%02x%02x" % (
        round(ca.red() * (1 - amount) + cb.red() * amount),
        round(ca.green() * (1 - amount) + cb.green() * amount),
        round(ca.blue() * (1 - amount) + cb.blue() * amount),
    )


def _is_light(color: str) -> bool:
    c = QColor(color)
    return (c.red() * 299 + c.green() * 587 + c.blue() * 114) / 1000 > 160


def icon_font() -> str:
    """Windows' own icon font, as used by WinUI controls for glyph icons."""
    families = QFontDatabase.families()
    return next((name for name in ("Segoe Fluent Icons", "Segoe MDL2 Assets", "Segoe UI Symbol") if name in families), "Segoe UI Symbol")


def apply_appearance(app, theme: str, accent: str) -> None:
    """Apply light/dark and accent to the FluentWinUI3 Quick style.

    Changing ``styleHints.colorScheme`` makes Qt rebuild the style palette; the accent
    roles are then stamped on top of that palette. The accent is also used by
    FluentWinUI3's button/checkbox/switch/combo delegates.
    """
    dark = theme == "dark"
    hints = app.styleHints()
    target = Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light
    hints.setColorScheme(target)
    palette = app.palette()
    color = QColor(accent)
    text_on_accent = QColor("#111111") if _is_light(accent) else QColor("#FFFFFF")
    palette.setColor(QPalette.ColorRole.Accent, color)
    palette.setColor(QPalette.ColorRole.Highlight, color)
    palette.setColor(QPalette.ColorRole.Link, color)
    palette.setColor(QPalette.ColorRole.HighlightedText, text_on_accent)
    app.setPalette(palette)


def _color_property(name: str, notify: Signal):
    return Property(str, lambda self, name=name: self._colors.get(name, "#000000"), notify=notify)


class UiTheme(QObject):
    """Semantic surface/status colours + fonts exposed to QML as context property ``ui``."""

    changed = Signal()

    def __init__(self, app=None, parent=None):
        super().__init__(parent)
        self._app = app or QGuiApplication.instance()
        self._theme = "light"
        self._accent = DEFAULT_ACCENT
        self._colors: dict[str, str] = {}
        # UI text keeps Qt's platform default font. Only glyph icons (Segoe icon font)
        # use a named family, because a symbol font is required to render them.
        self._icon_font = icon_font()
        self._build_colors()

    # -- properties -------------------------------------------------------------
    @Property(str, notify=changed)
    def theme(self) -> str:
        return self._theme

    @Property(str, notify=changed)
    def iconFont(self) -> str:
        return self._icon_font

    @Property(bool, notify=changed)
    def isDark(self) -> bool:
        return self._theme == "dark"

    canvas = _color_property("canvas", changed)
    sidebar = _color_property("sidebar", changed)
    surface = _color_property("surface", changed)
    surfaceAlt = _color_property("surfaceAlt", changed)
    border = _color_property("border", changed)
    divider = _color_property("divider", changed)
    text = _color_property("text", changed)
    textSecondary = _color_property("textSecondary", changed)
    textTertiary = _color_property("textTertiary", changed)
    accent = _color_property("accent", changed)
    accentText = _color_property("accentText", changed)
    accentSoft = _color_property("accentSoft", changed)
    selected = _color_property("selected", changed)
    hover = _color_property("hover", changed)
    success = _color_property("success", changed)
    successSoft = _color_property("successSoft", changed)
    warning = _color_property("warning", changed)
    warningSoft = _color_property("warningSoft", changed)
    danger = _color_property("danger", changed)
    dangerSoft = _color_property("dangerSoft", changed)
    info = _color_property("info", changed)
    infoSoft = _color_property("infoSoft", changed)
    neutralSoft = _color_property("neutralSoft", changed)

    # -- behaviour --------------------------------------------------------------
    def set_app(self, app) -> None:
        self._app = app
        self._icon_font = icon_font()

    def _build_colors(self) -> None:
        dark = self._theme == "dark"
        accent = self._accent if isinstance(self._accent, str) and len(self._accent) == 7 else DEFAULT_ACCENT
        if dark:
            base = {
                "canvas": "#202020",
                "sidebar": "#1C1C1C",
                "surface": "#2B2B2B",
                "surfaceAlt": "#252525",
                "border": "#3A3A3A",
                "divider": "#343434",
                "text": "#F5F5F5",
                "textSecondary": "#C6C6C6",
                "textTertiary": "#9D9D9D",
                "hover": "#303030",
                "success": "#6CCB5F",
                "successSoft": "#20381F",
                "warning": "#FCE100",
                "warningSoft": "#3B3406",
                "danger": "#FF99A4",
                "dangerSoft": "#442726",
                "info": "#60CDFF",
                "infoSoft": "#173A47",
                "neutralSoft": "#363636",
            }
            tint_amount = 0.24
        else:
            base = {
                "canvas": "#F3F3F3",
                "sidebar": "#F7F8FA",
                "surface": "#FFFFFF",
                "surfaceAlt": "#FAFBFC",
                "border": "#E3E6EB",
                "divider": "#EBEDF0",
                "text": "#1B1F27",
                "textSecondary": "#5B6170",
                "textTertiary": "#8A909C",
                "hover": "#ECEEF3",
                "success": "#0F7B0F",
                "successSoft": "#E6F4E6",
                "warning": "#9D5D00",
                "warningSoft": "#FFF3D3",
                "danger": "#C42B1C",
                "dangerSoft": "#FDE7E9",
                "info": "#005FB8",
                "infoSoft": "#E5F1FB",
                "neutralSoft": "#ECEEF3",
            }
            tint_amount = 0.12
        base["accent"] = accent
        base["accentText"] = "#111111" if _is_light(accent) else "#FFFFFF"
        base["accentSoft"] = _mix(base["surface"], accent, tint_amount)
        base["selected"] = _mix(base["sidebar"], accent, tint_amount + 0.04)
        self._colors = base

    def apply(self, theme: str, accent: str) -> None:
        self._theme = theme if theme in ("light", "dark") else "light"
        self._accent = accent if isinstance(accent, str) and len(accent) == 7 else DEFAULT_ACCENT
        self._build_colors()
        if self._app is not None:
            apply_appearance(self._app, self._theme, self._accent)
        self.changed.emit()
