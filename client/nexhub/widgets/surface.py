"""全软件「液态玻璃 / Liquid Glass」光学表面材质引擎（GPU GLSL 真折射 + 轻量矢量玻璃）。

提供四层光学渲染原语：
1. 沉静深墨蓝极光底景（``paint_ambient_backdrop``，32px 量化 QPixmap 缓存，<0.2ms）
2. 轻量矢量液态玻璃 + 鼠标跟随镜面高光边（``paint_glass_panel``，零外部依赖）
3. 浮层/弹窗专用 GPU GLSL 物理真折射（``GpuGlassBackdrop``，SDF 倒角 + 斯涅尔折射 + 色散，零 NumPy，硬件不可用自动回退）
4. 统一带 Windows 11 DWM 原生圆角的 ``SurfaceCard`` / ``InsetSurface`` / ``GlassDialog``
"""
from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass

from PyQt6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import QDialog, QWidget
from qfluentwidgets import CardWidget, isDarkTheme

from .gl_glass import GpuGlassBackdrop, gpu_glass_supported

SURFACE_MODES = ("solid", "liquid_glass")
BUTTON_RADIUS_MIN = 4
BUTTON_RADIUS_MAX = 20
_CURRENT_MODE = "liquid_glass"
_BUTTON_RADIUS = 16
_AMBIENT_PIXMAP_CACHE: dict[tuple[int, int, bool, int], QPixmap] = {}
_AMBIENT_IMAGE_CACHE: dict[tuple[int, int, bool], QImage] = {}


def pyglass_available() -> bool:
    """兼容旧接口：现返回 GPU GLSL 液态玻璃是否可用。"""
    return gpu_glass_supported()


