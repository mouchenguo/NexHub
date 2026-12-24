"""主页专属 Fluent 卡片与可视化组件。"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QBoxLayout,
    QFileDialog,
    QHBoxLayout,
    QMenu,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    AvatarWidget,
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon as FIF,
    ProgressRing,
    StrongBodyLabel,
    Theme,
    TitleLabel,
    TransparentToolButton,
    isDarkTheme,
)

from ..config import split_server_url
from ..file_utils import human_size, relative_time
from ..paths import app_data_dir, resource_path
from ..services.npc_service import npc_exe_path
from ..workspace import PAGE_SPECS_BY_ID
from .common import (
    MiniMetricBox,
    SegmentedStorageBar,
    accent_icon_badge,
    build_default_avatar,
    clear_layout,
    icon_button,
    icon_widget,
    make_button,
    status_pill,
)
from .plugin_controls import plugin_avatar
from .surface import InsetSurface, SurfaceCard

CUSTOM_BANNER_FILENAME = "custom_banner.png"
DOCUMENT_EXTS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".xml", ".log",
}
MEDIA_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg",
    ".mp4", ".mov", ".mkv", ".avi", ".mp3", ".wav", ".flac",
}
ARCHIVE_EXTS = {".zip", ".7z", ".rar", ".tar", ".gz", ".xz", ".bz2"}


@dataclass(frozen=True)
class BannerSlide:
    slide_id: str
    tag: str
    title: str
    description: str
    cta_text: str
    target_page: str
    image_path: Path
    fallback_colors: tuple[str, str]
    is_custom: bool = False


_InsetBox = InsetSurface


class _BannerDot(QWidget):
    """轮播指示点：激活态为拉长胶囊，非激活态为半透明圆点。"""

    clicked = pyqtSignal(int)

    def __init__(self, index: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.index = index
        self._active = False
        self._light_surface = False
        self.setFixedSize(22, 14)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_active(self, active: bool) -> None:
        self._active = active
        self.setFixedSize(22 if active else 12, 14)
        self.update()

    def set_light_surface(self, light: bool) -> None:
        self._light_surface = bool(light)
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.index)
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        if self._light_surface:
            active_c = QColor(37, 99, 235, 220)
            idle_c = QColor(15, 23, 42, 72)
        else:
            active_c = QColor(255, 255, 255, 240)
            idle_c = QColor(255, 255, 255, 120)
        if self._active:
            painter.setBrush(active_c)
            painter.drawRoundedRect(QRectF(2, 4, self.width() - 4, 6), 3, 3)
        else:
            painter.setBrush(idle_c)
            painter.drawEllipse(QRectF((self.width() - 6) / 2, 4, 6, 6))


class PromoBannerCard(QWidget):
    """主页左上角图片广告轮播卡，支持内置海报轮播与自定义本地图片替换。"""

    action_triggered = pyqtSignal(str)
    banner_changed = pyqtSignal()

    CARD_HEIGHT = 224
    RADIUS = 14

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self._slides: list[BannerSlide] = []
        self._pixmaps: dict[str, QPixmap] = {}
        self._index = 0
        self._hovered = False

        self.ctx = ctx
        self.setMinimumWidth(320)
        self.setFixedHeight(self.CARD_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._timer = QTimer(self)
        self._timer.setInterval(6000)
        self._timer.timeout.connect(self.next_slide)

        self._build_overlay()
        self.reload_slides()

    def _build_overlay(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 18, 18)
        layout.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.addStretch(1)
        self.edit_button = TransparentToolButton(FIF.PHOTO.icon(Theme.DARK), self)
        self.edit_button.setFixedSize(32, 32)
        self.edit_button.setToolTip("自定义广告图片")
        self.edit_button.setStyleSheet(
            "TransparentToolButton {"
            "background-color: rgba(15, 23, 42, 130);"
            "border: 1px solid rgba(255, 255, 255, 45);"
            "border-radius: 8px;"
            "color: #ffffff;"
            "}"
            "TransparentToolButton:hover {"
            "background-color: rgba(15, 23, 42, 185);"
            "}"
        )
        self.edit_button.clicked.connect(self._open_customize_menu)
        top_row.addWidget(self.edit_button)
        layout.addLayout(top_row)

        layout.addStretch(1)

        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(10)
        bottom_row.addStretch(1)
        self.cta_button = make_button(
            "立即体验",
            primary=True,
            icon=FIF.RIGHT_ARROW,
            on_click=self._trigger_cta,
        )
        bottom_row.addWidget(self.cta_button)

        self.pager_host = QWidget()
        self.pager_layout = QHBoxLayout(self.pager_host)
        self.pager_layout.setContentsMargins(8, 3, 8, 3)
        self.pager_layout.setSpacing(4)
        self.pager_host.setStyleSheet(
            "background-color: rgba(8, 13, 26, 115);"
            "border: 1px solid rgba(255, 255, 255, 32);"
            "border-radius: 13px;"
        )

        self.prev_btn = TransparentToolButton(FIF.CARE_LEFT_SOLID.icon(Theme.DARK))
        self.prev_btn.setFixedSize(22, 20)
        self.prev_btn.setIconSize(QSize(11, 11))
        self.prev_btn.setToolTip("上一张")
        self.prev_btn.clicked.connect(self.prev_slide)

        self.dots_layout = QHBoxLayout()
        self.dots_layout.setContentsMargins(2, 0, 2, 0)
        self.dots_layout.setSpacing(4)

        self.next_btn = TransparentToolButton(FIF.CARE_RIGHT_SOLID.icon(Theme.DARK))
        self.next_btn.setFixedSize(22, 20)
        self.next_btn.setIconSize(QSize(11, 11))
        self.next_btn.setToolTip("下一张")
        self.next_btn.clicked.connect(self.next_slide)

        self.pager_layout.addWidget(self.prev_btn)
        self.pager_layout.addLayout(self.dots_layout)
        self.pager_layout.addWidget(self.next_btn)
        bottom_row.addWidget(self.pager_host)
        layout.addLayout(bottom_row)

    @staticmethod
    def _custom_banner_path() -> Path:
        return app_data_dir() / CUSTOM_BANNER_FILENAME

    def reload_slides(self) -> None:
        slides: list[BannerSlide] = []
        custom_path = self._custom_banner_path()
        if custom_path.is_file():
            slides.append(
                BannerSlide(
                    slide_id="custom",
                    tag="自定义海报 · 本地展示",
                    title="我的专属工作台横幅",
                    description="已加载本地自定义广告图片，点击右上角可随时更换或恢复默认推荐。",
                    cta_text="打开我的网盘",
                    target_page="my_shares",
                    image_path=custom_path,
                    fallback_colors=("#0f172a", "#1e3a8a"),
                    is_custom=True,
                )
            )
        slides.extend(
            [
                BannerSlide(
                    slide_id="cloud",
                    tag="云端存储 · 文件共享",
                    title="个人云盘与文件共享",
                    description="支持 OSS 长期存储与大文件临时穿透，网页端与客户端均可按需下载。",
                    cta_text="进入我的网盘",
                    target_page="my_shares",
                    image_path=resource_path("banners/banner_cloud.png"),
                    fallback_colors=("#09142b", "#0b3b5c"),
                ),
                BannerSlide(
                    slide_id="rdp",
                    tag="远程桌面 · 本地加密",
                    title="一键发起 Windows 远程桌面",
                    description="本机 DPAPI 与 AES-GCM 加密凭据，自动感知同号在线设备并支持穿透直连。",
                    cta_text="管理 RDP 主机",
                    target_page="rdp",
                    image_path=resource_path("banners/banner_rdp.png"),
                    fallback_colors=("#11102a", "#2a1959"),
                ),
                BannerSlide(
                    slide_id="plugins",
                    tag="独立进程 · 扩展工作台",
                    title="按需加载的插件工作空间",
                    description="安装与加载分离，独立进程运行扩展工具，不拖慢主界面响应。",
                    cta_text="探索插件广场",
                    target_page="plugin_market",
                    image_path=resource_path("banners/banner_plugins.png"),
                    fallback_colors=("#091c22", "#113d3f"),
                ),
            ]
        )
        self._slides = slides
        self._pixmaps.clear()
        for slide in self._slides:
            if slide.image_path.is_file():
                pix = QPixmap(str(slide.image_path))
                if not pix.isNull():
                    self._pixmaps[slide.slide_id] = pix
        self._index = 0
        self._rebuild_dots()
        self._sync_slide_controls()

    def _rebuild_dots(self) -> None:
        clear_layout(self.dots_layout)
        self._dots: list[_BannerDot] = []
        for idx in range(len(self._slides)):
            dot = _BannerDot(idx, self)
            dot.clicked.connect(self.set_slide)
            self.dots_layout.addWidget(dot)
            self._dots.append(dot)

    def _sync_chrome_theme(self) -> None:
        if not self._slides:
            return
        slide = self._slides[self._index]
        light_editorial = (not isDarkTheme()) and (not slide.is_custom)
        icon_theme = Theme.LIGHT if light_editorial else Theme.DARK
        self.edit_button.setIcon(FIF.PHOTO.icon(icon_theme))
        self.prev_btn.setIcon(FIF.CARE_LEFT_SOLID.icon(icon_theme))
        self.next_btn.setIcon(FIF.CARE_RIGHT_SOLID.icon(icon_theme))
        if light_editorial:
            self.edit_button.setStyleSheet(
                "TransparentToolButton {"
                "background-color: rgba(255, 255, 255, 165);"
                "border: 1px solid rgba(24, 54, 108, 32);"
                "border-radius: 16px;"
                "}"
                "TransparentToolButton:hover {"
                "background-color: rgba(255, 255, 255, 225);"
                "}"
            )
            self.pager_host.setStyleSheet(
                "background-color: rgba(255, 255, 255, 165);"
                "border: 1px solid rgba(24, 54, 108, 28);"
                "border-radius: 13px;"
            )
        else:
            self.edit_button.setStyleSheet(
                "TransparentToolButton {"
                "background-color: rgba(15, 23, 42, 130);"
                "border: 1px solid rgba(255, 255, 255, 45);"
                "border-radius: 16px;"
                "}"
                "TransparentToolButton:hover {"
                "background-color: rgba(15, 23, 42, 185);"
                "}"
            )
            self.pager_host.setStyleSheet(
                "background-color: rgba(8, 13, 26, 115);"
                "border: 1px solid rgba(255, 255, 255, 32);"
                "border-radius: 13px;"
            )
        for dot in getattr(self, "_dots", []):
            dot.set_light_surface(light_editorial)

    def _sync_slide_controls(self) -> None:
        if not self._slides:
            return
        slide = self._slides[self._index]
        self.cta_button.setText(slide.cta_text)
        for idx, dot in enumerate(self._dots):
            dot.set_active(idx == self._index)
        multi = len(self._slides) > 1
        self.pager_host.setVisible(multi)
        self._sync_chrome_theme()
        self.update()

    def set_slide(self, index: int) -> None:
        if not self._slides:
            return
        self._index = index % len(self._slides)
        self._sync_slide_controls()

    def next_slide(self) -> None:
        if len(self._slides) > 1:
            self.set_slide(self._index + 1)

    def prev_slide(self) -> None:
        if len(self._slides) > 1:
            self.set_slide(self._index - 1)

    def _trigger_cta(self) -> None:
        if not self._slides:
            return
        self.action_triggered.emit(self._slides[self._index].target_page)

    def _open_customize_menu(self) -> None:
        has_custom = self._custom_banner_path().is_file()
        if not has_custom:
            self._choose_custom_image()
            return
        menu = QMenu(self)
        replace_action = QAction("更换自定义广告图片...", menu)
        replace_action.triggered.connect(self._choose_custom_image)
        reset_action = QAction("恢复默认轮播海报", menu)
        reset_action.triggered.connect(self._reset_custom_image)
        menu.addAction(replace_action)
        menu.addSeparator()
        menu.addAction(reset_action)
        menu.exec(self.edit_button.mapToGlobal(QPoint(0, self.edit_button.height() + 4)))

    def _choose_custom_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择首页广告图片",
            "",
            "图片 (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if not path:
            return
        src = Path(path)
        pix = QPixmap(str(src))
        if pix.isNull():
            self.ctx.notify("无法读取所选图片文件", "error")
            return
        target = self._custom_banner_path()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if src.suffix.lower() == ".png":
                shutil.copy2(src, target)
            else:
                pix.save(str(target), "PNG")
        except OSError as exc:
            self.ctx.notify(f"保存广告图片失败：{exc}", "error")
            return
        self.reload_slides()
        self.banner_changed.emit()
        self.ctx.notify("已更新首页广告图片", "success")

    def _reset_custom_image(self) -> None:
        target = self._custom_banner_path()
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            self.ctx.notify(f"恢复默认广告失败：{exc}", "error")
            return
        self.reload_slides()
        self.banner_changed.emit()
        self.ctx.notify("已恢复默认推荐轮播", "success")

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if not self._hovered and len(self._slides) > 1:
            self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        super().hideEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        self._timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        if self.isVisible() and len(self._slides) > 1:
            self._timer.start()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        if not self._slides:
            return
        slide = self._slides[self._index]
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )

        w, h = self.width(), self.height()
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, w, h), self.RADIUS, self.RADIUS)
        painter.setClipPath(clip)

        dark = isDarkTheme()
        light_editorial = (not dark) and (not slide.is_custom)

        # 1) 底图或降级渐变（浅色默认海报改为通透日间底面，避免在浅色画布上形成突兀黑块）
        pixmap = self._pixmaps.get(slide.slide_id)
        if light_editorial:
            day_grad = QLinearGradient(0, 0, w, h)
            day_grad.setColorAt(0.0, QColor(246, 250, 255, 224))
            day_grad.setColorAt(0.62, QColor(232, 241, 255, 206))
            day_grad.setColorAt(1.0, QColor(218, 234, 254, 198))
            painter.fillRect(0, 0, w, h, day_grad)
            if pixmap is not None and not pixmap.isNull():
                painter.save()
                painter.setOpacity(0.16)
                scaled = pixmap.scaled(
                    w,
                    h,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                sx = max(0, (scaled.width() - w) // 2)
                sy = max(0, (scaled.height() - h) // 2)
                painter.drawPixmap(0, 0, scaled, sx, sy, w, h)
                painter.restore()
        elif pixmap is not None and not pixmap.isNull():
            scaled = pixmap.scaled(
                w,
                h,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            sx = max(0, (scaled.width() - w) // 2)
            sy = max(0, (scaled.height() - h) // 2)
            painter.drawPixmap(0, 0, scaled, sx, sy, w, h)
        else:
            grad = QLinearGradient(0, 0, w, h)
            grad.setColorAt(0.0, QColor(slide.fallback_colors[0]))
            grad.setColorAt(1.0, QColor(slide.fallback_colors[1]))
            painter.fillRect(0, 0, w, h, grad)

        # 2) 柔和阅读遮罩
        if not light_editorial:
            scrim = QLinearGradient(0, 0, w, 0)
            if slide.is_custom:
                scrim.setColorAt(0.0, QColor(8, 13, 26, 175))
                scrim.setColorAt(0.50, QColor(8, 13, 26, 95))
                scrim.setColorAt(1.0, QColor(8, 13, 26, 20))
            else:
                scrim.setColorAt(0.0, QColor(10, 16, 30, 224))
                scrim.setColorAt(0.56, QColor(10, 16, 30, 164))
                scrim.setColorAt(1.0, QColor(10, 16, 30, 56))
            painter.fillRect(0, 0, w, h, scrim)

        # 3) 矢量文字层（安静分类文字 + 主标题 + 副标题，去除标题上方发光药丸）
        left_x = 24
        text_width = max(240, min(int(w * 0.60), 430))

        tag_font = QFont(painter.font())
        tag_font.setPixelSize(12)
        tag_font.setWeight(QFont.Weight.Medium)
        painter.setFont(tag_font)
        painter.setPen(QColor("#2563eb") if light_editorial else QColor(147, 197, 253, 220))
        painter.drawText(QRectF(left_x, 24, text_width, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, slide.tag)

        # 主标题
        title_font = QFont(painter.font())
        title_font.setPixelSize(20)
        title_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor("#0f172a") if light_editorial else QColor("#f8fafc"))
        title_rect = QRectF(left_x, 52, text_width, 54)
        painter.drawText(
            title_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
            slide.title,
        )

        # 副标题
        title_bound = painter.fontMetrics().boundingRect(
            title_rect.toRect(),
            Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
            slide.title,
        )
        desc_y = max(86, title_bound.bottom() + 8)
        desc_font = QFont(painter.font())
        desc_font.setPixelSize(12)
        desc_font.setWeight(QFont.Weight.Normal)
        painter.setFont(desc_font)
        painter.setPen(QColor("#475569") if light_editorial else QColor(203, 213, 225, 225))
        desc_rect = QRectF(left_x, desc_y, text_width, max(36, self.height() - desc_y - 60))
        painter.drawText(
            desc_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
            slide.description,
        )

        # 4) 卡片细边框
        painter.setClipping(False)
        rim_color = QColor(255, 255, 255, 34) if dark else QColor(24, 54, 108, 28)
        painter.setPen(QPen(rim_color, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            QRectF(0.5, 0.5, w - 1.0, h - 1.0), self.RADIUS, self.RADIUS
        )


class UserProfileCard(SurfaceCard):
    """主页右上角用户信息卡，与左侧图片广告等高对齐。"""

    CARD_HEIGHT = 224

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent, radius=16)
        self.ctx = ctx
        self.setFixedHeight(self.CARD_HEIGHT)
        self.setMinimumWidth(260)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        # 1) 头像 + 名称 + 角色徽章
        top_row = QHBoxLayout()
        top_row.setSpacing(14)

        self.avatar = AvatarWidget(self)
        self.avatar.setRadius(26)
        self.avatar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.avatar.setToolTip("点击打开账户或更换头像")
        self.avatar.mouseReleaseEvent = self._on_avatar_clicked  # type: ignore[method-assign]
        top_row.addWidget(self.avatar)

        info_col = QVBoxLayout()
        info_col.setSpacing(4)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        self.name_label = StrongBodyLabel("本地用户")
        name_font = QFont(self.name_label.font())
        name_font.setPixelSize(16)
        name_font.setWeight(QFont.Weight.Bold)
        self.name_label.setFont(name_font)
        name_row.addWidget(self.name_label)
        self.role_pill = status_pill("离线演示")
        name_row.addWidget(self.role_pill)
        name_row.addStretch(1)
        info_col.addLayout(name_row)

        self.status_label = CaptionLabel("● 未登录 · 离线预览模式")
        info_col.addWidget(self.status_label)
        top_row.addLayout(info_col, 1)
        layout.addLayout(top_row)

        # 2) 中部两栏环境摘要
        self.summary_box = _InsetBox(10, self)
        summary_layout = QHBoxLayout(self.summary_box)
        summary_layout.setContentsMargins(14, 10, 14, 10)
        summary_layout.setSpacing(12)

        left_col = QVBoxLayout()
        left_col.setSpacing(2)
        left_col.addWidget(CaptionLabel("服务器节点"))
        self.server_value = StrongBodyLabel("--")
        left_col.addWidget(self.server_value)
        summary_layout.addLayout(left_col, 1)

        right_col = QVBoxLayout()
        right_col.setSpacing(2)
        self.right_title = CaptionLabel("设备与工作台")
        self.right_value = StrongBodyLabel("--")
        right_col.addWidget(self.right_title)
        right_col.addWidget(self.right_value)
        summary_layout.addLayout(right_col, 1)
        layout.addWidget(self.summary_box)

        layout.addStretch(1)

        # 3) 底部操作区
        self.actions_layout = QHBoxLayout()
        self.actions_layout.setSpacing(8)
        layout.addLayout(self.actions_layout)

    def _on_avatar_clicked(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self.ctx.online:
                self.ctx.choose_avatar()
            else:
                self.ctx.open_account_panel()

    def sync_avatar(self) -> None:
        display = self.ctx.config.display_name or self.ctx.config.username or "本地用户"
        pix = self.ctx.avatar_pixmap()
        if isinstance(pix, QPixmap) and not pix.isNull():
            self.avatar.setImage(pix)
        else:
            self.avatar.setImage(build_default_avatar(display, 128))
        self.avatar.setRadius(26)
        self.avatar.update()

    def update_data(self, *, online_devices: int | None = None) -> None:
        online = self.ctx.online
        dark = isDarkTheme()
        display = self.ctx.config.display_name or self.ctx.config.username or "本地用户"
        username = self.ctx.config.username or "guest"
        self.name_label.setText(display)
        self.sync_avatar()

        if online:
            self.role_pill.setVisible(self.ctx.is_admin)
            if self.ctx.is_admin:
                self.role_pill.setText("管理员")
                self.role_pill.set_tone("accent")
            dot_color = "#4cc38a" if dark else "#16a34a"
            self.status_label.setText(f"● @{username} · 已连接服务器")
            self.status_label.setStyleSheet(f"color: {dot_color};")
        else:
            self.role_pill.setVisible(False)
            dot_color = "#d29922" if dark else "#9a6700"
            self.status_label.setText("● 未登录 · 离线预览模式")
            self.status_label.setStyleSheet(f"color: {dot_color};")

        scheme, host, port = split_server_url(self.ctx.config.server_url)
        host_text = f"{host}:{port}" if host else "未配置地址"
        self.server_value.setText(f"{host_text} ({scheme.upper()})")

        nav_count = len(self.ctx.workspace.page_ids())
        rdp_count = len(self.ctx.rdp.list_hosts())
        if online:
            dev_text = f"{online_devices} 台在线" if online_devices is not None else "同步中"
            self.right_title.setText("同号在线 · 侧栏")
            self.right_value.setText(f"{dev_text} · {nav_count} 项")
        else:
            plugin_count = len(self.ctx.plugins.installed_ids())
            self.right_title.setText("本机主机 · 插件")
            self.right_value.setText(f"{rdp_count} 台 RDP · {plugin_count} 个插件")

        clear_layout(self.actions_layout)
        if not online:
            self.actions_layout.addWidget(
                make_button(
                    "登录 / 注册",
                    primary=True,
                    on_click=self.ctx.open_account_panel,
                )
            )
            self.actions_layout.addWidget(
                make_button(
                    "服务器设置",
                    icon=FIF.SETTING,
                    on_click=lambda: self.ctx.open_settings("server"),
                )
            )
        else:
            self.actions_layout.addWidget(
                make_button(
                    "账户资料",
                    primary=True,
                    icon=FIF.PEOPLE,
                    on_click=self.ctx.open_account_panel,
                )
            )
            if self.ctx.can_update_nickname:
                self.actions_layout.addWidget(
                    make_button(
                        "修改昵称",
                        icon=FIF.EDIT,
                        on_click=self.ctx.change_nickname,
                    )
                )
            else:
                self.actions_layout.addWidget(
                    make_button(
                        "系统设置",
                        icon=FIF.SETTING,
                        on_click=lambda: self.ctx.open_settings("general"),
                    )
                )
            if self.ctx.is_admin:
                self.actions_layout.addWidget(
                    icon_button(
                        FIF.LINK,
                        tooltip="打开网页管理后台",
                        on_click=self._open_web_admin,
                    )
                )
        self.actions_layout.addStretch(1)

    def _open_web_admin(self) -> None:
        base = (self.ctx.config.server_url or "").rstrip("/")
        if not base:
            self.ctx.notify("请先在设置页填写服务器地址", "warning")
            return
        QDesktopServices.openUrl(QUrl(f"{base}/admin"))


_SegmentedStorageBar = SegmentedStorageBar
_MiniMetricBox = MiniMetricBox


class DriveUsageCard(SurfaceCard):
    """通栏网盘使用情况卡片：环形表盘 + 分段空间分布 + 文件指标 + 快捷操作。"""

    upload_requested = pyqtSignal()
    create_share_requested = pyqtSignal()
    open_drive_requested = pyqtSignal()
    open_web_drive_requested = pyqtSignal()

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent, radius=16)
        self.ctx = ctx
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(14)

        # 1) 顶部栏（严格垂直居中，避免状态胶囊与右侧操作按钮错位）
        self.header_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.header_layout.setSpacing(10)
        header = self.header_layout
        header.addWidget(
            accent_icon_badge(FIF.CLOUD, "#4f8cff", 36, 18),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.addWidget(StrongBodyLabel("网盘使用情况"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.mode_pill = status_pill("演示配额预览", FIF.INFO)
        self.mode_pill.setFixedHeight(26)
        title_row.addWidget(self.mode_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        title_col.addLayout(title_row)
        self.subtitle_label = CaptionLabel("OSS 长期缓存与个人网盘共用用户存储配额")
        title_col.addWidget(self.subtitle_label)
        header.addLayout(title_col, 1)
        self.header_actions = QHBoxLayout()
        self.header_actions.setSpacing(8)
        self.header_actions.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.header_actions.addWidget(
            make_button(
                "上传至网盘",
                primary=True,
                icon=FIF.UP,
                on_click=self.upload_requested.emit,
            ),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        self.header_actions.addWidget(
            make_button(
                "发布共享",
                icon=FIF.SHARE,
                on_click=self.create_share_requested.emit,
            ),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        self.header_actions.addWidget(
            make_button(
                "管理网盘",
                transparent=True,
                icon=FIF.FOLDER,
                on_click=self.open_drive_requested.emit,
            ),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        self.header_actions.addWidget(
            icon_button(
                FIF.LINK,
                tooltip="打开网页网盘",
                on_click=self.open_web_drive_requested.emit,
            ),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        header.addLayout(self.header_actions)
        layout.addLayout(header)

        # 2) 主体两段布局（去除重复显示 0% 的圆环，聚焦单一分段存储条与三项等宽指标）
        self.body_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.body_layout.setSpacing(20)
        body = self.body_layout

        self.ring = ProgressRing(self)
        self.ring.hide()
        info_row = QHBoxLayout()
        info_row.setSpacing(16)

        mid_col = QVBoxLayout()
        mid_col.setSpacing(8)

        usage_row = QHBoxLayout()
        self.usage_main_label = StrongBodyLabel("已用 0 B / 配额 50.0 GB")
        usage_row.addWidget(self.usage_main_label)
        usage_row.addStretch(1)
        self.remain_label = CaptionLabel("剩余可用 50.0 GB")
        usage_row.addWidget(self.remain_label)
        mid_col.addLayout(usage_row)

        self.storage_bar = _SegmentedStorageBar(self)
        mid_col.addWidget(self.storage_bar)

        legend_row = QHBoxLayout()
        legend_row.setSpacing(14)
        self.drive_legend = CaptionLabel("● 网盘直存 0 B")
        self.cache_legend = CaptionLabel("● 共享缓存 0 B")
        self.types_label = CaptionLabel("")
        legend_row.addWidget(self.drive_legend)
        legend_row.addWidget(self.cache_legend)
        legend_row.addStretch(1)
        legend_row.addWidget(self.types_label)
        mid_col.addLayout(legend_row)

        info_row.addLayout(mid_col, 1)
        body.addLayout(info_row, 1)

        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(10)
        self.files_metric = _MiniMetricBox("网盘文件", "0")
        self.shares_metric = _MiniMetricBox("活跃共享", "0")
        self.downloads_metric = _MiniMetricBox("累计下载", "0")
        metrics_row.addWidget(self.files_metric)
        metrics_row.addWidget(self.shares_metric)
        metrics_row.addWidget(self.downloads_metric)
        body.addLayout(metrics_row)

        layout.addLayout(body)
        self._sync_responsive_layout(self.width())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_responsive_layout(event.size().width())

    def _sync_responsive_layout(self, width: int) -> None:
        # 实际可用宽度会被内容最小尺寸放大，阈值需为完整宽屏布局预留空间。
        horizontal = width >= 1000
        direction = (
            QBoxLayout.Direction.LeftToRight
            if horizontal
            else QBoxLayout.Direction.TopToBottom
        )
        if self.header_layout.direction() != direction:
            self.header_layout.setDirection(direction)
            self.header_layout.setStretch(1, 1 if horizontal else 0)
            self.header_layout.invalidate()
        if self.body_layout.direction() != direction:
            self.body_layout.setDirection(direction)
            self.body_layout.setStretch(0, 1 if horizontal else 0)
            self.body_layout.invalidate()
        self.updateGeometry()

    def update_data(
        self,
        *,
        used: int,
        drive_used: int,
        quota: int,
        drive_items: list[dict],
        active_shares: int,
        total_downloads: int,
        online: bool,
    ) -> None:
        safe_quota = max(1, int(quota or 0))
        safe_used = max(0, int(used or 0))
        safe_drive = max(0, min(safe_used, int(drive_used or 0)))
        cache_used = max(0, safe_used - safe_drive)
        remaining = max(0, safe_quota - safe_used)
        pct = min(100, int(round(safe_used / safe_quota * 100))) if quota > 0 else 0

        if online:
            self.mode_pill.setText("OSS 云端存储")
            self.mode_pill.setIcon(FIF.CLOUD)
            self.mode_pill.set_tone("accent")
            self.subtitle_label.setText("云端个人网盘与 OSS 共享缓存共用配额")
        else:
            self.mode_pill.setText("演示配额预览")
            self.mode_pill.setIcon(FIF.INFO)
            self.mode_pill.set_tone("")
            self.subtitle_label.setText("登录后自动同步云端 OSS 网盘文件与实时配额")

        if pct >= 90:
            ring_color = "#f85149"
        elif pct >= 75:
            ring_color = "#d29922"
        else:
            ring_color = "#4f8cff"
        self.ring.setCustomBarColor(ring_color, ring_color)
        self.ring.setValue(pct)

        self.usage_main_label.setText(
            f"已用 {human_size(safe_used)} / 配额 {human_size(quota)}（{pct}%）"
        )
        self.remain_label.setText(f"剩余可用 {human_size(remaining)}")
        self.storage_bar.set_ratios(safe_drive / safe_quota, cache_used / safe_quota)

        dark = isDarkTheme()
        self.drive_legend.setText(f"● 网盘直存 {human_size(safe_drive)}")
        self.drive_legend.setStyleSheet(f"color: {'#60a5fa' if dark else '#2563eb'};")
        self.cache_legend.setText(f"● 共享缓存 {human_size(cache_used)}")
        self.cache_legend.setStyleSheet(f"color: {'#4cc38a' if dark else '#16a34a'};")

        if online and drive_items:
            self.types_label.setText(_summarize_file_types(drive_items))
        elif online:
            self.types_label.setText("网盘暂无文件")
        else:
            self.types_label.setText("本地共享数据预览")

        self.files_metric.set_value(str(len(drive_items)) if online else "0")
        self.shares_metric.set_value(str(max(0, int(active_shares))))
        self.downloads_metric.set_value(str(max(0, int(total_downloads))))


def _summarize_file_types(items: list[dict]) -> str:
    docs = media = archives = others = 0
    for item in items:
        name = str(item.get("name") or item.get("path") or "")
        ext = Path(name).suffix.lower()
        if ext in DOCUMENT_EXTS:
            docs += 1
        elif ext in MEDIA_EXTS:
            media += 1
        elif ext in ARCHIVE_EXTS:
            archives += 1
        else:
            others += 1
    parts = []
    if docs:
        parts.append(f"文档 {docs}")
    if media:
        parts.append(f"媒体 {media}")
    if archives:
        parts.append(f"压缩包 {archives}")
    if others:
        parts.append(f"其他 {others}")
    return " · ".join(parts) if parts else f"共 {len(items)} 个文件"


class FeatureTileCard(SurfaceCard):
    """功能工作台 4 列交互磁贴。"""

    clicked = pyqtSignal()

    def __init__(
        self,
        *,
        title: str,
        subtitle: str,
        icon: FIF,
        accent_color: str,
        parent: QWidget | None = None,
    ):
        super().__init__(parent, radius=13)
        self.setMinimumHeight(124)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 15, 16, 14)
        layout.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(accent_icon_badge(icon, accent_color, 36, 18))
        top.addStretch(1)
        self.state_pill = CaptionLabel("已隐藏")
        self.state_pill.hide()
        top.addWidget(self.state_pill)
        layout.addLayout(top)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        title_label = StrongBodyLabel(title)
        title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        desc_label = CaptionLabel(subtitle)
        desc_label.setWordWrap(True)
        desc_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(title_label)
        text_col.addWidget(desc_label)
        layout.addLayout(text_col)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.stat_label = CaptionLabel("")
        self.stat_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        bottom.addWidget(self.stat_label, 1)
        arrow = icon_widget(FIF.CHEVRON_RIGHT_MED, 14)
        arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        bottom.addWidget(arrow)
        layout.addLayout(bottom)

    def update_state(self, *, stat_text: str, hidden: bool) -> None:
        self.stat_label.setText(stat_text)
        self.state_pill.setVisible(bool(hidden))

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class PluginQuickCard(SurfaceCard):
    """主页左下栏：扩展插件快控与隐藏选项卡一键恢复。"""

    open_plugin_requested = pyqtSignal(str)
    open_page_requested = pyqtSignal(str)

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent, radius=14)
        self.ctx = ctx
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(accent_icon_badge(FIF.DEVELOPER_TOOLS, "#8b5cf6", 34, 17))
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        title_col.addWidget(StrongBodyLabel("扩展插件与工作空间"))
        self.subtitle_label = CaptionLabel("插件在独立进程运行，按需加载到工作空间")
        title_col.addWidget(self.subtitle_label)
        header.addLayout(title_col, 1)
        header.addWidget(
            make_button(
                "管理选项卡",
                transparent=True,
                icon=FIF.ADD,
                on_click=self.ctx.open_workspace_manager,
            )
        )
        header.addWidget(
            make_button(
                "插件广场",
                icon=FIF.SHOPPING_CART,
                on_click=lambda: self.open_page_requested.emit("plugin_market"),
            )
        )
        layout.addLayout(header)

        self.list_layout = QVBoxLayout()
        self.list_layout.setSpacing(8)
        layout.addLayout(self.list_layout)
        layout.addStretch(1)

    def update_data(self) -> None:
        clear_layout(self.list_layout)
        plugins = self.ctx.plugins.all_plugins()
        loaded = set(self.ctx.workspace.loaded_plugin_ids())

        if plugins:
            self.subtitle_label.setText(
                f"已安装 {len(plugins)} 个插件 · 工作空间已加载 {len(loaded)} 个"
            )
            for record in plugins[:4]:
                is_loaded = record.plugin_id in loaded
                running = is_loaded and self.ctx.plugin_processes.is_running(record.plugin_id)
                box = _InsetBox(10, self)
                row = QHBoxLayout(box)
                row.setContentsMargins(12, 10, 12, 10)
                row.setSpacing(10)
                avatar = plugin_avatar(record.glyph, record.icon_path)
                avatar.setRadius(17)
                row.addWidget(avatar)

                info = QVBoxLayout()
                info.setSpacing(1)
                info.addWidget(StrongBodyLabel(f"{record.name} v{record.version}"))
                desc = CaptionLabel(record.description or "独立进程插件")
                desc.setWordWrap(True)
                info.addWidget(desc)
                row.addLayout(info, 1)

                if running:
                    row.addWidget(status_pill("运行中", tone="success"))
                elif is_loaded:
                    row.addWidget(status_pill("已加载", tone="accent"))
                else:
                    row.addWidget(status_pill("未加载"))

                row.addWidget(
                    make_button(
                        "打开" if is_loaded else "加载",
                        primary=not is_loaded,
                        icon=FIF.PLAY if not is_loaded else FIF.RIGHT_ARROW,
                        on_click=lambda _=False, pid=record.plugin_id: (
                            self.open_plugin_requested.emit(pid)
                        ),
                    )
                )
                self.list_layout.addWidget(box)
        else:
            self.subtitle_label.setText("尚未安装本地插件 · 精选官方扩展推荐")
            previews = (
                ("◍", "内存优化", "一键清理工作集，释放后台闲置内存资源"),
                ("↗", "Clash-Verge 规则代理", "内置 mihomo 核心，同步规则与测速分流一站完成"),
            )
            for glyph, name, desc in previews:
                box = _InsetBox(10, self)
                row = QHBoxLayout(box)
                row.setContentsMargins(12, 10, 12, 10)
                row.setSpacing(10)
                avatar = plugin_avatar(glyph)
                avatar.setRadius(17)
                row.addWidget(avatar)
                info = QVBoxLayout()
                info.setSpacing(1)
                info.addWidget(StrongBodyLabel(name))
                info.addWidget(CaptionLabel(desc))
                row.addLayout(info, 1)
                row.addWidget(
                    make_button(
                        "去安装",
                        transparent=True,
                        icon=FIF.DOWNLOAD,
                        on_click=lambda: self.open_page_requested.emit("plugin_market"),
                    )
                )
                self.list_layout.addWidget(box)

        hidden_ids = [
            pid for pid in self.ctx.workspace.hidden_pages if pid in PAGE_SPECS_BY_ID
        ]
        if hidden_ids:
            restore_box = _InsetBox(10, self)
            restore_row = QHBoxLayout(restore_box)
            restore_row.setContentsMargins(12, 8, 12, 8)
            restore_row.setSpacing(8)
            names = "、".join(PAGE_SPECS_BY_ID[pid].title for pid in hidden_ids)
            restore_row.addWidget(CaptionLabel(f"已隐藏侧栏页：{names}"), 1)
            restore_row.addWidget(
                make_button(
                    "恢复全部",
                    transparent=True,
                    icon=FIF.VIEW if hasattr(FIF, "VIEW") else FIF.ADD,
                    on_click=self._restore_hidden_pages,
                )
            )
            self.list_layout.addWidget(restore_box)

    def _restore_hidden_pages(self) -> None:
        for pid in list(self.ctx.workspace.hidden_pages):
            self.ctx.workspace.set_hidden(pid, False)
        self.ctx.save_workspace()
        self.ctx.notify("已恢复所有隐藏的工作空间选项卡", "success")


class SystemActivityCard(SurfaceCard):
    """主页右下栏：服务就绪度条 + 最近共享/下载动态时间线。"""

    open_page_requested = pyqtSignal(str)

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent, radius=14)
        self.ctx = ctx
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(accent_icon_badge(FIF.SPEED_HIGH, "#10b981", 34, 17))
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        title_col.addWidget(StrongBodyLabel("服务就绪度与最近动态"))
        title_col.addWidget(CaptionLabel("本地端口、穿透隧道状态与最近传输记录"))
        header.addLayout(title_col, 1)
        header.addWidget(
            make_button(
                "设置",
                transparent=True,
                icon=FIF.SETTING,
                on_click=lambda: self.open_page_requested.emit("settings:general"),
            )
        )
        layout.addLayout(header)

        # 服务状态条
        self.status_strip = _InsetBox(10, self)
        strip_layout = QHBoxLayout(self.status_strip)
        strip_layout.setContentsMargins(12, 9, 12, 9)
        strip_layout.setSpacing(10)

        self.embedded_pill = status_pill("内嵌服务待命", FIF.SYNC)
        self.npc_pill = status_pill("NPC 未配置", FIF.VPN)
        strip_layout.addWidget(self.embedded_pill)
        strip_layout.addWidget(self.npc_pill)
        strip_layout.addStretch(1)
        self.open_dir_btn = make_button(
            "下载目录",
            transparent=True,
            icon=FIF.FOLDER,
            on_click=self._open_download_dir,
        )
        strip_layout.addWidget(self.open_dir_btn)
        layout.addWidget(self.status_strip)

        self.timeline_layout = QVBoxLayout()
        self.timeline_layout.setSpacing(6)
        layout.addLayout(self.timeline_layout)
        layout.addStretch(1)

    def _open_download_dir(self) -> None:
        target = Path(self.ctx.config.download_dir)
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def update_data(self, activities: list[dict]) -> None:
        port = self.ctx.config.local_api_port
        if self.ctx.embedded.running:
            self.embedded_pill.setText(f"内嵌服务 :{port}")
            self.embedded_pill.set_tone("success")
        else:
            self.embedded_pill.setText(f"端口 :{port} 待命")
            self.embedded_pill.set_tone("")

        npc_installed = npc_exe_path().is_file()
        npc_ready = npc_installed and bool((self.ctx.config.nps.vkey or "").strip())
        if npc_ready:
            self.npc_pill.setText("NPC 隧道已就绪")
            self.npc_pill.set_tone("success")
        elif npc_installed:
            self.npc_pill.setText("NPC 已安装 · 待配置")
            self.npc_pill.set_tone("warning")
        else:
            self.npc_pill.setText("NPC 未配置")
            self.npc_pill.set_tone("")

        self.open_dir_btn.setToolTip(f"打开默认下载目录：{self.ctx.config.download_dir}")

        clear_layout(self.timeline_layout)
        rows = [item for item in (activities or []) if isinstance(item, dict)]
        if rows:
            tone_map = {"accent": "#4f8cff", "success": "#3fb950", "warning": "#d29922"}
            for item in rows[:4]:
                box = _InsetBox(9, self)
                row = QHBoxLayout(box)
                row.setContentsMargins(12, 8, 12, 8)
                row.setSpacing(10)
                dot = CaptionLabel("●")
                dot.setStyleSheet(
                    f"color: {tone_map.get(str(item.get('tone') or ''), '#8b949e')};"
                )
                row.addWidget(dot)
                text_col = QVBoxLayout()
                text_col.setSpacing(1)
                text_col.addWidget(StrongBodyLabel(str(item.get("title") or "")))
                detail = str(item.get("detail") or "")
                if detail:
                    text_col.addWidget(CaptionLabel(detail))
                row.addLayout(text_col, 1)
                row.addWidget(CaptionLabel(relative_time(item.get("time"))))
                self.timeline_layout.addWidget(box)
            return

        guides = (
            (FIF.UP, "#4f8cff", "上传文件至个人网盘", "备份文件到云端，随时生成公开分享链接", "my_shares"),
            (FIF.VPN, "#10b981", "配置 NPC 内网穿透", "在设置页一键配置主机与 RDP 公网隧道", "settings:npc"),
            (FIF.PROJECTOR, "#8b5cf6", "添加常用 RDP 主机", "本机加密保存凭据，一键调用系统远程桌面", "rdp"),
        )
        for icon, color, title, desc, page_id in guides:
            box = _InsetBox(9, self)
            row = QHBoxLayout(box)
            row.setContentsMargins(12, 8, 12, 8)
            row.setSpacing(10)
            row.addWidget(accent_icon_badge(icon, color, 30, 15))
            text_col = QVBoxLayout()
            text_col.setSpacing(1)
            text_col.addWidget(StrongBodyLabel(title))
            text_col.addWidget(CaptionLabel(desc))
            row.addLayout(text_col, 1)
            row.addWidget(
                make_button(
                    "前往",
                    transparent=True,
                    icon=FIF.CHEVRON_RIGHT_MED,
                    on_click=lambda _=False, pid=page_id: self.open_page_requested.emit(pid),
                )
            )
            self.timeline_layout.addWidget(box)
