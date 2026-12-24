"""NexHub Fluent 主窗口。"""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QTimer, Qt
from PyQt6.QtGui import (
    QAction,
    QColor,
    QCloseEvent,
    QCursor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QMenu,
    QSystemTrayIcon,
    QWidget,
)
from qfluentwidgets import (
    FluentIcon as FIF,
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    NavigationItemPosition,
    isDarkTheme,
)

from .context import AppContext
from .paths import VERSION, remembered_avatar_path, resource_path
from .views.account import ChangeNicknameDialog, ChangePasswordDialog
from .views.account_panel import AccountPanel
from .views.dashboard import DashboardPage
from .views.home import HomePage
from .views.intranet import IntranetPage
from .views.mesh import MeshPage
from .views.my_shares import MySharesPage
from .views.plugin_market import PluginMarketPage
from .views.plugin_workspace import PluginWorkspacePage
from .views.rdp import RdpPage
from .views.settings import SettingsCenter
from .views.square import SquarePage
from .views.workspace_manager import WorkspaceManagerDialog
from .widgets.common import ask_confirm, build_default_avatar
from .widgets.surface import (
    apply_window_surface,
    connect_surface_changed,
    current_button_radius,
    current_surface_mode,
    paint_ambient_backdrop,
    paint_liquid_glass_button,
    set_global_button_radius,
    set_global_surface_mode,
)

_NAV_GLASS_INSTALLED = False