def _ambient_backdrop_pixmap(width: int, height: int, dark: bool, alpha: int = 255) -> QPixmap:
    """按 32px 量化尺寸缓存沉静深墨蓝底景 QPixmap，局部重绘 <0.2ms。"""
    qw = max(32, min(((int(width) + 31) // 32) * 32, 2560))
    qh = max(32, min(((int(height) + 31) // 32) * 32, 1600))
    key = (qw, qh, bool(dark), int(alpha))
    cached = _AMBIENT_PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached

    pm = QPixmap(qw, qh)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    # 深色：明显而丝滑的深海钴蓝 -> 午夜紫罗兰 -> 极光青渐变
    # 浅色：通透柔美的晴空蓝 -> 雾感薰衣草 -> 冰川薄荷渐变
    if dark:
        bg_grad = QLinearGradient(0, 0, qw, qh)
        bg_grad.setColorAt(0.0, QColor(11, 20, 46, alpha))
        bg_grad.setColorAt(0.38, QColor(18, 22, 54, alpha))
        bg_grad.setColorAt(0.72, QColor(24, 18, 52, alpha))
        bg_grad.setColorAt(1.0, QColor(10, 32, 54, alpha))
        p.fillRect(0, 0, qw, qh, bg_grad)
    else:
        bg_grad = QLinearGradient(0, 0, qw, qh)
        bg_grad.setColorAt(0.0, QColor(176, 212, 252, alpha))
        bg_grad.setColorAt(0.36, QColor(216, 224, 254, alpha))
        bg_grad.setColorAt(0.68, QColor(232, 214, 252, alpha))
        bg_grad.setColorAt(1.0, QColor(176, 232, 248, alpha))
        p.fillRect(0, 0, qw, qh, bg_grad)

    scale = max(0.0, min(1.0, alpha / 255.0))
    blobs = (
        (
            QPointF(qw * 0.10, qh * 0.10),
            max(qw, qh) * 0.56,
            QColor(59, 130, 246, int((92 if dark else 124) * scale)),
        ),
        (
            QPointF(qw * 0.88, qh * 0.16),
            max(qw, qh) * 0.54,
            QColor(139, 92, 246, int((86 if dark else 116) * scale)),
        ),
        (
            QPointF(qw * 0.78, qh * 0.90),
            max(qw, qh) * 0.54,
            QColor(14, 165, 233, int((78 if dark else 116) * scale)),
        ),
        (
            QPointF(qw * 0.20, qh * 0.88),
            max(qw, qh) * 0.46,
            QColor(168, 85, 247, int((46 if dark else 82) * scale)),
        ),
    )
    for center, radius, color in blobs:
        grad = QRadialGradient(center, max(120.0, radius))
        grad.setColorAt(0.0, color)
        grad.setColorAt(0.55, QColor(color.red(), color.green(), color.blue(), color.alpha() // 3))
        grad.setColorAt(1.0, QColor(color.red(), color.green(), color.blue(), 0))
        p.fillRect(0, 0, qw, qh, grad)
    p.end()

    if len(_AMBIENT_PIXMAP_CACHE) >= 6:
        _AMBIENT_PIXMAP_CACHE.pop(next(iter(_AMBIENT_PIXMAP_CACHE)))
    _AMBIENT_PIXMAP_CACHE[key] = pm
    return pm


def _ambient_backdrop_image(width: int, height: int, dark: bool) -> QImage:
    """缓存环境底景 QImage，供 GPU GLSL 着色器纹理上传复用（零 NumPy）。"""
    qw = max(64, min(((int(width) + 31) // 32) * 32, 1920))
    qh = max(64, min(((int(height) + 31) // 32) * 32, 1200))
    key = (qw, qh, bool(dark))
    cached = _AMBIENT_IMAGE_CACHE.get(key)
    if cached is not None:
        return cached
    img = _ambient_backdrop_pixmap(qw, qh, dark, alpha=255).toImage().convertToFormat(
        QImage.Format.Format_RGBA8888
    )
    if len(_AMBIENT_IMAGE_CACHE) >= 4:
        _AMBIENT_IMAGE_CACHE.pop(next(iter(_AMBIENT_IMAGE_CACHE)))
    _AMBIENT_IMAGE_CACHE[key] = img
    return img


def capture_widget_backdrop(
    widget: QWidget | None,
    *,
    scrim_alpha: int = 104,
    dark: bool | None = None,
) -> QImage | None:
    """捕获宿主窗口当前画面为 QImage 并叠加轻底罩，供 GPU GLSL 浮层实时真折射。"""
    if widget is None:
        return None
    w, h = widget.width(), widget.height()
    if w < 32 or h < 32:
        return None
    try:
        pm = widget.grab()
        if pm.isNull():
            return None
        dpr = max(1.0, float(pm.devicePixelRatio()))
        img = pm.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        img.setDevicePixelRatio(dpr)
        if scrim_alpha > 0:
            p = QPainter(img)
            paint_ambient_backdrop(
                p,
                int(round(img.width() / dpr)),
                int(round(img.height() / dpr)),
                alpha=scrim_alpha,
                mode="liquid_glass",
                dark=isDarkTheme() if dark is None else bool(dark),
            )
            p.end()
        return img
    except Exception:  # noqa: BLE001 - 离屏或窗口未就绪时自动降级
        return None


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


def normalize_button_radius(value: object) -> int:
    try:
        num = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        num = 16
    return max(BUTTON_RADIUS_MIN, min(BUTTON_RADIUS_MAX, num))


def current_button_radius() -> int:
    return _BUTTON_RADIUS


def set_global_button_radius(radius: int) -> None:
    global _BUTTON_RADIUS
    normalized = normalize_button_radius(radius)
    if normalized != _BUTTON_RADIUS:
        _BUTTON_RADIUS = normalized
        if _BUS is not None:
            _BUS.surface_changed.emit(_CURRENT_MODE)
    else:
        _BUTTON_RADIUS = normalized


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
                card_bg=QColor(22, 30, 46, 188),
                card_bg_bottom=QColor(16, 22, 35, 174),
                card_border=QColor(255, 255, 255, 24),
                specular_top=QColor(255, 255, 255, 76),
                inset_bg=QColor(12, 18, 30, 152),
                inset_border=QColor(255, 255, 255, 20),
                blur_radius=24,
                backdrop_opacity=0.76,
            )
        return SurfaceTokens(
            mode="liquid_glass",
            card_bg=QColor(255, 255, 255, 210),
            card_bg_bottom=QColor(246, 249, 255, 192),
            card_border=QColor(15, 23, 42, 22),
            specular_top=QColor(255, 255, 255, 245),
            inset_bg=QColor(15, 23, 42, 10),
            inset_border=QColor(15, 23, 42, 18),
            blur_radius=24,
            backdrop_opacity=0.82,
        )

    if is_dark:
        return SurfaceTokens(
            mode="solid",
            card_bg=QColor(19, 26, 39, 255),
            card_bg_bottom=QColor(19, 26, 39, 255),
            card_border=QColor(255, 255, 255, 22),
            specular_top=QColor(255, 255, 255, 28),
            inset_bg=QColor(14, 20, 32, 255),
            inset_border=QColor(255, 255, 255, 18),
            blur_radius=0,
            backdrop_opacity=1.0,
        )
    return SurfaceTokens(
        mode="solid",
        card_bg=QColor(255, 255, 255, 244),
        card_bg_bottom=QColor(250, 252, 255, 244),
        card_border=QColor(15, 23, 42, 20),
        specular_top=QColor(255, 255, 255, 235),
        inset_bg=QColor(241, 245, 252, 255),
        inset_border=QColor(15, 23, 42, 16),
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
    """绘制全局沉静极光底景（带 QPixmap 缓存，局部重绘 <0.2ms）。"""
    if width <= 0 or height <= 0:
        return
    is_dark = isDarkTheme() if dark is None else bool(dark)
    normalized = normalize_surface_mode(mode if mode is not None else _CURRENT_MODE)

    painter.save()
    if normalized != "liquid_glass":
        base = QColor(11, 15, 23, alpha) if is_dark else QColor(241, 245, 251, alpha)
        painter.fillRect(0, 0, width, height, base)
        painter.restore()
        return

    pm = _ambient_backdrop_pixmap(width, height, is_dark, alpha)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.drawPixmap(QRectF(0.0, 0.0, float(width), float(height)), pm, QRectF(pm.rect()))
    painter.restore()


def paint_glass_panel(
    painter: QPainter,
    rect: QRectF,
    radius: float,
    *,
    kind: str = "card",
    hovered: bool = False,
    selected: bool = False,
    mouse_pos: QPointF | None = None,
    mode: str | None = None,
    dark: bool | None = None,
) -> None:
    """四层矢量液态玻璃：深墨蓝磨砂体 -> 弯月面柔光 -> 1px 发丝折射边（支持鼠标跟随流光）-> 顶部镜面线。"""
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
            bg = QColor(25, 34, 51, 255) if (hovered and is_dark) else tokens.card_bg
            painter.setBrush(bg)
            border_pen = QPen(
                QColor("#4f8cff") if selected else tokens.card_border,
                1.4 if selected else 1.0,
            )
            painter.setPen(border_pen)
            painter.drawRoundedRect(rect, radius, radius)
        painter.restore()
        return

    # 0) 轻量化半透卡片面板（把视觉重心与高强度光学折射集中留给按键与导航胶囊）
    body_rect = rect
    if kind != "inset" and not is_dark and rect.width() > 24 and rect.height() > 24:
        body_rect = rect.adjusted(1.0, 0.5, -1.0, -2.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(22, 46, 92, 12))
        painter.drawRoundedRect(body_rect.translated(0.0, 2.0), radius, radius)

    # 1) 清爽半透底面
    clip = QPainterPath()
    clip.addRoundedRect(body_rect, radius, radius)
    painter.setClipPath(clip)

    if kind == "inset":
        if is_dark:
            body_grad = QLinearGradient(body_rect.topLeft(), body_rect.bottomRight())
            body_grad.setColorAt(0.0, QColor(10, 16, 28, 142 if hovered else 120))
            body_grad.setColorAt(1.0, QColor(8, 13, 24, 130 if hovered else 110))
        else:
            body_grad = QLinearGradient(body_rect.topLeft(), body_rect.bottomLeft())
            body_grad.setColorAt(0.0, QColor(246, 250, 255, 146 if hovered else 124))
            body_grad.setColorAt(1.0, QColor(255, 255, 255, 168 if hovered else 144))
    elif selected:
        if is_dark:
            body_grad = QLinearGradient(body_rect.topLeft(), body_rect.bottomRight())
            body_grad.setColorAt(0.0, QColor(45, 86, 168, 60 if hovered else 46))
            body_grad.setColorAt(1.0, QColor(16, 24, 42, 162))
        else:
            body_grad = QLinearGradient(body_rect.topLeft(), body_rect.bottomRight())
            body_grad.setColorAt(0.0, QColor(226, 240, 255, 182))
            body_grad.setColorAt(1.0, QColor(246, 250, 255, 160))
    else:
        if is_dark:
            body_grad = QLinearGradient(body_rect.topLeft(), body_rect.bottomRight())
            body_grad.setColorAt(0.0, QColor(18, 25, 42, 152 if hovered else 138))
            body_grad.setColorAt(1.0, QColor(12, 18, 32, 140 if hovered else 126))
        else:
            body_grad = QLinearGradient(body_rect.topLeft(), body_rect.bottomLeft())
            body_grad.setColorAt(0.0, QColor(255, 255, 255, 174 if hovered else 156))
            body_grad.setColorAt(1.0, QColor(246, 250, 255, 150 if hovered else 134))

    painter.fillRect(body_rect, body_grad)
    painter.setClipping(False)

    # 2) 克制 1px 发丝边界
    if selected:
        painter.setPen(QPen(QColor("#4f8cff"), 1.4))
    elif is_dark:
        painter.setPen(QPen(QColor(255, 255, 255, 30 if kind != "inset" else 20), 1.0))
    else:
        painter.setPen(QPen(QColor(255, 255, 255, 225) if kind != "inset" else QColor(24, 48, 92, 24), 1.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(body_rect, radius, radius)

    if not is_dark and kind != "inset" and not selected:
        painter.setPen(QPen(QColor(24, 48, 92, 22), 1.0))
        painter.drawRoundedRect(body_rect.adjusted(-0.5, -0.5, 0.5, 0.5), radius + 0.4, radius + 0.4)

    painter.restore()


class SurfaceCard(CardWidget):
    """支持液态玻璃光学材质（浮层可选 GPU GLSL 真折射）与鼠标跟随流光的卡片容器。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        radius: int = 14,
        surface_mode: str | None = None,
        refractive: bool = False,
        glass_thickness: float = 0.44,
        glass_frost: float = 0.28,
        glass_shadow: bool = False,
    ):
        super().__init__(parent)
        self._surface_mode = normalize_surface_mode(surface_mode) if surface_mode else None
        self._hovered = False
        self._mouse_pos: QPointF | None = None
        self._refractive = bool(refractive)
        self._custom_backdrop: QImage | None = None
        self._custom_backdrop_origin = QPoint(0, 0)
        self._gl_layer: GpuGlassBackdrop | None = None
        if self._refractive and gpu_glass_supported():
            self._gl_layer = GpuGlassBackdrop(self, radius=float(radius))
            self._gl_layer.lower()
            self._gl_layer.hide()
        self.setMouseTracking(True)
        self.setBorderRadius(radius)
        connect_surface_changed(self._on_surface_changed)

    def _sync_gl_layer(self) -> None:
        if self._gl_layer is None:
            return
        mode = self._surface_mode if self._surface_mode is not None else _CURRENT_MODE
        if mode != "liquid_glass" or not gpu_glass_supported():
            self._gl_layer.hide()
            return
        self._gl_layer.setGeometry(self.rect())
        self._gl_layer.lower()
        dark = isDarkTheme()
        win = self.window()
        if self._custom_backdrop is not None:
            origin = self.mapTo(win, QPoint(0, 0)) - self._custom_backdrop_origin if win is not None else QPoint(0, 0)
            self._gl_layer.set_backdrop_image(self._custom_backdrop, origin)
        else:
            bw = win.width() if win is not None else max(self.width(), 640)
            bh = win.height() if win is not None else max(self.height(), 480)
            origin = self.mapTo(win, QPoint(0, 0)) if win is not None else QPoint(0, 0)
            self._gl_layer.set_backdrop_image(_ambient_backdrop_image(bw, bh, dark), origin)
        m_norm = QPointF(
            (self._mouse_pos.x() / max(1.0, float(self.width()))) if self._mouse_pos is not None else 0.5,
            (self._mouse_pos.y() / max(1.0, float(self.height()))) if self._mouse_pos is not None else 0.2,
        )
        self._gl_layer.set_params(
            radius=float(self.getBorderRadius()),
            dark=dark,
            hovered=self._hovered,
            mouse_norm=m_norm,
        )
        if not self._gl_layer.isVisible() and not self._gl_layer._failed:
            self._gl_layer.show()
            self._gl_layer.lower()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_gl_layer()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._sync_gl_layer()

    def _on_surface_changed(self, _mode: str) -> None:
        self._sync_gl_layer()
        self.update()

    def set_surface_mode(self, mode: str) -> None:
        self._surface_mode = normalize_surface_mode(mode)
        self._sync_gl_layer()
        self.update()

    def set_custom_backdrop(self, backdrop: QImage | None, origin: QPoint | None = None) -> None:
        """为浮层玻璃卡片注入宿主窗口 QImage 快照，供 GPU GLSL 实时真折射。"""
        self._custom_backdrop = backdrop if isinstance(backdrop, QImage) else None
        self._custom_backdrop_origin = origin if origin is not None else QPoint(0, 0)
        self._sync_gl_layer()
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        if self._gl_layer is not None and self._gl_layer.is_ready:
            self._gl_layer.set_params(hovered=True)
        self.update()
        super().enterEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        pos = event.position()
        self._mouse_pos = pos
        if self._gl_layer is not None and self._gl_layer.is_ready:
            self._gl_layer.set_params(
                hovered=True,
                mouse_norm=QPointF(
                    pos.x() / max(1.0, float(self.width())),
                    pos.y() / max(1.0, float(self.height())),
                ),
            )
        else:
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        self._mouse_pos = None
        if self._gl_layer is not None and self._gl_layer.is_ready:
            self._gl_layer.set_params(hovered=False)
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        if self._gl_layer is not None and self._gl_layer.is_ready:
            return
        painter = QPainter(self)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        paint_glass_panel(
            painter,
            rect,
            float(self.getBorderRadius()),
            kind="card",
            hovered=self._hovered,
            mouse_pos=self._mouse_pos,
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
        bg = "rgba(14, 20, 32, 180)"
        bg_focus = "rgba(20, 29, 46, 215)"
        border = "rgba(255, 255, 255, 26)"
    else:
        bg = "rgba(255, 255, 255, 195)"
        bg_focus = "rgba(255, 255, 255, 240)"
        border = "rgba(15, 23, 42, 24)"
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
        f"SegmentedItem[isSelected=false]:hover, SegmentedToolItem[isSelected=false]:hover {{"
        f"background-color: {'rgba(255, 255, 255, 14)' if is_dark else 'rgba(255, 255, 255, 76)'};"
        f"border-radius: {_BUTTON_RADIUS}px;"
        f"}}"
    )


class GlassDialog(QDialog):
    """统一液态玻璃弹窗基类：GPU GLSL 折射（硬件可用时）+ DWM 原生圆角 + 玻璃输入控件。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._gl_layer: GpuGlassBackdrop | None = None
        if gpu_glass_supported():
            self._gl_layer = GpuGlassBackdrop(self, radius=14.0)
            self._gl_layer.lower()
            self._gl_layer.hide()
        connect_surface_changed(self._on_surface_changed)

    def _sync_gl_layer(self) -> None:
        if self._gl_layer is None:
            return
        if current_surface_mode() != "liquid_glass" or not gpu_glass_supported():
            self._gl_layer.hide()
            return
        self._gl_layer.setGeometry(self.rect())
        self._gl_layer.lower()
        dark = isDarkTheme()
        # 优先捕获宿主主窗口真实画面供弹窗 GPU 真折射，找不到宿主时回退环境极光底景
        host = self.parentWidget().window() if self.parentWidget() is not None else None
        captured = capture_widget_backdrop(host, scrim_alpha=0) if (host is not None and host is not self and host.isVisible()) else None
        if captured is not None and host is not None:
            origin = self.mapToGlobal(QPoint(0, 0)) - host.mapToGlobal(QPoint(0, 0))
            self._gl_layer.set_backdrop_image(captured, origin)
        else:
            self._gl_layer.set_backdrop_image(
                _ambient_backdrop_image(max(self.width(), 320), max(self.height(), 240), dark),
                QPoint(0, 0),
            )
        self._gl_layer.set_params(radius=14.0, dark=dark)
        if not self._gl_layer.isVisible() and not self._gl_layer._failed:
            self._gl_layer.show()
            self._gl_layer.lower()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_gl_layer()

    def _on_surface_changed(self, _mode: str) -> None:
        self._apply_dialog_surface()
        self._sync_gl_layer()
        self.update()

    def _apply_dialog_surface(self) -> None:
        apply_dwm_window_hints(self)
        qss = glass_control_qss()
        self.setStyleSheet(qss if qss else "")

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._apply_dialog_surface()
        self._sync_gl_layer()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        if self._gl_layer is not None and self._gl_layer.is_ready:
            return
        painter = QPainter(self)
        w, h = self.width(), self.height()
        paint_ambient_backdrop(painter, w, h)
        if current_surface_mode() == "liquid_glass":
            paint_glass_panel(
                painter,
                QRectF(0.5, 0.5, w - 1.0, h - 1.0),
                12.0,
                kind="card",
            )


def apply_window_surface(window: QWidget | None, mode: str) -> None:
    """应用全局表面模式（liquid_glass / solid）并刷新主窗口与 DWM 属性。"""
    normalized = normalize_surface_mode(mode)
    set_global_surface_mode(normalized)
    if window is None:
        return
    apply_dwm_window_hints(window)
    window.update()


def paint_liquid_glass_button(
    painter: QPainter,
    rect: QRectF,
    *,
    variant: str = "secondary",
    tint: QColor | None = None,
    radius: float | None = None,
    hovered: bool = False,
    pressed: bool = False,
    enabled: bool = True,
    mouse_pos: QPointF | None = None,
    dark: bool | None = None,
) -> QRectF:
    """克制精雕薄晶液态玻璃按键/胶囊渲染（参考薄壁镜面高光胶囊，零塑料感）。

    variant:
        - "primary": 通透蓝宝石晶透主按钮
        - "tinted": 语义色晶透按钮/状态胶囊
        - "secondary": 透明薄晶按键（背景渐变自然透出 + 定向发丝镜面高光边）
        - "capsule": 分段切换选中薄晶胶囊
        - "ghost": 静息极轻轮廓，悬停浮现薄晶玻璃
        - "nav_active": 侧栏当前选中薄晶胶囊
        - "nav_hover": 侧栏悬停薄晶胶囊
    """
    if rect.width() <= 4 or rect.height() <= 4:
        return rect
    is_dark = isDarkTheme() if dark is None else bool(dark)

    pad_x = 1.4 if pressed else 0.8
    pad_top = 1.4 if pressed else 0.8
    pad_bot = 1.4 if pressed else 2.0
    body = QRectF(
        rect.left() + pad_x,
        rect.top() + pad_top,
        max(4.0, rect.width() - pad_x * 2),
        max(4.0, rect.height() - pad_top - pad_bot),
    )
    r = min(
        body.height() * 0.5,
        float(radius) if radius is not None else float(_BUTTON_RADIUS),
    )

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if not enabled:
        painter.setOpacity(0.42)

    # ghost 静息态仅保留极轻发丝轮廓；悬停/按下浮现完整薄晶玻璃
    if variant == "ghost" and not hovered and not pressed:
        if is_dark:
            painter.setBrush(QColor(255, 255, 255, 7))
            painter.setPen(QPen(QColor(255, 255, 255, 22), 0.9))
        else:
            painter.setBrush(QColor(255, 255, 255, 68))
            painter.setPen(QPen(QColor(255, 255, 255, 165), 0.9))
        painter.drawRoundedRect(body, r, r)
        if not is_dark:
            painter.setPen(QPen(QColor(26, 56, 108, 22), 0.8))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(body.adjusted(-0.4, -0.4, 0.4, 0.4), r + 0.3, r + 0.3)
        painter.restore()
        return body

    is_primary = variant == "primary"
    is_tinted = variant == "tinted" and tint is not None
    base_tint = QColor("#4f8cff") if is_primary else (QColor(tint) if is_tinted else None)

    # 1) 克制微浮接触影（把薄玻璃从底景轻轻托起，不糊脏）
    if not pressed:
        if base_tint is not None and (is_primary or not is_dark):
            sh = QColor(base_tint)
            sh.setAlpha(44 if not is_dark else 52)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(sh)
            painter.drawRoundedRect(body.translated(0.0, 1.8), r, r)
        else:
            sc = QColor(24, 52, 104, 24) if not is_dark else QColor(0, 0, 0, 56)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(sc)
            painter.drawRoundedRect(body.translated(0.0, 1.6), r, r)

    # 2) 清澈薄晶玻璃体（让背后彩色渐变自然透出）
    clip = QPainterPath()
    clip.addRoundedRect(body, r, r)
    painter.setClipPath(clip)

    body_grad = QLinearGradient(body.topLeft(), body.bottomLeft())
    if is_primary:
        if is_dark:
            body_grad.setColorAt(0.0, QColor(92, 152, 255, 212 if hovered else 192))
            body_grad.setColorAt(0.5, QColor(56, 118, 242, 190 if hovered else 172))
            body_grad.setColorAt(1.0, QColor(72, 134, 250, 204 if hovered else 184))
        else:
            body_grad.setColorAt(0.0, QColor(76, 140, 254, 224 if hovered else 208))
            body_grad.setColorAt(0.5, QColor(48, 114, 240, 206 if hovered else 192))
            body_grad.setColorAt(1.0, QColor(64, 130, 248, 216 if hovered else 202))
    elif is_tinted and base_tint is not None:
        c_top = base_tint.lighter(114)
        c_mid = QColor(base_tint)
        c_bot = base_tint.lighter(108)
        a_top = (206 if hovered else 190) if not is_dark else (64 if hovered else 48)
        a_mid = (188 if hovered else 172) if not is_dark else (46 if hovered else 34)
        c_top.setAlpha(a_top)
        c_mid.setAlpha(a_mid)
        c_bot.setAlpha(a_top)
        body_grad.setColorAt(0.0, c_top)
        body_grad.setColorAt(0.5, c_mid)
        body_grad.setColorAt(1.0, c_bot)
    elif variant in ("capsule", "nav_active"):
        if is_dark:
            # 参考薄壁烟晶胶囊：极低浊度透底 + 轻暗基底衬托高亮边缘
            painter.fillRect(body, QColor(10, 14, 24, 108 if hovered else 92))
            body_grad.setColorAt(0.0, QColor(255, 255, 255, 32 if hovered else 24))
            body_grad.setColorAt(0.5, QColor(255, 255, 255, 12 if hovered else 9))
            body_grad.setColorAt(1.0, QColor(255, 255, 255, 22 if hovered else 16))
        else:
            body_grad.setColorAt(0.0, QColor(255, 255, 255, 198 if hovered else 180))
            body_grad.setColorAt(0.5, QColor(255, 255, 255, 128 if hovered else 108))
            body_grad.setColorAt(1.0, QColor(255, 255, 255, 168 if hovered else 150))
    elif variant == "nav_hover":
        if is_dark:
            body_grad.setColorAt(0.0, QColor(255, 255, 255, 20))
            body_grad.setColorAt(0.5, QColor(255, 255, 255, 9))
            body_grad.setColorAt(1.0, QColor(255, 255, 255, 14))
        else:
            body_grad.setColorAt(0.0, QColor(255, 255, 255, 142))
            body_grad.setColorAt(0.5, QColor(255, 255, 255, 86))
            body_grad.setColorAt(1.0, QColor(255, 255, 255, 118))
    else:
        # secondary / hovered ghost：通透薄晶按钮
        if is_dark:
            painter.fillRect(body, QColor(12, 17, 30, 96 if hovered else 82))
            body_grad.setColorAt(0.0, QColor(255, 255, 255, 34 if hovered else 22))
            body_grad.setColorAt(0.5, QColor(255, 255, 255, 14 if hovered else 9))
            body_grad.setColorAt(1.0, QColor(255, 255, 255, 22 if hovered else 15))
        else:
            body_grad.setColorAt(0.0, QColor(255, 255, 255, 188 if hovered else 164))
            body_grad.setColorAt(0.5, QColor(255, 255, 255, 118 if hovered else 96))
            body_grad.setColorAt(1.0, QColor(255, 255, 255, 158 if hovered else 136))

    painter.fillRect(body, body_grad)

    # 3) 柔顺无接缝顶部薄面反光（绝不画硬边乳白圆斑）
    sheen = QLinearGradient(body.topLeft(), QPointF(body.left(), body.top() + body.height() * 0.44))
    if is_primary:
        sheen_a = 78 if hovered else 64
    elif is_dark:
        sheen_a = 32 if hovered else 22
    else:
        sheen_a = 120 if hovered else 96
    sheen.setColorAt(0.0, QColor(255, 255, 255, sheen_a))
    sheen.setColorAt(0.55, QColor(255, 255, 255, sheen_a // 4))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    painter.fillRect(body, sheen)

    # 4) 轻柔鼠标跟随流光
    if hovered and mouse_pos is not None:
        glow = QRadialGradient(mouse_pos, max(body.width(), body.height()) * 0.58)
        glow_a = 48 if (is_primary or not is_dark) else 34
        glow.setColorAt(0.0, QColor(255, 255, 255, glow_a))
        glow.setColorAt(0.6, QColor(255, 255, 255, glow_a // 4))
        glow.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(body, glow)

    painter.setClipping(False)

    # 5) 核心特征：单层精雕定向镜面玻璃发丝边（上亮 -> 侧淡 -> 下微反光，与参考胶囊一致）
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if not is_dark and not is_primary and not is_tinted:
        # 浅色底景上先铺一层 0.9px 极淡冷色外发丝，让纯白高光边在浅色卡片内同样锐利
        painter.setPen(QPen(QColor(24, 54, 108, 52 if hovered else 40), 0.9))
        painter.drawRoundedRect(body.adjusted(-0.4, -0.4, 0.4, 0.4), r + 0.35, r + 0.35)

    if hovered and mouse_pos is not None:
        rim = QRadialGradient(mouse_pos, max(body.width(), body.height()) * 0.70)
        rim.setColorAt(0.0, QColor(255, 255, 255, 245 if not is_dark else 205))
        rim.setColorAt(0.5, QColor(255, 255, 255, 165 if not is_dark else 108))
        rim.setColorAt(1.0, QColor(255, 255, 255, 92 if not is_dark else 48))
    else:
        rim = QLinearGradient(body.topLeft(), body.bottomRight())
        if is_primary:
            rim.setColorAt(0.0, QColor(255, 255, 255, 190))
            rim.setColorAt(0.45, QColor(255, 255, 255, 62))
            rim.setColorAt(1.0, QColor(255, 255, 255, 138))
        elif is_tinted and base_tint is not None and is_dark:
            c_hi = base_tint.lighter(145)
            c_mid = QColor(base_tint)
            c_hi.setAlpha(182)
            c_mid.setAlpha(68)
            rim.setColorAt(0.0, c_hi)
            rim.setColorAt(0.5, c_mid)
            rim.setColorAt(1.0, c_hi)
        elif not is_dark:
            rim.setColorAt(0.0, QColor(255, 255, 255, 248))
            rim.setColorAt(0.46, QColor(255, 255, 255, 118))
            rim.setColorAt(1.0, QColor(255, 255, 255, 212))
        else:
            top_a = 172 if variant in ("capsule", "nav_active") else (148 if hovered else 118)
            mid_a = 52 if variant in ("capsule", "nav_active") else (46 if hovered else 36)
            bot_a = 114 if variant in ("capsule", "nav_active") else (96 if hovered else 74)
            rim.setColorAt(0.0, QColor(255, 255, 255, top_a))
            rim.setColorAt(0.48, QColor(255, 255, 255, mid_a))
            rim.setColorAt(1.0, QColor(255, 255, 255, bot_a))

    painter.setPen(QPen(rim, 1.1))
    painter.drawRoundedRect(body, r, r)

    painter.restore()
    return body
