"""统一设置与用户中心：左侧分组导航 + 右侧详情双栏布局。"""
from __future__ import annotations

import re
from pathlib import Path

from PyQt6.QtCore import QRectF, QSize, QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QIntValidator, QKeyEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    AvatarWidget,
    BodyLabel,
    CaptionLabel,
    CheckBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PasswordLineEdit,
    SearchLineEdit,
    SegmentedWidget,
    Slider,
    StrongBodyLabel,
    SwitchButton,
    TitleLabel,
    isDarkTheme,
)

from ..api_client import ApiClient
from ..compat import ServerCompatibility
from ..config import build_server_url, normalize_server_url, split_server_url
from ..file_utils import GIB, human_size
from ..paths import VERSION, app_data_dir, config_path, install_dir
from ..services.autostart import (
    autostart_enabled,
    autostart_supported,
    set_autostart,
)
from ..services.credential_store import CredentialStore
from ..services.plugin_market import normalize_market_url
from ..services.update_service import UpdateInfo, check_for_updates
from ..widgets.common import (
    Banner,
    EmptyState,
    SegmentedStorageBar,
    StatusPill,
    ask_confirm,
    build_default_avatar,
    icon_button,
    icon_widget,
    make_button,
    status_pill,
)
from ..widgets.surface import (
    BUTTON_RADIUS_MAX,
    BUTTON_RADIUS_MIN,
    apply_window_surface,
    connect_surface_changed,
    current_surface_mode,
    glass_control_qss,
    normalize_button_radius,
    paint_ambient_backdrop,
    paint_glass_panel,
    set_global_button_radius,
)
from ..workers import FunctionWorker
from .npc import NpcSettingsPanel
from .nps_tunnels import NpsTunnelPanel
from .update_dialog import UpdateDialog