def _install_glass_navigation_style() -> None:
    """为左侧栏导航项与 SegmentedWidget 分段控件注入克制薄晶液态玻璃胶囊渲染。"""
    global _NAV_GLASS_INSTALLED
    if _NAV_GLASS_INSTALLED:
        return
    try:
        from qfluentwidgets import SegmentedWidget
        from qfluentwidgets.common.color import autoFallbackThemeColor
        from qfluentwidgets.common.icon import drawIcon
        from qfluentwidgets.components.navigation.navigation_widget import NavigationPushButton
    except Exception:  # noqa: BLE001
        return

    orig_nav_paint = NavigationPushButton.paintEvent
    orig_seg_paint = SegmentedWidget.paintEvent

    def _glass_nav_paint(self, e):  # noqa: ANN001
        if current_surface_mode() != "liquid_glass":
            return orig_nav_paint(self, e)

        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        if not self.isEnabled():
            painter.setOpacity(0.42)

        m = self._margins()
        pl, pr = m.left(), m.right()
        global_rect = QRect(self.mapToGlobal(QPoint()), self.size())
        is_selected = self._canDrawIndicator()
        is_hovered = ((self.isEnter and global_rect.contains(QCursor.pos())) or self.isAboutSelected) and self.isEnabled()

        pill_rect = QRectF(self.rect()).adjusted(2.0, 1.0, -2.0, -0.5)
        pill_r = min(pill_rect.height() * 0.5, float(current_button_radius()))
        if is_selected:
            paint_liquid_glass_button(
                painter,
                pill_rect,
                variant="nav_active",
                radius=pill_r,
                hovered=bool(self.isEnter),
                pressed=bool(self.isPressed),
                enabled=self.isEnabled(),
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(autoFallbackThemeColor(self.lightIndicatorColor, self.darkIndicatorColor))
            ind = self.indicatorRect()
            painter.drawRoundedRect(QRectF(ind.left() + 4.5, ind.top() + 1.0, 2.5, max(8.0, ind.height() - 2.0)), 1.25, 1.25)
        elif is_hovered:
            paint_liquid_glass_button(
                painter,
                pill_rect,
                variant="nav_hover",
                radius=pill_r,
                hovered=True,
                pressed=bool(self.isPressed),
                enabled=self.isEnabled(),
            )

        drawIcon(self._icon, painter, QRectF(12.5 + pl, 10, 16, 16))
        if self.isCompacted:
            return

        font = QFont(self.font())
        if is_selected:
            font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(self.textColor())
        left = 44 + pl if not self.icon().isNull() else pl + 16
        painter.drawText(
            QRectF(left, 0, self.width() - 13 - left - pr, self.height()),
            Qt.AlignmentFlag.AlignVCenter,
            self.text(),
        )

    def _glass_segmented_paint(self, e):  # noqa: ANN001
        if current_surface_mode() != "liquid_glass":
            return orig_seg_paint(self, e)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()

        # 1) 外层凹槽轨道（圆角随按键圆角实时联动）
        track = QRectF(0.6, 0.6, self.width() - 1.2, self.height() - 1.2)
        btn_r = float(current_button_radius())
        track_r = min(track.height() * 0.5, btn_r + 2.0)
        painter.setBrush(QColor(8, 12, 22, 118) if dark else QColor(255, 255, 255, 82))
        track_rim = QLinearGradient(track.topLeft(), track.bottomRight())
        if dark:
            track_rim.setColorAt(0.0, QColor(255, 255, 255, 44))
            track_rim.setColorAt(0.5, QColor(255, 255, 255, 18))
            track_rim.setColorAt(1.0, QColor(255, 255, 255, 32))
        else:
            track_rim.setColorAt(0.0, QColor(255, 255, 255, 196))
            track_rim.setColorAt(0.5, QColor(26, 56, 108, 28))
            track_rim.setColorAt(1.0, QColor(255, 255, 255, 160))
        painter.setPen(QPen(track_rim, 1.0))
        painter.drawRoundedRect(track, track_r, track_r)

        # 2) 当前选中薄晶滑动胶囊
        item = self.currentItem()
        if item is None:
            return
        pill = QRectF(item.rect()).adjusted(2.5, 2.0, -2.5, -1.0).translated(float(self.slideAni.value()), 0.0)
        paint_liquid_glass_button(
            painter,
            pill,
            variant="capsule",
            radius=min(pill.height() * 0.5, btn_r),
            hovered=bool(getattr(item, "isHover", False)),
            pressed=bool(getattr(item, "isPressed", False)),
            enabled=self.isEnabled(),
            dark=dark,
        )

    NavigationPushButton.paintEvent = _glass_nav_paint
    SegmentedWidget.paintEvent = _glass_segmented_paint
    _NAV_GLASS_INSTALLED = True
from .workers import FunctionWorker
from .workspace import (
    BOTTOM_PAGE_IDS,
    PAGE_SPECS_BY_ID,
    PLUGIN_PAGE_PREFIX,
    is_plugin_page,
    plugin_id_from_page,
)

ADD_TAB_ROUTE = "workspace_add_tab"

PAGE_FACTORIES = {
    "home": HomePage,
    "my_shares": MySharesPage,
    "square": SquarePage,
    "rdp": RdpPage,
    "intranet": IntranetPage,
    "mesh": MeshPage,
    "plugin_market": PluginMarketPage,
    "dashboard": DashboardPage,
}

INFO_METHODS = {
    "success": InfoBar.success,
    "error": InfoBar.error,
    "warning": InfoBar.warning,
    "info": InfoBar.info,
}

INFO_TITLES = {
    "success": "操作成功",
    "error": "操作失败",
    "warning": "提示",
    "info": "信息",
}


def build_app_icon() -> QIcon:
    """优先使用打包的 ICO，缺失时再用画布生成品牌图标。"""
    icon_file = resource_path("nexhub.ico")
    if icon_file.exists():
        return QIcon(str(icon_file))
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    gradient = QLinearGradient(0, 0, 64, 64)
    gradient.setColorAt(0, QColor("#4f8cff"))
    gradient.setColorAt(1, QColor("#9b7bff"))
    painter.setBrush(gradient)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(2, 2, 60, 60, 16, 16)
    painter.setPen(QPen(QColor("#ffffff")))
    font = painter.font()
    font.setPointSize(28)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "N")
    painter.end()
    return QIcon(pixmap)


