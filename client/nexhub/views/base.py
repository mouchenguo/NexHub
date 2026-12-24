"""Fluent 页面基类：滚动容器、页面标题和全局状态。"""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    SingleDirectionScrollArea,
    TitleLabel,
    isDarkTheme,
)

from ..context import AppContext
from ..widgets.common import icon_button, status_pill


class BasePage(QWidget):
    page_id = ""
    title = ""
    subtitle = ""

    def __init__(self, ctx: AppContext, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName(self.page_id)
        self._loaded = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.scroll = SingleDirectionScrollArea(orient=Qt.Orientation.Vertical)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.content = QWidget()
        self.content.setObjectName("PageContent")
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(32, 20, 32, 28)
        self.content_layout.setSpacing(16)
        self.scroll.setWidget(self.content)
        self.scroll.enableTransparentBackground()
        self.scroll.viewport().installEventFilter(self)
        outer.addWidget(self.scroll)

        self._build_header()
        self.build()
        self.ctx.theme.theme_changed.connect(self._sync_header)

    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        header = QHBoxLayout()
        header.setSpacing(10)

        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.title_label = TitleLabel(self.title)
        self.subtitle_label = BodyLabel(self.subtitle)
        self.subtitle_label.setWordWrap(True)
        title_box.addWidget(self.title_label)
        title_box.addWidget(self.subtitle_label)
        header.addLayout(title_box, 1)

        self.header_actions = QHBoxLayout()
        self.header_actions.setSpacing(8)
        self.header_actions.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.connection_pill = status_pill("离线体验", FIF.INFO)
        self.connection_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.connection_pill.setToolTip("点击管理账户或服务器连接")
        self.connection_pill.clicked.connect(self.ctx.open_account_panel)
        self.theme_button = icon_button(
            FIF.BRIGHTNESS,
            tooltip="切换深浅主题",
            on_click=self.ctx.theme.toggle,
        )
        self.header_actions.addWidget(self.connection_pill)
        self.header_actions.addWidget(self.theme_button)
        header.addLayout(self.header_actions)
        self.content_layout.addLayout(header)

        self._sync_header()

    def _sync_viewport_width(self) -> None:
        viewport_w = self.scroll.viewport().width()
        if viewport_w > 0:
            side = 20 if viewport_w < 980 else 32
            self.content_layout.setContentsMargins(side, 20, side, 28)
            self.content.setMaximumWidth(viewport_w)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if watched is self.scroll.viewport() and event.type() == event.Type.Resize:
            self._sync_viewport_width()
        return super().eventFilter(watched, event)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._sync_viewport_width()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_viewport_width()

    def add_header_action(self, widget: QWidget) -> None:
        self.header_actions.insertWidget(0, widget)

    def _sync_header(self, _theme: str | None = None) -> None:
        online = self.ctx.online
        dark = isDarkTheme()
        self.subtitle_label.setStyleSheet(
            f"color: {'#8b949e' if dark else '#5f6c7b'};"
        )
        self.connection_pill.setText("ECS 已连接" if online else "离线体验")
        self.connection_pill.setIcon(FIF.CONNECT if online else FIF.INFO)
        self.connection_pill.set_tone("success" if online else "")
        target = "浅色" if self.ctx.theme.effective_theme == "dark" else "深色"
        self.theme_button.setToolTip(f"切换为{target}主题")

    # ------------------------------------------------------------------
    def build(self) -> None:
        """子类构建页面内容。"""

    def on_show(self) -> None:
        self._loaded = True
        self._sync_header()
        self.refresh()

    def refresh(self) -> None:
        """子类按需实现数据刷新。"""

    def add_stretch(self) -> None:
        self.content_layout.addStretch(1)


def page_caption(text: str) -> CaptionLabel:
    label = CaptionLabel(text)
    label.setWordWrap(True)
    return label
