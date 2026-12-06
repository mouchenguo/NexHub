"""全软件「液态玻璃 / Liquid Glass」光学表面材质引擎。

提供四层光学渲染原语：
1. 环境极光漫射底景（``paint_ambient_backdrop``）
2. 斜向半透磨砂玻璃体 + 顶部弯月面内折射柔光 + 对角线高光折射边 + 镜面高光弧线（``paint_glass_panel``）
3. 自动响应全局材质切换与悬停流光的 ``SurfaceCard`` / ``InsetSurface``
4. 统一带 Windows 11 DWM 原生圆角与极光磨砂底景的 ``GlassDialog`` 基类
"""
from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import QDialog, QWidget
from qfluentwidgets import CardWidget, isDarkTheme

SURFACE_MODES = ("solid", "liquid_glass")
_CURRENT_MODE = "liquid_glass"


class _SurfaceBus(QObject):
    surface_changed = pyqtSignal(str)


_BUS: _SurfaceBus | None = None


def _bus() -> _SurfaceBus:
    global _BUS
    if _BUS is None:
        _BUS = _SurfaceBus()
    return _BUS


def connect_surface_changed(slot) -> None:
    _bus().surface_changed.connect(slot)


def normalize_surface_mode(value: object) -> str:
    text = str(value or "liquid_glass").strip().lower()
    return text if text in SURFACE_MODES else "liquid_glass"


def current_surface_mode() -> str:
    return _CURRENT_MODE


def set_global_surface_mode(mode: str) -> None:
    global _CURRENT_MODE
    normalized = normalize_surface_mode(mode)
    if normalized != _CURRENT_MODE:
        _CURRENT_MODE = normalized
        if _BUS is not None:
            _BUS.surface_changed.emit(normalized)
    else:
        _CURRENT_MODE = normalized


@dataclass(frozen=True)
class SurfaceTokens:
    mode: str
    card_bg: QColor
    card_bg_bottom: QColor
    card_border: QColor
    specular_top: QColor
    inset_bg: QColor
    inset_border: QColor
    blur_radius: int
    backdrop_opacity: float


def surface_tokens(mode: str | None = None, dark: bool | None = None) -> SurfaceTokens:
    is_dark = isDarkTheme() if dark is None else bool(dark)
    normalized = normalize_surface_mode(mode if mode is not None else _CURRENT_MODE)
    if normalized == "liquid_glass":
        if is_dark:
            return SurfaceTokens(
                mode="liquid_glass",
                card_bg=QColor(30, 38, 54, 152),
                card_bg_bottom=QColor(18, 24, 36, 134),
                card_border=QColor(255, 255, 255, 42),
                specular_top=QColor(255, 255, 255, 92),
                inset_bg=QColor(255, 255, 255, 16),
                inset_border=QColor(255, 255, 255, 30),
                blur_radius=28,
                backdrop_opacity=0.72,
            )
        return SurfaceTokens(
            mode="liquid_glass",
            card_bg=QColor(255, 255, 255, 192),
            card_bg_bottom=QColor(242, 247, 255, 168),
            card_border=QColor(255, 255, 255, 225),
            specular_top=QColor(255, 255, 255, 250),
            inset_bg=QColor(15, 23, 42, 11),
            inset_border=QColor(255, 255, 255, 165),
            blur_radius=28,
            backdrop_opacity=0.78,
        )

    if is_dark:
        return SurfaceTokens(
            mode="solid",
            card_bg=QColor(255, 255, 255, 14),
            card_bg_bottom=QColor(255, 255, 255, 10),
            card_border=QColor(255, 255, 255, 22),
            specular_top=QColor(255, 255, 255, 30),
            inset_bg=QColor(255, 255, 255, 11),
            inset_border=QColor(255, 255, 255, 18),
            blur_radius=0,
            backdrop_opacity=1.0,
        )
    return SurfaceTokens(
        mode="solid",
        card_bg=QColor(255, 255, 255, 218),
        card_bg_bottom=QColor(250, 252, 255, 205),
        card_border=QColor(15, 23, 42, 20),
        specular_top=QColor(255, 255, 255, 235),
        inset_bg=QColor(15, 23, 42, 10),
        inset_border=QColor(15, 23, 42, 18),
        blur_radius=0,
        backdrop_opacity=1.0,
    )