class MainWindow(FluentWindow):
    """使用 FluentWindow 自带可折叠侧边导航。"""

    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.ctx.attach_window(self)
        self._pages: dict[str, QWidget] = {}
        self._sidebar_expanded = False
        self._avatar_worker = None
        self._avatar_upload_worker = None
        self._avatar_reload_pending = False
        self._avatar_pixmap: QPixmap | None = None
        self._allow_close = False
        self._tray_notified = False
        self._startup_update_checked = False
        self._tray: QSystemTrayIcon | None = None
        self._nav_mounted: set[str] = set()
        self._placeholder: QWidget | None = None
        self._build_window()
        self._build_workspace()
        self.account_panel = AccountPanel(self.ctx, self)
        self.settings_center = SettingsCenter(self.ctx, self)
        self.account_panel.settings_requested.connect(lambda: self.open_settings("general"))
        self.settings_center.avatar_requested.connect(self._choose_avatar)
        self.settings_center.nickname_requested.connect(self._change_nickname)
        self.settings_center.password_requested.connect(self._change_password)
        self.ctx.connection_changed.connect(self._on_connection_changed)
        self.ctx.profile_changed.connect(self._on_profile_changed)
        self.ctx.workspace_changed.connect(self._sync_navigation)
        self.ctx.theme.theme_changed.connect(self._sync_window_surface)
        connect_surface_changed(self._sync_window_surface)
        self._setup_tray()
        QTimer.singleShot(450, self._restore_active_plugins)
        QTimer.singleShot(1600, self._check_updates_on_startup)
        if self.ctx.server_compat.warning:
            QTimer.singleShot(
                1200,
                lambda: self.show_toast(self.ctx.server_compat.warning, "warning"),
            )
        # qfluentwidgets 在首次 addSubInterface 时会把尚未显示窗口重置为
        # 500x500，因此初始尺寸必须在页面全部添加完成后再应用。
        self._apply_initial_geometry()
        self.stackedWidget.currentChanged.connect(self._on_page_changed)
        QTimer.singleShot(0, self._initial_page)
        QTimer.singleShot(80, self._expand_sidebar)
        QTimer.singleShot(700, self._check_npc_startup)

    # ------------------------------------------------------------------
    def _build_window(self) -> None:
        self.setWindowTitle("NexHub · 文件共享与远程主机")
        self.setWindowIcon(build_app_icon())

        # 纯色或液态玻璃底景，保证 Win10/Win11 与截图效果一致；
        self.setMicaEffectEnabled(False)
        self.setCustomBackgroundColor(QColor("#f3f6fb"), QColor("#181b20"))
        mode = getattr(self.ctx.config, "surface_mode", "liquid_glass")
        set_global_surface_mode(mode)
        set_global_button_radius(getattr(self.ctx.config, "button_radius", 16))
        _install_glass_navigation_style()
        apply_window_surface(self, mode)

        nav = self.navigationInterface
        nav.setExpandWidth(232)
        nav.setMinimumExpandWidth(1040)
        nav.setCollapsible(True)
        nav.setReturnButtonVisible(False)
        nav.setMenuButtonVisible(True)
        nav.addItemHeader("工作空间")
        nav.installEventFilter(self)
        nav.displayModeChanged.connect(self.update)

    def _restore_active_plugins(self) -> None:
        """恢复上次在运行、且仍在工作空间中的插件；只在后台启动。"""
        active = set(self.ctx.config.active_plugins)
        loaded = set(self.ctx.workspace.loaded_plugin_ids())
        for record in self.ctx.plugins.all():
            if record.plugin_id not in active or record.plugin_id not in loaded:
                continue
            try:
                self.ctx.plugin_processes.start(record, hidden=True)
            except Exception as exc:  # noqa: BLE001
                self.ctx.notify(f"插件「{record.name}」后台恢复失败：{exc}", "warning")

    def _apply_initial_geometry(self) -> None:
        """按屏幕可用区域决定初始尺寸；必须在页面添加完成后调用。"""
        screen = QApplication.primaryScreen()
        available = screen.availableGeometry() if screen else None
        screen_width = max(640, available.width() if available else 1360)
        screen_height = max(480, available.height() if available else 880)
        width = min(1360, max(720, int(screen_width * 0.92)), screen_width)
        height = min(880, max(640, int(screen_height * 0.90)), screen_height)
        min_width = min(1120, max(640, int(screen_width * 0.80)))
        min_height = min(720, max(480, int(screen_height * 0.75)))
        self.setMinimumSize(min_width, min_height)
        self.resize(width, height)
        if available is not None:
            self.move(
                available.x() + max(0, (available.width() - width) // 2),
                available.y() + max(0, (available.height() - height) // 2),
            )

    def _build_workspace(self) -> None:
        """建立用户卡片与侧栏；页面本身按需实例化（懒加载）。"""
        nav = self.navigationInterface
        display = self.ctx.config.display_name or self.ctx.config.username or "本地用户"
        role = "管理员" if self.ctx.config.role == "admin" else "普通用户"
        if self.ctx.config.demo_mode:
            role = "点击登录"
        elif self.ctx.config.username:
            role = f"@{self.ctx.config.username} · {role}"
        self.setWindowTitle(f"NexHub v{VERSION} · {display}")
        self.user_card = nav.addUserCard(
            "user-card",
            FIF.PEOPLE,
            display,
            role,
            onClick=self._show_account_panel,
            position=NavigationItemPosition.BOTTOM,
            aboveMenuButton=True,
        )
        self.user_card.setToolTip("点击打开账户与全部设置")
        self._set_default_avatar()
        QTimer.singleShot(250, self._load_user_avatar)
        self._sync_navigation()

    # ------------------------------------------------------------------ 工作空间
    def _page_icon(self, page_id: str):
        if is_plugin_page(page_id):
            return FIF.DEVELOPER_TOOLS
        spec = PAGE_SPECS_BY_ID.get(page_id)
        return getattr(FIF, spec.icon, FIF.APPLICATION) if spec else FIF.APPLICATION

    def _page_title(self, page_id: str) -> str:
        if is_plugin_page(page_id):
            record = self.ctx.plugins.get(plugin_id_from_page(page_id))
            return record.name if record else "插件"
        spec = PAGE_SPECS_BY_ID.get(page_id)
        return spec.title if spec else page_id

    def _page_position(self, page_id: str):
        """只把首页固定在顶部，业务页进入可滚动区，设置保留在底部。

        qfluentwidgets 的 TOP 区不参与滚动。若把全部页面都放进 TOP，
        页面或插件稍多时会把 bottomLayout 挤出窗口，设置和用户卡片
        因而看起来“消失”。SCROLL 区会主动收缩并为底部预留空间。
        """
        if page_id in BOTTOM_PAGE_IDS:
            return NavigationItemPosition.BOTTOM
        if page_id == "home":
            return NavigationItemPosition.TOP
        return NavigationItemPosition.SCROLL

    def _create_page(self, page_id: str):
        if is_plugin_page(page_id):
            plugin_id = plugin_id_from_page(page_id)
            if not self.ctx.workspace.is_plugin_loaded(plugin_id):
                return None
            return PluginWorkspacePage(self.ctx, plugin_id, self)
        factory = PAGE_FACTORIES.get(page_id)
        return factory(self.ctx, self) if factory else None

    def _ensure_page(self, page_id: str):
        page = self._pages.get(page_id)
        if page is not None:
            if self.stackedWidget.indexOf(page) < 0:
                self.addSubInterface(
                    page,
                    self._page_icon(page_id),
                    self._page_title(page_id),
                    self._page_position(page_id),
                )
                self._nav_mounted.add(page_id)
            return page
        page = self._create_page(page_id)
        if page is None:
            return None
        self._pages[page_id] = page
        self.addSubInterface(
            page,
            self._page_icon(page_id),
            self._page_title(page_id),
            self._page_position(page_id),
        )
        self._nav_mounted.add(page_id)
        return page

    def _ensure_placeholder(self) -> None:
        """在页面栈里保留一个中转页。

        qfluentwidgets 在“页面栈被移空”时会崩溃，因此重建侧栏期间
        必须保证 stackedWidget 里至少还有一个页面。
        """
        if self._placeholder is None:
            self._placeholder = QWidget()
            self._placeholder.setObjectName("workspace_placeholder")
        if self.stackedWidget.indexOf(self._placeholder) < 0:
            self.stackedWidget.addWidget(self._placeholder)

    def _sync_navigation(self) -> None:
        """按工作空间注册表重建侧栏；“添加选项卡”永远是最后一项。

        注意：qfluentwidgets 的 ``removeInterface`` 会销毁导航项，
        且页面栈被移空会崩溃，所以先放一个占位页再整体重建。
        """
        desired = self.ctx.workspace.page_ids()
        nav = self.navigationInterface
        self._ensure_placeholder()
        current = self.stackedWidget.currentWidget()
        current_id = current.objectName() if current is not None else ""
        if current is not None and current_id not in desired:
            self.stackedWidget.setCurrentWidget(self._placeholder)
            current = None

        panel_items = getattr(getattr(nav, "panel", None), "items", {}) or {}
        for page_id in list(self._nav_mounted):
            nav_entry = panel_items.get(page_id)
            nav_item = getattr(nav_entry, "widget", None)
            if nav_item is not None:
                nav_item.hide()
                nav_item.setParent(None)
            page = self._pages.get(page_id)
            if page is not None:
                self.removeInterface(page, isDelete=False)
            else:
                nav.removeWidget(page_id)
            self._nav_mounted.discard(page_id)

        add_entry = panel_items.get(ADD_TAB_ROUTE)
        add_btn = getattr(add_entry, "widget", None)
        if add_btn is not None:
            add_btn.hide()
            add_btn.setParent(None)
        nav.removeWidget(ADD_TAB_ROUTE)

        for page_id in desired:
            self._ensure_page(page_id)

        nav.addItem(
            ADD_TAB_ROUTE,
            FIF.ADD,
            "添加选项卡",
            onClick=self.open_workspace_manager,
            position=NavigationItemPosition.SCROLL,
        )
        self._place_bottom_pages()
        # 页面可能在后台重建；布局稳定后再强制刷新一次底部区域，
        # 保证设置与用户卡片不会停留在 qfluentwidgets 的旧几何位置。
        QTimer.singleShot(0, self._refresh_navigation_footer)

        if current is not None and self.stackedWidget.indexOf(current) >= 0:
            self.switchTo(current)
        else:
            self.navigate("home")

    def _place_bottom_pages(self) -> None:
        """把底部页面（设置）放到用户卡片上方。

        qfluentwidgets 的 BOTTOM 项是追加到 bottomLayout 末尾，而用户卡片
        也在同一布局里，所以重建后需要把底部页面重新提到卡片之前。
        """
        user_card = getattr(self, "user_card", None)
        if user_card is None:
            return
        panel = getattr(self.navigationInterface, "panel", None)
        layout = getattr(panel, "bottomLayout", None)
        if layout is None:
            return

        def index_of(widget) -> int | None:
            for index in range(layout.count()):
                item = layout.itemAt(index)
                if item is not None and item.widget() is widget:
                    return index
            return None

        card_index = index_of(user_card)
        if card_index is None:
            return

        target = 0
        for page_id in BOTTOM_PAGE_IDS:
            widget = self.navigationInterface.widget(page_id)
            if widget is None or index_of(widget) is None:
                continue
            layout.removeWidget(widget)
            layout.insertWidget(target, widget, 0, Qt.AlignmentFlag.AlignBottom)
            target += 1

        layout.invalidate()

    def _refresh_navigation_footer(self) -> None:
        """重新计算并显示固定底栏，兼容窗口缩放和导航重建后的布局延迟。"""
        user_card = getattr(self, "user_card", None)
        if user_card is None:
            return
        panel = getattr(self.navigationInterface, "panel", None)
        footer = getattr(panel, "bottomLayout", None)
        if footer is None:
            return

        user_card.show()
        user_card.raise_()
        footer.invalidate()
        panel.updateGeometry()
        panel.update()

    def open_workspace_manager(self) -> None:
        dialog = WorkspaceManagerDialog(self.ctx, self)
        dialog.exec()

    def _initial_page(self) -> None:
        current = self.stackedWidget.currentWidget()
        if current:
            self._on_page_changed(self.stackedWidget.currentIndex())
        self.navigate("home")

    def _expand_sidebar(self) -> None:
        if not self._sidebar_expanded and self.width() >= 1040:
            self._sidebar_expanded = True
            self.navigationInterface.expand(useAni=False)

    def _check_npc_startup(self) -> None:
        panel = getattr(self.settings_center, "npc_panel", None)
        check = getattr(panel, "startup_check", None)
        if callable(check):
            check()

    def _check_updates_on_startup(self) -> None:
        """登录状态下每次启动最多自动检查一次；失败静默处理。"""
        if self._startup_update_checked or not self.ctx.online:
            return
        self._startup_update_checked = True
        check = getattr(self.settings_center, "check_updates", None)
        if callable(check):
            check(auto=True)

    # ------------------------------------------------------------------ 用户卡片
    def avatar_pixmap(self) -> QPixmap | None:
        return self._avatar_pixmap

    def open_account_panel(self) -> None:
        if self.ctx.online:
            self.account_panel.close_panel()
            self.open_settings("account")
        else:
            self.settings_center.close_panel()
            self.account_panel.open_panel()

    def open_settings(self, section: str = "general") -> None:
        self.account_panel.close_panel()
        self.settings_center.open_panel(section)

    def choose_avatar(self) -> None:
        self._choose_avatar()

    def change_nickname(self) -> None:
        self._change_nickname()

    def _show_account_panel(self) -> None:
        if self.account_panel.isVisible():
            self.account_panel.close_panel()
        elif self.settings_center.isVisible():
            self.settings_center.close_panel()
        else:
            self.open_account_panel()

    def _choose_avatar(self) -> None:
        if not self.ctx.online:
            self.show_toast("离线体验模式不支持上传头像", "warning")
            return
        if self._avatar_upload_worker and self._avatar_upload_worker.isRunning():
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择头像",
            "",
            "图片 (*.png *.jpg *.jpeg *.webp)",
        )
        if not path:
            return
        self.show_toast("正在上传头像...", "info")
        self._avatar_upload_worker = FunctionWorker(
            self.ctx.api.upload_avatar, path, parent=self
        )
        self._avatar_upload_worker.succeeded.connect(self._on_avatar_uploaded)
        self._avatar_upload_worker.failed.connect(
            lambda message: self.show_toast(f"头像上传失败：{message}", "error")
        )
        self._avatar_upload_worker.start()

    def _on_avatar_uploaded(self, result: dict) -> None:
        user = result.get("user", {}) if isinstance(result, dict) else {}
        if user.get("display_name"):
            self.ctx.config.display_name = user["display_name"]
            self.ctx.config.save()
        self._load_user_avatar()
        self.refresh_shell()
        self.show_toast("头像已更新", "success")

    def _load_user_avatar(self) -> None:
        if not self.ctx.online:
            self._set_default_avatar()
            return
        if self._avatar_worker and self._avatar_worker.isRunning():
            self._avatar_reload_pending = True
            return
        self._avatar_worker = FunctionWorker(self.ctx.api.fetch_avatar, parent=self)
        self._avatar_worker.succeeded.connect(self._apply_avatar)
        self._avatar_worker.failed.connect(lambda _message: self._set_default_avatar())
        self._avatar_worker.finished.connect(self._on_avatar_worker_finished)
        self._avatar_worker.start()

    def _on_avatar_worker_finished(self) -> None:
        if self._avatar_reload_pending:
            self._avatar_reload_pending = False
            QTimer.singleShot(0, self._load_user_avatar)

    def _apply_avatar(self, data: bytes) -> None:
        if data:
            pixmap = QPixmap()
            if pixmap.loadFromData(data):
                self._avatar_pixmap = pixmap
                if (
                    self.ctx.config.remember_me
                    and isinstance(self.ctx.config.saved_account, dict)
                    and self.ctx.config.saved_account.get("username") == self.ctx.config.username
                ):
                    try:
                        pixmap.scaled(
                            128,
                            128,
                            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                            Qt.TransformationMode.SmoothTransformation,
                        ).save(str(remembered_avatar_path()), "PNG")
                    except OSError:
                        pass
                self.user_card.setAvatar(pixmap)
                center = getattr(self, "settings_center", None)
                if center is not None:
                    center.sync_avatar()
                self._restore_avatar_radius()
                self._sync_home_avatar()
                return
        self._set_default_avatar()

    def _set_default_avatar(self) -> None:
        self._avatar_pixmap = None
        display = self.ctx.config.display_name or self.ctx.config.username or "本地用户"
        self.user_card.setAvatar(build_default_avatar(display, 128))
        center = getattr(self, "settings_center", None)
        if center is not None:
            center.sync_avatar()
        self._restore_avatar_radius()
        self._sync_home_avatar()

    def _sync_home_avatar(self) -> None:
        home = self._pages.get("home")
        if home is not None and hasattr(home, "sync_avatar"):
            home.sync_avatar()

    def _restore_avatar_radius(self) -> None:
        compacted = bool(getattr(self.user_card, "isCompacted", False))
        self.user_card.avatar.setRadius(12 if compacted else 32)
        self.user_card.update()

    def _change_nickname(self) -> None:
        if not self.ctx.online:
            self.show_toast("离线体验模式不支持修改昵称", "warning")
            return
        if not self.ctx.can_update_nickname:
            self.show_toast("当前服务端不支持修改昵称，请升级服务端", "warning")
            return
        ChangeNicknameDialog(self.ctx, self).exec()

    def _change_password(self) -> None:
        if not self.ctx.online:
            self.show_toast("离线体验模式不支持修改密码", "warning")
            return
        ChangePasswordDialog(self.ctx, self).exec()

    def _logout(self) -> None:
        if ask_confirm(self, "退出登录", "确定退出当前账号？本地设置与主题会被保留。"):
            self.ctx.logout()

    # ------------------------------------------------------------------
    def navigate(self, page_id: str) -> None:
        if page_id == "settings":
            self.open_settings("general")
            return
        if page_id.startswith("settings:"):
            self.open_settings(page_id.split(":", 1)[1] or "general")
            return
        if page_id == "account":
            self.open_settings("account")
            return
        if getattr(self, "account_panel", None) is not None and self.account_panel.isVisible():
            self.account_panel.close_panel()
        if getattr(self, "settings_center", None) is not None and self.settings_center.isVisible():
            self.settings_center.close_panel()
        # 不可见（已隐藏 / 非管理员 / 插件未加载）时统一回主页
        if not self.ctx.workspace.is_visible(page_id):
            page_id = "home"
        page = self._ensure_page(page_id)
        if page is None:
            return
        if self.stackedWidget.indexOf(page) < 0:
            self.addSubInterface(
                page,
                self._page_icon(page_id),
                self._page_title(page_id),
                self._page_position(page_id),
            )
            self._nav_mounted.add(page_id)
        if self.stackedWidget.currentWidget() is page:
            self.navigationInterface.setCurrentItem(page.objectName())
            page.on_show()
            return
        self.switchTo(page)
        self.navigationInterface.setCurrentItem(page.objectName())

    def _on_page_changed(self, index: int) -> None:
        page = self.stackedWidget.widget(index)
        if page is not None:
            if page.objectName():
                self.navigationInterface.setCurrentItem(page.objectName())
            if hasattr(page, "on_show"):
                page.on_show()

    def refresh_shell(self) -> None:
        display = self.ctx.config.display_name or self.ctx.config.username or "本地用户"
        self.setWindowTitle(f"NexHub v{VERSION} · {display}")
        if hasattr(self, "user_card"):
            if self.ctx.online:
                role = "管理员" if self.ctx.config.role == "admin" else "普通用户"
                if self.ctx.config.username:
                    role = f"@{self.ctx.config.username} · {role}"
            else:
                role = "点击登录"
            set_title = getattr(self.user_card, "setTitle", None)
            set_subtitle = getattr(self.user_card, "setSubtitle", None)
            title_getter = getattr(self.user_card, "title", None)
            subtitle_getter = getattr(self.user_card, "subtitle", None)
            current_title = title_getter() if callable(title_getter) else None
            current_subtitle = subtitle_getter() if callable(subtitle_getter) else None
            if callable(set_title) and current_title != display:
                set_title(display)
            elif not callable(set_title):
                self.user_card.setName(display)
            if callable(set_subtitle) and current_subtitle != role:
                set_subtitle(role)
            if self._avatar_pixmap is None:
                self.user_card.setAvatar(build_default_avatar(display, 128))
                self._restore_avatar_radius()
            self.user_card.setToolTip(f"{display} · {role} · 点击打开账户面板")
        for page in self._pages.values():
            sync = getattr(page, "_sync_header", None)
            if callable(sync):
                sync()
        panel = getattr(self, "settings_center", None)
        if panel is not None:
            panel._sync_account_state()

    def _on_connection_changed(self, online: bool) -> None:
        # 登录/退出可能改变角色，仪表盘选项卡需要立即出现或消失
        self._sync_navigation()
        self.refresh_shell()
        if online:
            self._load_user_avatar()
            if not self._startup_update_checked:
                QTimer.singleShot(900, self._check_updates_on_startup)
        else:
            self._set_default_avatar()
        current = self.stackedWidget.currentWidget()
        if current is not None and hasattr(current, "on_show"):
            current.on_show()
        # 登录/退出后即使当前不在 RDP 页，也刷新同账号在线列表缓存。
        rdp_page = self._pages.get("rdp")
        if rdp_page is not None and current is not rdp_page:
            refresh = getattr(rdp_page, "refresh", None)
            if callable(refresh):
                refresh()

    def _on_profile_changed(self, _user: dict) -> None:
        """昵称更新后同步窗口标题、用户卡片和当前页面。"""
        self.refresh_shell()
        current = self.stackedWidget.currentWidget()
        if current is not None and hasattr(current, "on_show"):
            current.on_show()

    def _sync_window_surface(self, *_args) -> None:
        apply_window_surface(self, getattr(self.ctx.config, "surface_mode", "liquid_glass"))
        from qfluentwidgets import SegmentedWidget
        from qfluentwidgets.components.navigation.navigation_widget import NavigationPushButton

        for widget in self.findChildren(SegmentedWidget):
            widget.update()
        for nav_btn in self.findChildren(NavigationPushButton):
            nav_btn.update()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if watched is getattr(self, "navigationInterface", None) and event.type() == QEvent.Type.Resize:
            self.update()
        return super().eventFilter(watched, event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        painter = QPainter(self)
        try:
            paint_ambient_backdrop(painter, self.width(), self.height())
            nav = getattr(self, "navigationInterface", None)
            nav_w = nav.width() if nav is not None and nav.isVisible() else 0
            if nav_w > 0:
                dark = isDarkTheme()
                glass = current_surface_mode() == "liquid_glass"
                top_y = float(self.titleBar.height() if hasattr(self, "titleBar") else 48)
                bot_y = float(self.height())

                if bot_y > top_y + 16.0:
                    tint_grad = QLinearGradient(QPointF(0.0, top_y), QPointF(0.0, min(bot_y, top_y + 36.0)))
                    if glass:
                        tint_c = QColor(8, 12, 22, 26) if dark else QColor(255, 255, 255, 55)
                    else:
                        tint_c = QColor(14, 17, 24, 48) if dark else QColor(255, 255, 255, 72)
                    tint_grad.setColorAt(0.0, QColor(tint_c.red(), tint_c.green(), tint_c.blue(), 0))
                    tint_grad.setColorAt(1.0, tint_c)
                    painter.fillRect(0, int(top_y), nav_w, int(bot_y - top_y), tint_grad)

                    x = float(nav_w) - 0.5
                    y0 = top_y + 4.0
                    y1 = bot_y - 12.0
                    if y1 > y0 + 20.0:
                        grad = QLinearGradient(QPointF(x, y0), QPointF(x, y1))
                        if glass:
                            if dark:
                                grad.setColorAt(0.00, QColor(255, 255, 255, 0))
                                grad.setColorAt(0.08, QColor(255, 255, 255, 28))
                                grad.setColorAt(0.50, QColor(148, 185, 255, 34))
                                grad.setColorAt(0.92, QColor(255, 255, 255, 26))
                                grad.setColorAt(1.00, QColor(255, 255, 255, 0))
                            else:
                                grad.setColorAt(0.00, QColor(15, 23, 42, 0))
                                grad.setColorAt(0.08, QColor(15, 23, 42, 22))
                                grad.setColorAt(0.50, QColor(15, 23, 42, 26))
                                grad.setColorAt(0.92, QColor(15, 23, 42, 20))
                                grad.setColorAt(1.00, QColor(15, 23, 42, 0))
                        else:
                            c = QColor(255, 255, 255, 22) if dark else QColor(15, 23, 42, 22)
                            grad.setColorAt(0.00, QColor(c.red(), c.green(), c.blue(), 0))
                            grad.setColorAt(0.08, c)
                            grad.setColorAt(0.92, c)
                            grad.setColorAt(1.00, QColor(c.red(), c.green(), c.blue(), 0))
                        painter.setPen(QPen(grad, 1.0))
                        painter.drawLine(QPointF(x, y0), QPointF(x, y1))
        finally:
            painter.end()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        for overlay in (getattr(self, "account_panel", None), getattr(self, "settings_center", None)):
            if overlay is not None:
                overlay.sync_geometry()

    # ------------------------------------------------------------------
    def show_toast(self, message: str, tone: str = "success") -> None:
        method = INFO_METHODS.get(tone, InfoBar.info)
        method(
            INFO_TITLES.get(tone, "信息"),
            message,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=2600,
            parent=self,
        )

    # ------------------------------------------------------------------ 托盘
    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self._tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu()
        show_action = QAction("显示 NexHub", menu)
        show_action.triggered.connect(self.restore_from_tray)
        quit_action = QAction("退出 NexHub", menu)
        quit_action.triggered.connect(self.request_quit)
        menu.addAction(show_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self._tray.setContextMenu(menu)
        self._tray.setToolTip("NexHub · 文件共享与 RDP")
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()
        # 隐藏窗口后应用不能自动退出，设备心跳仍需继续运行。
        app = QApplication.instance()
        if app is not None:
            app.setQuitOnLastWindowClosed(False)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.restore_from_tray()

    def hide_to_tray(self, *, notify: bool = True) -> None:
        if self._allow_close:
            return
        if self._tray is None:
            if notify:
                self.request_quit()
            return
        self.hide()
        if notify and not self._tray_notified:
            self._tray_notified = True
            self._tray.showMessage(
                "NexHub 仍在运行",
                "已最小化到系统托盘，双击托盘图标可重新打开。",
                QSystemTrayIcon.MessageIcon.Information,
                2600,
            )

    def restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def prepare_close(self) -> None:
        """供退出登录时绕过托盘拦截。"""
        self._allow_close = True
        if self._tray:
            self._tray.hide()

    def request_quit(self) -> None:
        self._allow_close = True
        if self._tray:
            self._tray.hide()
        try:
            self.ctx.shutdown()
        finally:
            app = QApplication.instance()
            if app is not None:
                app.quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._allow_close:
            event.ignore()
            self.hide_to_tray()
            return
        self.ctx.shutdown()
        super().closeEvent(event)
