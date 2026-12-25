"""服务器管理中心（原仪表盘）：全站监控、用户管理、空间调整、文件清理与服务端配置。

普通用户不可见（工作空间注册表 + navigate 双重拦截）。
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QDoubleValidator
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    AvatarWidget,
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    FluentStyleSheet,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PasswordLineEdit,
    ProgressBar,
    ProgressRing,
    SearchLineEdit,
    SegmentedWidget,
    StrongBodyLabel,
    SwitchButton,
    isDarkTheme,
)

from ..api_client import ApiError
from ..file_utils import GIB, human_size, relative_time
from ..paths import VERSION
from ..widgets.common import (
    Banner,
    EmptyState,
    MiniMetricBox,
    SegmentedStorageBar,
    StatCard,
    accent_icon_badge,
    ask_confirm,
    build_default_avatar,
    clear_layout,
    form_field,
    make_button,
    make_card,
    section_header,
    status_pill,
)
from ..widgets.surface import GlassDialog, InsetSurface
from ..workers import FunctionWorker
from .base import BasePage

LOGS_LIMIT = 40
LEVEL_TONES = {"error": "#f85149", "warning": "#d29922", "info": "#58a6ff"}
ACTIVITY_TONES = {"accent": "#58a6ff", "success": "#3fb950", "warning": "#d29922"}


class UserQuotaDialog(GlassDialog):
    """管理员调整指定用户的个人空间配额。"""

    def __init__(
        self,
        ctx,
        user: dict,
        global_quota: int,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.ctx = ctx
        self.user = user
        self.global_quota = max(0, int(global_quota or 0))
        self.updated = False
        self._worker: FunctionWorker | None = None
        FluentStyleSheet.DIALOG.apply(self)
        self.setWindowTitle("NexHub · 调整用户空间配额")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(460)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        display = str(self.user.get("display_name") or self.user.get("username") or "")
        layout.addWidget(StrongBodyLabel(f"调整「{display}」(@{self.user.get('username', '')}) 的存储空间"))
        used = int(self.user.get("oss_used") or 0)
        global_gb = self.global_quota / GIB if self.global_quota else 50.0
        layout.addWidget(
            CaptionLabel(
                f"当前已用：{human_size(used)} · 全站默认配额：{global_gb:.1f} GB"
            )
        )

        self.follow_default = CheckBox("跟随全站默认配额")
        custom_quota = self.user.get("custom_quota")
        self.follow_default.setChecked(custom_quota is None)
        self.follow_default.toggled.connect(self._sync_enabled)
        layout.addWidget(self.follow_default)

        self.quota_edit = LineEdit()
        self.quota_edit.setValidator(QDoubleValidator(0.1, 102400.0, 2, self))
        self.quota_edit.setPlaceholderText("输入专属空间上限（单位 GB），例如 20")
        if custom_quota is not None:
            self.quota_edit.setText(f"{int(custom_quota) / GIB:.2f}")
        else:
            self.quota_edit.setText(f"{global_gb:.1f}")
        layout.addLayout(form_field("专属配额（GB）", self.quota_edit))
        self._sync_enabled(self.follow_default.isChecked())

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(make_button("取消", on_click=self.reject))
        self.save_btn = make_button(
            "保存配额", primary=True, icon=FIF.SAVE, on_click=self._save
        )
        footer.addWidget(self.save_btn)
        layout.addLayout(footer)

    def _sync_enabled(self, follow: bool) -> None:
        self.quota_edit.setEnabled(not follow)

    def _save(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        if self.follow_default.isChecked():
            quota_gb = None
        else:
            raw = self.quota_edit.text().strip()
            try:
                quota_gb = float(raw)
            except ValueError:
                InfoBar.error(
                    "格式错误",
                    "请输入有效的 GB 数值",
                    parent=self,
                    position=InfoBarPosition.TOP,
                )
                return
            if quota_gb <= 0:
                InfoBar.error(
                    "数值无效",
                    "专属配额必须大于 0（若需恢复默认请勾选上方开关）",
                    parent=self,
                    position=InfoBarPosition.TOP,
                )
                return

        self.save_btn.setEnabled(False)
        self._worker = FunctionWorker(
            self.ctx.api.admin_update_user_quota,
            int(self.user["id"]),
            quota_gb,
            parent=self,
        )
        self._worker.succeeded.connect(self._on_saved)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_saved(self, result: dict) -> None:
        self.updated = True
        self.ctx.notify(str((result or {}).get("message") or "空间配额已更新"), "success")
        self.accept()

    def _on_failed(self, message: str) -> None:
        self.save_btn.setEnabled(True)
        InfoBar.error("保存失败", message, parent=self, position=InfoBarPosition.TOP)


class ResetUserPasswordDialog(GlassDialog):
    """管理员重置指定用户密码。"""

    def __init__(self, ctx, user: dict, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.user = user
        self._worker: FunctionWorker | None = None
        FluentStyleSheet.DIALOG.apply(self)
        self.setWindowTitle("NexHub · 重置用户密码")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(440)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        display = str(self.user.get("display_name") or self.user.get("username") or "")
        layout.addWidget(StrongBodyLabel(f"重置「{display}」(@{self.user.get('username', '')}) 的密码"))
        layout.addWidget(CaptionLabel("重置后该用户所有现有登录会话将立即失效。"))

        self.password_edit = PasswordLineEdit()
        self.password_edit.setPlaceholderText("至少 10 位新密码")
        layout.addLayout(form_field("新密码", self.password_edit))

        self.confirm_edit = PasswordLineEdit()
        self.confirm_edit.setPlaceholderText("再次输入新密码")
        self.confirm_edit.returnPressed.connect(self._save)
        layout.addLayout(form_field("确认密码", self.confirm_edit))

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(make_button("取消", on_click=self.reject))
        self.save_btn = make_button(
            "确认重置", primary=True, icon=FIF.FINGERPRINT, on_click=self._save
        )
        footer.addWidget(self.save_btn)
        layout.addLayout(footer)

    def _save(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        pwd = self.password_edit.text()
        if len(pwd) < 10:
            InfoBar.error(
                "密码太短",
                "新密码至少需要 10 位",
                parent=self,
                position=InfoBarPosition.TOP,
            )
            return
        if pwd != self.confirm_edit.text():
            InfoBar.error(
                "两次输入不一致",
                "请确认两次输入的新密码一致",
                parent=self,
                position=InfoBarPosition.TOP,
            )
            return
        self.save_btn.setEnabled(False)
        self._worker = FunctionWorker(
            self.ctx.api.admin_reset_user_password,
            int(self.user["id"]),
            pwd,
            parent=self,
        )
        self._worker.succeeded.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_done(self, result: dict) -> None:
        self.ctx.notify(str((result or {}).get("message") or "密码已重置"), "success")
        self.accept()

    def _on_failed(self, message: str) -> None:
        self.save_btn.setEnabled(True)
        InfoBar.error("重置失败", message, parent=self, position=InfoBarPosition.TOP)


class UserFilesDialog(GlassDialog):
    """管理员查看并清理指定用户的网盘文件与共享资源。"""

    def __init__(self, ctx, user: dict, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.user = user
        self.changed = False
        self._worker: FunctionWorker | None = None
        self._action_worker: FunctionWorker | None = None
        self._data: dict = {}
        FluentStyleSheet.DIALOG.apply(self)
        self.setWindowTitle("NexHub · 用户文件与共享管理")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumSize(760, 560)
        self._build()
        self.reload()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        header = QHBoxLayout()
        display = str(self.user.get("display_name") or self.user.get("username") or "")
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(StrongBodyLabel(f"「{display}」(@{self.user.get('username', '')}) 的文件与共享"))
        self.summary_label = CaptionLabel("正在载入文件列表...")
        title_col.addWidget(self.summary_label)
        header.addLayout(title_col, 1)
        header.addWidget(make_button("刷新", transparent=True, icon=FIF.SYNC, on_click=self.reload))
        layout.addLayout(header)

        self.segment = SegmentedWidget()
        self.segment.addItem("drive", "网盘文件")
        self.segment.addItem("shares", "发布的共享")
        self.segment.currentItemChanged.connect(self._on_tab_changed)
        layout.addWidget(self.segment)

        self.stack = QStackedWidget()
        self.drive_scroll, self.drive_list = self._make_scroll_list()
        self.share_scroll, self.share_list = self._make_scroll_list()
        self.stack.addWidget(self.drive_scroll)
        self.stack.addWidget(self.share_scroll)
        layout.addWidget(self.stack, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(make_button("关闭", on_click=self.accept))
        layout.addLayout(footer)

    @staticmethod
    def _make_scroll_list() -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background: transparent;")
        host = QWidget()
        box = QVBoxLayout(host)
        box.setContentsMargins(0, 4, 4, 4)
        box.setSpacing(8)
        box.addStretch(1)
        scroll.setWidget(host)
        return scroll, box

    def _on_tab_changed(self, key: str) -> None:
        self.stack.setCurrentWidget(self.drive_scroll if key == "drive" else self.share_scroll)

    def reload(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        self._worker = FunctionWorker(
            self.ctx.api.admin_user_files, int(self.user["id"]), parent=self
        )
        self._worker.succeeded.connect(self._on_loaded)
        self._worker.failed.connect(
            lambda msg: self.summary_label.setText(f"加载失败：{msg}")
        )
        self._worker.start()

    def _on_loaded(self, payload: dict) -> None:
        self._data = payload if isinstance(payload, dict) else {}
        user_info = self._data.get("user") or self.user
        drive_files = self._data.get("drive_files") or []
        shares = self._data.get("shares") or []
        used = int(user_info.get("oss_used") or 0)
        quota = int(user_info.get("oss_quota") or 0)
        self.summary_label.setText(
            f"网盘 {len(drive_files)} 个文件 · {len(shares)} 个共享 · "
            f"已用 {human_size(used)} / {human_size(quota)}"
        )
        self._render_drive_files(drive_files)
        self._render_shares(shares)

    def _render_drive_files(self, items: list[dict]) -> None:
        self._clear_scroll_box(self.drive_list)
        if not items:
            self.drive_list.insertWidget(0, CaptionLabel("该用户网盘暂无文件。"))
            return
        for item in items:
            box = InsetSurface(10, self)
            row = QHBoxLayout(box)
            row.setContentsMargins(12, 9, 12, 9)
            row.setSpacing(10)
            row.addWidget(accent_icon_badge(FIF.DOCUMENT, "#4f8cff", 30, 15))
            col = QVBoxLayout()
            col.setSpacing(1)
            col.addWidget(StrongBodyLabel(str(item.get("path") or item.get("name") or "")))
            col.addWidget(
                CaptionLabel(
                    f"{human_size(int(item.get('size') or 0))} · {relative_time(item.get('created_at'))}"
                )
            )
            row.addLayout(col, 1)
            row.addWidget(
                make_button(
                    "删除文件",
                    transparent=True,
                    icon=FIF.DELETE,
                    on_click=lambda _=False, obj=item: self._delete_drive_file(obj),
                )
            )
            self.drive_list.insertWidget(self.drive_list.count() - 1, box)

    def _render_shares(self, shares: list[dict]) -> None:
        self._clear_scroll_box(self.share_list)
        if not shares:
            self.share_list.insertWidget(0, CaptionLabel("该用户暂未发布共享。"))
            return
        for share in shares:
            box = InsetSurface(10, self)
            row = QHBoxLayout(box)
            row.setContentsMargins(12, 9, 12, 9)
            row.setSpacing(10)
            is_oss = share.get("storage_type") == "oss"
            active = share.get("status") == "active"
            row.addWidget(
                accent_icon_badge(
                    FIF.CLOUD if is_oss else FIF.SYNC,
                    "#4f8cff" if is_oss else "#10b981",
                    30,
                    15,
                )
            )
            col = QVBoxLayout()
            col.setSpacing(2)
            title_row = QHBoxLayout()
            title_row.setSpacing(6)
            title_row.addWidget(StrongBodyLabel(str(share.get("name") or "")))
            title_row.addWidget(
                status_pill(
                    "活跃" if active else "已取消",
                    tone="success" if active else "",
                )
            )
            title_row.addStretch(1)
            col.addLayout(title_row)
            col.addWidget(
                CaptionLabel(
                    f"{'OSS' if is_oss else '临时穿透'} · {share.get('file_count', 0)} 个文件 · "
                    f"{human_size(int(share.get('total_size') or 0))} · 下载 {share.get('downloads', 0)} 次"
                )
            )
            row.addLayout(col, 1)
            if active:
                row.addWidget(
                    make_button(
                        "关闭",
                        transparent=True,
                        icon=FIF.CANCEL,
                        on_click=lambda _=False, obj=share: self._cancel_share(obj),
                    )
                )
            row.addWidget(
                make_button(
                    "删除",
                    transparent=True,
                    icon=FIF.DELETE,
                    on_click=lambda _=False, obj=share: self._delete_share(obj),
                )
            )
            self.share_list.insertWidget(self.share_list.count() - 1, box)

    @staticmethod
    def _clear_scroll_box(box: QVBoxLayout) -> None:
        while box.count() > 1:
            item = box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _delete_drive_file(self, item: dict) -> None:
        if not ask_confirm(
            self,
            "删除用户网盘文件",
            f"确定删除「{item.get('path') or item.get('name')}」？\n引用它的共享也会被取消。",
        ):
            return
        self._run_action(
            self.ctx.api.admin_delete_drive_file,
            int(item["id"]),
            "网盘文件已删除",
        )

    def _cancel_share(self, share: dict) -> None:
        if not ask_confirm(self, "关闭共享", f"确定强制关闭共享「{share.get('name')}」？"):
            return
        self._run_action(self.ctx.api.admin_cancel_share, int(share["id"]), "共享已关闭")

    def _delete_share(self, share: dict) -> None:
        if not ask_confirm(
            self,
            "删除共享",
            f"确定永久删除共享「{share.get('name')}」及其 OSS 缓存？",
        ):
            return
        self._run_action(self.ctx.api.admin_delete_share, int(share["id"]), "共享已删除")

    def _run_action(self, fn, target_id: int, ok_msg: str) -> None:
        if self._action_worker and self._action_worker.isRunning():
            return
        self._action_worker = FunctionWorker(fn, target_id, parent=self)
        self._action_worker.succeeded.connect(
            lambda _r: (
                setattr(self, "changed", True),
                self.ctx.notify(ok_msg, "success"),
                self.reload(),
            )
        )
        self._action_worker.failed.connect(
            lambda msg: InfoBar.error("操作失败", msg, parent=self, position=InfoBarPosition.TOP)
        )
        self._action_worker.start()


class DashboardPage(BasePage):
    page_id = "dashboard"
    title = "服务器管理"
    subtitle = "管理员专属：全站用量、用户审核与封号、空间配额、文件清理与系统配置"

    def __init__(self, ctx, parent=None):
        self._worker: FunctionWorker | None = None
        self._action_worker: FunctionWorker | None = None
        self._overview: dict = {}
        self._users: list[dict] = []
        self._global_quota: int = 50 * GIB
        self._auto_approve: bool = False
        self._shares: list[dict] = []
        self._settings: dict = {}
        self._nps_snapshot: dict = {}
        self._syncing_auto_approve = False
        self._logs_expanded = False
        super().__init__(ctx, parent)

    # ------------------------------------------------------------------ 构建
    def build(self) -> None:
        self.add_header_action(
            make_button("刷新", transparent=True, icon=FIF.SYNC, on_click=self.refresh)
        )
        self.add_header_action(
            make_button(
                "网页管理后台",
                transparent=True,
                icon=FIF.LINK,
                on_click=self._open_web_admin,
            )
        )

        self.banner = Banner("", FIF.INFO)
        self.banner.setVisible(False)
        self.content_layout.addWidget(self.banner)

        # 顶部视图切换栏
        nav_row = QHBoxLayout()
        self.tab_segment = SegmentedWidget()
        self.tab_segment.addItem("overview", "总览与日志")
        self.tab_segment.addItem("users", "用户管理")
        self.tab_segment.addItem("shares", "共享资源")
        self.tab_segment.addItem("nps", "NPS 管理")
        self.tab_segment.addItem("settings", "服务器设置")
        self.tab_segment.currentItemChanged.connect(self._on_tab_changed)
        nav_row.addWidget(self.tab_segment)
        nav_row.addStretch(1)
        self.server_label = CaptionLabel("")
        nav_row.addWidget(self.server_label)
        self.content_layout.addLayout(nav_row)

        self.stack = QStackedWidget()
        self.overview_tab = self._build_overview_tab()
        self.users_tab = self._build_users_tab()
        self.shares_tab = self._build_shares_tab()
        self.nps_tab = self._build_nps_tab()
        self.settings_tab = self._build_settings_tab()
        self.stack.addWidget(self.overview_tab)
        self.stack.addWidget(self.users_tab)
        self.stack.addWidget(self.shares_tab)
        self.stack.addWidget(self.nps_tab)
        self.stack.addWidget(self.settings_tab)
        self.content_layout.addWidget(self.stack, 1)
        self.tab_segment.setCurrentItem("overview")
        self._render_current_logs()
        self._render_users()
        self._render_shares()
        self._render_nps()

    def _build_overview_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        grid = QGridLayout()
        grid.setSpacing(14)
        self.oss_card = StatCard("OSS 已用", "--", "全站存储占用", FIF.CLOUD)
        self.share_card = StatCard("活跃共享", "--", "当前有效的共享", FIF.SHARE)
        self.download_card = StatCard("累计下载", "--", "全站下载次数", FIF.DOWNLOAD)
        self.user_card = StatCard("注册用户", "--", "含待审核账号", FIF.PEOPLE)
        for column, card in enumerate(
            (self.oss_card, self.share_card, self.download_card, self.user_card)
        ):
            grid.addWidget(card, 0, column)
            grid.setColumnStretch(column, 1)
        layout.addLayout(grid)

        storage_card, storage_layout = make_card(20, 12)
        header, actions = section_header("存储用量", "全站 OSS 配额与占用分布")
        self.overview_mode_pill = status_pill("OSS", FIF.CLOUD, tone="accent")
        actions.addWidget(self.overview_mode_pill)
        storage_layout.addWidget(header)

        ring_row = QHBoxLayout()
        ring_row.setSpacing(16)
        self.overview_ring = ProgressRing(storage_card)
        self.overview_ring.hide()

        mid_col = QVBoxLayout()
        mid_col.setSpacing(7)
        usage_row = QHBoxLayout()
        usage_row.addWidget(CaptionLabel("全站已用"))
        self.usage_label = StrongBodyLabel("--")
        usage_row.addWidget(self.usage_label)
        usage_row.addStretch(1)
        self.percent_label = CaptionLabel("0%")
        usage_row.addWidget(self.percent_label)
        mid_col.addLayout(usage_row)

        self.overview_bar = SegmentedStorageBar(storage_card)
        mid_col.addWidget(self.overview_bar)
        self.quota_label = CaptionLabel("配额 --")
        mid_col.addWidget(self.quota_label)
        ring_row.addLayout(mid_col, 1)

        self.drive_files_box = MiniMetricBox("全站网盘文件", "--")
        ring_row.addWidget(self.drive_files_box)
        storage_layout.addLayout(ring_row)
        layout.addWidget(storage_card)

        logs_card, logs_layout = make_card(20, 12)
        header, log_actions = section_header(
            "系统日志", f"最近 {LOGS_LIMIT} 条服务端全局日志"
        )
        self.logs_subtitle = header.findChildren(CaptionLabel)[-1]
        self.log_level_filter = ComboBox()
        self.log_level_filter.addItems(["全部级别", "INFO", "WARNING", "ERROR"])
        self.log_level_filter.setFixedWidth(116)
        self.log_level_filter.currentIndexChanged.connect(self._render_current_logs)
        log_actions.addWidget(self.log_level_filter)
        self.logs_toggle_btn = make_button(
            "展开日志",
            transparent=True,
            icon=FIF.DOWN,
            on_click=self._toggle_logs,
        )
        log_actions.addWidget(self.logs_toggle_btn)
        logs_layout.addWidget(header)

        self.logs_host = QWidget()
        self.logs_layout = QVBoxLayout(self.logs_host)
        self.logs_layout.setContentsMargins(0, 0, 0, 0)
        self.logs_layout.setSpacing(4)
        self.logs_host.setVisible(self._logs_expanded)
        logs_layout.addWidget(self.logs_host)
        layout.addWidget(logs_card)
        layout.addStretch(1)
        return page

    def _build_users_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        toolbar, toolbar_layout = make_card(16, 10)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.user_search = SearchLineEdit()
        self.user_search.setPlaceholderText("搜索用户名或昵称...")
        self.user_search.setFixedWidth(230)
        self.user_search.textChanged.connect(self._render_users)
        row.addWidget(self.user_search)

        self.user_status_filter = ComboBox()
        self.user_status_filter.addItems(["全部账号", "待审核", "已通过", "已封禁", "已拒绝"])
        self.user_status_filter.setFixedWidth(124)
        self.user_status_filter.currentIndexChanged.connect(self._render_users)
        row.addWidget(self.user_status_filter)

        row.addStretch(1)
        row.addWidget(CaptionLabel("注册自动审核"))
        self.auto_approve_switch = SwitchButton()
        self.auto_approve_switch.setOnText("自动通过")
        self.auto_approve_switch.setOffText("人工审核")
        self.auto_approve_switch.checkedChanged.connect(self._on_auto_approve_toggled)
        row.addWidget(self.auto_approve_switch)
        toolbar_layout.addLayout(row)
        layout.addWidget(toolbar)

        self.pending_banner = Banner(
            "",
            FIF.INFO,
            make_button(
                "仅看待审核",
                transparent=True,
                on_click=lambda: self.user_status_filter.setCurrentIndex(1),
            ),
        )
        self.pending_banner.hide()
        layout.addWidget(self.pending_banner)

        users_card, users_card_layout = make_card(18, 10)
        header, _ = section_header("用户列表", "支持审核、封号解封、调整个人空间配额与删除用户文件")
        self.users_subtitle = header.findChildren(CaptionLabel)[-1]
        users_card_layout.addWidget(header)
        self.users_layout = QVBoxLayout()
        self.users_layout.setSpacing(8)
        users_card_layout.addLayout(self.users_layout)
        layout.addWidget(users_card)
        layout.addStretch(1)
        return page

    def _build_shares_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        toolbar, toolbar_layout = make_card(16, 10)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.share_search = SearchLineEdit()
        self.share_search.setPlaceholderText("搜索共享名称或发布者...")
        self.share_search.setFixedWidth(240)
        self.share_search.textChanged.connect(self._render_shares)
        row.addWidget(self.share_search)

        self.share_status_filter = ComboBox()
        self.share_status_filter.addItems(["全部状态", "活跃", "已取消"])
        self.share_status_filter.setFixedWidth(120)
        self.share_status_filter.currentIndexChanged.connect(self._render_shares)
        row.addWidget(self.share_status_filter)
        row.addStretch(1)
        self.shares_count_label = CaptionLabel("共 0 个共享")
        row.addWidget(self.shares_count_label)
        toolbar_layout.addLayout(row)
        layout.addWidget(toolbar)

        shares_card, shares_card_layout = make_card(18, 10)
        header, _ = section_header("全站共享资源", "管理员可强制关闭或永久删除任意用户发布的共享")
        shares_card_layout.addWidget(header)
        self.shares_layout = QVBoxLayout()
        self.shares_layout.setSpacing(8)
        shares_card_layout.addLayout(self.shares_layout)
        layout.addWidget(shares_card)
        layout.addStretch(1)
        return page

    def _build_settings_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        cfg_card, cfg_layout = make_card(20, 12)
        header, _ = section_header("服务器核心配置", "修改后立即同步至服务端数据库")
        cfg_layout.addWidget(header)

        form_grid = QGridLayout()
        form_grid.setSpacing(14)
        self.global_quota_edit = LineEdit()
        self.global_quota_edit.setValidator(QDoubleValidator(0.1, 102400.0, 2, self))
        self.global_quota_edit.setPlaceholderText("全站默认配额（GB）")
        form_grid.addLayout(
            form_field(
                "全站默认 OSS 容量上限（GB）",
                self.global_quota_edit,
                "未单独设置专属空间的用户默认使用此上限",
            ),
            0,
            0,
        )

        self.web_base_edit = LineEdit()
        self.web_base_edit.setPlaceholderText("例如 http://47.108.130.177")
        form_grid.addLayout(
            form_field(
                "公网分享域名（web_base）",
                self.web_base_edit,
                "留空则自动使用请求地址生成分享链接",
            ),
            0,
            1,
        )
        form_grid.setColumnStretch(0, 1)
        form_grid.setColumnStretch(1, 1)
        cfg_layout.addLayout(form_grid)

        switch_row = QHBoxLayout()
        switch_row.setSpacing(10)
        switch_row.addWidget(StrongBodyLabel("新用户注册自动审核"))
        switch_row.addWidget(CaptionLabel("关闭时新注册用户需管理员审核后方可登录"))
        switch_row.addStretch(1)
        self.settings_auto_approve = SwitchButton()
        self.settings_auto_approve.setOnText("已开启")
        self.settings_auto_approve.setOffText("已关闭")
        switch_row.addWidget(self.settings_auto_approve)
        cfg_layout.addLayout(switch_row)

        btn_row = QHBoxLayout()
        btn_row.addWidget(
            make_button(
                "保存服务器设置",
                primary=True,
                icon=FIF.SAVE,
                on_click=self._save_server_settings,
            )
        )
        btn_row.addWidget(
            make_button(
                "打开网页管理后台",
                icon=FIF.LINK,
                on_click=self._open_web_admin,
            )
        )
        btn_row.addStretch(1)
        cfg_layout.addLayout(btn_row)
        layout.addWidget(cfg_card)

        status_card, status_layout = make_card(20, 12)
        status_head, _ = section_header("服务运行状态", "OSS 存储模式与 NPS 穿透网关状态")
        status_layout.addWidget(status_head)
        self.oss_status_box = InsetSurface(10, status_card)
        oss_row = QHBoxLayout(self.oss_status_box)
        oss_row.setContentsMargins(14, 10, 14, 10)
        oss_row.setSpacing(10)
        oss_row.addWidget(accent_icon_badge(FIF.CLOUD, "#4f8cff", 32, 16))
        self.oss_status_label = BodyLabel("OSS 状态加载中...")
        oss_row.addWidget(self.oss_status_label, 1)
        self.oss_public_btn = make_button(
            "切到公网",
            transparent=True,
            on_click=lambda: self._switch_oss_network("public"),
        )
        self.oss_internal_btn = make_button(
            "切到内网",
            transparent=True,
            on_click=lambda: self._switch_oss_network("internal"),
        )
        oss_row.addWidget(self.oss_public_btn)
        oss_row.addWidget(self.oss_internal_btn)
        status_layout.addWidget(self.oss_status_box)

        self.nps_status_box = InsetSurface(10, status_card)
        nps_row = QHBoxLayout(self.nps_status_box)
        nps_row.setContentsMargins(14, 10, 14, 10)
        nps_row.setSpacing(10)
        nps_row.addWidget(accent_icon_badge(FIF.VPN, "#10b981", 32, 16))
        self.nps_status_label = BodyLabel("NPS 状态加载中...")
        nps_row.addWidget(self.nps_status_label, 1)
        status_layout.addWidget(self.nps_status_box)
        layout.addWidget(status_card)
        layout.addStretch(1)
        return page

    def _on_tab_changed(self, route_key: str) -> None:
        mapping = {
            "overview": self.overview_tab,
            "users": self.users_tab,
            "shares": self.shares_tab,
            "nps": self.nps_tab,
            "settings": self.settings_tab,
        }
        target = mapping.get(route_key, self.overview_tab)
        self.stack.setCurrentWidget(target)

    def _toggle_logs(self) -> None:
        self._logs_expanded = not self._logs_expanded
        self.logs_host.setVisible(self._logs_expanded)
        self.logs_toggle_btn.setText("收起日志" if self._logs_expanded else "展开日志")
        self.logs_toggle_btn.setIcon(FIF.UP if self._logs_expanded else FIF.DOWN)

    # ------------------------------------------------------------------ 数据刷新
    def refresh(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        if not self.ctx.online:
            self._show_banner(
                "离线体验模式无法管理远程服务器，请用管理员账号登录。", FIF.INFO
            )
            return
        self._worker = FunctionWorker(self._fetch, parent=self)
        self._worker.succeeded.connect(self._apply)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _fetch(self) -> dict:
        try:
            overview = self.ctx.api.admin_overview(LOGS_LIMIT)
        except ApiError as exc:
            if exc.status_code == 404:
                try:
                    return {
                        "ok": True,
                        "fallback": True,
                        "data": self.ctx.api.dashboard(),
                    }
                except ApiError as inner:
                    return {
                        "ok": False,
                        "status": inner.status_code,
                        "message": inner.message,
                    }
                except Exception as inner:  # noqa: BLE001
                    return {"ok": False, "status": 0, "message": str(inner)}
            return {"ok": False, "status": exc.status_code, "message": exc.message}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": 0, "message": str(exc)}

        def _safe(fn, default):
            try:
                return fn(), None
            except ApiError as exc:
                return default, exc.status_code
            except Exception:  # noqa: BLE001
                return default, 0

        users_resp, users_status = _safe(self.ctx.api.admin_list_users, {})
        shares_resp, _ = _safe(self.ctx.api.admin_list_shares, [])
        settings_resp, _ = _safe(self.ctx.api.admin_get_settings, {})
        nps_resp, _ = _safe(self.ctx.api.admin_nps_clients, {})
        return {
            "ok": True,
            "data": overview,
            "users_resp": users_resp if isinstance(users_resp, dict) else {},
            "users_status": users_status,
            "shares": shares_resp if isinstance(shares_resp, list) else [],
            "settings": settings_resp if isinstance(settings_resp, dict) else {},
            "nps": nps_resp if isinstance(nps_resp, dict) else {},
        }

    def _apply(self, result: dict) -> None:
        if not isinstance(result, dict) or not result.get("ok"):
            self._on_failed(result if isinstance(result, dict) else {})
            return
        payload = result.get("data") or {}
        payload = payload if isinstance(payload, dict) else {}
        if result.get("fallback"):
            self._apply_fallback(payload)
            return

        self._overview = payload
        if result.get("users_status") == 404:
            self._show_banner(
                "当前服务端版本较旧，尚未开启客户端用户/文件管理接口，请先升级部署服务端。",
                FIF.INFO,
            )
        else:
            self.banner.setVisible(False)

        usage = self._overview.get("usage") or {}
        server = self._overview.get("server") or {}
        oss_used = int(usage.get("oss_used") or 0)
        quota = int(usage.get("oss_quota") or 0)
        percent = max(0, min(100, int(usage.get("oss_percent") or 0)))
        self.oss_card.set_value(human_size(oss_used), f"配额 {human_size(quota)}")
        self.share_card.set_value(
            str(int(usage.get("active_shares") or 0)), "全站活跃共享"
        )
        self.download_card.set_value(
            str(int(usage.get("downloads") or 0)), "累计下载次数"
        )
        users_count = int(usage.get("users") or 0)
        pending_count = int(usage.get("pending_users") or 0)
        self.user_card.set_value(str(users_count), f"待审核 {pending_count} 个")

        ring_color = "#f85149" if percent >= 90 else "#d29922" if percent >= 75 else "#4f8cff"
        self.overview_ring.setCustomBarColor(ring_color, ring_color)
        self.overview_ring.setValue(percent)
        self.overview_bar.set_ratios(oss_used / max(1, quota), 0.0)
        self.usage_label.setText(human_size(oss_used))
        self.percent_label.setText(f"{percent}%")
        self.quota_label.setText(f"配额 {human_size(quota)} · 客户端 v{VERSION}")
        self.drive_files_box.set_value(str(int(usage.get("drive_files") or 0)))

        oss_mode = str(server.get("oss_mode") or "oss")
        self.overview_mode_pill.setText("阿里云 OSS" if oss_mode == "oss" else "本地回退")
        server_version = str(server.get("version") or "")
        uptime = str(server.get("uptime") or "")
        self.server_label.setText(
            f"服务端 v{server_version} · 运行 {uptime}" if server_version else ""
        )
        self._render_current_logs()

        users_resp = result.get("users_resp") or {}
        self._users = list(users_resp.get("items") or [])
        self._global_quota = int(users_resp.get("global_quota") or quota or (50 * GIB))
        self._auto_approve = bool(users_resp.get("auto_approve"))
        self._sync_auto_approve_switches(self._auto_approve)
        self._render_users()

        self._shares = list(result.get("shares") or [])
        self._render_shares()

        self._settings = dict(result.get("settings") or {})
        self._apply_settings()

        self._nps_snapshot = dict(result.get("nps") or {})
        self._render_nps()

    def _apply_fallback(self, payload: dict) -> None:
        self._overview = {}
        used = int(payload.get("oss_used") or 0)
        quota = int(payload.get("oss_quota") or 0)
        percent = int(round(used / quota * 100)) if quota else 0
        self.oss_card.set_value(human_size(used), f"我的用量 · 配额 {human_size(quota)}")
        self.share_card.set_value(str(int(payload.get("active_shares") or 0)), "我的活跃共享")
        self.download_card.set_value(
            str(int(payload.get("total_downloads") or 0)), "我的累计下载"
        )
        self.user_card.set_value("--", "需服务端 ≥ 0.1.7")
        self.overview_ring.setValue(max(0, min(100, percent)))
        self.overview_bar.set_ratios(used / max(1, quota), 0.0)
        self.usage_label.setText(human_size(used))
        self.percent_label.setText(f"{percent}%")
        self.quota_label.setText(f"配额 {human_size(quota)} · 客户端 v{VERSION}")
        server = payload.get("server") or {}
        version = str(server.get("version") or "")
        uptime = str(server.get("uptime") or "")
        self.server_label.setText(
            f"服务端 v{version} · 运行 {uptime}" if version else ""
        )
        self.logs_subtitle.setText("服务端未提供全局日志接口，以下为我的最近活动")
        self._render_activity(payload.get("recent_activity") or [])
        self._show_banner(
            "当前服务端版本较旧，请升级服务端后解锁完整服务器与用户管理功能。",
            FIF.INFO,
        )

    def _render_current_logs(self) -> None:
        logs = self._overview.get("logs") or []
        level_idx = self.log_level_filter.currentIndex()
        wanted = {1: "info", 2: "warning", 3: "error"}.get(level_idx, "")
        if wanted:
            logs = [item for item in logs if str(item.get("level") or "").lower() == wanted]
        self._render_logs(logs)

    def _render_activity(self, items: list) -> None:
        clear_layout(self.logs_layout)
        rows = [item for item in items if isinstance(item, dict)]
        if not rows:
            self.logs_layout.addWidget(CaptionLabel("暂无最近活动。"))
            return
        for item in rows[:8]:
            box = InsetSurface(8, self)
            layout = QHBoxLayout(box)
            layout.setContentsMargins(12, 7, 12, 7)
            layout.setSpacing(10)
            dot = CaptionLabel("●")
            tone = ACTIVITY_TONES.get(str(item.get("tone") or ""), "#8b949e")
            dot.setStyleSheet(f"color: {tone};")
            dot.setMinimumWidth(16)
            layout.addWidget(dot)
            title = CaptionLabel(str(item.get("title") or ""))
            title.setMinimumWidth(220)
            layout.addWidget(title)
            layout.addWidget(CaptionLabel(str(item.get("detail") or "")), 1)
            layout.addWidget(CaptionLabel(relative_time(item.get("time"))))
            self.logs_layout.addWidget(box)

    def _render_logs(self, logs: list) -> None:
        clear_layout(self.logs_layout)
        items = [item for item in logs if isinstance(item, dict)]
        if not items:
            self.logs_layout.addWidget(CaptionLabel("暂无符合条件的系统日志。"))
            return
        for item in items[:LOGS_LIMIT]:
            box = InsetSurface(8, self)
            layout = QHBoxLayout(box)
            layout.setContentsMargins(12, 7, 12, 7)
            layout.setSpacing(10)
            level = str(item.get("level") or "info").lower()
            level_label = CaptionLabel(level.upper())
            level_label.setStyleSheet(f"color: {LEVEL_TONES.get(level, '#8b949e')};")
            level_label.setMinimumWidth(56)
            layout.addWidget(level_label)
            meta = " · ".join(
                part
                for part in (
                    str(item.get("category") or ""),
                    str(item.get("username") or ""),
                )
                if part
            )
            meta_label = CaptionLabel(meta or "system")
            meta_label.setMinimumWidth(120)
            layout.addWidget(meta_label)
            message = CaptionLabel(str(item.get("message") or ""))
            message.setWordWrap(True)
            layout.addWidget(message, 1)
            layout.addWidget(CaptionLabel(relative_time(item.get("created_at"))))
            self.logs_layout.addWidget(box)

    # ------------------------------------------------------------------ 用户管理
    def _sync_auto_approve_switches(self, enabled: bool) -> None:
        self._syncing_auto_approve = True
        try:
            self.auto_approve_switch.setChecked(enabled)
            self.settings_auto_approve.setChecked(enabled)
        finally:
            self._syncing_auto_approve = False

    def _on_auto_approve_toggled(self, checked: bool) -> None:
        if self._syncing_auto_approve or not self.ctx.online:
            return
        if self._action_worker and self._action_worker.isRunning():
            return
        self._action_worker = FunctionWorker(
            self.ctx.api.admin_update_settings,
            {"registration_auto_approve": bool(checked)},
            parent=self,
        )
        self._action_worker.succeeded.connect(
            lambda _r: (
                self.ctx.notify(
                    f"注册审核模式已切换为：{'自动通过' if checked else '人工审核'}",
                    "success",
                ),
                self.refresh(),
            )
        )
        self._action_worker.failed.connect(
            lambda msg: (
                self.ctx.notify(f"切换失败：{msg}", "error"),
                self.refresh(),
            )
        )
        self._action_worker.start()

    def _render_users(self) -> None:
        clear_layout(self.users_layout)
        query = self.user_search.text().strip().lower()
        filter_idx = self.user_status_filter.currentIndex()
        pending_total = sum(1 for u in self._users if u.get("status") == "pending")
        if pending_total:
            self.pending_banner.label.setText(
                f"当前有 {pending_total} 个新注册账号等待审核，请及时处理。"
            )
            self.pending_banner.show()
        else:
            self.pending_banner.hide()

        filtered = []
        for user in self._users:
            uname = str(user.get("username") or "").lower()
            dname = str(user.get("display_name") or "").lower()
            if query and query not in uname and query not in dname:
                continue
            status = str(user.get("status") or "approved")
            enabled = bool(user.get("enabled", True))
            if filter_idx == 1 and status != "pending":
                continue
            if filter_idx == 2 and status != "approved":
                continue
            if filter_idx == 3 and enabled:
                continue
            if filter_idx == 4 and status != "rejected":
                continue
            filtered.append(user)

        self.users_subtitle.setText(
            f"共 {len(self._users)} 名用户 · 待审核 {pending_total} · "
            f"当前显示 {len(filtered)} 名 · 全站默认配额 {human_size(self._global_quota)}"
        )
        if not filtered:
            self.users_layout.addWidget(CaptionLabel("没有符合筛选条件的用户。"))
            return

        for user in filtered:
            self.users_layout.addWidget(self._build_user_card(user))

    def _build_user_card(self, user: dict) -> QWidget:
        card = InsetSurface(11, self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(12)
        display = str(user.get("display_name") or user.get("username") or "")
        avatar = AvatarWidget(card)
        avatar.setRadius(20)
        avatar.setImage(build_default_avatar(display, 96))
        top.addWidget(avatar)

        info_col = QVBoxLayout()
        info_col.setSpacing(3)
        name_row = QHBoxLayout()
        name_row.setSpacing(7)
        name_row.addWidget(StrongBodyLabel(display))
        name_row.addWidget(CaptionLabel(f"@{user.get('username', '')}"))

        is_admin = user.get("role") == "admin"
        name_row.addWidget(
            status_pill("管理员" if is_admin else "普通用户", tone="accent" if is_admin else "")
        )
        status = str(user.get("status") or "approved")
        if status == "pending":
            name_row.addWidget(status_pill("待审核", tone="warning"))
        elif status == "rejected":
            name_row.addWidget(status_pill("已拒绝", tone="danger"))
        else:
            name_row.addWidget(status_pill("已通过", tone="success"))

        enabled = bool(user.get("enabled", True))
        if not enabled:
            name_row.addWidget(status_pill("已封禁", tone="danger"))
        name_row.addStretch(1)
        info_col.addLayout(name_row)

        used = int(user.get("oss_used") or 0)
        quota = max(1, int(user.get("oss_quota") or self._global_quota or 1))
        custom_quota = user.get("custom_quota")
        quota_tag = "专属配额" if custom_quota is not None else "默认配额"
        info_col.addWidget(
            CaptionLabel(
                f"空间：{human_size(used)} / {human_size(quota)}（{quota_tag}）"
                f" · 网盘 {user.get('drive_count', 0)} 个文件 · {user.get('share_count', 0)} 个共享"
                f" · 最后登录：{relative_time(user.get('last_login'))}"
            )
        )
        top.addLayout(info_col, 1)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        if not is_admin and status != "approved":
            actions.addWidget(
                make_button(
                    "通过",
                    primary=True,
                    icon=FIF.ACCEPT,
                    on_click=lambda _=False, u=user: self._review_user(u, "approve"),
                )
            )
        if not is_admin and status == "pending":
            actions.addWidget(
                make_button(
                    "拒绝",
                    transparent=True,
                    icon=FIF.CLOSE,
                    on_click=lambda _=False, u=user: self._review_user(u, "reject"),
                )
            )
        if not is_admin:
            actions.addWidget(
                make_button(
                    "封号" if enabled else "解封",
                    transparent=True,
                    icon=FIF.CANCEL if enabled else FIF.ACCEPT,
                    on_click=lambda _=False, u=user: self._toggle_user(u),
                )
            )
        actions.addWidget(
            make_button(
                "调空间",
                transparent=True,
                icon=FIF.CLOUD,
                on_click=lambda _=False, u=user: self._edit_user_quota(u),
            )
        )
        actions.addWidget(
            make_button(
                "管理文件",
                transparent=True,
                icon=FIF.FOLDER,
                on_click=lambda _=False, u=user: self._manage_user_files(u),
            )
        )
        actions.addWidget(
            make_button(
                "改密",
                transparent=True,
                icon=FIF.FINGERPRINT,
                on_click=lambda _=False, u=user: self._reset_user_password(u),
            )
        )
        top.addLayout(actions)
        layout.addLayout(top)

        bar = ProgressBar(card)
        bar.setRange(0, 100)
        bar.setValue(max(0, min(100, int(round(used / quota * 100)))))
        layout.addWidget(bar)
        return card

    def _review_user(self, user: dict, action: str) -> None:
        verb = "通过" if action == "approve" else "拒绝"
        if not ask_confirm(
            self,
            f"{verb}注册审核",
            f"确定{verb}用户「{user.get('username')}」的注册申请？",
        ):
            return
        self._run_admin_action(
            self.ctx.api.admin_review_user, int(user["id"]), action
        )

    def _toggle_user(self, user: dict) -> None:
        enabled = bool(user.get("enabled", True))
        verb = "封禁" if enabled else "解封"
        hint = "封禁后该用户现有登录会话将立即失效。" if enabled else "解封后用户可重新登录客户端。"
        if not ask_confirm(
            self,
            f"{verb}账号",
            f"确定{verb}用户「{user.get('username')}」？\n{hint}",
        ):
            return
        self._run_admin_action(self.ctx.api.admin_toggle_user, int(user["id"]))

    def _edit_user_quota(self, user: dict) -> None:
        dialog = UserQuotaDialog(self.ctx, user, self._global_quota, self.window())
        if dialog.exec() and dialog.updated:
            self.refresh()

    def _manage_user_files(self, user: dict) -> None:
        dialog = UserFilesDialog(self.ctx, user, self.window())
        dialog.exec()
        if dialog.changed:
            self.refresh()

    def _reset_user_password(self, user: dict) -> None:
        dialog = ResetUserPasswordDialog(self.ctx, user, self.window())
        dialog.exec()

    def _run_admin_action(self, fn, *args) -> None:
        if self._action_worker and self._action_worker.isRunning():
            return
        self._action_worker = FunctionWorker(fn, *args, parent=self)
        self._action_worker.succeeded.connect(
            lambda res: (
                self.ctx.notify(
                    str((res or {}).get("message") or "操作完成"), "success"
                ),
                self.refresh(),
            )
        )
        self._action_worker.failed.connect(
            lambda msg: self.ctx.notify(f"操作失败：{msg}", "error")
        )
        self._action_worker.start()

    # ------------------------------------------------------------------ 共享资源
    def _render_shares(self) -> None:
        clear_layout(self.shares_layout)
        query = self.share_search.text().strip().lower()
        status_idx = self.share_status_filter.currentIndex()
        filtered = []
        for share in self._shares:
            name = str(share.get("name") or "").lower()
            owner = str(share.get("owner") or "").lower()
            owner_disp = str(share.get("owner_display") or "").lower()
            if query and query not in name and query not in owner and query not in owner_disp:
                continue
            status = str(share.get("status") or "active")
            if status_idx == 1 and status != "active":
                continue
            if status_idx == 2 and status == "active":
                continue
            filtered.append(share)

        self.shares_count_label.setText(f"共 {len(self._shares)} 个 · 显示 {len(filtered)} 个")
        if not filtered:
            self.shares_layout.addWidget(CaptionLabel("没有符合条件的共享资源。"))
            return

        for share in filtered[:120]:
            box = InsetSurface(10, self)
            row = QHBoxLayout(box)
            row.setContentsMargins(14, 10, 14, 10)
            row.setSpacing(12)
            is_oss = share.get("storage_type") == "oss"
            active = share.get("status") == "active"
            row.addWidget(
                accent_icon_badge(
                    FIF.CLOUD if is_oss else FIF.SYNC,
                    "#4f8cff" if is_oss else "#10b981",
                    34,
                    17,
                )
            )
            col = QVBoxLayout()
            col.setSpacing(2)
            title_row = QHBoxLayout()
            title_row.setSpacing(7)
            title_row.addWidget(StrongBodyLabel(str(share.get("name") or "未命名共享")))
            title_row.addWidget(
                status_pill("活跃" if active else "已取消", tone="success" if active else "")
            )
            title_row.addWidget(
                status_pill(
                    "OSS 长期" if is_oss else "临时穿透",
                    tone="accent" if is_oss else "warning",
                )
            )
            title_row.addStretch(1)
            col.addLayout(title_row)
            col.addWidget(
                CaptionLabel(
                    f"发布者：{share.get('owner_display') or share.get('owner') or '--'}"
                    f" · {share.get('file_count', 0)} 个文件 · {human_size(int(share.get('total_size') or 0))}"
                    f" · 下载 {share.get('downloads', 0)} 次 · {relative_time(share.get('created_at'))}"
                )
            )
            row.addLayout(col, 1)

            link = str(share.get("public_url") or "")
            if link:
                row.addWidget(
                    make_button(
                        "复制链接",
                        transparent=True,
                        icon=FIF.COPY,
                        on_click=lambda _=False, url=link: (
                            QApplication.clipboard().setText(url),
                            self.ctx.notify("分享链接已复制", "success"),
                        ),
                    )
                )
            if active:
                row.addWidget(
                    make_button(
                        "关闭",
                        transparent=True,
                        icon=FIF.CANCEL,
                        on_click=lambda _=False, s=share: self._admin_cancel_share(s),
                    )
                )
            row.addWidget(
                make_button(
                    "删除",
                    transparent=True,
                    icon=FIF.DELETE,
                    on_click=lambda _=False, s=share: self._admin_delete_share(s),
                )
            )
            self.shares_layout.addWidget(box)

    def _admin_cancel_share(self, share: dict) -> None:
        if not ask_confirm(self, "强制关闭共享", f"确定关闭「{share.get('name')}」？"):
            return
        self._run_admin_action(self.ctx.api.admin_cancel_share, int(share["id"]))

    def _admin_delete_share(self, share: dict) -> None:
        if not ask_confirm(
            self,
            "删除共享",
            f"确定永久删除「{share.get('name')}」及其 OSS 缓存？",
        ):
            return
        self._run_admin_action(self.ctx.api.admin_delete_share, int(share["id"]))

    # ------------------------------------------------------------------ 服务器设置
    def _apply_settings(self) -> None:
        if not self._settings:
            return
        quota_gb = self._settings.get("oss_quota_gb")
        if quota_gb is not None:
            self.global_quota_edit.setText(str(quota_gb))
        self.web_base_edit.setText(str(self._settings.get("web_base") or ""))
        self._sync_auto_approve_switches(
            bool(self._settings.get("registration_auto_approve"))
        )

        oss = self._settings.get("oss") or {}
        mode = str(oss.get("mode") or "local")
        network = str(oss.get("network") or "public")
        endpoint = str(oss.get("endpoint") or "未配置")
        if mode == "oss":
            self.oss_status_label.setText(
                f"阿里云 OSS 已启用 · 当前网络：{'内网' if network == 'internal' else '公网'} · {endpoint}"
            )
        else:
            self.oss_status_label.setText("未配置 OSS 密钥，当前使用 ECS 本地磁盘回退存储")
        self.oss_public_btn.setEnabled(mode == "oss" and network != "public")
        self.oss_internal_btn.setEnabled(mode == "oss" and network != "internal")

        nps = self._settings.get("nps_status") or {}
        nps_ok = bool(nps.get("ok"))
        nps_msg = str(nps.get("message") or ("Bridge 连通正常" if nps_ok else "未配置或不可达"))
        self.nps_status_label.setText(f"NPS 服务状态：{nps_msg}")

    def _save_server_settings(self) -> None:
        if not self.ctx.online:
            self.ctx.notify("离线体验模式无法修改服务器设置", "warning")
            return
        raw_gb = self.global_quota_edit.text().strip()
        try:
            quota_gb = float(raw_gb)
        except ValueError:
            self.ctx.notify("请填写有效的容量上限（GB）", "error")
            return
        if quota_gb <= 0:
            self.ctx.notify("容量上限必须大于 0", "error")
            return
        payload = {
            "oss_quota_gb": quota_gb,
            "web_base": self.web_base_edit.text().strip(),
            "registration_auto_approve": self.settings_auto_approve.isChecked(),
        }
        self._run_admin_action(self.ctx.api.admin_update_settings, payload)

    def _switch_oss_network(self, network: str) -> None:
        self._run_admin_action(
            self.ctx.api.admin_update_settings, {"oss_network": network}
        )

    def _build_nps_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        grid = QGridLayout()
        grid.setSpacing(12)
        self.nps_total_card = StatCard("NPS 客户端", "--", "含外部原生", FIF.VPN)
        self.nps_online_card = StatCard("在线主机", "--", "当前已连接", FIF.CONNECT)
        self.nps_tunnel_card = StatCard("TCP 隧道", "--", "全部转发规则", FIF.LINK)
        self.nps_node_card = StatCard("Bridge 节点", "--", "8024 探测", FIF.CLOUD)
        for col, card in enumerate(
            (self.nps_total_card, self.nps_online_card, self.nps_tunnel_card, self.nps_node_card)
        ):
            grid.addWidget(card, 0, col)
        layout.addLayout(grid)

        clients_card, clients_layout = make_card(18, 12)
        c_head, c_actions = section_header(
            "NPS 客户端管理",
            "一机一客户端；支持手动核对、改备注、复制 vkey、启停与清理历史重复客户端",
        )
        c_actions.addWidget(
            make_button("新建客户端", primary=True, icon=FIF.ADD, on_click=self._nps_create_client)
        )
        clients_layout.addWidget(c_head)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.nps_search = SearchLineEdit()
        self.nps_search.setPlaceholderText("搜索备注 / ID / 主机名")
        self.nps_search.setMinimumWidth(180)
        self.nps_search.setMaximumWidth(280)
        self.nps_search.textChanged.connect(self._render_nps_clients)
        filter_row.addWidget(self.nps_search)
        self.nps_filter = ComboBox()
        self.nps_filter.addItems(["全部来源", "仅 NexHub 主机", "仅外部原生", "仅在线", "仅离线"])
        self.nps_filter.setFixedWidth(148)
        self.nps_filter.currentIndexChanged.connect(self._render_nps_clients)
        filter_row.addWidget(self.nps_filter)
        filter_row.addStretch(1)
        self.nps_api_hint = CaptionLabel("")
        filter_row.addWidget(self.nps_api_hint)
        clients_layout.addLayout(filter_row)

        self.nps_clients_host = QWidget()
        self.nps_clients_layout = QVBoxLayout(self.nps_clients_host)
        self.nps_clients_layout.setContentsMargins(0, 0, 0, 0)
        self.nps_clients_layout.setSpacing(8)
        clients_layout.addWidget(self.nps_clients_host)
        layout.addWidget(clients_card)

        tunnels_card, tunnels_layout = make_card(18, 12)
        t_head, _t_actions = section_header(
            "TCP 隧道总览",
            "查看全部 NPS 客户端下的 TCP 转发规则，支持搜索、筛选、启停与删除",
        )
        tunnels_layout.addWidget(t_head)

        t_filter_row = QHBoxLayout()
        t_filter_row.setSpacing(8)
        self.nps_tunnel_search = SearchLineEdit()
        self.nps_tunnel_search.setPlaceholderText("搜索备注 / 主机 / 端口 / 目标")
        self.nps_tunnel_search.setMinimumWidth(180)
        self.nps_tunnel_search.setMaximumWidth(280)
        self.nps_tunnel_search.textChanged.connect(self._render_nps_tunnels)
        t_filter_row.addWidget(self.nps_tunnel_search)
        self.nps_tunnel_filter = ComboBox()
        self.nps_tunnel_filter.addItems(
            [
                "全部来源",
                "仅 NexHub 主机",
                "仅外部原生",
                "仅 npc.conf 托管",
                "仅 NPS 任务",
                "仅已启用",
                "仅已停用",
                "仅主机在线",
                "仅主机离线",
            ]
        )
        self.nps_tunnel_filter.setFixedWidth(156)
        self.nps_tunnel_filter.currentIndexChanged.connect(self._render_nps_tunnels)
        t_filter_row.addWidget(self.nps_tunnel_filter)
        t_filter_row.addStretch(1)
        self.nps_tunnel_hint = CaptionLabel("")
        t_filter_row.addWidget(self.nps_tunnel_hint)
        tunnels_layout.addLayout(t_filter_row)

        self.nps_tunnels_host = QWidget()
        self.nps_tunnels_layout = QVBoxLayout(self.nps_tunnels_host)
        self.nps_tunnels_layout.setContentsMargins(0, 0, 0, 0)
        self.nps_tunnels_layout.setSpacing(6)
        tunnels_layout.addWidget(self.nps_tunnels_host)
        layout.addWidget(tunnels_card)
        layout.addStretch(1)
        return page

    def _render_nps(self) -> None:
        if not hasattr(self, "nps_total_card"):
            return
        snap = self._nps_snapshot or {}
        summary = snap.get("summary") or {}
        status = snap.get("status") or {}
        total = int(summary.get("total_clients") or 0)
        online = int(summary.get("online_clients") or 0)
        nx_cnt = int(summary.get("nexhub_clients") or 0)
        ext_cnt = int(summary.get("external_clients") or 0)
        t_cnt = int(summary.get("total_tunnels") or 0)
        self.nps_total_card.set_value(str(total), f"NexHub {nx_cnt} · 外部 {ext_cnt}")
        self.nps_online_card.set_value(str(online), f"离线 {max(0, total - online)}")
        self.nps_tunnel_card.set_value(str(t_cnt), "含 npc.conf 托管")
        node_ok = bool(status.get("online"))
        cfg = snap.get("config") or {}
        self.nps_node_card.set_value(
            "在线" if node_ok else ("--" if not snap else "离线"),
            f"{cfg.get('server_addr') or '--'}:{cfg.get('server_port') or 8024}",
        )
        err = str(snap.get("api_error") or "")
        self.nps_api_hint.setText(f"警告：{err}" if err else f"共 {total} 个客户端")
        self._render_nps_lists()

    def _render_nps_lists(self) -> None:
        self._render_nps_clients()
        self._render_nps_tunnels()

    def _render_nps_clients(self) -> None:
        clear_layout(self.nps_clients_layout)
        snap = self._nps_snapshot or {}
        clients = list(snap.get("clients") or [])
        kw = self.nps_search.text().strip().lower()
        mode = self.nps_filter.currentIndex()

        filtered = []
        for c in clients:
            hay = f"{c.get('client_id')} {c.get('remark')} {c.get('hostname')} {c.get('machine_id')} {c.get('owner_username')}".lower()
            if kw and kw not in hay:
                continue
            if mode == 1 and c.get("source") != "nexhub":
                continue
            if mode == 2 and c.get("source") != "external":
                continue
            if mode == 3 and not c.get("online"):
                continue
            if mode == 4 and c.get("online"):
                continue
            filtered.append(c)

        if not filtered:
            self.nps_clients_layout.addWidget(
                EmptyState("暂无匹配的 NPS 客户端", "可刷新数据或切换筛选条件。", FIF.VPN)
            )
        for c in filtered:
            cid = int(c.get("client_id") or 0)
            remark = str(c.get("remark") or f"Client #{cid}")
            vkey = str(c.get("vkey") or "")
            is_nx = c.get("source") == "nexhub"
            is_online = bool(c.get("online"))
            is_enabled = bool(c.get("enabled", True))
            row_card = InsetSurface(10, self.nps_clients_host)
            row = QHBoxLayout(row_card)
            row.setContentsMargins(14, 10, 14, 10)
            row.setSpacing(10)

            info = QVBoxLayout()
            info.setSpacing(3)
            top = QHBoxLayout()
            top.setSpacing(6)
            top.addWidget(StrongBodyLabel(f"#{cid} · {remark}"))
            top.addWidget(
                status_pill("NexHub 主机" if is_nx else "外部原生", tone="accent" if is_nx else "")
            )
            top.addWidget(
                status_pill("在线" if is_online else "离线", tone="success" if is_online else "")
            )
            if not is_enabled:
                top.addWidget(status_pill("已停用", tone="danger"))
            top.addStretch(1)
            info.addLayout(top)
            mid_text = f" · 指纹 {str(c.get('machine_id'))[:12]}…" if c.get("machine_id") else ""
            meta = CaptionLabel(
                f"流量 {human_size(int(c.get('flow_total') or 0))} · 连接 {int(c.get('now_conn') or 0)}"
                f" · 隧道 {int(c.get('tunnel_count') or 0)} 条 · vkey {vkey[:10]}…{mid_text}"
            )
            info.addWidget(meta)
            row.addLayout(info, 1)

            row.addWidget(
                make_button(
                    "复制密钥",
                    transparent=True,
                    icon=FIF.COPY,
                    on_click=lambda _=False, vk=vkey: (
                        QApplication.clipboard().setText(vk),
                        self.ctx.notify("vkey 已复制", "success"),
                    ),
                )
            )
            row.addWidget(
                make_button(
                    "改备注",
                    transparent=True,
                    icon=FIF.EDIT,
                    on_click=lambda _=False, i=cid, r=remark: self._nps_edit_remark(i, r),
                )
            )
            row.addWidget(
                make_button(
                    "停用" if is_enabled else "启用",
                    transparent=True,
                    on_click=lambda _=False, i=cid, nxt=not is_enabled: self._run_admin_action(
                        self.ctx.api.admin_nps_toggle_client, i, nxt
                    ),
                )
            )
            row.addWidget(
                make_button(
                    "删除",
                    transparent=True,
                    icon=FIF.DELETE,
                    on_click=lambda _=False, i=cid, r=remark, nx=is_nx: self._nps_delete_client(i, r, nx),
                )
            )
            self.nps_clients_layout.addWidget(row_card)

    def _render_nps_tunnels(self) -> None:
        clear_layout(self.nps_tunnels_layout)
        snap = self._nps_snapshot or {}
        tunnels = list(snap.get("tunnels") or [])
        client_sources = {
            int(c.get("client_id") or 0): str(c.get("source") or "external")
            for c in (snap.get("clients") or [])
            if int(c.get("client_id") or 0) > 0
        }
        kw = self.nps_tunnel_search.text().strip().lower()
        mode = self.nps_tunnel_filter.currentIndex()

        filtered = []
        for t in tunnels:
            cid = int(t.get("client_id") or 0)
            src = str(t.get("source") or "nps")
            c_remark = str(t.get("client_remark") or "")
            c_src = str(t.get("client_source") or "").strip()
            if not c_src:
                c_src = client_sources.get(
                    cid,
                    "nexhub" if (src == "nexhub_conf" or c_remark.startswith("NexHub/")) else "external",
                )
            hay = (
                f"{t.get('id')} {cid} {c_remark} {t.get('remark')} "
                f"{t.get('public_port')} {t.get('target')}"
            ).lower()
            if kw and kw not in hay:
                continue
            if mode == 1 and c_src != "nexhub":
                continue
            if mode == 2 and c_src != "external":
                continue
            if mode == 3 and src != "nexhub_conf":
                continue
            if mode == 4 and src != "nps":
                continue
            if mode == 5 and not bool(t.get("enabled", True)):
                continue
            if mode == 6 and bool(t.get("enabled", True)):
                continue
            if mode == 7 and not bool(t.get("client_online")):
                continue
            if mode == 8 and bool(t.get("client_online")):
                continue
            filtered.append(t)

        if hasattr(self, "nps_tunnel_hint"):
            if len(filtered) == len(tunnels):
                self.nps_tunnel_hint.setText(f"共 {len(tunnels)} 条隧道")
            else:
                self.nps_tunnel_hint.setText(f"匹配 {len(filtered)} / {len(tunnels)} 条")

        if not filtered:
            self.nps_tunnels_layout.addWidget(
                EmptyState(
                    "暂无匹配的 TCP 隧道规则" if tunnels else "暂无 TCP 隧道规则",
                    "可调整搜索关键词或筛选条件。" if tunnels else "创建穿透规则后会在此显示。",
                    FIF.LINK,
                )
            )
        for t in filtered:
            tid = int(t.get("id") or 0)
            src = str(t.get("source") or "nps")
            enabled = bool(t.get("enabled", True))
            tcard = InsetSurface(10, self.nps_tunnels_host)
            trow = QHBoxLayout(tcard)
            trow.setContentsMargins(14, 8, 14, 8)
            trow.setSpacing(10)
            tinfo = QVBoxLayout()
            tinfo.setSpacing(2)
            tinfo.addWidget(
                StrongBodyLabel(
                    f"#{tid} · {t.get('client_remark') or ''} → 公网 :{t.get('public_port') or '--'}"
                )
            )
            tinfo.addWidget(
                CaptionLabel(
                    f"本地 {t.get('target') or '--'} · {t.get('remark') or '无备注'}"
                    f" · {'npc.conf 托管' if src == 'nexhub_conf' else 'NPS 任务'}"
                )
            )
            trow.addLayout(tinfo, 1)
            trow.addWidget(
                status_pill("启用" if enabled else "停用", tone="success" if enabled else "danger")
            )
            trow.addWidget(
                make_button(
                    "停用" if enabled else "启用",
                    transparent=True,
                    on_click=lambda _=False, i=tid, s=src, nxt=not enabled: self._run_admin_action(
                        self.ctx.api.admin_nps_toggle_tunnel, i, s, nxt
                    ),
                )
            )
            trow.addWidget(
                make_button(
                    "删除",
                    transparent=True,
                    icon=FIF.DELETE,
                    on_click=lambda _=False, i=tid, s=src, p=t.get("public_port"): (
                        self._run_admin_action(self.ctx.api.admin_nps_delete_tunnel, i, s)
                        if ask_confirm(self, "删除 TCP 隧道", f"确定删除隧道 #{i}（端口 {p}）？")
                        else None
                    ),
                )
            )
            self.nps_tunnels_layout.addWidget(tcard)

    def _nps_create_client(self) -> None:
        remark, ok = QInputDialog.getText(
            self, "新建 NPS 客户端", "备注 / 主机名（例如 NexHub/Host/Office-PC）："
        )
        if not ok or not remark.strip():
            return
        self._run_admin_action(
            self.ctx.api.admin_nps_create_client, {"remark": remark.strip()}
        )

    def _nps_edit_remark(self, client_id: int, current_remark: str) -> None:
        remark, ok = QInputDialog.getText(
            self, f"修改客户端 #{client_id} 备注", "新备注：", text=current_remark
        )
        if not ok or not remark.strip():
            return
        self._run_admin_action(
            self.ctx.api.admin_nps_update_client, client_id, {"remark": remark.strip()}
        )

    def _nps_delete_client(self, client_id: int, remark: str, is_nexhub: bool) -> None:
        prefix = "" if is_nexhub else "警告：这是外部原生客户端！\n"
        if not ask_confirm(
            self,
            "删除 NPS 客户端",
            f"{prefix}确定永久删除客户端 #{client_id}「{remark}」及其关联记录？",
        ):
            return
        self._run_admin_action(self.ctx.api.admin_nps_delete_client, client_id)

    # ------------------------------------------------------------------ 失败与外链
    def _on_failed(self, result) -> None:
        if isinstance(result, dict):
            status = int(result.get("status") or 0)
            message = str(result.get("message") or "未知错误")
        else:
            status = 0
            message = str(result)
        if status == 403:
            self._show_banner("当前账号不是管理员，无法查看服务器管理中心。", FIF.INFO)
        elif status == 404:
            self._show_banner(
                "当前服务端未提供 /api/admin/overview（需升级服务端）。", FIF.INFO
            )
        else:
            self._show_banner(f"服务器状态读取失败：{message}", FIF.INFO)

    def _show_banner(self, text: str, icon) -> None:
        self.banner.label.setText(text)
        self.banner.setVisible(True)

    def _open_web_admin(self) -> None:
        server = self._overview.get("server") or {}
        url = str(server.get("web_url") or "").strip()
        if not url:
            base = (self.ctx.config.server_url or "").rstrip("/")
            url = f"{base}/admin" if base else ""
        if not url:
            self.ctx.notify("请先在设置页填写服务器地址", "warning")
            return
        QDesktopServices.openUrl(QUrl(url))