def paint_ambient_backdrop(
    painter: QPainter,
    width: int,
    height: int,
    *,
    alpha: int = 255,
    mode: str | None = None,
    dark: bool | None = None,
) -> None:
    """绘制全局极光漫射底景，使上方半透液态玻璃组件产生通透色彩折射。"""
    if width <= 0 or height <= 0:
        return
    is_dark = isDarkTheme() if dark is None else bool(dark)
    normalized = normalize_surface_mode(mode if mode is not None else _CURRENT_MODE)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if normalized != "liquid_glass":
        base = QColor(20, 23, 31, alpha) if is_dark else QColor(243, 246, 251, alpha)
        painter.fillRect(0, 0, width, height, base)
        painter.restore()
        return

    base = QColor(10, 14, 24, alpha) if is_dark else QColor(234, 241, 251, alpha)
    painter.fillRect(0, 0, width, height, base)

    scale = max(0.0, min(1.0, alpha / 255.0))
    blobs = (
        (
            QPointF(width * 0.14, height * 0.12),
            max(width, height) * 0.56,
            QColor(59, 130, 246, int((58 if is_dark else 42) * scale)),
        ),
        (
            QPointF(width * 0.86, height * 0.18),
            max(width, height) * 0.52,
            QColor(139, 92, 246, int((48 if is_dark else 34) * scale)),
        ),
        (
            QPointF(width * 0.52, height * 0.92),
            max(width, height) * 0.58,
            QColor(6, 182, 212, int((36 if is_dark else 28) * scale)),
        ),
        (
            QPointF(width * 0.18, height * 0.82),
            max(width, height) * 0.42,
            QColor(16, 185, 129, int((24 if is_dark else 20) * scale)),
        ),
    )
    for center, radius, color in blobs:
        grad = QRadialGradient(center, max(120.0, radius))
        grad.setColorAt(0.0, color)
        grad.setColorAt(0.55, QColor(color.red(), color.green(), color.blue(), color.alpha() // 3))
        grad.setColorAt(1.0, QColor(color.red(), color.green(), color.blue(), 0))
        painter.fillRect(0, 0, width, height, grad)
    painter.restore()


def paint_glass_panel(
    painter: QPainter,
    rect: QRectF,
    radius: float,
    *,
    kind: str = "card",
    hovered: bool = False,
    selected: bool = False,
    mode: str | None = None,
    dark: bool | None = None,
) -> None:
    """四层液态玻璃渲染：磨砂渐变体 -> 顶部弯月面柔光 -> 对角线折射边 -> 镜面高光弧线。"""
    if rect.width() <= 2 or rect.height() <= 2:
        return
    is_dark = isDarkTheme() if dark is None else bool(dark)
    normalized = normalize_surface_mode(mode if mode is not None else _CURRENT_MODE)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    if normalized != "liquid_glass":
        tokens = surface_tokens("solid", dark=is_dark)
        if kind == "inset":
            painter.setBrush(tokens.inset_bg)
            painter.setPen(QPen(tokens.inset_border, 1.0))
            painter.drawRoundedRect(rect, radius, radius)
        else:
            grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            grad.setColorAt(0.0, tokens.card_bg)
            grad.setColorAt(1.0, tokens.card_bg_bottom)
            painter.setBrush(grad)
            border_pen = QPen(
                QColor("#3b82f6" if is_dark else "#2563eb") if selected else tokens.card_border,
                1.5 if selected else 1.0,
            )
            painter.setPen(border_pen)
            painter.drawRoundedRect(rect, radius, radius)
        painter.restore()
        return

    # 1) 斜向半透磨砂玻璃体
    clip = QPainterPath()
    clip.addRoundedRect(rect, radius, radius)
    painter.setClipPath(clip)

    if kind == "inset":
        if is_dark:
            top_c = QColor(255, 255, 255, 22 if hovered else 15)
            bot_c = QColor(255, 255, 255, 12 if hovered else 8)
        else:
            top_c = QColor(255, 255, 255, 150 if hovered else 120)
            bot_c = QColor(241, 245, 253, 130 if hovered else 100)
    elif selected:
        if is_dark:
            top_c = QColor(59, 130, 246, 56 if hovered else 42)
            bot_c = QColor(30, 41, 59, 165)
        else:
            top_c = QColor(219, 234, 254, 210)
            bot_c = QColor(239, 246, 255, 185)
    else:
        if is_dark:
            top_c = QColor(36, 46, 66, 174 if hovered else 150)
            bot_c = QColor(20, 26, 40, 154 if hovered else 132)
        else:
            top_c = QColor(255, 255, 255, 214 if hovered else 194)
            bot_c = QColor(240, 246, 255, 190 if hovered else 168)

    body_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    body_grad.setColorAt(0.0, top_c)
    body_grad.setColorAt(1.0, bot_c)
    painter.fillRect(rect, body_grad)

    # 2) 顶部弯月面内折射柔光 Sheen
    if kind != "inset":
        sheen_h = min(44.0, rect.height() * 0.42)
        sheen_rect = QRectF(rect.left(), rect.top(), rect.width(), sheen_h)
        sheen = QLinearGradient(sheen_rect.topLeft(), sheen_rect.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, (32 if hovered else 24) if is_dark else 145))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(sheen_rect, sheen)

    painter.setClipping(False)

    # 3) 对角线高光折射边缘 Rim Border
    if selected:
        rim_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        rim_grad.setColorAt(0.0, QColor("#60a5fa"))
        rim_grad.setColorAt(1.0, QColor("#818cf8"))
        painter.setPen(QPen(rim_grad, 1.6))
    else:
        rim_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if is_dark:
            rim_grad.setColorAt(0.0, QColor(255, 255, 255, 115 if hovered else 86))
            rim_grad.setColorAt(0.45, QColor(130, 180, 255, 48))
            rim_grad.setColorAt(1.0, QColor(255, 255, 255, 58))
        else:
            rim_grad.setColorAt(0.0, QColor(255, 255, 255, 250))
            rim_grad.setColorAt(0.5, QColor(148, 163, 184, 72))
            rim_grad.setColorAt(1.0, QColor(255, 255, 255, 210))
        painter.setPen(QPen(rim_grad, 1.15))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(rect, radius, radius)

    # 4) 顶部镜面高光弧线 Specular Crest
    inset = max(12.0, radius)
    if rect.width() > inset * 2 + 12 and kind != "inset":
        y = rect.top() + 1.1
        spec_grad = QLinearGradient(rect.left() + inset, y, rect.right() - inset, y)
        peak = 128 if is_dark else 255
        spec_grad.setColorAt(0.0, QColor(255, 255, 255, 0))
        spec_grad.setColorAt(0.25, QColor(255, 255, 255, peak))
        spec_grad.setColorAt(0.75, QColor(255, 255, 255, peak))
        spec_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setPen(QPen(spec_grad, 1.0))
        painter.drawLine(
            QPointF(rect.left() + inset, y),
            QPointF(rect.right() - inset, y),
        )

    painter.restore()


class SurfaceCard(CardWidget):
    """支持液态玻璃光学材质与悬停折射流光的 Fluent 卡片容器。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        radius: int = 14,
        surface_mode: str | None = None,
    ):
        super().__init__(parent)
        self._surface_mode = normalize_surface_mode(surface_mode) if surface_mode else None
        self._hovered = False
        self.setBorderRadius(radius)
        connect_surface_changed(self._on_surface_changed)

    def _on_surface_changed(self, _mode: str) -> None:
        self.update()

    def set_surface_mode(self, mode: str) -> None:
        self._surface_mode = normalize_surface_mode(mode)
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, e) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        rect = QRectF(0.6, 0.6, self.width() - 1.2, self.height() - 1.2)
        paint_glass_panel(
            painter,
            rect,
            float(self.getBorderRadius()),
            kind="card",
            hovered=self._hovered,
            mode=self._surface_mode,
        )


class InsetSurface(QWidget):
    """卡片内部次级嵌槽容器，统一支持深浅主题与液态玻璃叠层。"""

    def __init__(
        self,
        radius: int = 10,
        parent: QWidget | None = None,
        *,
        surface_mode: str | None = None,
    ):
        super().__init__(parent)
        self._radius = radius
        self._surface_mode = normalize_surface_mode(surface_mode) if surface_mode else None
        connect_surface_changed(self._on_surface_changed)

    def _on_surface_changed(self, _mode: str) -> None:
        self.update()

    def set_surface_mode(self, mode: str) -> None:
        self._surface_mode = normalize_surface_mode(mode)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        paint_glass_panel(
            painter,
            rect,
            float(self._radius),
            kind="inset",
            mode=self._surface_mode,
        )


def apply_dwm_window_hints(widget: QWidget) -> None:
    """在 Windows 11 上开启原生圆角与深色沉浸边框，异常静默忽略。"""
    if sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return
    if not widget.isVisible():
        return
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return
        dwmapi = ctypes.windll.dwmapi
        dark_val = ctypes.c_int(1 if isDarkTheme() else 0)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val))
        corner_pref = ctypes.c_int(2)  # DWMWCP_ROUND
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref))
    except Exception:  # noqa: BLE001 - 兼容 Win10 / 离屏平台
        pass


def glass_control_qss(mode: str | None = None, dark: bool | None = None) -> str:
    """为容器内的输入控件提供磨砂半透与聚焦微光样式。"""
    normalized = normalize_surface_mode(mode if mode is not None else _CURRENT_MODE)
    if normalized != "liquid_glass":
        return ""
    is_dark = isDarkTheme() if dark is None else bool(dark)
    if is_dark:
        bg = "rgba(255, 255, 255, 16)"
        bg_focus = "rgba(255, 255, 255, 24)"
        border = "rgba(255, 255, 255, 34)"
    else:
        bg = "rgba(255, 255, 255, 178)"
        bg_focus = "rgba(255, 255, 255, 232)"
        border = "rgba(15, 23, 42, 28)"
    return (
        f"LineEdit, SearchLineEdit, PasswordLineEdit, ComboBox, SpinBox, PlainTextEdit {{"
        f"background-color: {bg};"
        f"border: 1px solid {border};"
        f"border-radius: 8px;"
        f"}}"
        f"LineEdit:focus, SearchLineEdit:focus, PasswordLineEdit:focus, PlainTextEdit:focus {{"
        f"background-color: {bg_focus};"
        f"border: 1px solid #4f8cff;"
        f"}}"
    )


class GlassDialog(QDialog):
    """统一液态玻璃弹窗基类：极光底景 + DWM 原生圆角 + 玻璃输入控件。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        connect_surface_changed(self._on_surface_changed)

    def _on_surface_changed(self, _mode: str) -> None:
        self._apply_dialog_surface()
        self.update()

    def _apply_dialog_surface(self) -> None:
        apply_dwm_window_hints(self)
        qss = glass_control_qss()
        if qss:
            self.setStyleSheet(qss)
        else:
            self.setStyleSheet("")

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._apply_dialog_surface()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        paint_ambient_backdrop(painter, self.width(), self.height())
        if current_surface_mode() == "liquid_glass":
            rim = QColor(255, 255, 255, 36) if isDarkTheme() else QColor(255, 255, 255, 180)
            painter.setPen(QPen(rim, 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0))


def apply_window_surface(window: QWidget, mode: str = "liquid_glass") -> None:
    """同步全局液态玻璃模式、DWM 窗体圆角与透明页面栈。"""
    normalized = normalize_surface_mode(mode)
    set_global_surface_mode(normalized)
    window.setProperty("nexhubSurfaceMode", normalized)
    apply_dwm_window_hints(window)

    stacked = getattr(window, "stackedWidget", None)
    if stacked is not None:
        stacked.setStyleSheet("QStackedWidget { background: transparent; }")

    window.update()