class _SettingsNavButton(QPushButton):
    """左侧设置菜单项：圆角胶囊高亮选中态。"""

    def __init__(self, icon: FIF, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self._fif = icon
        self._selected = False
        self.setCheckable(True)
        self.setFixedHeight(34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(15, 15))
        self.apply_theme()

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self.setChecked(self._selected)
        self.apply_theme()

    def apply_theme(self) -> None:
        self.setIcon(self._fif.icon())
        dark = isDarkTheme()
        text_color = "#f0f4ff" if dark else "#111827"
        muted_color = "#cbd5e1" if dark else "#374151"
        if self._selected:
            bg = "rgba(255, 255, 255, 24)" if dark else "rgba(37, 99, 235, 22)"
            fg = "#ffffff" if dark else "#1d4ed8"
            weight = "600"
        else:
            bg = "transparent"
            fg = muted_color
            weight = "400"
        hover_bg = "rgba(255, 255, 255, 14)" if dark else "rgba(15, 23, 42, 10)"
        glass = current_surface_mode() == "liquid_glass"
        border_rule = (
            ("1px solid rgba(255, 255, 255, 42)" if dark else "1px solid rgba(37, 99, 235, 65)")
            if (self._selected and glass)
            else "none"
        )
        self.setStyleSheet(
            f"_SettingsNavButton {{"
            f"background-color: {bg};"
            f"color: {fg};"
            f"border: {border_rule};"
            f"border-radius: 8px;"
            f"padding: 0 12px;"
            f"text-align: left;"
            f"font-weight: {weight};"
            f"font-size: 13px;"
            f"}}"
            f"_SettingsNavButton:hover {{"
            f"background-color: {bg if self._selected else hover_bg};"
            f"color: {text_color};"
            f"}}"
        )


class _ChoiceCard(QFrame):
    """可视化单选卡片（用于主题与列表排版选择）。"""

    clicked = pyqtSignal()

    def __init__(
        self,
        icon: FIF,
        title: str,
        description: str,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._selected = False
        self._hovered = False
        self.setFixedHeight(106)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)
        self._icon_widget = icon_widget(icon, 18)
        layout.addWidget(self._icon_widget, 0, Qt.AlignmentFlag.AlignLeft)
        self._title_label = StrongBodyLabel(title)
        layout.addWidget(self._title_label)
        self._desc_label = CaptionLabel(description)
        self._desc_label.setWordWrap(True)
        layout.addWidget(self._desc_label)
        layout.addStretch(1)
        self.apply_theme()

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self.apply_theme()

    def apply_theme(self) -> None:
        self.setStyleSheet("_ChoiceCard { background: transparent; border: none; }")
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        paint_glass_panel(
            painter,
            QRectF(0.6, 0.6, self.width() - 1.2, self.height() - 1.2),
            12.0,
            kind="card",
            hovered=self._hovered,
            selected=self._selected,
        )

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _AutoHeightStack(QStackedWidget):
    """按当前可见子页面自适应高度的栈容器，避免高页面撑开短页面。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.currentChanged.connect(self._sync_policies)

    def _sync_policies(self, index: int) -> None:
        for i in range(self.count()):
            widget = self.widget(i)
            if widget is None:
                continue
            policy = widget.sizePolicy()
            policy.setVerticalPolicy(
                QSizePolicy.Policy.Maximum if i == index else QSizePolicy.Policy.Ignored
            )
            widget.setSizePolicy(policy)
        self.adjustSize()
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        current = self.currentWidget()
        return current.sizeHint() if current is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        current = self.currentWidget()
        return current.minimumSizeHint() if current is not None else super().minimumSizeHint()


class _GlassGroupBox(QFrame):
    """液态玻璃分段卡片主容器。"""

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        paint_glass_panel(
            painter,
            QRectF(0.6, 0.6, self.width() - 1.2, self.height() - 1.2),
            12.0,
            kind="card",
        )


class _SettingGroupCard(QWidget):
    """带外置组标题的圆角分段设置卡片，行间自动插入细分割线。"""

    def __init__(
        self,
        title: str = "",
        subtitle: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._dividers: list[QFrame] = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        if title or subtitle:
            header_box = QWidget(self)
            header_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
            h_layout = QVBoxLayout(header_box)
            h_layout.setContentsMargins(0, 0, 0, 0)
            h_layout.setSpacing(2)
            if title:
                t_lbl = StrongBodyLabel(title)
                t_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
                h_layout.addWidget(t_lbl)
            if subtitle:
                sub = CaptionLabel(subtitle)
                sub.setWordWrap(True)
                sub.setTextColor(QColor("#64748b"), QColor("#8b95a7"))
                sub.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
                h_layout.addWidget(sub)
            outer.addWidget(header_box)

        self.card = _GlassGroupBox(self)
        self.card.setObjectName("SettingGroupBox")
        self.card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._card_layout = QVBoxLayout(self.card)
        self._card_layout.setContentsMargins(0, 0, 0, 0)
        self._card_layout.setSpacing(0)
        outer.addWidget(self.card)
        self.apply_theme()

    def _add_divider(self) -> None:
        if self._card_layout.count() == 0:
            return
        line = QFrame(self.card)
        line.setFixedHeight(1)
        self._dividers.append(line)
        self._card_layout.addWidget(line)
        self._style_divider(line)

    def _style_divider(self, line: QFrame) -> None:
        color = "rgba(255, 255, 255, 14)" if isDarkTheme() else "rgba(15, 23, 42, 14)"
        line.setStyleSheet(f"background-color: {color}; border: none;")

    def add_row(
        self,
        title: str,
        description: str = "",
        control: QWidget | None = None,
    ) -> QWidget:
        self._add_divider()
        row = QWidget(self.card)
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(18, 12, 18, 12)
        row_layout.setSpacing(16)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(3)
        text_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        t_lbl = BodyLabel(title)
        t_lbl.setStyleSheet("font-weight: 500;")
        t_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        text_col.addWidget(t_lbl)
        if description:
            desc = CaptionLabel(description)
            desc.setWordWrap(True)
            desc.setTextColor(QColor("#64748b"), QColor("#8b95a7"))
            desc.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
            text_col.addWidget(desc)
        row_layout.addLayout(text_col, 1)

        if control is not None:
            row_layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self._card_layout.addWidget(row)
        return row

    def add_widget(self, widget: QWidget, margins: tuple[int, int, int, int] = (18, 12, 18, 12)) -> None:
        self._add_divider()
        wrap = QWidget(self.card)
        wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        wrap_layout = QVBoxLayout(wrap)
        wrap_layout.setContentsMargins(*margins)
        wrap_layout.setSpacing(8)
        wrap_layout.addWidget(widget)
        self._card_layout.addWidget(wrap)

    def apply_theme(self) -> None:
        self.card.update()
        for line in self._dividers:
            self._style_divider(line)


class SettingsCenter(QWidget):
    """统一设置与用户中心（左菜单 + 右内容双栏，覆盖主窗口客户区）。"""

    avatar_requested = pyqtSignal()
    nickname_requested = pyqtSignal()
    password_requested = pyqtSignal()

    LEFT_WIDTH = 236

    def __init__(self, ctx, parent: QWidget):
        super().__init__(parent)
        self.ctx = ctx
        self._worker: FunctionWorker | None = None
        self._auth_worker: FunctionWorker | None = None
        self._profile_worker: FunctionWorker | None = None
        self._drive_worker: FunctionWorker | None = None
        self._update_worker: FunctionWorker | None = None
        self._latest_update: UpdateInfo | None = None
        self._update_auto = False
        self._update_dialog: UpdateDialog | None = None
        self._syncing_autostart = False
        self._current_section = "account"
        self._nav_buttons: dict[str, _SettingsNavButton] = {}
        self._nav_meta: dict[str, dict] = {}
        self._group_headers: list[tuple[CaptionLabel, list[str]]] = []
        self._section_pages: dict[str, QWidget] = {}
        self._section_titles: dict[str, tuple[str, str]] = {}
        self._group_cards: list[_SettingGroupCard] = []
        self._choice_cards: list[_ChoiceCard] = []

        self.setObjectName("SettingsCenter")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._build()
        self.ctx.theme.theme_changed.connect(self._on_theme_changed)
        self.ctx.server_compat_changed.connect(self._on_compat_changed)
        connect_surface_changed(self._on_theme_changed)
        self._on_theme_changed()
        self._sync_account_state()
        self.hide()

    # ------------------------------------------------------------------ 整体骨架
    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 左侧导航栏
        self.left_pane = QFrame(self)
        self.left_pane.setObjectName("SettingsLeftPane")
        self.left_pane.setFixedWidth(self.LEFT_WIDTH)
        left_layout = QVBoxLayout(self.left_pane)
        left_layout.setContentsMargins(14, 14, 14, 14)
        left_layout.setSpacing(8)

        self.back_btn = make_button(
            "返回工作空间",
            transparent=True,
            icon=FIF.RETURN,
            on_click=self.close_panel,
        )
        left_layout.addWidget(self.back_btn, 0, Qt.AlignmentFlag.AlignLeft)

        self.search_edit = SearchLineEdit(self.left_pane)
        self.search_edit.setPlaceholderText("搜索设置")
        self.search_edit.textChanged.connect(self._filter_nav)
        left_layout.addWidget(self.search_edit)
        left_layout.addSpacing(2)

        nav_scroll = QScrollArea(self.left_pane)
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        nav_scroll.viewport().setAutoFillBackground(False)
        nav_host = QWidget()
        nav_host.setAutoFillBackground(False)
        nav_host.setStyleSheet("background: transparent;")
        self._nav_layout = QVBoxLayout(nav_host)
        self._nav_layout.setContentsMargins(0, 2, 0, 2)
        self._nav_layout.setSpacing(3)
        nav_scroll.setWidget(nav_host)
        left_layout.addWidget(nav_scroll, 1)

        # 左下角用户底栏
        self.footer_card = QFrame(self.left_pane)
        self.footer_card.setObjectName("SettingsFooterUser")
        self.footer_card.setCursor(Qt.CursorShape.PointingHandCursor)
        footer_layout = QHBoxLayout(self.footer_card)
        footer_layout.setContentsMargins(8, 8, 8, 8)
        footer_layout.setSpacing(10)
        self.footer_avatar = AvatarWidget(self.footer_card)
        self.footer_avatar.setRadius(18)
        footer_layout.addWidget(self.footer_avatar)
        footer_text = QVBoxLayout()
        footer_text.setSpacing(1)
        self.footer_name = StrongBodyLabel("本地用户")
        self.footer_sub = CaptionLabel("点击登录")
        footer_text.addWidget(self.footer_name)
        footer_text.addWidget(self.footer_sub)
        footer_layout.addLayout(footer_text, 1)
        self.footer_card.mouseReleaseEvent = lambda e: (  # type: ignore[method-assign]
            self.select_section("account")
            if e.button() == Qt.MouseButton.LeftButton
            else None
        )
        left_layout.addWidget(self.footer_card)
        root.addWidget(self.left_pane)

        # 右侧内容区
        self.right_pane = QFrame(self)
        self.right_pane.setObjectName("SettingsRightPane")
        right_outer = QVBoxLayout(self.right_pane)
        right_outer.setContentsMargins(0, 0, 0, 0)
        right_outer.setSpacing(0)

        self.right_scroll = QScrollArea(self.right_pane)
        self.right_scroll.setWidgetResizable(True)
        self.right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.right_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.right_scroll.viewport().setAutoFillBackground(False)

        scroll_container = QWidget()
        scroll_container.setAutoFillBackground(False)
        scroll_container.setStyleSheet("background: transparent;")
        container_layout = QHBoxLayout(scroll_container)
        container_layout.setContentsMargins(40, 28, 40, 36)

        content_col = QWidget()
        content_col.setMaximumWidth(860)
        content_col.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        col_layout = QVBoxLayout(content_col)
        col_layout.setContentsMargins(0, 0, 0, 0)
        col_layout.setSpacing(20)
        col_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        head_widget = QWidget(content_col)
        head_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        head_row = QHBoxLayout(head_widget)
        head_row.setContentsMargins(0, 0, 0, 0)
        head_text = QVBoxLayout()
        head_text.setSpacing(4)
        self.page_title = TitleLabel("账户与安全")
        self.page_subtitle = CaptionLabel("")
        self.page_subtitle.setWordWrap(True)
        self.page_subtitle.setTextColor(QColor("#64748b"), QColor("#8b95a7"))
        head_text.addWidget(self.page_title)
        head_text.addWidget(self.page_subtitle)
        head_row.addLayout(head_text, 1)
        head_row.addWidget(
            icon_button(FIF.CLOSE, tooltip="关闭设置 (Esc)", on_click=self.close_panel),
            0,
            Qt.AlignmentFlag.AlignTop,
        )
        col_layout.addWidget(head_widget)

        self.section_stack = _AutoHeightStack()
        col_layout.addWidget(self.section_stack)

        container_layout.addWidget(content_col, 1, Qt.AlignmentFlag.AlignTop)
        self.right_scroll.setWidget(scroll_container)
        right_outer.addWidget(self.right_scroll, 1)
        root.addWidget(self.right_pane, 1)

        # 构建全部 9 个子页面 + 搜空页
        self._build_sections()
        self.empty_search_page = EmptyState(
            "未找到匹配的设置",
            "请尝试搜索其他关键词，例如：头像、密码、主题、服务器、NPC、隧道、下载。",
            FIF.SEARCH,
        )
        self.section_stack.addWidget(self.empty_search_page)
        self.select_section("account")

    def _add_nav_group(self, title: str, items: list[tuple[str, FIF, str, str, str]]) -> None:
        header = CaptionLabel(title)
        header.setTextColor(QColor("#64748b"), QColor("#7d8797"))
        header.setContentsMargins(10, 12, 10, 4)
        self._nav_layout.addWidget(header)
        keys: list[str] = []
        for key, icon, label, subtitle, keywords in items:
            btn = _SettingsNavButton(icon, label, self.left_pane)
            btn.clicked.connect(lambda _=False, k=key: self.select_section(k))
            self._nav_layout.addWidget(btn)
            self._nav_buttons[key] = btn
            self._nav_meta[key] = {
                "title": label,
                "subtitle": subtitle,
                "keywords": f"{label} {subtitle} {keywords}".lower(),
            }
            self._section_titles[key] = (label, subtitle)
            keys.append(key)
        self._group_headers.append((header, keys))

    def _register_section(self, key: str, widget: QWidget) -> None:
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        if widget.layout() is not None:
            widget.layout().setSpacing(18)
        self._section_pages[key] = widget
        self.section_stack.addWidget(widget)

    def _build_sections(self) -> None:
        self._add_nav_group(
            "账户",
            [
                ("account", FIF.PEOPLE, "账户与安全", "登录注册、个人头像、昵称、配额与密码安全", "用户 头像 昵称 密码 登录 注册 退出"),
            ],
        )
        self._add_nav_group(
            "设置",
            [
                ("general", FIF.SETTING, "通用", "开机启动、工作空间选项卡与本地目录", "启动 自启 托盘 工作空间 选项卡"),
                ("appearance", FIF.BRIGHTNESS, "外观", "深浅主题、列表排版、表面质感与按键圆角", "主题 深色 浅色 排版 紧凑 宽松 液态玻璃 圆角 按键 个性化"),
                ("transfer", FIF.DOWNLOAD, "下载与传输", "默认下载路径、本地代理端口与 OSS 传输说明", "下载 目录 路径 代理 oss"),
            ],
        )
        self._add_nav_group(
            "连接与扩展",
            [
                ("server", FIF.GLOBE, "服务器连接", "配置 ECS 服务器地址、端口与协议兼容检测", "ecs ip 端口 协议 连接 测试"),
                ("npc", FIF.VPN, "NPC 内网穿透", "客户端 NPC 安装、npc.conf 配置与自动配置", "npc nps 穿透 vkey 端口"),
                ("tunnels", FIF.CONNECT, "NPS 隧道管理", "创建与管理 NPS 主机和 TCP 转发隧道", "隧道 转发 主机 端口 tcp"),
                ("plugins", FIF.APPLICATION, "插件与工作空间", "插件广场源地址、已加载插件与进程管理", "插件 市场 扩展 工作空间"),
            ],
        )
        self._add_nav_group(
            "系统",
            [
                ("about", FIF.INFO, "关于与更新", "版本检查更新、下载页与本地配置文件", "版本 更新 检查 关于 配置"),
            ],
        )
        self._nav_layout.addStretch(1)

        self._register_section("account", self._build_account_section())
        self._register_section("general", self._build_general_section())
        self._register_section("appearance", self._build_appearance_section())
        self._register_section("transfer", self._build_transfer_section())
        self._register_section("server", self._build_server_section())
        self._register_section("npc", self._build_npc_section())
        self._register_section("tunnels", self._build_tunnels_section())
        self._register_section("plugins", self._build_plugins_section())
        self._register_section("about", self._build_about_section())

    # ------------------------------------------------------------------ 1) 账户与安全
    def _build_account_section(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        self.stack = _AutoHeightStack()
        self.login_page = self._build_login_page()
        self.profile_page = self._build_profile_page()
        self.stack.addWidget(self.login_page)
        self.stack.addWidget(self.profile_page)
        layout.addWidget(self.stack)
        return host

    def _build_login_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        offline_group = _SettingGroupCard("当前未登录")
        self._group_cards.append(offline_group)
        offline_group.add_row(
            "本地离线体验模式",
            "登录 NexHub 账号后即可解锁个人云端网盘、修改头像与昵称、查看空间配额及管理安全密码。",
            make_button(
                "立即登录 / 注册",
                primary=True,
                icon=FIF.FINGERPRINT,
                on_click=self._switch_to_login_panel,
            ),
        )
        layout.addWidget(offline_group)

        srv_group = _SettingGroupCard("服务器连接快捷预览")
        self._group_cards.append(srv_group)
        self.offline_server_label = CaptionLabel(self.ctx.config.server_url)
        srv_group.add_row(
            "当前目标服务器",
            "如需调整 IP、端口或协议，可前往「服务器连接」设置。",
            make_button(
                "前往修改地址",
                icon=FIF.GLOBE,
                on_click=lambda: self.select_section("server"),
            ),
        )
        srv_group.add_widget(self.offline_server_label)
        layout.addWidget(srv_group)
        return page

    def _switch_to_login_panel(self) -> None:
        self.close_panel()
        self.ctx.open_account_panel()

    def _build_login_form(self) -> QWidget:
        form = QWidget()
        layout = QVBoxLayout(form)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        layout.addWidget(CaptionLabel("账号或昵称"))
        self.username_edit = LineEdit()
        self.username_edit.setPlaceholderText("请输入用户名或昵称")
        layout.addWidget(self.username_edit)

        layout.addWidget(CaptionLabel("密码"))
        self.password_edit = PasswordLineEdit()
        self.password_edit.setPlaceholderText("请输入密码")
        self.password_edit.returnPressed.connect(self._login)
        layout.addWidget(self.password_edit)

        self.remember_check = CheckBox("记住我（本机 DPAPI 加密保存，下次自动登录）")
        layout.addWidget(self.remember_check)

        self.login_status = CaptionLabel("")
        self.login_status.setWordWrap(True)
        layout.addWidget(self.login_status)

        btn_row = QHBoxLayout()
        self.login_button = make_button(
            "登录 NexHub", primary=True, icon=FIF.FINGERPRINT, on_click=self._login
        )
        btn_row.addWidget(self.login_button)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        return form

    def _build_register_form(self) -> QWidget:
        form = QWidget()
        layout = QVBoxLayout(form)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        layout.addWidget(CaptionLabel("用户名（3-32 位字母、数字、_ . -）"))
        self.register_username_edit = LineEdit()
        self.register_username_edit.setPlaceholderText("例如 alice")
        layout.addWidget(self.register_username_edit)

        layout.addWidget(CaptionLabel("显示名称（可选）"))
        self.register_display_edit = LineEdit()
        self.register_display_edit.setPlaceholderText("例如 张三")
        layout.addWidget(self.register_display_edit)

        layout.addWidget(CaptionLabel("密码（至少 10 位）"))
        self.register_password_edit = PasswordLineEdit()
        self.register_password_edit.setPlaceholderText("请输入至少 10 位密码")
        layout.addWidget(self.register_password_edit)

        layout.addWidget(CaptionLabel("确认密码"))
        self.register_confirm_edit = PasswordLineEdit()
        self.register_confirm_edit.setPlaceholderText("请再次输入密码")
        self.register_confirm_edit.returnPressed.connect(self._register)
        layout.addWidget(self.register_confirm_edit)

        self.register_status = CaptionLabel("")
        self.register_status.setWordWrap(True)
        layout.addWidget(self.register_status)

        btn_row = QHBoxLayout()
        self.register_button = make_button(
            "提交注册", primary=True, icon=FIF.ADD, on_click=self._register
        )
        btn_row.addWidget(self.register_button)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        return form

    def _build_profile_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        # 分组 1：个人资料
        profile_group = _SettingGroupCard("个人资料", "管理头像、显示昵称与个人云端存储配额")
        self._group_cards.append(profile_group)

        avatar_ctrl = QWidget()
        av_row = QHBoxLayout(avatar_ctrl)
        av_row.setContentsMargins(0, 0, 0, 0)
        av_row.setSpacing(10)
        self.profile_avatar = AvatarWidget(avatar_ctrl)
        self.profile_avatar.setRadius(24)
        av_row.addWidget(self.profile_avatar)
        self.profile_role_pill = StatusPill("普通用户", FIF.PEOPLE, tone="success")
        av_row.addWidget(self.profile_role_pill)
        av_row.addWidget(
            make_button("更换头像", icon=FIF.CAMERA, on_click=self.avatar_requested.emit)
        )
        self.profile_name_caption = CaptionLabel("")
        profile_group.add_row("账号与头像", "支持 PNG / JPG / WEBP 图片", avatar_ctrl)

        nick_box = QWidget()
        nick_row = QHBoxLayout(nick_box)
        nick_row.setContentsMargins(0, 0, 0, 0)
        nick_row.setSpacing(8)
        self.nickname_edit = LineEdit()
        self.nickname_edit.setPlaceholderText("输入新昵称（1-32 字符）")
        self.nickname_edit.setMaxLength(32)
        self.nickname_edit.setFixedWidth(210)
        self.nickname_edit.returnPressed.connect(self._save_nickname)
        nick_row.addWidget(self.nickname_edit)
        self.nickname_save_btn = make_button(
            "保存昵称", primary=True, icon=FIF.SAVE, on_click=self._save_nickname
        )
        nick_row.addWidget(self.nickname_save_btn)
        profile_group.add_row("显示昵称", "仅用于界面展示，登录用户名保持不变", nick_box)

        quota_widget = QWidget()
        q_col = QVBoxLayout(quota_widget)
        q_col.setContentsMargins(0, 0, 0, 0)
        q_col.setSpacing(6)
        q_top = QHBoxLayout()
        self.acct_quota_label = BodyLabel("个人网盘配额加载中...")
        self.acct_quota_pct = CaptionLabel("--")
        q_top.addWidget(self.acct_quota_label)
        q_top.addStretch(1)
        q_top.addWidget(self.acct_quota_pct)
        q_col.addLayout(q_top)
        self.acct_quota_bar = SegmentedStorageBar(quota_widget)
        q_col.addWidget(self.acct_quota_bar)
        profile_group.add_widget(quota_widget)
        layout.addWidget(profile_group)

        # 分组 2：安全与会话
        sec_group = _SettingGroupCard("安全与会话", "修改登录密码、管理自动登录凭据或退出账号")
        self._group_cards.append(sec_group)

        pwd_box = QWidget()
        pwd_col = QVBoxLayout(pwd_box)
        pwd_col.setContentsMargins(0, 0, 0, 0)
        pwd_col.setSpacing(8)
        pwd_row = QHBoxLayout()
        pwd_row.setSpacing(8)
        self.old_pwd_edit = PasswordLineEdit()
        self.old_pwd_edit.setPlaceholderText("当前密码")
        self.new_pwd_edit = PasswordLineEdit()
        self.new_pwd_edit.setPlaceholderText("新密码（至少 10 位）")
        self.confirm_pwd_edit = PasswordLineEdit()
        self.confirm_pwd_edit.setPlaceholderText("确认新密码")
        pwd_row.addWidget(self.old_pwd_edit, 1)
        pwd_row.addWidget(self.new_pwd_edit, 1)
        pwd_row.addWidget(self.confirm_pwd_edit, 1)
        pwd_col.addLayout(pwd_row)
        pwd_btn_row = QHBoxLayout()
        self.pwd_status_label = CaptionLabel("修改后其他设备上的旧登录状态不会自动失效。")
        pwd_btn_row.addWidget(self.pwd_status_label, 1)
        self.pwd_save_btn = make_button(
            "更新密码", primary=True, icon=FIF.FINGERPRINT, on_click=self._save_password
        )
        pwd_btn_row.addWidget(self.pwd_save_btn)
        pwd_col.addLayout(pwd_btn_row)
        sec_group.add_widget(pwd_box)

        self.cred_status_pill = StatusPill("未记住凭据", FIF.INFO)
        sec_group.add_row(
            "本机凭据保存",
            "使用 Windows DPAPI + AES-GCM 加密存储",
            self.cred_status_pill,
        )
        sec_group.add_row(
            "退出当前账号",
            "退出后将回到离线演示模式，本地配置与主题会保留",
            make_button("退出登录", icon=FIF.CANCEL, on_click=self._logout),
        )
        layout.addWidget(sec_group)

        # 分组 3：管理员快捷入口
        self.admin_group = _SettingGroupCard("管理员入口", "快速跳转全站服务器管理与网页后台")
        self._group_cards.append(self.admin_group)
        admin_btns = QWidget()
        ab_row = QHBoxLayout(admin_btns)
        ab_row.setContentsMargins(0, 0, 0, 0)
        ab_row.setSpacing(8)
        ab_row.addWidget(
            make_button(
                "打开服务器管理",
                primary=True,
                icon=FIF.SPEED_HIGH,
                on_click=self._open_dashboard,
            )
        )
        ab_row.addWidget(
            make_button("网页后台", icon=FIF.LINK, on_click=self._open_web_admin)
        )
        self.admin_group.add_row("服务器与用户管理", "审核新用户、封号解封、调整配额与清理文件", admin_btns)
        layout.addWidget(self.admin_group)
        return page

    # ------------------------------------------------------------------ 2) 通用
    def _build_general_section(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        startup_group = _SettingGroupCard("启动与窗口行为")
        self._group_cards.append(startup_group)
        self.autostart_switch = SwitchButton()
        self.autostart_switch.setChecked(autostart_enabled())
        self.autostart_switch.setEnabled(autostart_supported())
        self.autostart_switch.checkedChanged.connect(self._on_autostart_changed)
        startup_hint = (
            "登录 Windows 后自动启动 NexHub 并最小化到系统托盘"
            if autostart_supported()
            else "当前系统不支持 Windows 开机自启"
        )
        startup_group.add_row("开机自动启动", startup_hint, self.autostart_switch)
        startup_group.add_row(
            "关闭主窗口时",
            "最小化到系统托盘保持设备在线心跳（可在托盘右键彻底退出）",
            StatusPill("最小化到托盘", FIF.INFO, tone="accent"),
        )
        layout.addWidget(startup_group)

        ws_group = _SettingGroupCard("工作空间")
        self._group_cards.append(ws_group)
        ws_group.add_row(
            "侧边栏选项卡与插件挂载",
            "自定义显示或隐藏「我的网盘」「共享广场」「RDP 主机」及已安装插件",
            make_button(
                "管理工作空间",
                icon=FIF.APPLICATION,
                on_click=self.ctx.open_workspace_manager,
            ),
        )
        layout.addWidget(ws_group)

        dir_group = _SettingGroupCard("本地数据目录")
        self._group_cards.append(dir_group)
        dir_group.add_row(
            "程序安装目录",
            str(install_dir()),
            make_button("打开目录", icon=FIF.APPLICATION, on_click=self._open_install_dir),
        )
        dir_group.add_row(
            "用户数据目录",
            f"{app_data_dir()}（包含 config.json、插件与日志）",
            make_button("打开目录", icon=FIF.FOLDER, on_click=self._open_data_dir),
        )
        layout.addWidget(dir_group)
        return host

    # ------------------------------------------------------------------ 3) 外观
    def _build_appearance_section(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)

        # 主题可视化卡片
        theme_box = QVBoxLayout()
        theme_box.setSpacing(8)
        theme_box.addWidget(StrongBodyLabel("颜色主题"))
        theme_cards_row = QHBoxLayout()
        theme_cards_row.setSpacing(12)
        self._theme_cards: dict[str, _ChoiceCard] = {}
        for key, icon, title, desc in (
            ("dark", FIF.QUIET_HOURS, "深色模式", "低眩光深邃暗色界面，适合夜间或长时间使用"),
            ("light", FIF.BRIGHTNESS, "浅色模式", "明亮通透的日间桌面质感，清晰柔和"),
            ("system", FIF.SYNC, "跟随系统", "自动跟随 Windows 深浅色主题实时切换"),
        ):
            card = _ChoiceCard(icon, title, desc, host)
            card.clicked.connect(lambda k=key: self.ctx.theme.set_theme(k))
            theme_cards_row.addWidget(card)
            self._theme_cards[key] = card
            self._choice_cards.append(card)
        theme_box.addLayout(theme_cards_row)
        layout.addLayout(theme_box)

        # 排版可视化双卡（复刻图二）
        density_box = QVBoxLayout()
        density_box.setSpacing(8)
        density_box.addWidget(StrongBodyLabel("列表排版布局"))
        density_cards_row = QHBoxLayout()
        density_cards_row.setSpacing(12)
        self._density_cards: dict[str, _ChoiceCard] = {}
        for key, icon, title, desc in (
            ("comfortable", FIF.ALIGNMENT, "宽松卡片", "保留舒适间距与完整信息展示，适合日常浏览"),
            ("compact", FIF.DOCUMENT, "紧凑列表", "单行显示更多网盘与共享条目，适合高频批量操作"),
        ):
            card = _ChoiceCard(icon, title, desc, host)
            card.clicked.connect(lambda k=key: self._set_density(k))
            density_cards_row.addWidget(card)
            self._density_cards[key] = card
            self._choice_cards.append(card)
        density_box.addLayout(density_cards_row)
        layout.addLayout(density_box)

        # 表面质感开关
        surface_group = _SettingGroupCard("全局视觉材质")
        self._group_cards.append(surface_group)
        self.surface_segment = SegmentedWidget()
        self.surface_segment.addItem("liquid_glass", "液态玻璃")
        self.surface_segment.addItem("solid", "经典实色")
        self.surface_segment.setFixedWidth(196)
        self.surface_segment.currentItemChanged.connect(self._on_surface_segment)
        surface_group.add_row(
            "卡片与窗体表面风格",
            "开启柔和渐变背景与薄晶玻璃按键；切换经典实色可获得纯色平面界面",
            self.surface_segment,
        )

        # 按键圆角滑块 + 实时数值 + 示例按键预览
        radius_box = QWidget()
        radius_row = QHBoxLayout(radius_box)
        radius_row.setContentsMargins(0, 0, 0, 0)
        radius_row.setSpacing(12)
        self.button_radius_slider = Slider(Qt.Orientation.Horizontal, radius_box)
        self.button_radius_slider.setRange(BUTTON_RADIUS_MIN, BUTTON_RADIUS_MAX)
        self.button_radius_slider.setFixedWidth(156)
        self.button_radius_slider.valueChanged.connect(self._on_button_radius_changed)
        radius_row.addWidget(self.button_radius_slider)

        self.button_radius_value = CaptionLabel("16 px")
        rad_font = QFont(self.button_radius_value.font())
        rad_font.setPixelSize(12)
        self.button_radius_value.setFont(rad_font)
        self.button_radius_value.setFixedWidth(48)
        radius_row.addWidget(self.button_radius_value)

        self.radius_preview_btn = make_button("示例按键", primary=True)
        self.radius_preview_btn.setFixedHeight(32)
        self.radius_preview_btn.setCursor(Qt.CursorShape.ArrowCursor)
        radius_row.addWidget(self.radius_preview_btn)

        self._radius_save_timer = QTimer(self)
        self._radius_save_timer.setSingleShot(True)
        self._radius_save_timer.setInterval(180)
        self._radius_save_timer.timeout.connect(self._save_button_radius)

        surface_group.add_row(
            "按键圆角",
            "实时调节全软件按钮、状态胶囊、分段条与侧栏选中项的圆角弧度（4–20 px）",
            radius_box,
        )
        layout.addWidget(surface_group)

        self._sync_appearance_controls()
        return host

    # ------------------------------------------------------------------ 4) 下载与传输
    def _build_transfer_section(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        group = _SettingGroupCard("下载目录与传输代理")
        self._group_cards.append(group)

        path_box = QWidget()
        path_row = QHBoxLayout(path_box)
        path_row.setContentsMargins(0, 0, 0, 0)
        path_row.setSpacing(8)
        self.download_edit = LineEdit()
        self.download_edit.setText(str(self.ctx.config.download_path))
        self.download_edit.setFixedWidth(280)
        path_row.addWidget(self.download_edit)
        path_row.addWidget(make_button("选择目录", icon=FIF.FOLDER, on_click=self._choose_download))
        path_row.addWidget(
            make_button("保存", primary=True, icon=FIF.SAVE, on_click=self._save_transfer)
        )
        group.add_row("默认下载路径", "从共享广场或网盘下载文件时的默认保存目录", path_box)

        port_label = CaptionLabel(f"127.0.0.1:{self.ctx.config.local_api_port}")
        port_font = QFont(port_label.font())
        port_font.setPixelSize(13)
        port_label.setFont(port_font)
        group.add_row(
            "内嵌临时穿透端口",
            "用于本机临时穿透共享的本地监听端口",
            port_label,
        )
        group.add_widget(
            Banner(
                "OSS 上传、删除与容量统计全部由 ECS 后端安全代理，客户端不保存云端密钥。",
                FIF.INFO,
            )
        )
        layout.addWidget(group)
        return host

    # ------------------------------------------------------------------ 5) 服务器连接
    def _build_server_section(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        group = _SettingGroupCard("ECS 服务器地址", "填写服务器 IP/域名与端口，修改后立即生效")
        self._group_cards.append(group)

        addr_box = QWidget()
        addr_row = QHBoxLayout(addr_box)
        addr_row.setContentsMargins(0, 0, 0, 0)
        addr_row.setSpacing(8)
        self.server_host_edit = LineEdit()
        self.server_host_edit.setPlaceholderText("例如 47.108.130.177")
        self.server_host_edit.setFixedWidth(210)
        addr_row.addWidget(self.server_host_edit)
        self.server_port_edit = LineEdit()
        self.server_port_edit.setValidator(QIntValidator(1, 65535, self))
        self.server_port_edit.setPlaceholderText("80")
        self.server_port_edit.setFixedWidth(74)
        addr_row.addWidget(self.server_port_edit)
        group.add_row("服务器 IP / 域名与端口", "例如 47.108.130.177 : 80", addr_box)

        self.server_protocol = SegmentedWidget()
        self.server_protocol.addItem("http", "HTTP")
        self.server_protocol.addItem("https", "HTTPS")
        self.server_protocol.setFixedWidth(160)
        group.add_row("协议", "根据服务端监听方式选择 HTTP 或 HTTPS", self.server_protocol)

        actions_box = QWidget()
        act_row = QHBoxLayout(actions_box)
        act_row.setContentsMargins(0, 0, 0, 0)
        act_row.setSpacing(8)
        self.test_button = make_button("测试连接", icon=FIF.CONNECT, on_click=self._test_server)
        act_row.addWidget(self.test_button)
        act_row.addWidget(
            make_button("保存地址", primary=True, icon=FIF.SAVE, on_click=self._save_server)
        )
        group.add_row("连接与保存", "先测试可达性，再保存为默认服务器", actions_box)

        status_box = QWidget()
        st_col = QVBoxLayout(status_box)
        st_col.setContentsMargins(0, 0, 0, 0)
        st_col.setSpacing(4)
        self.server_status = CaptionLabel("尚未测试当前连接")
        self.server_status.setWordWrap(True)
        self.compat_status = CaptionLabel("")
        self.compat_status.setWordWrap(True)
        st_col.addWidget(self.server_status)
        st_col.addWidget(self.compat_status)
        group.add_widget(status_box)

        layout.addWidget(group)
        self._sync_server_fields()
        self._sync_compat_label(self.ctx.server_compat)
        return host

    # ------------------------------------------------------------------ 6) NPC
    def _build_npc_section(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        self.npc_panel = NpcSettingsPanel(self.ctx, self)
        npc_group = _SettingGroupCard("NPC 客户端管理", "安装 NPC、一键自动配置并管理隧道连接状态")
        self._group_cards.append(npc_group)
        npc_group.add_widget(self.npc_panel)
        npc_group.add_row(
            "NPS 隧道列表",
            "在主机下创建多条 TCP 转发隧道用于 RDP 或临时穿透",
            make_button(
                "前往隧道管理",
                icon=FIF.CONNECT,
                on_click=lambda: self.select_section("tunnels"),
            ),
        )
        layout.addWidget(npc_group)
        return host

    # ------------------------------------------------------------------ 7) 隧道管理
    def _build_tunnels_section(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        self.nps_tunnel_panel = NpsTunnelPanel(self.ctx, self, embedded=True)
        layout.addWidget(self.nps_tunnel_panel)
        return host

    # ------------------------------------------------------------------ 8) 插件与工作空间
    def _build_plugins_section(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        group = _SettingGroupCard("插件广场与工作空间")
        self._group_cards.append(group)

        pm_box = QWidget()
        pm_row = QHBoxLayout(pm_box)
        pm_row.setContentsMargins(0, 0, 0, 0)
        pm_row.setSpacing(8)
        self.plugin_market_edit = LineEdit()
        self.plugin_market_edit.setText(self.ctx.config.plugin_market_url)
        self.plugin_market_edit.setPlaceholderText("例如 47.108.130.177:8001/nexhub")
        self.plugin_market_edit.setFixedWidth(260)
        pm_row.addWidget(self.plugin_market_edit)
        pm_row.addWidget(
            make_button("保存", primary=True, icon=FIF.SAVE, on_click=self._save_plugin_market)
        )
        group.add_row("插件广场 API 地址", "保存后返回「插件广场」刷新即可生效", pm_box)

        installed_n = len(self.ctx.plugins.installed_ids())
        loaded_n = len(self.ctx.workspace.loaded_plugin_ids())
        group.add_row(
            "工作空间选项卡",
            f"已安装 {installed_n} 个插件，当前已加载 {loaded_n} 个到侧边栏",
            make_button(
                "打开工作空间管理",
                icon=FIF.APPLICATION,
                on_click=self.ctx.open_workspace_manager,
            ),
        )
        group.add_widget(
            Banner(
                "插件在独立子进程中沙箱运行；安装后需在工作空间管理中勾选加载才会出现在侧栏。",
                FIF.INFO,
            )
        )
        layout.addWidget(group)
        return host

    # ------------------------------------------------------------------ 9) 关于与更新
    def _build_about_section(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        info_group = _SettingGroupCard("版本与更新")
        self._group_cards.append(info_group)
        self.check_update_button = make_button(
            "检查更新", primary=True, icon=FIF.SYNC, on_click=self._check_update
        )
        self.update_status = CaptionLabel(f"当前版本 v{VERSION}")
        info_group.add_row(
            f"NexHub 客户端 v{VERSION}",
            "基于 PyQt6-Fluent-Widgets 构建，支持 Ed25519 签名校验更新",
            self.check_update_button,
        )
        info_group.add_row("更新状态", "", self.update_status)
        info_group.add_row(
            "官方下载页",
            "查看全部安装包、绿色便携版与历史版本",
            make_button("打开下载页", icon=FIF.GLOBE, on_click=self._open_download_page),
        )
        layout.addWidget(info_group)

        paths_group = _SettingGroupCard("本地环境与配置")
        self._group_cards.append(paths_group)
        paths_group.add_row(
            "配置文件",
            str(config_path()),
            make_button("打开配置", icon=FIF.DOCUMENT, on_click=self._open_config),
        )
        paths_group.add_row(
            "程序安装目录",
            str(install_dir()),
            make_button("打开目录", icon=FIF.APPLICATION, on_click=self._open_install_dir),
        )
        paths_group.add_row(
            "用户数据目录",
            str(app_data_dir()),
            make_button("打开目录", icon=FIF.FOLDER, on_click=self._open_data_dir),
        )
        layout.addWidget(paths_group)
        return host

    # ------------------------------------------------------------------ 导航、过滤与主题
    def select_section(self, key: str) -> None:
        if key not in self._section_pages:
            key = "account"
        self._current_section = key
        for btn_key, btn in self._nav_buttons.items():
            btn.set_selected(btn_key == key)
        title, subtitle = self._section_titles.get(key, ("设置", ""))
        self.page_title.setText(title)
        self.page_subtitle.setText(subtitle)
        self.section_stack.setCurrentWidget(self._section_pages[key])
        self.right_scroll.verticalScrollBar().setValue(0)
        if key == "tunnels" and hasattr(self, "nps_tunnel_panel"):
            self.nps_tunnel_panel.on_show()
        elif key == "account":
            self._sync_account_state()
            self._refresh_account_drive_quota()

    def _filter_nav(self, raw: str) -> None:
        query = (raw or "").strip().lower()
        first_visible: str | None = None
        for key, btn in self._nav_buttons.items():
            matched = not query or query in self._nav_meta[key]["keywords"]
            btn.setVisible(matched)
            if matched and first_visible is None:
                first_visible = key
        for header, keys in self._group_headers:
            header.setVisible(any(self._nav_buttons[k].isVisible() for k in keys))

        if first_visible is None:
            self.page_title.setText("未找到匹配项")
            self.page_subtitle.setText(f"没有与“{raw.strip()}”相关的设置")
            self.section_stack.setCurrentWidget(self.empty_search_page)
            return
        if not self._nav_buttons.get(self._current_section, _SettingsNavButton(FIF.INFO, "")).isVisible():
            self.select_section(first_visible)
        elif self.section_stack.currentWidget() is self.empty_search_page:
            self.select_section(self._current_section)

    def _on_theme_changed(self, *_args) -> None:
        dark = isDarkTheme()
        glass = current_surface_mode() == "liquid_glass"
        if glass:
            left_bg = "rgba(14, 20, 34, 150)" if dark else "rgba(255, 255, 255, 158)"
            right_bg = "transparent"
            border = "rgba(255, 255, 255, 26)" if dark else "rgba(255, 255, 255, 190)"
            hover_bg = "rgba(255, 255, 255, 18)" if dark else "rgba(255, 255, 255, 90)"
        else:
            left_bg = "#131720" if dark else "#eaf0f8"
            right_bg = "#0f1218" if dark else "#f5f7fb"
            border = "rgba(255, 255, 255, 16)" if dark else "rgba(15, 23, 42, 16)"
            hover_bg = "rgba(255, 255, 255, 12)" if dark else "rgba(15, 23, 42, 8)"
        self.setStyleSheet(
            f"QWidget#SettingsCenter {{ background-color: {right_bg}; }}"
            f"QFrame#SettingsLeftPane {{ background-color: {left_bg}; border-right: 1px solid {border}; }}"
            f"QFrame#SettingsRightPane {{ background-color: {right_bg}; }}"
            f"QFrame#SettingsFooterUser {{ border-radius: 10px; }}"
            f"QFrame#SettingsFooterUser:hover {{ background-color: {hover_bg}; }}"
            + glass_control_qss()
        )
        for btn in self._nav_buttons.values():
            btn.apply_theme()
        for card in self._group_cards:
            card.apply_theme()
        for card in self._choice_cards:
            card.apply_theme()
        self._sync_appearance_controls()
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        paint_ambient_backdrop(painter, self.width(), self.height())

    def sync_geometry(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        title_bar = getattr(parent, "titleBar", None)
        top = title_bar.height() if title_bar is not None else 32
        self.setGeometry(0, top, parent.width(), max(0, parent.height() - top))

    def open_panel(self, section: str | None = None) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.sync_geometry()
        self.refresh()
        self.select_section(section or self._current_section or "account")
        self.show()
        self.raise_()
        title_bar = getattr(parent, "titleBar", None)
        if title_bar is not None:
            title_bar.raise_()

    def close_panel(self) -> None:
        self.hide()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt 命名
        if event.key() == Qt.Key.Key_Escape:
            self.close_panel()
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ 数据同步与交互
    def refresh(self) -> None:
        self._sync_server_fields()
        self._sync_appearance_controls()
        self._sync_account_state()
        if hasattr(self, "autostart_switch"):
            self._syncing_autostart = True
            try:
                self.autostart_switch.setChecked(autostart_enabled())
            finally:
                self._syncing_autostart = False
        if hasattr(self, "plugin_market_edit"):
            self.plugin_market_edit.setText(self.ctx.config.plugin_market_url)
        if hasattr(self, "download_edit"):
            self.download_edit.setText(str(self.ctx.config.download_dir))
        if hasattr(self, "npc_panel"):
            self.npc_panel.refresh()

    def _sync_appearance_controls(self) -> None:
        if hasattr(self, "_theme_cards"):
            current = self.ctx.config.theme
            for key, card in self._theme_cards.items():
                card.set_selected(key == current)
        if hasattr(self, "_density_cards"):
            compact = str(getattr(self.ctx.config, "drive_density", "comfortable")) == "compact"
            target = "compact" if compact else "comfortable"
            for key, card in self._density_cards.items():
                card.set_selected(key == target)
        if hasattr(self, "surface_segment"):
            mode = str(getattr(self.ctx.config, "surface_mode", "liquid_glass"))
            self.surface_segment.blockSignals(True)
            try:
                self.surface_segment.setCurrentItem(
                    mode if mode in ("solid", "liquid_glass") else "liquid_glass"
                )
            finally:
                self.surface_segment.blockSignals(False)
        if hasattr(self, "button_radius_slider"):
            radius = normalize_button_radius(getattr(self.ctx.config, "button_radius", 16))
            self.button_radius_slider.blockSignals(True)
            try:
                self.button_radius_slider.setValue(radius)
            finally:
                self.button_radius_slider.blockSignals(False)
            self.button_radius_value.setText(f"{radius} px")

    def _set_density(self, density: str) -> None:
        self.ctx.config.drive_density = "compact" if density == "compact" else "comfortable"
        try:
            self.ctx.config.save()
        except OSError:
            pass
        self._sync_appearance_controls()
        self.ctx.notify(
            "已切换为紧凑列表" if density == "compact" else "已切换为宽松卡片",
            "success",
        )

    def _on_surface_segment(self, route_key: str) -> None:
        mode = "liquid_glass" if route_key == "liquid_glass" else "solid"
        if getattr(self.ctx.config, "surface_mode", "liquid_glass") == mode:
            return
        self.ctx.config.surface_mode = mode
        try:
            self.ctx.config.save()
        except OSError:
            pass
        if self.ctx.main_window is not None:
            apply_window_surface(self.ctx.main_window, mode)
        self.ctx.notify(
            "已切换为液态微光表面" if mode == "liquid_glass" else "已切换为经典实色表面",
            "info",
        )

    def _on_button_radius_changed(self, value: int) -> None:
        radius = normalize_button_radius(value)
        self.button_radius_value.setText(f"{radius} px")
        self.ctx.config.button_radius = radius
        set_global_button_radius(radius)
        if hasattr(self, "_radius_save_timer"):
            self._radius_save_timer.start()

    def _save_button_radius(self) -> None:
        try:
            self.ctx.config.save()
        except OSError:
            pass

    def _on_autostart_changed(self, enabled: bool) -> None:
        if self._syncing_autostart:
            return
        try:
            set_autostart(bool(enabled))
        except Exception as exc:  # noqa: BLE001
            self._syncing_autostart = True
            try:
                self.autostart_switch.setChecked(not enabled)
            finally:
                self._syncing_autostart = False
            InfoBar.error(
                "开机自启设置失败",
                str(exc),
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
            )
            return
        InfoBar.success(
            "已保存",
            "已开启开机自启" if enabled else "已关闭开机自启",
            parent=self,
            position=InfoBarPosition.TOP_RIGHT,
        )

    # ------------------------------------------------------------------ 账户逻辑
    def _sync_account_state(self) -> None:
        online = self.ctx.online
        display = self.ctx.config.display_name or self.ctx.config.username or "本地用户"
        self.footer_name.setText(display)
        if online:
            role_txt = "管理员" if self.ctx.is_admin else "普通用户"
            self.footer_sub.setText(f"@{self.ctx.config.username} · {role_txt}")
        else:
            self.footer_sub.setText("未登录 · 演示模式")
        self.sync_avatar()

        if hasattr(self, "stack"):
            self.stack.setCurrentWidget(self.profile_page if online else self.login_page)
        if online and hasattr(self, "nickname_edit"):
            self.nickname_edit.setText(display)
            self.nickname_edit.setEnabled(self.ctx.can_update_nickname)
            self.nickname_save_btn.setEnabled(self.ctx.can_update_nickname)
            if self.ctx.is_admin:
                self.profile_role_pill.setText("管理员")
                self.profile_role_pill.set_tone("accent")
            else:
                self.profile_role_pill.setText("普通用户")
                self.profile_role_pill.set_tone("success")
            has_cred = bool(self.ctx.config.remember_me and self.ctx.config.credential_enc)
            self.cred_status_pill.setText("已加密记住" if has_cred else "未保存密码")
            self.cred_status_pill.set_tone("success" if has_cred else "")
            self.admin_group.setVisible(self.ctx.is_admin)
        elif hasattr(self, "offline_server_label"):
            self.offline_server_label.setText(self.ctx.config.server_url)

    def sync_avatar(self) -> None:
        display = self.ctx.config.display_name or self.ctx.config.username or "本地用户"
        pix = self.ctx.avatar_pixmap()
        if isinstance(pix, QPixmap) and not pix.isNull():
            self.footer_avatar.setImage(pix)
            if hasattr(self, "profile_avatar"):
                self.profile_avatar.setImage(pix)
        else:
            default_pix = build_default_avatar(display, 128)
            self.footer_avatar.setImage(default_pix)
            if hasattr(self, "profile_avatar"):
                self.profile_avatar.setImage(default_pix)
        self.footer_avatar.setRadius(18)
        if hasattr(self, "profile_avatar"):
            self.profile_avatar.setRadius(24)

    def _refresh_account_drive_quota(self) -> None:
        if not self.ctx.online or not hasattr(self, "acct_quota_label"):
            return
        if self.ctx.config.token == "preview-token":
            return
        if self._drive_worker and self._drive_worker.isRunning():
            return
        self._drive_worker = FunctionWorker(self.ctx.api.drive_list, parent=self)
        self._drive_worker.succeeded.connect(self._on_drive_loaded)
        self._drive_worker.failed.connect(
            lambda _m: self.acct_quota_label.setText("个人网盘配额同步失败")
        )
        self._drive_worker.start()

    def _on_drive_loaded(self, data: dict) -> None:
        if not isinstance(data, dict):
            return
        used = int(data.get("used") or 0)
        drive_used = int(data.get("drive_used") or 0)
        quota = int(data.get("quota") or 0) or (50 * GIB)
        cache_used = max(0, used - drive_used)
        pct = min(100, int(round(used / max(1, quota) * 100)))
        self.acct_quota_label.setText(f"已用 {human_size(used)} / 配额 {human_size(quota)}")
        self.acct_quota_pct.setText(f"{pct}%")
        self.acct_quota_bar.set_ratios(drive_used / max(1, quota), cache_used / max(1, quota))

    def _on_auth_mode_changed(self, route_key: str) -> None:
        registering = route_key == "register"
        self.auth_stack.setCurrentWidget(
            self.register_form if registering else self.login_form
        )
        if registering:
            self.register_username_edit.setFocus()
        else:
            self.username_edit.setFocus()

    def _acct_server_url_or_error(self) -> tuple[str, str]:
        host = self.acct_server_host_edit.text().strip()
        if not host:
            return "", "请填写服务器 IP 或域名"
        text = self.acct_server_port_edit.text().strip()
        if not text.isdigit() or not (1 <= int(text) <= 65535):
            return "", "请填写有效的端口号（1-65535）"
        scheme = self.protocol_segment.currentRouteKey() or "http"
        url = build_server_url(scheme, host, int(text))
        return (url, "") if url else ("", "服务器地址无效")

    def _login(self) -> None:
        if self._auth_worker and self._auth_worker.isRunning():
            return
        username = self.username_edit.text().strip()
        password = self.password_edit.text()
        if not username or not password:
            self.login_status.setText("请填写账号/昵称与密码")
            return
        server_url, error = self._acct_server_url_or_error()
        if error:
            self.login_status.setText(error)
            return
        self.ctx.config.server_url = server_url
        self.ctx.config.save()
        self._sync_server_fields()
        self.login_button.setEnabled(False)
        self.login_button.setText("正在登录...")
        self.login_status.setText("正在连接服务器...")
        self._auth_worker = FunctionWorker(
            self.ctx.login, username, password, self.remember_check.isChecked(), parent=self
        )
        self._auth_worker.succeeded.connect(self._on_login_success)
        self._auth_worker.failed.connect(self._on_login_failed)
        self._auth_worker.start()

    def _on_login_success(self, _user: dict) -> None:
        self.login_button.setEnabled(True)
        self.login_button.setText("登录 NexHub")
        self.password_edit.clear()
        self.username_edit.setText(self.ctx.config.username)
        self.login_status.setText("登录成功")
        self._sync_account_state()
        self.close_panel()
        self.ctx.navigate("home")
        compat = self.ctx.server_compat
        if compat.error:
            self.ctx.notify(compat.error, "error")
        elif compat.warning:
            self.ctx.notify(compat.warning, "warning")
        else:
            self.ctx.notify("登录成功", "success")

    def _on_login_failed(self, message: str) -> None:
        self.login_button.setEnabled(True)
        self.login_button.setText("登录 NexHub")
        self.login_status.setText(f"登录失败：{message}")

    def _register(self) -> None:
        if self._auth_worker and self._auth_worker.isRunning():
            return
        username = self.register_username_edit.text().strip()
        display_name = self.register_display_edit.text().strip()
        password = self.register_password_edit.text()
        confirm = self.register_confirm_edit.text()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
            self.register_status.setText("用户名需为 3-32 位字母、数字或 _ . -")
            return
        if len(display_name) > 32:
            self.register_status.setText("显示名称不能超过 32 个字符")
            return
        if len(password) < 10:
            self.register_status.setText("密码至少需要 10 位")
            return
        if password != confirm:
            self.register_status.setText("两次输入的密码不一致")
            return
        server_url, error = self._acct_server_url_or_error()
        if error:
            self.register_status.setText(error)
            return
        self.ctx.config.server_url = server_url
        self.ctx.config.save()
        self._sync_server_fields()
        self.register_button.setEnabled(False)
        self.register_button.setText("正在提交...")
        self.register_status.setText("正在提交注册信息...")
        self._auth_worker = FunctionWorker(
            self.ctx.register, username, password, display_name, parent=self
        )
        self._auth_worker.succeeded.connect(self._on_register_success)
        self._auth_worker.failed.connect(self._on_register_failed)
        self._auth_worker.start()

    def _on_register_success(self, result: dict) -> None:
        self.register_button.setEnabled(True)
        self.register_button.setText("提交注册")
        result = result if isinstance(result, dict) else {}
        message = str(result.get("message") or "注册成功")
        self.register_password_edit.clear()
        self.register_confirm_edit.clear()
        if result.get("token"):
            self.register_status.setText(message)
            self._sync_account_state()
            self.close_panel()
            self.ctx.navigate("home")
            self.ctx.notify(message, "success")
            return
        user = result.get("user", {})
        username = str(user.get("username") or self.register_username_edit.text()).strip()
        self.register_status.setText(message)
        self.username_edit.setText(username)
        self.auth_segment.setCurrentItem("login")
        self._on_auth_mode_changed("login")
        self.login_status.setText(message)
        self.password_edit.setFocus()

    def _on_register_failed(self, message: str) -> None:
        self.register_button.setEnabled(True)
        self.register_button.setText("提交注册")
        self.register_status.setText(f"注册失败：{message}")

    def _save_nickname(self) -> None:
        if self._profile_worker and self._profile_worker.isRunning():
            return
        nickname = self.nickname_edit.text().strip()
        if not nickname:
            self.ctx.notify("昵称不能为空", "warning")
            return
        if any(ord(c) < 32 or ord(c) == 127 for c in nickname):
            self.ctx.notify("昵称不能包含控制字符", "warning")
            return
        self.nickname_save_btn.setEnabled(False)
        self._profile_worker = FunctionWorker(self.ctx.update_nickname, nickname, parent=self)
        self._profile_worker.succeeded.connect(self._on_nickname_saved)
        self._profile_worker.failed.connect(self._on_nickname_failed)
        self._profile_worker.start()

    def _on_nickname_saved(self, _res) -> None:
        self.nickname_save_btn.setEnabled(True)
        self._sync_account_state()
        self.ctx.notify("昵称已更新", "success")

    def _on_nickname_failed(self, message: str) -> None:
        self.nickname_save_btn.setEnabled(True)
        self.ctx.notify(f"修改昵称失败：{message}", "error")

    def _save_password(self) -> None:
        if self._profile_worker and self._profile_worker.isRunning():
            return
        old = self.old_pwd_edit.text()
        new = self.new_pwd_edit.text()
        confirm = self.confirm_pwd_edit.text()
        if not old or not new:
            self.ctx.notify("请填写当前密码与新密码", "warning")
            return
        if len(new) < 10:
            self.ctx.notify("新密码至少需要 10 位", "warning")
            return
        if new != confirm:
            self.ctx.notify("两次输入的新密码不一致", "warning")
            return
        self.pwd_save_btn.setEnabled(False)
        self.pwd_save_btn.setText("保存中...")
        self._profile_worker = FunctionWorker(
            self.ctx.change_password, old, new, parent=self
        )
        self._profile_worker.succeeded.connect(
            lambda _res, p=new: self._on_password_saved(p)
        )
        self._profile_worker.failed.connect(self._on_password_failed)
        self._profile_worker.start()

    def _on_password_saved(self, new_password: str) -> None:
        self.pwd_save_btn.setEnabled(True)
        self.pwd_save_btn.setText("更新密码")
        self.old_pwd_edit.clear()
        self.new_pwd_edit.clear()
        self.confirm_pwd_edit.clear()
        if self.ctx.config.remember_me and self.ctx.config.username:
            self.ctx.config.credential_enc = CredentialStore.save(
                self.ctx.config.username, new_password
            )
            self.ctx.config.save()
        self.ctx.notify("密码已更新", "success")

    def _on_password_failed(self, message: str) -> None:
        self.pwd_save_btn.setEnabled(True)
        self.pwd_save_btn.setText("更新密码")
        self.ctx.notify(f"修改密码失败：{message}", "error")

    def _logout(self) -> None:
        if not ask_confirm(self, "退出登录", "退出后将回到演示预览模式，确定退出吗？"):
            return
        self.ctx.logout()
        self._sync_account_state()
        self.close_panel()
        self.ctx.open_account_panel()

    def _open_dashboard(self) -> None:
        self.close_panel()
        self.ctx.navigate("dashboard")

    def _open_web_admin(self) -> None:
        base = (self.ctx.config.server_url or "").rstrip("/")
        if base:
            QDesktopServices.openUrl(QUrl(f"{base}/admin"))

    # ------------------------------------------------------------------ 服务器设置
    def _sync_server_fields(self) -> None:
        scheme, host, port = split_server_url(self.ctx.config.server_url)
        if hasattr(self, "server_host_edit"):
            self.server_host_edit.setText(host)
            self.server_port_edit.setText(str(port))
            self.server_protocol.setCurrentItem(scheme)
        if hasattr(self, "acct_server_host_edit"):
            self.acct_server_host_edit.setText(host)
            self.acct_server_port_edit.setText(str(port))
            self.protocol_segment.setCurrentItem(scheme)

    def _server_port(self) -> int | None:
        text = self.server_port_edit.text().strip()
        if not text.isdigit():
            return None
        port = int(text)
        return port if 1 <= port <= 65535 else None

    def _server_url_from_fields(self) -> str:
        port = self._server_port()
        if port is None:
            return ""
        scheme = self.server_protocol.currentRouteKey() or "http"
        return build_server_url(scheme, self.server_host_edit.text().strip(), port)

    def _test_server(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        if not self.server_host_edit.text().strip() or self._server_port() is None:
            InfoBar.warning("地址无效", "请填写有效的服务器地址与端口", parent=self, position=InfoBarPosition.TOP_RIGHT)
            return
        url = self._server_url_from_fields()
        self.test_button.setEnabled(False)
        self.test_button.setText("测试中...")
        self.server_status.setText("正在连接服务器...")
        self._worker = FunctionWorker(ApiClient.test_connection, url, parent=self)
        self._worker.succeeded.connect(self._on_test_success)
        self._worker.failed.connect(self._on_test_failed)
        self._worker.start()

    def _on_test_success(self, payload: dict) -> None:
        self.test_button.setEnabled(True)
        self.test_button.setText("测试连接")
        compat = ServerCompatibility.from_payload(payload)
        version = compat.server_version or payload.get("version") or "未知"
        self.server_status.setText(f"连接成功 · 服务端 v{version}")
        self._sync_compat_label(compat)
        if normalize_server_url(self.ctx.config.server_url) == normalize_server_url(
            self._server_url_from_fields()
        ):
            self.ctx.apply_server_compat(payload)
        InfoBar.success("连接成功", compat.summary, parent=self, position=InfoBarPosition.TOP_RIGHT)

    def _on_test_failed(self, message: str) -> None:
        self.test_button.setEnabled(True)
        self.test_button.setText("测试连接")
        self.server_status.setText(message)
        InfoBar.error("连接失败", message, parent=self, position=InfoBarPosition.TOP_RIGHT)

    def _on_compat_changed(self, compatibility: ServerCompatibility) -> None:
        self._sync_compat_label(compatibility)

    def _sync_compat_label(self, compatibility: ServerCompatibility) -> None:
        if not hasattr(self, "compat_status"):
            return
        text = compatibility.summary
        if compatibility.message:
            text += f"\n{compatibility.message}"
        self.compat_status.setText(text)

    def _save_server(self) -> None:
        if not self.server_host_edit.text().strip() or self._server_port() is None:
            InfoBar.warning("地址无效", "请填写有效的服务器地址与端口", parent=self, position=InfoBarPosition.TOP_RIGHT)
            return
        url = self._server_url_from_fields()
        changed = normalize_server_url(url) != normalize_server_url(self.ctx.config.server_url)
        self.ctx.config.server_url = url
        self.ctx.config.save()
        if changed:
            self.ctx.apply_server_compat({})
        self._sync_server_fields()
        if self.ctx.main_window:
            self.ctx.main_window.refresh_shell()
        self.server_status.setText(f"服务器地址已保存：{url}")
        InfoBar.success("已保存", "服务器地址已更新", parent=self, position=InfoBarPosition.TOP_RIGHT)

    # ------------------------------------------------------------------ 传输与插件设置
    def _choose_download(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "选择默认下载目录", self.download_edit.text()
        )
        if folder:
            self.download_edit.setText(folder)

    def _save_transfer(self) -> None:
        folder = Path(self.download_edit.text().strip()).expanduser()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            InfoBar.error("无法创建目录", str(exc), parent=self, position=InfoBarPosition.TOP)
            return
        self.ctx.config.download_dir = str(folder)
        self.ctx.config.save()
        self.download_edit.setText(str(folder))
        InfoBar.success("已保存", "传输设置已保存", parent=self, position=InfoBarPosition.TOP_RIGHT)

    def _save_plugin_market(self) -> None:
        url = normalize_market_url(self.plugin_market_edit.text())
        if not url:
            InfoBar.error("地址无效", "请填写插件广场 API 地址", parent=self, position=InfoBarPosition.TOP)
            return
        self.ctx.config.plugin_market_url = url
        self.ctx.config.save()
        self.plugin_market_edit.setText(url)
        InfoBar.success("已保存", "插件广场地址已更新", parent=self, position=InfoBarPosition.TOP_RIGHT)

    # ------------------------------------------------------------------ 检查更新与目录
    def _check_update(self) -> None:
        self.check_updates(auto=False)

    def check_updates(self, auto: bool = False) -> None:
        if self._update_worker and self._update_worker.isRunning():
            return
        self._update_auto = auto
        self.check_update_button.setEnabled(False)
        self.check_update_button.setText("检查中...")
        self.update_status.setText("正在检查更新...")
        self._update_worker = FunctionWorker(
            check_for_updates, self.ctx.config, parent=self
        )
        self._update_worker.succeeded.connect(self._on_update_checked)
        self._update_worker.failed.connect(self._on_update_failed)
        self._update_worker.start()

    def _on_update_checked(self, info: UpdateInfo) -> None:
        self._latest_update = info
        self.check_update_button.setEnabled(True)
        self.check_update_button.setText("检查更新")
        if info.update_available:
            self.update_status.setText(
                f"发现新版本 v{info.latest_version}（当前 v{info.current_version}）"
            )
            self._show_update_dialog(info)
        else:
            self.update_status.setText(f"已是最新版本 v{info.current_version}")
            if not self._update_auto:
                InfoBar.info("检查完成", f"当前已是最新版本 v{info.current_version}", parent=self, position=InfoBarPosition.TOP_RIGHT)
        self._update_auto = False

    def _show_update_dialog(self, info: UpdateInfo) -> None:
        if self._update_dialog is not None and self._update_dialog.isVisible():
            return
        self._update_dialog = UpdateDialog(self.ctx, info, self)
        try:
            self._update_dialog.exec()
        finally:
            self._update_dialog = None

    def _on_update_failed(self, message: str) -> None:
        auto = self._update_auto
        self._update_auto = False
        self.check_update_button.setEnabled(True)
        self.check_update_button.setText("检查更新")
        self.update_status.setText(f"检查更新失败：{message}")
        if not auto:
            InfoBar.error("检查更新失败", message, parent=self, position=InfoBarPosition.TOP_RIGHT)

    def _open_download_page(self) -> None:
        target = (
            self._latest_update.page_url
            if self._latest_update and self._latest_update.page_url
            else f"{self.ctx.config.server_url.rstrip('/')}/downloads/"
        )
        QDesktopServices.openUrl(QUrl(target))

    def _open_install_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(install_dir())))

    def _open_data_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(app_data_dir())))

    def _open_config(self) -> None:
        target = config_path()
        QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(target if target.exists() else app_data_dir()))
        )


SettingsPage = SettingsCenter
