"""主页：图片广告、用户信息、网盘配额、功能工作台与扩展组件。"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QBoxLayout, QFileDialog, QGridLayout, QHBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, FluentIcon as FIF, StrongBodyLabel

from ..services.demo_store import DEMO_QUOTA
from ..widgets.common import make_button
from ..widgets.home_widgets import (
    DriveUsageCard,
    FeatureTileCard,
    PluginQuickCard,
    PromoBannerCard,
    SystemActivityCard,
    UserProfileCard,
)
from ..workers import DriveUploadWorker, FunctionWorker
from .base import BasePage


FEATURE_TILE_META: tuple[tuple[str, str, str, FIF, str], ...] = (
    ("my_shares", "我的网盘", "云端文件存储、文件夹管理与一键共享", FIF.CLOUD, "#4f8cff"),
    ("square", "共享广场", "浏览全站公开共享，目录树按需下载", FIF.GLOBE, "#10b981"),
    ("rdp", "RDP 主机", "本地加密凭据，一键直连远程桌面", FIF.PROJECTOR, "#8b5cf6"),
    ("plugin_market", "插件广场", "浏览、安装与更新独立进程扩展插件", FIF.SHOPPING_CART, "#f59e0b"),
)


class HomePage(BasePage):
    page_id = "home"
    title = "主页"
    subtitle = "云端存储、远程连接与扩展工作台"

    def __init__(self, ctx, parent=None):
        self._data_worker: FunctionWorker | None = None
        self._upload_worker: DriveUploadWorker | None = None
        self._reload_pending = False
        self._remote_cache: dict = {}
        self._tile_cards: dict[str, FeatureTileCard] = {}
        self._feature_columns = 0
        super().__init__(ctx, parent)
        self.ctx.workspace_changed.connect(self._on_local_state_changed)
        self.ctx.plugin_processes.changed.connect(self._on_local_state_changed)
        self.ctx.connection_changed.connect(self._on_connection_changed)
        self.ctx.profile_changed.connect(lambda _user: self.refresh(force_remote=False))
        self.ctx.theme.theme_changed.connect(self._on_theme_changed)

    # ------------------------------------------------------------------ 构建
    def build(self) -> None:
        self.add_header_action(
            make_button(
                "刷新",
                transparent=True,
                icon=FIF.SYNC,
                on_click=lambda: self.refresh(force_remote=True),
            )
        )

        # Row 1: 左上方图片广告 + 右上方用户信息（等高 224px）
        self.top_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.top_row.setSpacing(16)
        self.banner_card = PromoBannerCard(self.ctx, self)
        self.banner_card.action_triggered.connect(self._open_page)
        self.profile_card = UserProfileCard(self.ctx, self)
        self.top_row.addWidget(self.banner_card, 1)
        self.top_row.addWidget(self.profile_card, 1)
        self.content_layout.addLayout(self.top_row)

        # Row 2: 通栏网盘使用情况
        self.drive_card = DriveUsageCard(self.ctx, self)
        self.drive_card.upload_requested.connect(self._upload_to_drive)
        self.drive_card.create_share_requested.connect(self._open_create_share)
        self.drive_card.open_drive_requested.connect(lambda: self._open_page("my_shares"))
        self.drive_card.open_web_drive_requested.connect(self._open_web_drive)
        self.content_layout.addWidget(self.drive_card)

        # Row 3: 功能工作台磁贴（4 列）
        self.feature_header = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.feature_header.setSpacing(10)
        feature_title = QHBoxLayout()
        feature_title.setSpacing(10)
        feature_title.addWidget(StrongBodyLabel("功能工作台"))
        feature_title.addWidget(
            CaptionLabel("点击卡片进入功能；隐藏的选项卡会自动恢复")
        )
        feature_title.addStretch(1)
        self.feature_header.addLayout(feature_title, 1)
        feature_actions = QHBoxLayout()
        feature_actions.setSpacing(8)
        self.admin_dashboard_btn = make_button(
            "服务器管理",
            transparent=True,
            icon=FIF.SPEED_HIGH,
            on_click=lambda: self._open_page("dashboard"),
        )
        self.admin_web_btn = make_button(
            "网页管理后台",
            transparent=True,
            icon=FIF.LINK,
            on_click=self._open_web_admin,
        )
        feature_actions.addWidget(self.admin_dashboard_btn)
        feature_actions.addWidget(self.admin_web_btn)
        self.feature_header.addLayout(feature_actions)
        self.content_layout.addLayout(self.feature_header)

        self.tile_grid = QGridLayout()
        self.tile_grid.setContentsMargins(0, 0, 0, 0)
        self.tile_grid.setHorizontalSpacing(14)
        self.tile_grid.setVerticalSpacing(14)
        for col, (page_id, title, subtitle, icon, color) in enumerate(FEATURE_TILE_META):
            card = FeatureTileCard(
                title=title,
                subtitle=subtitle,
                icon=icon,
                accent_color=color,
                parent=self,
            )
            card.clicked.connect(lambda pid=page_id: self._open_page(pid))
            self._tile_cards[page_id] = card
            self.tile_grid.addWidget(card, 0, col)
            self.tile_grid.setColumnStretch(col, 1)
        self.content_layout.addLayout(self.tile_grid)

        # Row 4: 底部双栏实用组件
        self.bottom_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.bottom_row.setSpacing(16)
        self.plugin_card = PluginQuickCard(self.ctx, self)
        self.plugin_card.open_plugin_requested.connect(self._open_plugin)
        self.plugin_card.open_page_requested.connect(self._open_page)

        self.activity_card = SystemActivityCard(self.ctx, self)
        self.activity_card.open_page_requested.connect(self._open_page)

        self.bottom_row.addWidget(self.plugin_card, 1)
        self.bottom_row.addWidget(self.activity_card, 1)
        self.content_layout.addLayout(self.bottom_row)
        self.content_layout.addStretch(1)

        self._render_from_snapshot({})
        self._sync_responsive_layout(self.width())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_responsive_layout(event.size().width())

    def _sync_responsive_layout(self, width: int) -> None:
        """按窗口宽度重排主区域，避免高 DPI 下内容被右侧裁切。"""
        top_direction = (
            QBoxLayout.Direction.LeftToRight
            if width >= 1100
            else QBoxLayout.Direction.TopToBottom
        )
        if self.top_row.direction() != top_direction:
            self.top_row.setDirection(top_direction)
            horizontal = top_direction == QBoxLayout.Direction.LeftToRight
            for index in range(self.top_row.count()):
                self.top_row.setStretch(index, 1 if horizontal else 0)

        feature_direction = (
            QBoxLayout.Direction.LeftToRight
            if width >= 900
            else QBoxLayout.Direction.TopToBottom
        )
        if self.feature_header.direction() != feature_direction:
            self.feature_header.setDirection(feature_direction)

        columns = 4 if width >= 1050 else 2 if width >= 700 else 1
        if columns != self._feature_columns:
            for card in self._tile_cards.values():
                self.tile_grid.removeWidget(card)
            for col in range(4):
                self.tile_grid.setColumnStretch(col, 0)
            for index, card in enumerate(self._tile_cards.values()):
                self.tile_grid.addWidget(card, index // columns, index % columns)
            for col in range(columns):
                self.tile_grid.setColumnStretch(col, 1)
            self._feature_columns = columns

        bottom_direction = (
            QBoxLayout.Direction.LeftToRight
            if width >= 1240
            else QBoxLayout.Direction.TopToBottom
        )
        if self.bottom_row.direction() != bottom_direction:
            self.bottom_row.setDirection(bottom_direction)
            horizontal = bottom_direction == QBoxLayout.Direction.LeftToRight
            for index in range(self.bottom_row.count()):
                self.bottom_row.setStretch(index, 1 if horizontal else 0)

        self.tile_grid.invalidate()
        self.top_row.invalidate()
        self.feature_header.invalidate()
        self.bottom_row.invalidate()
        self.content.updateGeometry()

    # ------------------------------------------------------------------ 刷新
    def sync_avatar(self) -> None:
        if hasattr(self, "profile_card"):
            self.profile_card.sync_avatar()

    def _on_theme_changed(self, _theme: str) -> None:
        self._render_from_snapshot(self._remote_cache if self.ctx.online else {})
        if hasattr(self, "banner_card"):
            self.banner_card._sync_chrome_theme()
            self.banner_card.update()

    def _on_local_state_changed(self) -> None:
        self.refresh(force_remote=False)

    def _on_connection_changed(self, online: bool) -> None:
        if not online:
            self._remote_cache = {}
        self.refresh(force_remote=online)

    def refresh(self, force_remote: bool = True) -> None:
        if not self.ctx.online:
            self._remote_cache = {}
            self._render_demo()
            return

        # 先用缓存/本地配置即时刷新骨架，避免切换回主页时出现空白闪烁
        self._render_from_snapshot(self._remote_cache)
        if not force_remote:
            return
        if self._data_worker is not None and self._data_worker.isRunning():
            self._reload_pending = True
            return

        self._data_worker = FunctionWorker(self._fetch_remote, parent=self)
        self._data_worker.succeeded.connect(self._on_remote_loaded)
        self._data_worker.failed.connect(self._on_remote_failed)
        self._data_worker.finished.connect(self._on_worker_finished)
        self._data_worker.start()

    def _fetch_remote(self) -> dict:
        def _safe(fn, default):
            try:
                return fn()
            except Exception:  # noqa: BLE001 - 单项接口失败不影响其余卡片
                return default

        return {
            "drive": _safe(self.ctx.api.drive_list, {}),
            "dashboard": _safe(self.ctx.api.dashboard, {}),
            "my_shares": _safe(self.ctx.shares.list_my_shares, []),
            "public_shares": _safe(self.ctx.shares.list_public_shares, []),
            "online_devices": _safe(self.ctx.devices.list_online, None),
        }

    def _on_remote_loaded(self, snapshot: dict) -> None:
        self._remote_cache = snapshot if isinstance(snapshot, dict) else {}
        if self.ctx.online:
            self._render_from_snapshot(self._remote_cache)

    def _on_remote_failed(self, _message: str) -> None:
        if self.ctx.online:
            self._render_from_snapshot(self._remote_cache)

    def _on_worker_finished(self) -> None:
        if self._reload_pending:
            self._reload_pending = False
            self.refresh(force_remote=True)

    def _render_demo(self) -> None:
        dash = self.ctx.demo.dashboard()
        my_shares = self.ctx.demo.list_shares("mine")
        public_shares = self.ctx.demo.list_shares("public")
        snapshot = {
            "drive": {
                "items": [],
                "used": int(dash.get("oss_used") or 0),
                "drive_used": 0,
                "quota": int(dash.get("oss_quota") or DEMO_QUOTA),
            },
            "dashboard": dash,
            "my_shares": my_shares,
            "public_shares": public_shares,
            "online_devices": None,
        }
        self._render_from_snapshot(snapshot)

    def _render_from_snapshot(self, snapshot: dict) -> None:
        online = self.ctx.online
        drive = snapshot.get("drive") if isinstance(snapshot.get("drive"), dict) else {}
        dash = snapshot.get("dashboard") if isinstance(snapshot.get("dashboard"), dict) else {}
        my_shares = snapshot.get("my_shares")
        my_shares = my_shares if isinstance(my_shares, list) else []
        public_shares = snapshot.get("public_shares")
        public_shares = public_shares if isinstance(public_shares, list) else []
        online_devices = snapshot.get("online_devices")
        online_dev_count = len(online_devices) if isinstance(online_devices, list) else None

        self.profile_card.update_data(online_devices=online_dev_count)

        drive_items = drive.get("items") if isinstance(drive.get("items"), list) else []
        used = int(drive.get("used") if drive else (dash.get("oss_used") or 0))
        drive_used = int(drive.get("drive_used") or 0)
        quota = int(
            (drive.get("quota") if drive else 0)
            or dash.get("oss_quota")
            or DEMO_QUOTA
        )
        active_shares = int(
            dash.get("active_shares")
            if dash
            else sum(1 for s in my_shares if s.get("status") == "active")
        )
        total_downloads = int(dash.get("total_downloads") or 0)
        self.drive_card.update_data(
            used=used,
            drive_used=drive_used,
            quota=quota,
            drive_items=drive_items,
            active_shares=active_shares,
            total_downloads=total_downloads,
            online=online,
        )

        # 管理员快捷入口
        self.admin_dashboard_btn.setVisible(self.ctx.is_admin)
        self.admin_web_btn.setVisible(self.ctx.is_admin)

        # 功能磁贴状态
        rdp_count = len(self.ctx.rdp.list_hosts())
        installed_count = len(self.ctx.plugins.installed_ids())
        loaded_count = len(self.ctx.workspace.loaded_plugin_ids())
        tile_stats = {
            "my_shares": (
                f"{len(drive_items)} 个网盘文件 · {active_shares} 个活跃共享"
                if online
                else f"本地 {active_shares} 个演示共享"
            ),
            "square": (
                f"{len(public_shares)} 个全站公开共享"
                if (online or public_shares)
                else "浏览成员分享资源"
            ),
            "rdp": (
                f"{rdp_count} 台本机 · {online_dev_count or 0} 台同号在线"
                if online
                else f"{rdp_count} 台本地加密主机"
            ),
            "plugin_market": f"已安装 {installed_count} 个 · 已加载 {loaded_count} 个",
        }
        for page_id, card in self._tile_cards.items():
            card.update_state(
                stat_text=tile_stats.get(page_id, ""),
                hidden=self.ctx.workspace.is_hidden(page_id),
            )

        self.plugin_card.update_data()
        activities = dash.get("recent_activity") if isinstance(dash.get("recent_activity"), list) else []
        self.activity_card.update_data(activities)

    # ------------------------------------------------------------------ 动作
    def _upload_to_drive(self) -> None:
        if not self.ctx.online:
            self.ctx.notify("离线体验模式不支持上传网盘，请先登录", "warning")
            return
        if self._upload_worker and self._upload_worker.isRunning():
            self.ctx.notify("已有网盘上传任务正在进行", "info")
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选择要上传到网盘的文件")
        if not paths:
            return
        files = [(str(Path(raw)), Path(raw).name) for raw in paths]
        self._upload_worker = DriveUploadWorker(self.ctx.api, files, parent=self)
        self._upload_worker.succeeded.connect(self._on_upload_done)
        self._upload_worker.failed.connect(
            lambda message: self.ctx.notify(f"上传网盘失败：{message}", "error")
        )
        self.ctx.notify(f"正在上传 {len(files)} 个文件至网盘...", "info")
        self._upload_worker.start()

    def _on_upload_done(self, result: dict) -> None:
        count = int((result or {}).get("count") or 0)
        self.ctx.notify(f"已上传 {count} 个文件到网盘", "success")
        self.refresh(force_remote=True)

    def _open_create_share(self) -> None:
        from .my_shares import CreateShareDialog

        dialog = CreateShareDialog(self.ctx, self.window())
        dialog.share_created.connect(lambda _share: self.refresh(force_remote=True))
        dialog.exec()

    def _open_web_drive(self) -> None:
        base = (self.ctx.config.server_url or "").rstrip("/")
        if not base:
            self.ctx.notify("请先在设置页填写服务器地址", "warning")
            return
        QDesktopServices.openUrl(QUrl(f"{base}/drive"))

    def _open_page(self, page_id: str) -> None:
        if page_id != "home" and self.ctx.workspace.is_hidden(page_id):
            self.ctx.set_workspace_page_hidden(page_id, False)
        self.ctx.navigate(page_id)

    def _open_plugin(self, plugin_id: str) -> None:
        if not self.ctx.workspace.is_plugin_loaded(plugin_id):
            try:
                self.ctx.load_plugin_workspace(plugin_id, start=True)
            except Exception as exc:  # noqa: BLE001
                self.ctx.notify(f"插件加载失败：{exc}", "error")
                return
        self.ctx.navigate(f"plugin:{plugin_id}")

    def _open_web_admin(self) -> None:
        base = (self.ctx.config.server_url or "").rstrip("/")
        if not base:
            self.ctx.notify("请先在设置页填写服务器地址", "warning")
            return
        QDesktopServices.openUrl(QUrl(f"{base}/admin"))
