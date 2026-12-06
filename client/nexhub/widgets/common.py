"""Fluent 通用组件与小型布局助手。"""
from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon as FIF,
    IconWidget,
    MessageBox,
    PillPushButton,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TitleLabel,
    TransparentPushButton,
    TransparentToolButton,
    isDarkTheme,
)

from .surface import (
    InsetSurface,
    SurfaceCard,
    connect_surface_changed,
    current_surface_mode,
    paint_glass_panel,
)


def icon_widget(icon: FIF, size: int = 28) -> IconWidget:
    widget = IconWidget()
    widget.setIcon(icon)
    widget.setFixedSize(size, size)
    return widget


class _AccentIconBadge(QWidget):
    """带柔和彩色圆角底座的矢量图标徽章，自动适配深浅主题。"""

    def __init__(
        self,
        icon: FIF,
        color: str = "#4f8cff",
        size: int = 38,
        icon_size: int = 18,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._icon = icon
        self._color = QColor(color)
        self._size = max(20, int(size))
        self._icon_size = max(12, int(icon_size))
        self.setFixedSize(self._size, self._size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_icon(self, icon: FIF, color: str | None = None) -> None:
        self._icon = icon
        if color is not None:
            self._color = QColor(color)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        bg = QColor(self._color)
        bg.setAlpha(42 if dark else 28)
        border = QColor(self._color)
        border.setAlpha(64)
        radius = min(12.0, self._size * 0.30)
        rect = QRectF(0.5, 0.5, self._size - 1.0, self._size - 1.0)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, radius, radius)

        icon_color = self._color.lighter(118) if dark else self._color.darker(108)
        offset = (self._size - self._icon_size) / 2.0
        icon_rect = QRectF(offset, offset, self._icon_size, self._icon_size)
        self._icon.render(painter, icon_rect, fill=icon_color.name())


def accent_icon_badge(
    icon: FIF,
    color: str = "#4f8cff",
    size: int = 38,
    icon_size: int = 18,
) -> QWidget:
    """创建带柔和彩色底色的 Fluent 图标徽章。"""
    return _AccentIconBadge(icon, color=color, size=size, icon_size=icon_size)


def build_default_avatar(name: str, size: int = 128) -> QPixmap:
    """绘制透明底抗锯齿圆形渐变首字母头像。"""
    dim = max(32, int(size))
    pixmap = QPixmap(dim, dim)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    grad = QLinearGradient(0, 0, dim, dim)
    grad.setColorAt(0.0, QColor("#4f8cff"))
    grad.setColorAt(1.0, QColor("#7c5cff"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(grad)
    margin = max(1.0, dim * 0.02)
    painter.drawEllipse(QRectF(margin, margin, dim - margin * 2, dim - margin * 2))

    cleaned = (name or "").strip()
    initial = cleaned[:1].upper() if cleaned else "N"
    font = QFont(painter.font())
    font.setPixelSize(max(12, int(dim * 0.40)))
    font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(font)
    painter.setPen(QColor("#ffffff"))
    painter.drawText(
        QRectF(0, 0, dim, dim),
        Qt.AlignmentFlag.AlignCenter,
        initial,
    )
    painter.end()
    return pixmap


_PILL_TONES = {
    "success": ("#3fb950", "#1a7f37"),
    "accent": ("#60a5fa", "#2563eb"),
    "warning": ("#d29922", "#9a6700"),
    "danger": ("#f85149", "#cf222e"),
}


class StatusPill(PillPushButton):
    """只用于展示或轻交互的状态胶囊，支持语义色调。"""

    def __init__(
        self,
        text: str,
        icon: FIF | None = None,
        tone: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._tone = ""
        if icon is not None:
            self.setIcon(icon)
        self.setText(text)
        self.setCheckable(False)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set_tone(tone)
        connect_surface_changed(lambda _m: self.update())

    def set_tone(self, tone: str) -> None:
        self._tone = tone if tone in _PILL_TONES else ""
        self.update()

    def paintEvent(self, e) -> None:  # noqa: N802 - Qt 命名
        glass = current_surface_mode() == "liquid_glass"
        if not self._tone and not glass:
            super().paintEvent(e)
            return

        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        dark = isDarkTheme()
        rect = QRectF(self.rect().adjusted(1, 1, -1, -1))
        r = rect.height() / 2.0
        if self._tone:
            dark_hex, light_hex = _PILL_TONES[self._tone]
            base = QColor(dark_hex if dark else light_hex)
            bg = QColor(base)
            alpha = (54 if glass else 40) if dark else (34 if glass else 26)
            if getattr(self, "isHover", False):
                alpha += 16
            bg.setAlpha(alpha)
            border = QColor(base)
            border.setAlpha((118 if glass else 88) if dark else (92 if glass else 70))
            painter.setPen(QPen(border, 1.0))
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, r, r)
            if glass:
                painter.setPen(QPen(QColor(255, 255, 255, 58 if dark else 150), 1.0))
                painter.drawLine(int(r), 1, int(self.width() - r), 1)
        else:
            base = QColor("#e2e8f0" if dark else "#334155")
            paint_glass_panel(
                painter,
                rect,
                r,
                kind="inset",
                hovered=bool(getattr(self, "isHover", False)),
            )

        raw_icon = getattr(self, "_icon", None)
        has_icon = raw_icon is not None and not self.icon().isNull()
        w, h = self.width(), self.height()
        painter.setFont(self.font())
        painter.setPen(base)
        if has_icon:
            icon_rect = QRectF(11.0, (h - 15.0) / 2.0, 15.0, 15.0)
            if hasattr(raw_icon, "render"):
                raw_icon.render(painter, icon_rect, fill=base.name())
            else:
                self._drawIcon(raw_icon, painter, icon_rect)
            text_rect = QRectF(32.0, 0.0, max(0.0, w - 43.0), float(h))
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self.text(),
            )
        else:
            painter.drawText(
                QRectF(0.0, 0.0, float(w), float(h)),
                Qt.AlignmentFlag.AlignCenter,
                self.text(),
            )


def status_pill(
    text: str, icon: FIF | None = None, tone: str = ""
) -> StatusPill:
    """只用于展示的状态胶囊，不参与切换。"""
    return StatusPill(text, icon=icon, tone=tone)


def latency_text(value) -> tuple[str, QColor]:
    """节点延迟文本与颜色，与插件内保持一致（绿/蓝/黄/红）。"""
    if value is None or value == "":
        return "未测", QColor("#8b949e")
    try:
        latency = int(value)
    except (TypeError, ValueError):
        return "未测", QColor("#8b949e")
    if latency < 0:
        return "超时", QColor("#f85149")
    if latency < 250:
        return f"{latency} ms", QColor("#3fb950")
    if latency < 400:
        return f"{latency} ms", QColor("#58a6ff")
    return f"{latency} ms", QColor("#d29922")


def latency_dot(value) -> str:
    """四色延迟圆点，用于 ComboBox 等无法逐项设置前景色的控件。"""
    text, _color = latency_text(value)
    if text == "未测":
        return "⚪"
    if text == "超时":
        return "🔴"
    try:
        latency = int(value)
    except (TypeError, ValueError):
        return "⚪"
    if latency < 250:
        return "🟢"
    if latency < 400:
        return "🔵"
    return "🟡"


def make_button(
    text: str,
    *,
    primary: bool = False,
    transparent: bool = False,
    icon: FIF | None = None,
    on_click: Callable | None = None,
    tooltip: str = "",
) -> PushButton:
    if primary:
        button = PrimaryPushButton(text, icon=icon)
    elif transparent:
        button = TransparentPushButton(text, icon=icon)
    else:
        button = PushButton(text, icon=icon)
    if tooltip:
        button.setToolTip(tooltip)
    if on_click:
        button.clicked.connect(on_click)
    return button


def icon_button(
    icon: FIF,
    *,
    tooltip: str = "",
    on_click: Callable | None = None,
) -> TransparentToolButton:
    button = TransparentToolButton(icon)
    if tooltip:
        button.setToolTip(tooltip)
    if on_click:
        button.clicked.connect(on_click)
    return button


def make_card(
    padding: int = 20, spacing: int = 12, *, radius: int = 14
) -> tuple[SurfaceCard, QVBoxLayout]:
    card = SurfaceCard(radius=radius)
    card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(padding, padding, padding, padding)
    layout.setSpacing(spacing)
    return card, layout


class SegmentedStorageBar(QWidget):
    """三段式空间分布条：主存储（蓝） + 缓存/共享（绿） + 剩余空间。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._primary_ratio = 0.0
        self._secondary_ratio = 0.0
        self.setFixedHeight(10)

    def set_ratios(self, primary_ratio: float, secondary_ratio: float = 0.0) -> None:
        self._primary_ratio = max(0.0, min(1.0, float(primary_ratio)))
        self._secondary_ratio = max(
            0.0, min(1.0 - self._primary_ratio, float(secondary_ratio))
        )
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        r = h / 2.0
        track = QColor(255, 255, 255, 24) if isDarkTheme() else QColor(15, 23, 42, 22)

        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, w, h), r, r)
        painter.setClipPath(clip)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRect(0, 0, w, h)

        x = 0.0
        if self._primary_ratio > 0:
            seg_w = max(5.0, w * self._primary_ratio)
            painter.setBrush(QColor("#4f8cff"))
            painter.drawRect(QRectF(x, 0, seg_w, h))
            x += seg_w
        if self._secondary_ratio > 0 and x < w:
            seg_w = min(w - x, max(5.0, w * self._secondary_ratio))
            painter.setBrush(QColor("#3fb950"))
            painter.drawRect(QRectF(x, 0, seg_w, h))
        if current_surface_mode() == "liquid_glass":
            gloss = QLinearGradient(0, 0, 0, h * 0.55)
            gloss.setColorAt(0.0, QColor(255, 255, 255, 72))
            gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillRect(QRectF(0, 0, w, h * 0.55), gloss)


class MiniMetricBox(QWidget):
    """紧凑指标卡，基于 InsetSurface，自动适配深浅色与液态玻璃叠层。"""

    def __init__(self, label: str, value: str = "--", parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumWidth(92)
        self._inset = InsetSurface(10, self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._inset)

        inner = QVBoxLayout(self._inset)
        inner.setContentsMargins(14, 12, 14, 12)
        inner.setSpacing(4)
        self.title_label = CaptionLabel(label)
        self.value_label = TitleLabel(value)
        val_font = QFont(self.value_label.font())
        val_font.setPixelSize(22)
        val_font.setWeight(QFont.Weight.Bold)
        self.value_label.setFont(val_font)
        inner.addWidget(self.title_label)
        inner.addWidget(self.value_label)

    def set_value(self, value: str) -> None:
        self.value_label.setText(value)


class FolderRow(SurfaceCard):
    """可点击的文件夹条目：图标、标题、说明和进入箭头。"""

    clicked = pyqtSignal()

    def __init__(
        self,
        icon: FIF,
        title: str,
        subtitle: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setBorderRadius(12)
        self.setMinimumHeight(74)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(14)
        layout.addWidget(accent_icon_badge(icon, "#4f8cff", 36, 18))
        text_box = QVBoxLayout()
        text_box.setSpacing(2)
        text_box.addWidget(StrongBodyLabel(title))
        if subtitle:
            subtitle_label = CaptionLabel(subtitle)
            subtitle_label.setWordWrap(True)
            text_box.addWidget(subtitle_label)
        layout.addLayout(text_box, 1)
        layout.addWidget(icon_widget(FIF.CHEVRON_RIGHT_MED, 16))

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class FolderDetail(QWidget):
    """文件夹子页面：返回按钮 + 标题 + 内容卡片。"""

    back_requested = pyqtSignal()

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(
            icon_button(
                FIF.RETURN,
                tooltip="返回上一级",
                on_click=lambda: self.back_requested.emit(),
            )
        )
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.title_label = TitleLabel(title)
        self.subtitle_label = CaptionLabel(subtitle)
        self.subtitle_label.setWordWrap(True)
        title_box.addWidget(self.title_label)
        title_box.addWidget(self.subtitle_label)
        header.addLayout(title_box)
        header.addStretch(1)
        layout.addLayout(header)

        self.card = SurfaceCard(radius=12)
        self.card.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self.content_layout = QVBoxLayout(self.card)
        self.content_layout.setContentsMargins(20, 16, 20, 16)
        self.content_layout.setSpacing(12)
        layout.addWidget(self.card)
        layout.addStretch(1)

    def set_title(self, title: str, subtitle: str = "") -> None:
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)

    def set_content(self, content: QWidget | None) -> None:
        while self.content_layout.count():
            item = self.content_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
        if content is not None:
            self.content_layout.addWidget(content)


def section_header(title: str, subtitle: str = "") -> tuple[QWidget, QHBoxLayout]:
    """卡片标题行，返回 (widget, actions_layout)。"""
    wrapper = QWidget()
    row = QHBoxLayout(wrapper)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(10)

    text_box = QVBoxLayout()
    text_box.setSpacing(2)
    text_box.addWidget(StrongBodyLabel(title))
    if subtitle:
        text_box.addWidget(CaptionLabel(subtitle))
    row.addLayout(text_box)
    row.addStretch(1)

    actions = QHBoxLayout()
    actions.setSpacing(8)
    row.addLayout(actions)
    return wrapper, actions


def form_field(label: str, widget: QWidget, hint: str = "") -> QVBoxLayout:
    """设置页字段：标签 + 控件 + 可选说明。"""
    box = QVBoxLayout()
    box.setSpacing(5)
    box.addWidget(BodyLabel(label))
    box.addWidget(widget)
    if hint:
        caption = CaptionLabel(hint)
        caption.setWordWrap(True)
        box.addWidget(caption)
    return box


class StatCard(SurfaceCard):
    """统计卡片：图标 + 标题 + 数值 + 说明。"""

    def __init__(
        self,
        title: str,
        value: str,
        hint: str,
        icon: FIF,
        parent: QWidget | None = None,
    ):
        super().__init__(parent, radius=14)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.setMinimumHeight(148)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(accent_icon_badge(icon, "#4f8cff", 34, 17))
        top.addWidget(CaptionLabel(title))
        top.addStretch(1)
        layout.addLayout(top)

        self.value_label = TitleLabel(value)
        layout.addWidget(self.value_label)
        self.hint_label = CaptionLabel(hint)
        self.hint_label.setWordWrap(True)
        layout.addWidget(self.hint_label)
        layout.addStretch(1)

    def set_value(self, value: str, hint: str | None = None) -> None:
        self.value_label.setText(value)
        if hint is not None:
            self.hint_label.setText(hint)


class EmptyState(QWidget):
    """列表空状态。"""

    def __init__(
        self,
        title: str,
        description: str = "",
        icon: FIF = FIF.FOLDER,
        action: QWidget | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 34, 24, 34)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(icon_widget(icon, 42), 0, Qt.AlignmentFlag.AlignHCenter)
        title_label = StrongBodyLabel(title)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title_label)
        if description:
            desc = CaptionLabel(description)
            desc.setWordWrap(True)
            desc.setMaximumWidth(480)
            desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(desc)
        if action is not None:
            layout.addSpacing(4)
            layout.addWidget(action, 0, Qt.AlignmentFlag.AlignHCenter)


class Banner(SurfaceCard):
    """带图标的信息条卡片。"""

    def __init__(
        self,
        text: str,
        icon: FIF = FIF.INFO,
        action: QWidget | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent, radius=10)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(10)
        layout.addWidget(icon_widget(icon, 18))
        self.label = BodyLabel(text)
        self.label.setWordWrap(True)
        layout.addWidget(self.label, 1)
        if action is not None:
            layout.addWidget(action)


def ask_confirm(parent: QWidget, title: str, content: str) -> bool:
    """Fluent 确认对话框（液态玻璃边框）。"""
    box = MessageBox(title, content, parent)
    box.yesButton.setText("确定")
    box.cancelButton.setText("取消")
    if current_surface_mode() == "liquid_glass" and hasattr(box, "widget"):
        dark = isDarkTheme()
        rim = "rgba(255, 255, 255, 48)" if dark else "rgba(255, 255, 255, 210)"
        bg = "rgba(22, 28, 42, 232)" if dark else "rgba(255, 255, 255, 236)"
        box.widget.setStyleSheet(
            f"QFrame {{ background-color: {bg}; border: 1px solid {rim}; border-radius: 14px; }}"
        )
    return bool(box.exec())


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        child = item.layout()
        if child:
            clear_layout(child)
