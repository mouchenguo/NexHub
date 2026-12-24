"""我的网盘：Fluent 共享对话框、网盘文件列表与下载链接。"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QPoint, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QCloseEvent, QDesktopServices, QFont
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QMenu,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    FluentStyleSheet,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ProgressBar,
    ProgressRing,
    RadioButton,
    SearchLineEdit,
    SegmentedWidget,
    StrongBodyLabel,
    TitleLabel,
    isDarkTheme,
)

from ..file_utils import OSS_LIMIT_BYTES, collect_manifest, human_size, relative_time
from ..services.demo_store import DEMO_QUOTA
from ..widgets.common import (
    Banner,
    EmptyState,
    MiniMetricBox,
    SegmentedStorageBar,
    accent_icon_badge,
    ask_confirm,
    clear_layout,
    icon_button,
    icon_widget,
    make_button,
    make_card,
    status_pill,
)
from ..widgets.file_browser import FileBrowserDialog
from ..widgets.info_popup import ClickableCard, ShareInfoPopup
from ..widgets.surface import GlassDialog, InsetSurface
from ..workers import DriveUploadWorker, FunctionWorker, ShareCreateWorker
from .base import BasePage


class _DriveExplorerRow(QWidget):
    """Explorer 式网盘条目：双击打开，右键请求上下文菜单。"""

    activated = pyqtSignal()
    context_requested = pyqtSignal(QPoint)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.selection_box: CheckBox | None = None
        self.selection_rows: list[_DriveExplorerRow] = [self]
        self._drag_selecting = False
        self._drag_value = True
        self._drag_anchor = 0
        self._drag_initial: list[bool] = [False]

    def set_selection_box(self, box: CheckBox) -> None:
        self.selection_box = box
        box.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def _apply_drag_value(self, value: bool) -> None:
        if self.selection_box is not None:
            self.selection_box.setChecked(value)

    def _apply_selection_range(self, current: int) -> None:
        low = min(self._drag_anchor, current)
        high = max(self._drag_anchor, current)
        for index, row in enumerate(self.selection_rows):
            if row.selection_box is None:
                continue
            row.selection_box.setChecked(
                self._drag_value
                if low <= index <= high
                else self._drag_initial[index]
            )

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.selection_box is not None
            and event.position().x() <= 42
        ):
            self._drag_selecting = True
            self._drag_initial = [
                bool(row.selection_box and row.selection_box.isChecked())
                for row in self.selection_rows
            ]
            self._drag_anchor = self.selection_rows.index(self)
            self._drag_value = not self._drag_initial[self._drag_anchor]
            self._apply_selection_range(self._drag_anchor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._drag_selecting and event.buttons() & Qt.MouseButton.LeftButton:
            target = QApplication.widgetAt(event.globalPosition().toPoint())
            while target is not None and not isinstance(target, _DriveExplorerRow):
                target = target.parentWidget()
            if target is not None:
                try:
                    current = self.selection_rows.index(target)
                except ValueError:
                    current = -1
                if current >= 0:
                    self._apply_selection_range(current)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._drag_selecting:
            self._drag_selecting = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.context_requested.emit(event.globalPos())
        event.accept()


class CreateShareDialog(GlassDialog):
    share_created = pyqtSignal(dict)

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self._manifest: dict | None = None
        self._scan_worker: FunctionWorker | None = None
        self._create_worker: ShareCreateWorker | None = None
        self._scan_generation = 0
        self._done = False
        FluentStyleSheet.DIALOG.apply(self)
        self.setWindowTitle("NexHub · 共享文件")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(680)
        self._build()
        self.adjustSize()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        layout.addWidget(TitleLabel("共享文件"))
        layout.addWidget(
            BodyLabel("小于 5GB 可选择 OSS 长期缓存；超过 5GB 自动使用临时穿透。")
        )

        source_card, source_layout = make_card(18, 10)
        source_layout.addWidget(StrongBodyLabel("共享内容"))
        path_row = QHBoxLayout()
        path_row.setSpacing(8)
        self.path_edit = LineEdit()
        self.path_edit.setPlaceholderText("选择要共享的文件或文件夹")
        self.path_edit.editingFinished.connect(self._scan_path)
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(
            make_button("选择文件", icon=FIF.DOCUMENT, on_click=self._browse_file)
        )
        path_row.addWidget(
            make_button("选择文件夹", icon=FIF.FOLDER, on_click=self._browse_folder)
        )
        source_layout.addLayout(path_row)
        self.scan_summary = CaptionLabel("尚未选择内容")
        source_layout.addWidget(self.scan_summary)
        layout.addWidget(source_card)

        layout.addWidget(StrongBodyLabel("存储方式"))
        options = QHBoxLayout()
        options.setSpacing(10)
        self.oss_radio = RadioButton()
        self.temp_radio = RadioButton()
        # 两个单选框分别位于不同 CardWidget 中，必须用 QButtonGroup
        # 才能保证全对话框内二选一。
        self.storage_group = QButtonGroup(self)
        self.storage_group.setExclusive(True)
        self.storage_group.addButton(self.oss_radio)
        self.storage_group.addButton(self.temp_radio)
        self.oss_card = self._option_card(
            self.oss_radio,
            FIF.CLOUD,
            "OSS 长期缓存",
            "上传至阿里云 OSS，共享长期有效。\n约产生外网流量费用，配额由管理员统一设置。",
        )
        self.temp_card = self._option_card(
            self.temp_radio,
            FIF.SYNC,
            "临时穿透共享",
            "不上传云端，通过 nps 从本机流式传输。\n关闭软件或取消共享后立即失效。",
        )
        self.temp_radio.setChecked(True)
        options.addWidget(self.oss_card, 1)
        options.addWidget(self.temp_card, 1)
        layout.addLayout(options)

        self.mirror_check = CheckBox("同时上传到我的网盘")
        self.mirror_check.setChecked(True)
        layout.addWidget(self.mirror_check)
        self.mirror_hint = CaptionLabel("")
        self.mirror_hint.setWordWrap(True)
        layout.addWidget(self.mirror_hint)

        self.oss_radio.toggled.connect(self._sync_options)
        self.temp_radio.toggled.connect(self._sync_options)
        if not self.ctx.online:
            self.oss_radio.setEnabled(False)
            self.oss_card.setEnabled(False)
            self.oss_card.setToolTip("登录后可使用 OSS 长期缓存")
            offline_hint = CaptionLabel("演示预览模式仅支持临时穿透共享；登录后解锁 OSS 长期缓存。")
            offline_hint.setWordWrap(True)
            layout.addWidget(offline_hint)

        self.limit_warning = Banner("", FIF.INFO)
        self.limit_warning.hide()
        layout.addWidget(self.limit_warning)

        self.description_edit = LineEdit()
        self.description_edit.setPlaceholderText("共享说明（可选，将展示在共享广场）")
        layout.addWidget(self.description_edit)
        self._sync_options()

        self.progress = ProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        self.progress_text = CaptionLabel("")
        self.progress_text.hide()
        layout.addWidget(self.progress)
        layout.addWidget(self.progress_text)

        self.result_area, result_layout = make_card(16, 8)
        self.result_label = BodyLabel("")
        self.result_label.setWordWrap(True)
        result_layout.addWidget(self.result_label)
        link_row = QHBoxLayout()
        self.link_edit = LineEdit()
        self.link_edit.setReadOnly(True)
        self.copy_button = make_button(
            "复制链接", icon=FIF.COPY, on_click=self._copy_link
        )
        link_row.addWidget(self.link_edit, 1)
        link_row.addWidget(self.copy_button)
        result_layout.addLayout(link_row)
        self.result_area.hide()
        layout.addWidget(self.result_area)
        layout.addStretch(1)

        footer = QHBoxLayout()
        footer.addWidget(CaptionLabel("客户端不会保存 OSS 密钥，上传由 ECS 后端代理。"))
        footer.addStretch(1)
        self.cancel_button = make_button("取消", on_click=self.reject)
        self.publish_button = make_button(
            "开始共享", primary=True, icon=FIF.SHARE, on_click=self._publish
        )
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.publish_button)
        layout.addLayout(footer)

    def _option_card(
        self, radio: RadioButton, icon: FIF, title: str, description: str
    ) -> CardWidget:
        card = CardWidget()
        card.setBorderRadius(10)
        card.setClickEnabled(True)
        layout = QHBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        layout.addWidget(radio, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(icon_widget(icon, 24), 0, Qt.AlignmentFlag.AlignTop)

        text_box = QVBoxLayout()
        text_box.setSpacing(3)
        text_box.addWidget(StrongBodyLabel(title))
        desc = CaptionLabel(description)
        desc.setWordWrap(True)
        text_box.addWidget(desc)
        layout.addLayout(text_box, 1)
        card.clicked.connect(lambda: radio.setChecked(True))
        return card

    # ------------------------------------------------------------------
    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择要共享的文件")
        if path:
            self.path_edit.setText(path)
            self._scan_path()

    def _browse_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择要共享的文件夹")
        if path:
            self.path_edit.setText(path)
            self._scan_path()

    def _scan_path(self) -> None:
        raw = self.path_edit.text().strip()
        if not raw:
            self._manifest = None
            self.scan_summary.setText("尚未选择内容")
            self.publish_button.setEnabled(False)
            return
        path = Path(raw).expanduser()
        if not path.exists():
            self._manifest = None
            self.scan_summary.setText("路径不存在，请重新选择")
            self.publish_button.setEnabled(False)
            return
        self._scan_generation += 1
        generation = self._scan_generation
        self._manifest = None
        self.publish_button.setEnabled(False)
        self.scan_summary.setText("正在扫描文件，请稍候...")
        self._scan_worker = FunctionWorker(collect_manifest, str(path), parent=self)
        self._scan_worker.succeeded.connect(
            lambda manifest, gen=generation: self._on_scanned(manifest, gen)
        )
        self._scan_worker.failed.connect(self._on_scan_failed)
        self._scan_worker.start()

    def _on_scanned(self, manifest: dict, generation: int) -> None:
        if generation != self._scan_generation:
            return
        if not manifest.get("files"):
            self._manifest = None
            self.scan_summary.setText("该路径下没有可共享的文件")
            self.publish_button.setEnabled(False)
            return
        self._manifest = manifest
        total = int(manifest["total_size"])
        self.scan_summary.setText(
            f"{manifest['name']}  ·  {manifest['file_count']} 个文件  ·  {human_size(total)}"
        )
        limit_exceeded = total >= OSS_LIMIT_BYTES
        oss_allowed = self.ctx.online and not limit_exceeded
        self.oss_radio.setEnabled(oss_allowed)
        self.oss_card.setEnabled(oss_allowed)
        if limit_exceeded:
            self.temp_radio.setChecked(True)
            self.limit_warning.label.setText(
                f"文件总大小为 {human_size(total)}，已达到 5GB 上限，"
                "仅支持临时穿透共享，OSS 长期缓存不可用。"
            )
            self.limit_warning.show()
        elif not self.ctx.online:
            self.temp_radio.setChecked(True)
            self.limit_warning.hide()
        else:
            self.limit_warning.hide()
        self._sync_options()
        self.publish_button.setEnabled(True)

    def _on_scan_failed(self, message: str) -> None:
        self._manifest = None
        self.scan_summary.setText(f"扫描失败：{message}")
        self.publish_button.setEnabled(False)

    def _sync_options(self) -> None:
        # RadioButton 本身表达选中状态，卡片保持 Fluent 原生样式
        if not self.oss_radio.isEnabled():
            self.temp_radio.setChecked(True)
        is_temp = not self.oss_radio.isChecked()
        self.mirror_check.setEnabled(is_temp and self.ctx.online)
        if not is_temp:
            # OSS 长期共享本身就是网盘对象，复用同一次上传，避免重复流量
            self.mirror_check.setChecked(False)
            self.mirror_hint.setText(
                "OSS 长期共享会直接出现在我的网盘，只上传一次，不会重复占用流量。"
            )
        elif not self.ctx.online:
            self.mirror_hint.setText("离线体验模式无法同步到网盘。")
        else:
            self.mirror_hint.setText(
                "临时穿透不落云端；勾选后会额外上传一份到我的网盘，网页端可随时下载。"
            )

    # ------------------------------------------------------------------
    def _publish(self) -> None:
        if self._create_worker and self._create_worker.isRunning():
            return
        if not self._manifest:
            InfoBar.warning(
                "尚未准备完成",
                "请先选择并扫描共享内容",
                parent=self,
                position=InfoBarPosition.TOP,
                duration=2200,
            )
            return
        if self.oss_radio.isChecked() and not self.ctx.online:
            InfoBar.warning(
                "需要登录",
                "演示预览模式不支持 OSS 长期缓存，请先登录或改用临时穿透共享",
                parent=self,
                position=InfoBarPosition.TOP,
            )
            return
        if self.oss_radio.isChecked() and self._manifest["total_size"] >= OSS_LIMIT_BYTES:
            InfoBar.warning(
                "文件过大",
                "文件超过 5GB，请选择临时穿透共享",
                parent=self,
                position=InfoBarPosition.TOP,
            )
            return

        storage = "oss" if self.oss_radio.isChecked() else "temp"
        self._set_busy(True)
        self.progress.setValue(0)
        self.progress.show()
        self.progress_text.show()
        self.progress_text.setText("正在准备...")
        self._create_worker = ShareCreateWorker(
            self.ctx.shares,
            self.path_edit.text().strip(),
            storage,
            self.description_edit.text().strip(),
            mirror_to_drive=self.mirror_check.isChecked() and storage == "temp",
            parent=self,
        )
        self._create_worker.progress_changed.connect(self._on_progress)
        self._create_worker.succeeded.connect(self._on_created)
        self._create_worker.failed.connect(self._on_create_failed)
        self._create_worker.start()

    def _on_progress(self, percent: int, message: str) -> None:
        self.progress.setValue(percent)
        self.progress_text.setText(message)

    def _on_created(self, share: dict) -> None:
        self._done = True
        self.progress.hide()
        self.progress_text.hide()
        self.result_area.show()
        self.adjustSize()
        kind = "OSS 长期缓存" if share.get("storage_type") == "oss" else "临时穿透"
        link = self.ctx.shares.public_link(share)
        self.copy_button.setVisible(bool(link))
        if link:
            self.link_edit.setText(link)
            self.result_label.setText(f"共享「{share.get('name', '')}」已发布，存储方式：{kind}。")
        else:
            self.link_edit.setText("")
            self.link_edit.setPlaceholderText("离线体验模式暂不生成公网链接")
            self.result_label.setText(
                f"共享「{share.get('name', '')}」已保存到本地演示数据。"
                "接入 ECS 后可在共享广场中生成网页链接。"
            )
        self.oss_radio.setEnabled(False)
        self.temp_radio.setEnabled(False)
        self.publish_button.hide()
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("完成")
        try:
            self.cancel_button.clicked.disconnect()
        except TypeError:
            pass
        self.cancel_button.clicked.connect(self.accept)
        InfoBar.success(
            "发布成功",
            f"共享「{share.get('name', '')}」已发布",
            parent=self,
            position=InfoBarPosition.TOP,
            duration=2200,
        )
        self.share_created.emit(share)
        if self.ctx.main_window:
            self.ctx.main_window.refresh_shell()

    def _on_create_failed(self, message: str) -> None:
        self._set_busy(False)
        self.progress.hide()
        self.progress_text.hide()
        InfoBar.error(
            "发布失败",
            message,
            parent=self,
            position=InfoBarPosition.TOP,
            duration=4200,
        )

    def _set_busy(self, busy: bool) -> None:
        self.path_edit.setEnabled(not busy)
        self.oss_radio.setEnabled(
            not busy
            and self.ctx.online
            and self._manifest is not None
            and self._manifest["total_size"] < OSS_LIMIT_BYTES
        )
        self.oss_card.setEnabled(self.oss_radio.isEnabled())
        self.temp_radio.setEnabled(not busy)
        self.description_edit.setEnabled(not busy)
        self.publish_button.setEnabled(not busy)
        self.cancel_button.setEnabled(not busy)

    def _copy_link(self) -> None:
        link = self.link_edit.text().strip()
        if not link:
            self.ctx.notify("当前离线体验模式没有可复制的公网链接", "warning")
            return
        from PyQt6.QtWidgets import QApplication

        QApplication.clipboard().setText(link)
        self.ctx.notify("链接已复制到剪贴板", "success")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._create_worker and self._create_worker.isRunning():
            InfoBar.warning(
                "正在发布",
                "共享正在发布中，请等待完成后再关闭窗口。",
                parent=self,
                position=InfoBarPosition.TOP,
            )
            event.ignore()
            return
        super().closeEvent(event)


class DriveFileShareDialog(GlassDialog):
    """为网盘文件或已选条目填写共享信息，确认后再创建共享页面。"""

    share_created = pyqtSignal(dict)

    def __init__(
        self,
        ctx,
        item: dict | None = None,
        parent: QWidget | None = None,
        *,
        file_ids: list[int] | None = None,
        folder_paths: list[str] | None = None,
        default_name: str = "",
        summary_text: str = "",
        display_path: str = "",
    ):
        super().__init__(parent)
        self.ctx = ctx
        self.item = dict(item) if isinstance(item, dict) else {}
        self.file_ids = list(file_ids or [])
        self.folder_paths = list(folder_paths or [])
        self._batch_mode = bool(self.file_ids or self.folder_paths) and not self.item
        self._default_name = (
            default_name
            or str(self.item.get("name") or "")
            or "网盘共享"
        )
        self._display_path = display_path or str(
            self.item.get("display_path")
            or self.item.get("path")
            or self.item.get("name")
            or self._default_name
        )
        self._summary_text = summary_text or (
            f"{self.item.get('name', '文件')} · "
            f"{human_size(int(self.item.get('size') or 0))}"
        )
        self._worker: FunctionWorker | None = None
        self._done = False
        self.setWindowTitle("NexHub · 共享文件")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(620)
        self._build()
        self.adjustSize()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        layout.addWidget(TitleLabel("共享文件"))
        layout.addWidget(
            BodyLabel("文件已保存在网盘，不会重复上传；填写信息后即可创建共享页面。")
        )

        source_card, source_layout = make_card(18, 10)
        source_layout.addWidget(StrongBodyLabel("共享内容"))
        path_row = QHBoxLayout()
        path_row.setSpacing(8)
        self.path_edit = LineEdit()
        self.path_edit.setReadOnly(True)
        self.path_edit.setText(self._display_path)
        path_row.addWidget(self.path_edit, 1)
        source_layout.addLayout(path_row)
        source_layout.addWidget(CaptionLabel(self._summary_text))
        layout.addWidget(source_card)

        layout.addWidget(StrongBodyLabel("存储方式"))
        storage_card = InsetSurface(10, self)
        storage_layout = QHBoxLayout(storage_card)
        storage_layout.setContentsMargins(14, 12, 14, 12)
        storage_layout.setSpacing(10)
        storage_layout.addWidget(icon_widget(FIF.CLOUD, 24))
        storage_text = QVBoxLayout()
        storage_text.setSpacing(3)
        storage_text.addWidget(StrongBodyLabel("OSS 长期共享"))
        storage_text.addWidget(
            CaptionLabel(
                "直接引用网盘中的 OSS 文件，共享长期有效，不会再次上传或额外占用空间。"
            )
        )
        storage_layout.addLayout(storage_text, 1)
        layout.addWidget(storage_card)

        layout.addWidget(StrongBodyLabel("共享名称"))
        self.name_edit = LineEdit()
        self.name_edit.setPlaceholderText("共享名称")
        self.name_edit.setText(self._default_name)
        layout.addWidget(self.name_edit)

        self.description_edit = LineEdit()
        self.description_edit.setPlaceholderText("共享说明（可选，将展示在共享广场）")
        layout.addWidget(self.description_edit)

        self.status_text = CaptionLabel("填写完成后点「开始共享」创建共享页面。")
        self.status_text.setWordWrap(True)
        layout.addWidget(self.status_text)
        layout.addStretch(1)

        footer = QHBoxLayout()
        footer.addWidget(CaptionLabel("共享信息可随时取消或重新创建。"))
        footer.addStretch(1)
        self.cancel_button = make_button("取消", on_click=self.reject)
        self.publish_button = make_button(
            "开始共享", primary=True, icon=FIF.SHARE, on_click=self._publish
        )
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.publish_button)
        layout.addLayout(footer)

    def _publish(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        name = self.name_edit.text().strip() or self._default_name
        desc = self.description_edit.text().strip()
        self._set_busy(True)
        self.status_text.setText("正在创建共享页面...")
        if self._batch_mode:
            self._worker = FunctionWorker(
                self.ctx.api.share_drive_items,
                self.file_ids,
                self.folder_paths,
                name,
                desc,
                parent=self,
            )
        else:
            self._worker = FunctionWorker(
                self.ctx.api.share_drive_file,
                int(self.item.get("id") or 0),
                name,
                desc,
                parent=self,
            )
        self._worker.succeeded.connect(self._on_created)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_created(self, share: dict) -> None:
        self._done = True
        self.share_created.emit(share)
        self.accept()

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self.status_text.setText("创建共享失败，请重试。")
        InfoBar.error(
            "创建共享失败",
            message,
            parent=self,
            position=InfoBarPosition.TOP,
            duration=4200,
        )

    def _set_busy(self, busy: bool) -> None:
        self.name_edit.setEnabled(not busy)
        self.description_edit.setEnabled(not busy)
        self.cancel_button.setEnabled(not busy)
        self.publish_button.setEnabled(not busy)
        self.publish_button.setText("正在创建..." if busy else "开始共享")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._worker and self._worker.isRunning():
            event.ignore()
            return
        super().closeEvent(event)


class MySharesPage(BasePage):
    page_id = "my_shares"
    title = "我的网盘"
    subtitle = "上传文件到网盘（OSS），随时共享；临时穿透可勾选同步进网盘"

    def __init__(self, ctx, parent=None):
        self._shares: list[dict] = []
        self._drive: dict = {}
        self._drive_folder = ""
        self._drive_back_stack: list[str] = []
        self._drive_forward_stack: list[str] = []
        self.compact = str(getattr(ctx.config, "drive_density", "comfortable")) == "compact"
        self._worker: FunctionWorker | None = None
        self._drive_worker: FunctionWorker | None = None
        self._upload_worker = None
        self._download_worker = None
        self._action_worker: FunctionWorker | None = None
        self._share_browse_worker: FunctionWorker | None = None
        self._drive_checks: list[tuple[str, dict, CheckBox]] = []
        self._drive_rows: list[_DriveExplorerRow] = []
        self._syncing_drive_select_all = False
        super().__init__(ctx, parent)

    def build(self) -> None:
        self._active_tab = "drive"
        self.add_header_action(
            make_button("上传文件", primary=True, icon=FIF.UP, on_click=self._upload_to_drive)
        )
        self.add_header_action(
            make_button("上传文件夹", icon=FIF.FOLDER_ADD, on_click=self._upload_folder_to_drive)
        )
        self.add_header_action(
            make_button("共享本地", icon=FIF.SHARE, on_click=self._open_create)
        )
        self.add_header_action(
            icon_button(FIF.SYNC, tooltip="刷新网盘与共享", on_click=self.refresh)
        )

        # 1) 精简顶部存储空间条（图例放到进度条下方，防止窄屏与高 DPI 下横向溢出）
        usage_card, usage_layout = make_card(18, 12)
        usage_layout.setSpacing(8)
        usage_top = QHBoxLayout()
        usage_top.setSpacing(10)
        usage_top.addWidget(StrongBodyLabel("网盘空间"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.drive_mode_pill = status_pill("演示配额预览", FIF.INFO)
        self.drive_mode_pill.setFixedHeight(26)
        usage_top.addWidget(self.drive_mode_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self.drive_usage_main = CaptionLabel("已用 0 B / 配额 50.0 GB")
        usage_font = QFont(self.drive_usage_main.font())
        usage_font.setPixelSize(12)
        self.drive_usage_main.setFont(usage_font)
        usage_top.addWidget(self.drive_usage_main, 0, Qt.AlignmentFlag.AlignVCenter)
        usage_top.addStretch(1)
        self.drive_remain_label = CaptionLabel("剩余可用 50.0 GB")
        usage_top.addWidget(self.drive_remain_label, 0, Qt.AlignmentFlag.AlignVCenter)
        usage_top.addSpacing(4)
        usage_top.addWidget(
            make_button("网页网盘", transparent=True, icon=FIF.LINK, on_click=self._open_web_drive)
        )
        usage_layout.addLayout(usage_top)

        self.drive_bar = SegmentedStorageBar(usage_card)
        usage_layout.addWidget(self.drive_bar)

        usage_meta_row = QHBoxLayout()
        usage_meta_row.setSpacing(12)
        self.drive_usage = CaptionLabel("正在载入网盘...")
        usage_meta_row.addWidget(self.drive_usage)
        self.drive_direct_legend = CaptionLabel("● 网盘直存 0 B")
        self.drive_cache_legend = CaptionLabel("● 共享缓存 0 B")
        usage_meta_row.addWidget(self.drive_direct_legend)
        usage_meta_row.addWidget(self.drive_cache_legend)
        usage_meta_row.addStretch(1)
        self.drive_upload_status = CaptionLabel("")
        usage_meta_row.addWidget(self.drive_upload_status)
        usage_layout.addLayout(usage_meta_row)

        # 保留隐藏的旧控件引用以兼容内部更新逻辑
        self.drive_ring = ProgressRing(usage_card)
        self.drive_ring.hide()
        self.drive_files_metric = MiniMetricBox("网盘文件", "0")
        self.drive_folders_metric = MiniMetricBox("文件夹", "0")
        self.drive_shares_metric = MiniMetricBox("活跃共享", "0")
        self.drive_files_metric.hide()
        self.drive_folders_metric.hide()
        self.drive_shares_metric.hide()

        self.content_layout.addWidget(usage_card)

        # 2) 单一合并主工作台（顶部视图切换：全部文件 / 我的共享 + 统一工具栏 + 对齐表格）
        main_card, main_layout = make_card(18, 12)
        main_layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)
        self.view_segment = SegmentedWidget()
        self.view_segment.addItem("drive", "全部文件")
        self.view_segment.addItem("shares", "我的共享")
        self.view_segment.setFixedWidth(188)
        self.view_segment.currentItemChanged.connect(self._on_view_tab_changed)
        toolbar.addWidget(self.view_segment)

        self.drive_search = SearchLineEdit()
        self.drive_search.setPlaceholderText("搜索文件名或路径")
        self.drive_search.setMinimumWidth(140)
        self.drive_search.setMaximumWidth(220)
        self.drive_search.textChanged.connect(self._render_drive)
        toolbar.addWidget(self.drive_search)

        self.search = SearchLineEdit()
        self.search.setPlaceholderText("搜索共享名称")
        self.search.setMinimumWidth(140)
        self.search.setMaximumWidth(220)
        self.search.textChanged.connect(self._render)
        self.search.hide()
        toolbar.addWidget(self.search)

        # 共享筛选控件（仅在「我的共享」视图显示）
        self.type_filter = ComboBox()
        self.type_filter.addItems(["全部类型", "OSS 长期缓存", "临时穿透"])
        self.type_filter.setFixedWidth(134)
        self.type_filter.hide()
        toolbar.addWidget(self.type_filter)

        self.status_filter = ComboBox()
        self.status_filter.addItems(["全部状态", "活跃", "已取消"])
        self.status_filter.setFixedWidth(104)
        self.status_filter.hide()
        toolbar.addWidget(self.status_filter)

        toolbar.addStretch(1)

        # 网盘操作控件（仅在「全部文件」视图显示）
        self.drive_select_all = CheckBox("全选")
        self.drive_select_all.setTristate(True)
        self.drive_select_all.stateChanged.connect(self._on_drive_select_all)
        toolbar.addWidget(self.drive_select_all)
        self.drive_share_button = make_button(
            "共享所选",
            icon=FIF.SHARE,
            on_click=self._share_drive_selection,
            tooltip="直接共享当前勾选的文件或整个文件夹",
        )
        toolbar.addWidget(self.drive_share_button)
        self.drive_delete_button = make_button(
            "删除所选",
            transparent=True,
            icon=FIF.DELETE,
            on_click=self._delete_drive_selection,
            tooltip="删除当前勾选的文件（含文件夹内文件）",
        )
        toolbar.addWidget(self.drive_delete_button)

        # 共享视图辅助控件
        self.density_segment = SegmentedWidget()
        self.density_segment.addItem("comfortable", "宽松")
        self.density_segment.addItem("compact", "紧凑")
        self.density_segment.setFixedWidth(124)
        self.density_segment.currentItemChanged.connect(self._on_density_segment)
        self.density_segment.hide()
        toolbar.addWidget(self.density_segment)

        self.new_share_btn = make_button("新建共享", icon=FIF.ADD, on_click=self._open_create)
        self.new_share_btn.hide()
        toolbar.addWidget(self.new_share_btn)
        main_layout.addLayout(toolbar)

        # 「全部文件」面板
        self.drive_panel = QWidget()
        drive_panel_layout = QVBoxLayout(self.drive_panel)
        drive_panel_layout.setContentsMargins(0, 0, 0, 0)
        drive_panel_layout.setSpacing(6)

        path_inset = InsetSurface(10, main_card)
        path_wrap = QHBoxLayout(path_inset)
        path_wrap.setContentsMargins(10, 4, 10, 4)
        path_wrap.setSpacing(6)
        self.drive_path_host = QWidget()
        self.drive_path_layout = QHBoxLayout(self.drive_path_host)
        self.drive_path_layout.setContentsMargins(0, 0, 0, 0)
        self.drive_path_layout.setSpacing(4)
        path_wrap.addWidget(self.drive_path_host, 1)
        path_wrap.addWidget(
            icon_button(FIF.SYNC, tooltip="刷新网盘", on_click=self._load_drive)
        )
        drive_panel_layout.addWidget(path_inset)

        # 对齐表头
        drive_head = QHBoxLayout()
        drive_head.setContentsMargins(12, 4, 12, 4)
        drive_head.setSpacing(10)
        dh_check = QWidget()
        dh_check.setFixedWidth(22)
        drive_head.addWidget(dh_check)
        drive_head.addWidget(CaptionLabel("名称"), 1)
        dh_size = CaptionLabel("大小")
        dh_size.setFixedWidth(78)
        dh_size.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        drive_head.addWidget(dh_size)
        dh_time = CaptionLabel("时间")
        dh_time.setFixedWidth(74)
        dh_time.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        drive_head.addWidget(dh_time)
        dh_act = CaptionLabel("操作")
        dh_act.setFixedWidth(182)
        dh_act.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        drive_head.addWidget(dh_act)
        drive_panel_layout.addLayout(drive_head)

        self._drive_head_line = QFrame()
        self._drive_head_line.setFixedHeight(1)
        drive_panel_layout.addWidget(self._drive_head_line)

        self.drive_host = QWidget()
        self.drive_layout = QVBoxLayout(self.drive_host)
        self.drive_layout.setContentsMargins(0, 0, 0, 0)
        self.drive_layout.setSpacing(4)
        drive_panel_layout.addWidget(self.drive_host)
        main_layout.addWidget(self.drive_panel)

        # 「我的共享」面板
        self.shares_panel = QWidget()
        shares_panel_layout = QVBoxLayout(self.shares_panel)
        shares_panel_layout.setContentsMargins(0, 0, 0, 0)
        shares_panel_layout.setSpacing(8)
        self.summary = CaptionLabel("正在载入共享...")
        shares_panel_layout.addWidget(self.summary)

        self.list_host = QWidget()
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(8)
        shares_panel_layout.addWidget(self.list_host)

        self.empty = EmptyState(
            "还没有共享",
            "在上方「上传文件」把文件存到云上，或点「新建共享」发布临时/长期共享。",
            FIF.SHARE,
            make_button(
                "新建共享",
                primary=True,
                icon=FIF.SHARE,
                on_click=self._open_create,
            ),
        )
        self.empty.hide()
        shares_panel_layout.addWidget(self.empty)
        self.shares_panel.hide()
        main_layout.addWidget(self.shares_panel)

        self.content_layout.addWidget(main_card)
        self.content_layout.addStretch(1)

        self.type_filter.currentIndexChanged.connect(self._render)
        self.status_filter.currentIndexChanged.connect(self._render)
        self.ctx.theme.theme_changed.connect(self._on_theme_changed)
        self._sync_divider_style()
        self._apply_density_layout()
        self._sync_density_segment()
        self._set_active_tab("drive")
        self._update_drive_usage_card()

    def _sync_divider_style(self) -> None:
        if hasattr(self, "_drive_head_line"):
            color = "rgba(255,255,255,0.08)" if isDarkTheme() else "rgba(15,23,42,0.09)"
            self._drive_head_line.setStyleSheet(f"background: {color}; border: none;")

    def _on_view_tab_changed(self, route_key: str) -> None:
        self._set_active_tab(route_key)

    def _set_active_tab(self, route_key: str) -> None:
        is_drive = route_key != "shares"
        self._active_tab = "drive" if is_drive else "shares"
        self.view_segment.setCurrentItem(self._active_tab)
        self.drive_panel.setVisible(is_drive)
        self.shares_panel.setVisible(not is_drive)
        self.drive_search.setVisible(is_drive)
        self.drive_select_all.setVisible(is_drive)
        self.drive_share_button.setVisible(is_drive)
        self.drive_delete_button.setVisible(is_drive)
        self.search.setVisible(not is_drive)
        self.type_filter.setVisible(not is_drive)
        self.status_filter.setVisible(not is_drive)
        self.density_segment.setVisible(not is_drive)
        self.new_share_btn.setVisible(not is_drive)

    def _on_theme_changed(self, _theme: str) -> None:
        self._sync_divider_style()
        self._update_drive_usage_card()
        self._render_drive()
        self._render()

    # ------------------------------------------------------------------
    def _on_density_segment(self, route_key: str) -> None:
        if getattr(self, "_syncing_density", False):
            return
        self._set_compact(route_key == "compact", persist=True)

    def _sync_density_segment(self, _value: object = None) -> None:
        if not hasattr(self, "density_segment"):
            return
        self._syncing_density = True
        try:
            self.density_segment.setCurrentItem(
                "compact" if self.compact else "comfortable"
            )
        finally:
            self._syncing_density = False

    def _set_compact(self, compact: bool, persist: bool = False) -> None:
        self.compact = bool(compact)
        if persist:
            self.ctx.config.drive_density = "compact" if self.compact else "comfortable"
            try:
                self.ctx.config.save()
            except OSError:
                pass
            self.ctx.notify(
                "已切换为紧凑列表" if self.compact else "已切换为宽松卡片", "success"
            )
        self._sync_density_segment()
        self._apply_density_layout()
        self._render_drive()
        self._render()

    def _sync_density_from_config(self) -> None:
        """设置页改过排版后，回到本页时自动跟随。"""
        wanted = str(getattr(self.ctx.config, "drive_density", "comfortable")) == "compact"
        if wanted != self.compact:
            self._set_compact(wanted)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._sync_density_from_config()

    def _apply_density_layout(self) -> None:
        self.list_layout.setSpacing(6 if self.compact else 10)
        self.drive_layout.setSpacing(6 if self.compact else 8)

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        self._load_drive()
        self._worker = FunctionWorker(self.ctx.shares.list_my_shares, parent=self)
        self._worker.succeeded.connect(self._on_loaded)
        self._worker.failed.connect(self._on_error)
        self._worker.start()

    # ------------------------------------------------------------------ 网盘
    def _load_drive(self) -> None:
        if not self.ctx.online:
            self.drive_usage.setText("离线体验模式不支持网盘")
            return
        if self._drive_worker and self._drive_worker.isRunning():
            return
        self._drive_worker = FunctionWorker(self.ctx.api.drive_list, parent=self)
        self._drive_worker.succeeded.connect(self._on_drive_loaded)
        self._drive_worker.failed.connect(
            lambda message: self.drive_usage.setText(f"网盘载入失败：{message}")
        )
        self._drive_worker.start()

    def _on_drive_loaded(self, payload: dict) -> None:
        self._drive = payload if isinstance(payload, dict) else {}
        self._render_drive()

    def _share_folder_name(self, folder_path: str) -> str:
        parts = folder_path.split("/")
        if len(parts) != 2 or parts[0] != "shared":
            return parts[-1]
        try:
            share_id = int(parts[1].split("-", 1)[0])
        except ValueError:
            return f"共享 {parts[1]}"
        for share in self._shares:
            if int(share.get("id") or 0) == share_id:
                return str(share.get("name") or f"共享 {share_id}")
        return f"共享 {share_id}"

    def _drive_view(self, items: list[dict]) -> tuple[list[dict], list[dict]]:
        folders: dict[str, dict] = {}
        files: list[dict] = []
        current = self._drive_folder
        for item in items:
            path = str(item.get("path") or item.get("name") or "")
            if current:
                prefix = current + "/"
                if not path.startswith(prefix):
                    continue
                relative = path[len(prefix) :]
                parts = relative.split("/")
                child_path = f"{current}/{parts[0]}" if len(parts) > 1 else ""
            else:
                relative = path
                parts = relative.split("/")
                if parts[0] == "shared" and len(parts) > 2:
                    child_path = f"shared/{parts[1]}"
                    relative = "/".join(parts[2:])
                elif len(parts) > 1:
                    child_path = parts[0]
                else:
                    child_path = ""
            if child_path:
                folder = folders.setdefault(
                    child_path,
                    {
                        "path": child_path,
                        "name": self._share_folder_name(child_path),
                        "file_count": 0,
                        "size": 0,
                    },
                )
                folder["file_count"] += 1
                folder["size"] += int(item.get("size") or 0)
            else:
                files.append({**item, "display_path": relative})
        return (
            sorted(folders.values(), key=lambda item: item["name"].lower()),
            sorted(files, key=lambda item: item["name"].lower()),
        )

    def _render_drive_path(self) -> None:
        clear_layout(self.drive_path_layout)
        back_button = icon_button(
            FIF.LEFT_ARROW,
            tooltip="后退",
            on_click=self._drive_back,
        )
        back_button.setFixedSize(28, 28)
        back_button.setEnabled(bool(self._drive_back_stack))
        self.drive_path_layout.addWidget(back_button)
        forward_button = icon_button(
            FIF.RIGHT_ARROW,
            tooltip="前进",
            on_click=self._drive_forward,
        )
        forward_button.setFixedSize(28, 28)
        forward_button.setEnabled(bool(self._drive_forward_stack))
        self.drive_path_layout.addWidget(forward_button)
        up_button = icon_button(
            FIF.UP,
            tooltip="返回上级文件夹",
            on_click=self._drive_go_up,
        )
        up_button.setFixedSize(28, 28)
        up_button.setEnabled(bool(self._drive_folder))
        self.drive_path_layout.addWidget(up_button)
        self.drive_path_layout.addSpacing(4)
        crumbs = [("全部文件", "")]
        if self._drive_folder:
            if self._drive_folder.startswith("shared/"):
                parts = self._drive_folder.split("/", 2)
                share_path = "/".join(parts[:2])
                crumbs.append((self._share_folder_name(share_path), share_path))
                nested = parts[2] if len(parts) > 2 else ""
                accumulated = share_path
                if nested:
                    for part in nested.split("/"):
                        accumulated = f"{accumulated}/{part}"
                        crumbs.append((part, accumulated))
            else:
                accumulated = ""
                for part in self._drive_folder.split("/"):
                    accumulated = f"{accumulated}/{part}" if accumulated else part
                    crumbs.append((part, accumulated))
        for index, (label, path) in enumerate(crumbs):
            if index:
                self.drive_path_layout.addWidget(CaptionLabel("/"))
            if index == len(crumbs) - 1:
                self.drive_path_layout.addWidget(StrongBodyLabel(label))
            else:
                self.drive_path_layout.addWidget(
                    make_button(
                        label,
                        transparent=True,
                        on_click=lambda _=None, value=path: self._open_drive_folder(
                            value
                        ),
                    )
                )
        self.drive_path_layout.addStretch(1)

    def _open_drive_folder(self, path: str, remember: bool = True) -> None:
        target = str(path or "")
        if target == self._drive_folder:
            return
        if remember:
            self._drive_back_stack.append(self._drive_folder)
            self._drive_forward_stack.clear()
        self._drive_folder = target
        self._render_drive()

    def _drive_go_up(self) -> None:
        if not self._drive_folder:
            return
        parts = self._drive_folder.split("/")
        target = "/".join(parts[:-1])
        if target == "shared":
            target = ""
        self._open_drive_folder(target)

    def _drive_back(self) -> None:
        if not self._drive_back_stack:
            return
        self._drive_forward_stack.append(self._drive_folder)
        self._drive_folder = self._drive_back_stack.pop()
        self._render_drive()

    def _drive_forward(self) -> None:
        if not self._drive_forward_stack:
            return
        self._drive_back_stack.append(self._drive_folder)
        self._drive_folder = self._drive_forward_stack.pop()
        self._render_drive()

    def _show_drive_menu(self, kind: str, item: dict, position: QPoint) -> None:
        menu = QMenu(self)
        if kind == "folder":
            open_action = QAction("打开", menu)
            open_action.triggered.connect(
                lambda _=None: self._open_drive_folder(str(item.get("path") or ""))
            )
            menu.addAction(open_action)
            menu.addSeparator()
            copy_action = QAction("复制文件夹路径", menu)
            copy_action.triggered.connect(
                lambda _=None: self._copy_drive_path(str(item.get("path") or ""))
            )
            menu.addAction(copy_action)
        else:
            download_action = QAction("下载", menu)
            download_action.triggered.connect(
                lambda _=None: self._download_drive_item(item)
            )
            menu.addAction(download_action)
            share_action = QAction("共享...", menu)
            share_action.triggered.connect(
                lambda _=None: self._open_drive_share_page(item)
            )
            menu.addAction(share_action)
            delete_action = QAction("删除", menu)
            delete_action.triggered.connect(
                lambda _=None: self._delete_drive_item(item)
            )
            menu.addAction(delete_action)
            menu.addSeparator()
            copy_action = QAction("复制文件路径", menu)
            copy_action.triggered.connect(
                lambda _=None: self._copy_drive_path(
                    str(item.get("display_path") or item.get("path") or "")
                )
            )
            menu.addAction(copy_action)
        menu.addSeparator()
        refresh_action = QAction("刷新", menu)
        refresh_action.triggered.connect(self._load_drive)
        menu.addAction(refresh_action)
        menu.exec(position)

    def _copy_drive_path(self, path: str) -> None:
        QApplication.clipboard().setText(path)
        self.ctx.notify("路径已复制", "success")

    def _on_drive_select_all(self, _state: int) -> None:
        if self._syncing_drive_select_all:
            return
        value = self.drive_select_all.checkState() != Qt.CheckState.Unchecked
        for _kind, _item, check in self._drive_checks:
            check.setChecked(value)
        self._sync_drive_select_all()

    def _sync_drive_select_all(self) -> None:
        if not hasattr(self, "drive_select_all"):
            return
        total = len(self._drive_checks)
        checked = sum(1 for _kind, _item, box in self._drive_checks if box.isChecked())
        state = (
            Qt.CheckState.Checked
            if total and checked == total
            else Qt.CheckState.PartiallyChecked
            if checked
            else Qt.CheckState.Unchecked
        )
        self._syncing_drive_select_all = True
        try:
            self.drive_select_all.setCheckState(state)
        finally:
            self._syncing_drive_select_all = False

    def _share_drive_selection(self) -> None:
        selected = [
            (kind, item)
            for kind, item, check in self._drive_checks
            if check.isChecked()
        ]
        if not selected:
            self.ctx.notify("请先勾选文件或文件夹", "warning")
            return
        if len(selected) == 1 and selected[0][0] == "file":
            self._share_drive_item(selected[0][1])
            return
        file_ids = [
            int(item.get("id") or 0)
            for kind, item in selected
            if kind == "file"
        ]
        folder_paths = [
            str(item.get("path") or "")
            for kind, item in selected
            if kind == "folder"
        ]
        default_name = (
            str(selected[0][1].get("name") or "网盘共享")
            if len(selected) == 1
            else f"{selected[0][1].get('name') or '网盘文件'} 等 {len(selected)} 项"
        )
        total_size = sum(int(item.get("size") or 0) for _k, item in selected)
        summary = f"已选择 {len(file_ids)} 个文件、{len(folder_paths)} 个文件夹 · 共 {human_size(total_size)}"
        display_path = "、".join(
            str(item.get("name") or item.get("path") or "")
            for _k, item in selected[:4]
        ) + (f" 等 {len(selected)} 项" if len(selected) > 4 else "")
        dialog = DriveFileShareDialog(
            self.ctx,
            None,
            self,
            file_ids=file_ids,
            folder_paths=folder_paths,
            default_name=default_name,
            summary_text=summary,
            display_path=display_path,
        )
        dialog.share_created.connect(self._on_drive_shared)
        dialog.exec()
        self.refresh()

    def _update_drive_usage_card(self) -> None:
        if not hasattr(self, "drive_ring"):
            return
        online = self.ctx.online
        items = [item for item in (self._drive.get("items") or []) if isinstance(item, dict)]
        used = int(self._drive.get("used") or 0)
        drive_used = int(self._drive.get("drive_used") or 0)
        quota = int(self._drive.get("quota") or 0) or DEMO_QUOTA
        if not online:
            used = sum(
                int(s.get("total_size") or 0)
                for s in self._shares
                if s.get("storage_type") == "oss" and s.get("status") == "active"
            )
            drive_used = 0
        cache_used = max(0, used - drive_used)
        safe_quota = max(1, quota)
        remaining = max(0, quota - used)
        pct = min(100, int(round(used / safe_quota * 100))) if quota > 0 else 0

        if online:
            self.drive_mode_pill.setText("OSS 云端存储")
            self.drive_mode_pill.setIcon(FIF.CLOUD)
            self.drive_mode_pill.set_tone("accent")
        else:
            self.drive_mode_pill.setText("离线体验")
            self.drive_mode_pill.setIcon(FIF.INFO)
            self.drive_mode_pill.set_tone("")

        ring_color = "#f85149" if pct >= 90 else "#d29922" if pct >= 75 else "#4f8cff"
        self.drive_ring.setCustomBarColor(ring_color, ring_color)
        self.drive_ring.setValue(pct)
        self.drive_usage_main.setText(f"已用 {human_size(used)} / 配额 {human_size(quota)}（{pct}%）")
        self.drive_remain_label.setText(f"剩余可用 {human_size(remaining)}")
        self.drive_bar.set_ratios(drive_used / safe_quota, cache_used / safe_quota)

        dark = isDarkTheme()
        self.drive_direct_legend.setText(f"● 网盘直存 {human_size(drive_used)}")
        self.drive_direct_legend.setStyleSheet(f"color: {'#60a5fa' if dark else '#2563eb'};")
        self.drive_cache_legend.setText(f"● 共享缓存 {human_size(cache_used)}")
        self.drive_cache_legend.setStyleSheet(f"color: {'#4cc38a' if dark else '#16a34a'};")

        top_folders, _ = self._drive_view(items)
        active_shares = sum(1 for s in self._shares if s.get("status") == "active")
        self.drive_files_metric.set_value(str(len(items)) if online else "0")
        self.drive_folders_metric.set_value(str(len(top_folders)) if online else "0")
        self.drive_shares_metric.set_value(str(active_shares))

    def _delete_drive_selection(self) -> None:
        if not self.ctx.online:
            self.ctx.notify("离线体验模式不支持删除网盘文件", "warning")
            return
        selected = [
            (kind, item)
            for kind, item, check in self._drive_checks
            if check.isChecked()
        ]
        if not selected:
            self.ctx.notify("请先勾选要删除的文件或文件夹", "warning")
            return
        if self._action_worker and self._action_worker.isRunning():
            return

        items = [item for item in (self._drive.get("items") or []) if isinstance(item, dict)]
        target_ids: list[int] = []
        seen: set[int] = set()
        for kind, obj in selected:
            if kind == "file":
                fid = int(obj.get("id") or 0)
                if fid and fid not in seen:
                    seen.add(fid)
                    target_ids.append(fid)
            else:
                prefix = str(obj.get("path") or "").rstrip("/") + "/"
                for row in items:
                    path = str(row.get("path") or "")
                    if path.startswith(prefix):
                        fid = int(row.get("id") or 0)
                        if fid and fid not in seen:
                            seen.add(fid)
                            target_ids.append(fid)

        if not target_ids:
            self.ctx.notify("所选条目下没有可删除的文件", "warning")
            return
        if not ask_confirm(
            self,
            "批量删除网盘文件",
            f"确定永久删除已选中的 {len(target_ids)} 个网盘文件？\n引用这些文件的共享链接会被自动取消，此操作不可恢复。",
        ):
            return

        def _batch_delete() -> int:
            deleted = 0
            for fid in target_ids:
                self.ctx.api.delete_drive_file(fid)
                deleted += 1
            return deleted

        self._action_worker = FunctionWorker(_batch_delete, parent=self)
        self._action_worker.succeeded.connect(
            lambda count: (
                self.ctx.notify(f"已删除 {count} 个网盘文件", "success"),
                self.refresh(),
            )
        )
        self._action_worker.failed.connect(
            lambda message: self.ctx.notify(f"批量删除失败：{message}", "error")
        )
        self._action_worker.start()

    def _render_drive(self) -> None:
        clear_layout(self.drive_layout)
        self._drive_checks = []
        self._drive_rows = []
        self._sync_drive_select_all()
        self._render_drive_path()
        self._update_drive_usage_card()

        items = [item for item in (self._drive.get("items") or []) if isinstance(item, dict)]
        used = int(self._drive.get("used") or 0)
        quota = int(self._drive.get("quota") or 0)
        query = self.drive_search.text().strip().lower() if hasattr(self, "drive_search") else ""

        if query:
            folders = []
            files = [
                {**item, "display_path": str(item.get("path") or item.get("name") or "")}
                for item in items
                if query in str(item.get("name") or "").lower()
                or query in str(item.get("path") or "").lower()
            ]
        else:
            folders, files = self._drive_view(items)

        total_folders = sum(
            1 for item in items if "/" in str(item.get("path") or "")
        )
        if not self.ctx.online:
            self.drive_usage.setText("离线体验模式 · 登录后同步云端网盘")
        elif query:
            self.drive_usage.setText(f"搜索“{query}”匹配 {len(files)} 个文件")
        elif total_folders and not self._drive_folder:
            self.drive_usage.setText(
                f"{len(folders)} 个文件夹 · {len(items)} 个文件 · "
                f"已用 {human_size(used)} / {human_size(quota)}"
            )
        else:
            self.drive_usage.setText(
                f"{len(items)} 个文件 · 已用 {human_size(used)} / {human_size(quota)}"
            )

        if not folders and not files:
            hint_text = (
                "没有找到匹配的网盘文件。"
                if query
                else "此文件夹为空。"
                if self._drive_folder
                else "网盘还是空的，点上方「上传文件」或「上传文件夹」开始。"
            )
            hint = CaptionLabel(hint_text)
            hint.setWordWrap(True)
            self.drive_layout.addWidget(hint)
            return

        margins = (8, 5, 10, 5) if self.compact else (12, 8, 12, 8)
        spacing = 8 if self.compact else 12
        row_height = 42 if self.compact else 54
        for folder in folders[:200]:
            row = _DriveExplorerRow()
            row.setToolTip("双击打开文件夹；右键查看更多操作")
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.setMinimumHeight(row_height)
            host_box = InsetSurface(10, self.drive_host) if not self.compact else row
            if not self.compact:
                wrap = QVBoxLayout(host_box)
                wrap.setContentsMargins(0, 0, 0, 0)
                wrap.addWidget(row)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(*margins)
            layout.setSpacing(spacing)
            check = CheckBox()
            check.setFixedWidth(22)
            layout.addWidget(check)
            row.set_selection_box(check)
            check.stateChanged.connect(lambda _state: self._sync_drive_select_all())
            self._drive_checks.append(("folder", folder, check))
            self._drive_rows.append(row)
            folder_icon = (
                accent_icon_badge(FIF.FOLDER, "#f59e0b", 32, 16)
                if not self.compact
                else icon_widget(FIF.FOLDER, 18)
            )
            folder_icon.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
            )
            layout.addWidget(folder_icon)
            name = StrongBodyLabel(str(folder.get("name") or "未命名文件夹"))
            name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            layout.addWidget(name, 1)
            summary = CaptionLabel(
                f"{folder.get('file_count', 0)} 个文件 · "
                f"{human_size(int(folder.get('size') or 0))}"
            )
            summary.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
            )
            layout.addWidget(summary)
            arrow = icon_widget(FIF.CHEVRON_RIGHT_MED, 16)
            arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            layout.addWidget(arrow)
            row.activated.connect(
                lambda data=folder: self._open_drive_folder(str(data["path"]))
            )
            row.context_requested.connect(
                lambda point, data=folder: self._show_drive_menu("folder", data, point)
            )
            self.drive_layout.addWidget(host_box)

        for item in files[:200]:
            row = _DriveExplorerRow()
            row.setToolTip("双击打开共享页面；右键查看更多操作")
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.setMinimumHeight(row_height)
            host_box = InsetSurface(10, self.drive_host) if not self.compact else row
            if not self.compact:
                wrap = QVBoxLayout(host_box)
                wrap.setContentsMargins(0, 0, 0, 0)
                wrap.addWidget(row)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(*margins)
            layout.setSpacing(spacing)
            check = CheckBox()
            check.setFixedWidth(22)
            layout.addWidget(check)
            row.set_selection_box(check)
            check.stateChanged.connect(lambda _state: self._sync_drive_select_all())
            self._drive_checks.append(("file", item, check))
            self._drive_rows.append(row)
            if not self.compact:
                file_icon = accent_icon_badge(FIF.DOCUMENT, "#4f8cff", 32, 16)
                file_icon.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
                )
                layout.addWidget(file_icon)
            display_label = str(item.get("display_path") or item.get("name") or "")
            name = StrongBodyLabel(display_label) if not self.compact else CaptionLabel(display_label)
            name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            name.setMinimumWidth(120)
            layout.addWidget(name, 1)
            size_font = QFont(self.font())
            size_font.setPixelSize(12)
            size = CaptionLabel(human_size(int(item.get("size") or 0)))
            size.setFont(size_font)
            size.setFixedWidth(78)
            size.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            size.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            layout.addWidget(size)
            created = CaptionLabel(relative_time(item.get("created_at")))
            created.setFixedWidth(74)
            created.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            created.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            layout.addWidget(created)
            act_host = QWidget()
            act_host.setFixedWidth(182)
            act_layout = QHBoxLayout(act_host)
            act_layout.setContentsMargins(0, 0, 0, 0)
            act_layout.setSpacing(4)
            act_layout.addStretch(1)
            download_button = make_button(
                "下载",
                transparent=True,
                icon=FIF.DOWNLOAD,
                on_click=lambda _=None, data=item: self._download_drive_item(data),
                tooltip="下载到本地",
            )
            download_button.setFixedWidth(64)
            download_button.setFixedHeight(28)
            share_button = make_button(
                "共享",
                transparent=True,
                icon=FIF.SHARE,
                on_click=lambda _=None, data=item: self._share_drive_item(data),
                tooltip="填写信息并创建共享",
            )
            share_button.setFixedWidth(64)
            share_button.setFixedHeight(28)
            delete_button = icon_button(
                FIF.DELETE,
                tooltip="删除文件",
                on_click=lambda _=None, data=item: self._delete_drive_item(data),
            )
            delete_button.setFixedSize(28, 28)
            act_layout.addWidget(download_button)
            act_layout.addWidget(share_button)
            act_layout.addWidget(delete_button)
            layout.addWidget(act_host)
            row.context_requested.connect(
                lambda point, data=item: self._show_drive_menu("file", data, point)
            )
            row.activated.connect(
                lambda data=item: self._open_drive_share_page(data)
            )
            self.drive_layout.addWidget(host_box)
        for row in self._drive_rows:
            row.selection_rows = self._drive_rows
        self._sync_drive_select_all()

    def _upload_to_drive(self) -> None:
        if not self.ctx.online:
            self.ctx.notify("离线体验模式不支持上传网盘", "warning")
            return
        if self._upload_worker and self._upload_worker.isRunning():
            self.ctx.notify("已有上传任务正在进行", "info")
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选择要上传到网盘的文件")
        if not paths:
            return
        files: list[tuple[str, str]] = []
        for raw in paths:
            path = Path(raw)
            relative = (
                f"{self._drive_folder}/{path.name}"
                if self._drive_folder
                else path.name
            )
            files.append((str(path), relative))
        self._start_drive_upload(files)

    def _upload_folder_to_drive(self) -> None:
        if not self.ctx.online:
            self.ctx.notify("离线体验模式不支持上传网盘", "warning")
            return
        if self._upload_worker and self._upload_worker.isRunning():
            self.ctx.notify("已有上传任务正在进行", "info")
            return
        folder = QFileDialog.getExistingDirectory(self, "选择要上传到网盘的文件夹")
        if not folder:
            return
        manifest = collect_manifest(folder)
        raw_files = manifest.get("files") or []
        if not raw_files:
            self.ctx.notify("所选文件夹中没有可上传的文件", "warning")
            return
        root = Path(manifest["root"])
        folder_name = str(manifest["name"] or root.name)
        prefix = f"{self._drive_folder}/{folder_name}" if self._drive_folder else folder_name
        files = [
            (str(root / item["path"]), f"{prefix}/{item['path']}")
            for item in raw_files
        ]
        self._start_drive_upload(files)

    def _start_drive_upload(self, files: list[tuple[str, str]]) -> None:
        self._upload_worker = DriveUploadWorker(self.ctx.api, files, parent=self)
        self._upload_worker.progress_changed.connect(self._on_upload_progress)
        self._upload_worker.succeeded.connect(self._on_upload_done)
        self._upload_worker.failed.connect(self._on_upload_failed)
        self.drive_upload_status.setText(f"准备上传 {len(files)} 个文件...")
        self.drive_usage.setText("正在上传到网盘...")
        self._upload_worker.start()

    def _on_upload_progress(self, percent: int, message: str) -> None:
        self.drive_upload_status.setText(f"{message}（{percent}%）")
        self.drive_usage.setText(f"{message}（{percent}%）")

    def _on_upload_done(self, result: dict) -> None:
        count = int((result or {}).get("count") or 0)
        self.drive_upload_status.setText("")
        self.ctx.notify(f"已上传 {count} 个文件到网盘", "success")
        self.refresh()

    def _on_upload_failed(self, message: str) -> None:
        self.drive_upload_status.setText("上传失败")
        self.drive_usage.setText("网盘上传失败")
        self.ctx.notify(f"上传网盘失败：{message}", "error")

    def _download_drive_item(self, item: dict) -> None:
        if not self.ctx.online:
            self.ctx.notify("离线体验模式不支持下载网盘文件", "warning")
            return
        if self._download_worker and self._download_worker.isRunning():
            self.ctx.notify("已有网盘下载任务正在进行，请稍候", "info")
            return
        file_id = int(item.get("id") or 0)
        if not file_id:
            self.ctx.notify("无效的网盘文件", "error")
            return
        default_dir = str(self.ctx.config.download_path)
        target_dir = QFileDialog.getExistingDirectory(
            self, "选择下载保存目录", default_dir
        )
        if not target_dir:
            return
        self.ctx.config.download_dir = target_dir
        self.ctx.config.save()
        filename = str(item.get("name") or Path(str(item.get("path") or "file")).name)
        from ..services.download_service import DownloadJob
        from ..workers import DownloadWorker

        job = DownloadJob(
            relative_path=filename,
            size=int(item.get("size") or 0),
            url=self.ctx.api.drive_download_url(file_id),
            headers=self.ctx.api.drive_download_headers(),
        )
        self._download_worker = DownloadWorker([job], target_dir, parent=self)
        self._download_worker.progress_changed.connect(self._on_drive_download_progress)
        self._download_worker.completed.connect(
            lambda errors, name=filename, folder=target_dir: self._on_drive_download_done(
                errors, name, folder
            )
        )
        self.drive_upload_status.setText(f"正在下载：{filename}...")
        self._download_worker.start()

    def _on_drive_download_progress(self, done: int, total: int, current: str) -> None:
        pct = int(done / max(1, total) * 100)
        self.drive_upload_status.setText(
            f"正在下载 {current}（{pct}% · {human_size(done)} / {human_size(total)}）"
        )

    def _on_drive_download_done(
        self, errors: list, filename: str, target_dir: str
    ) -> None:
        self.drive_upload_status.setText("")
        if errors:
            self.ctx.notify(f"下载失败：{errors[0]}", "error")
        else:
            self.ctx.notify(f"已下载「{filename}」到 {target_dir}", "success")

    def _share_drive_item(self, item: dict) -> None:
        dialog = DriveFileShareDialog(self.ctx, item, self)
        dialog.share_created.connect(
            lambda share: self._on_drive_shared(share, open_page=False)
        )
        dialog.exec()
        self.refresh()

    def _open_drive_share_page(self, item: dict) -> None:
        dialog = DriveFileShareDialog(self.ctx, item, self)
        dialog.share_created.connect(
            lambda share: self._on_drive_shared(share, open_page=True)
        )
        dialog.exec()
        self.refresh()

    def _publish_drive_item(self, item: dict, *, open_page: bool) -> None:
        if self._action_worker and self._action_worker.isRunning():
            return
        self._action_worker = FunctionWorker(
            self.ctx.api.share_drive_file,
            int(item.get("id") or 0),
            "",
            "",
            parent=self,
        )
        self._action_worker.succeeded.connect(
            lambda share: self._on_drive_shared(share, open_page=open_page)
        )
        self._action_worker.failed.connect(
            lambda message: self.ctx.notify(f"创建共享失败：{message}", "error")
        )
        self._action_worker.start()

    def _on_drive_shared(self, share: dict, *, open_page: bool = False) -> None:
        link = self.ctx.shares.public_link(share)
        if open_page and link:
            QDesktopServices.openUrl(QUrl(link))
            self.ctx.notify("已在浏览器中打开共享页面", "success")
            self.refresh()
            return
        QApplication.clipboard().setText(link)
        self.ctx.notify(
            f"共享已创建，链接已复制：{link}" if link else "共享已创建", "success"
        )
        self.refresh()

    def _delete_drive_item(self, item: dict) -> None:
        if not ask_confirm(
            self,
            "删除网盘文件",
            f"确定从网盘永久删除「{item.get('name', '')}」？\n引用它的共享会被自动取消。",
        ):
            return
        if self._action_worker and self._action_worker.isRunning():
            return
        self._action_worker = FunctionWorker(
            self.ctx.api.delete_drive_file, int(item.get("id") or 0), parent=self
        )
        self._action_worker.succeeded.connect(self._on_drive_deleted)
        self._action_worker.failed.connect(
            lambda message: self.ctx.notify(f"删除失败：{message}", "error")
        )
        self._action_worker.start()

    def _on_drive_deleted(self, _result) -> None:
        self.ctx.notify("已从网盘删除", "success")
        self.refresh()

    def _open_web_drive(self) -> None:
        base = (self.ctx.config.server_url or "").rstrip("/")
        if not base:
            self.ctx.notify("请先在「设置」里填写服务器地址", "warning")
            return
        QDesktopServices.openUrl(QUrl(f"{base}/drive"))

    def _on_loaded(self, shares: list[dict]) -> None:
        self._shares = shares
        self._render_drive()
        self._render()
        self._update_drive_usage_card()

    def _on_error(self, message: str) -> None:
        self.summary.setText(f"共享列表加载失败：{message}")
        self.ctx.notify(f"共享列表加载失败：{message}", "error")

    def _render(self) -> None:
        clear_layout(self.list_layout)
        query = self.search.text().strip().lower()
        type_index = self.type_filter.currentIndex()
        status_index = self.status_filter.currentIndex()
        filtered = []
        for share in self._shares:
            if (
                query
                and query not in share.get("name", "").lower()
                and query not in share.get("owner", "").lower()
            ):
                continue
            if type_index == 1 and share.get("storage_type") != "oss":
                continue
            if type_index == 2 and share.get("storage_type") == "oss":
                continue
            if status_index == 1 and share.get("status") != "active":
                continue
            if status_index == 2 and share.get("status") == "active":
                continue
            filtered.append(share)

        active = sum(1 for share in self._shares if share.get("status") == "active")
        self.summary.setText(
            f"共 {len(self._shares)} 个共享 · {active} 个活跃 · 显示 {len(filtered)} 个"
        )
        if not filtered:
            if not self._shares:
                self.empty.show()
            else:
                self.empty.hide()
                self.list_layout.addWidget(CaptionLabel("没有符合筛选条件的共享"))
            return
        self.empty.hide()
        for share in filtered:
            self.list_layout.addWidget(
                self._row_compact(share) if self.compact else self._row(share)
            )

    def _row_compact(self, share: dict) -> QWidget:
        """紧凑模式：与网盘一致的卡片行和右侧操作区。"""
        is_oss = share.get("storage_type") == "oss"
        active = share.get("status") == "active"
        frame = ClickableCard()
        frame.setMinimumHeight(54)
        row = QHBoxLayout(frame)
        row.setContentsMargins(12, 7, 10, 7)
        row.setSpacing(10)
        icon = icon_widget(FIF.CLOUD if is_oss else FIF.SYNC, 20)
        icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        row.addWidget(icon)

        text_box = QVBoxLayout()
        text_box.setSpacing(2)
        name = StrongBodyLabel(str(share.get("name") or "未命名共享"))
        name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_box.addWidget(name)
        meta = CaptionLabel(
            f"{'OSS' if is_oss else '临时'} · {'活跃' if active else '已取消'}"
            f" · {share.get('file_count', 0)} 个文件"
            f" · {human_size(share.get('total_size', 0))}"
        )
        meta.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_box.addWidget(meta)
        row.addLayout(text_box, 1)

        copy_button = make_button(
            "复制", transparent=True, icon=FIF.COPY, on_click=lambda: self._copy(share)
        )
        copy_button.setToolTip("复制链接")
        copy_button.setMinimumWidth(58)
        copy_button.setFixedHeight(30)
        if not self.ctx.shares.public_link(share):
            copy_button.setEnabled(False)
            copy_button.setToolTip("离线体验模式不生成公网链接")
        row.addWidget(copy_button)
        if active:
            cancel_button = make_button(
                "取消", transparent=True, icon=FIF.CANCEL, on_click=lambda: self._cancel(share)
            )
            cancel_button.setToolTip("取消共享")
            cancel_button.setMinimumWidth(58)
            cancel_button.setFixedHeight(30)
            row.addWidget(cancel_button)
        delete_button = make_button(
            "删除", transparent=True, icon=FIF.DELETE, on_click=lambda: self._delete(share)
        )
        delete_button.setToolTip("删除共享")
        delete_button.setMinimumWidth(58)
        delete_button.setFixedHeight(30)
        row.addWidget(delete_button)
        frame.point_clicked.connect(
            lambda position: self._show_info(
                share,
                frame,
                position=position,
            )
        )
        frame.double_clicked.connect(lambda: self._browse_share(share))
        return frame

    def _show_info(self, share: dict, anchor: QWidget, *, position=None) -> None:
        if getattr(self, "_info_popup", None) is None:
            self._info_popup = ShareInfoPopup(self)
        self._info_popup.show_for(
            share,
            anchor,
            on_copy=lambda: self._copy(share),
            public_link=self.ctx.shares.public_link(share),
            position=position,
        )

    def _browse_share(self, share: dict) -> None:
        if self._share_browse_worker and self._share_browse_worker.isRunning():
            self.ctx.notify("正在加载其他共享，请稍候", "warning")
            return
        self.ctx.notify("正在加载共享文件...", "info")
        self._share_browse_worker = FunctionWorker(
            self.ctx.shares.manifest,
            share,
            parent=self,
        )
        self._share_browse_worker.succeeded.connect(
            lambda manifest: self._open_share_browser(share, manifest)
        )
        self._share_browse_worker.failed.connect(
            lambda message: self.ctx.notify(f"无法打开共享：{message}", "error")
        )
        self._share_browse_worker.start()

    def _open_share_browser(self, share: dict, manifest: dict) -> None:
        dialog = FileBrowserDialog(
            self.ctx,
            title=share.get("name", "共享文件"),
            subtitle=f"发布者 {share.get('owner', '未知用户')} · token 鉴权访问",
            manifest=manifest,
            job_factory=lambda files: self.ctx.shares.build_download_jobs(share, files),
            storage_label="OSS 长期缓存"
            if share.get("storage_type") == "oss"
            else "临时穿透",
            parent=self,
        )
        dialog.exec()

    def _row(self, share: dict) -> QWidget:
        frame = InsetSurface(12, self.list_host)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(12)
        is_oss = share.get("storage_type") == "oss"
        row.addWidget(
            accent_icon_badge(
                FIF.CLOUD if is_oss else FIF.SYNC,
                "#4f8cff" if is_oss else "#10b981",
                38,
                19,
            )
        )

        info = QVBoxLayout()
        info.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setSpacing(7)
        title_row.addWidget(StrongBodyLabel(share.get("name", "未命名共享")))
        active = share.get("status") == "active"
        title_row.addWidget(
            status_pill(
                "活跃" if active else "已取消",
                FIF.ACCEPT if active else FIF.CANCEL,
                tone="success" if active else "",
            )
        )
        title_row.addWidget(
            status_pill(
                "OSS 长期" if is_oss else "临时穿透",
                FIF.CLOUD if is_oss else FIF.SYNC,
                tone="accent" if is_oss else "warning",
            )
        )
        title_row.addStretch(1)
        info.addLayout(title_row)
        if share.get("description"):
            info.addWidget(BodyLabel(share["description"]))
        info.addWidget(
            CaptionLabel(
                f"{share.get('file_count', 0)} 个文件 · {human_size(share.get('total_size', 0))}"
                f" · 下载 {share.get('downloads', 0)} 次"
                f" · {relative_time(share.get('created_at'))}"
            )
        )
        row.addLayout(info, 1)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        copy_button = make_button(
            "复制链接", transparent=True, icon=FIF.COPY, on_click=lambda: self._copy(share)
        )
        if not self.ctx.shares.public_link(share):
            copy_button.setEnabled(False)
            copy_button.setToolTip("离线体验模式不生成公网链接")
        actions.addWidget(copy_button)
        if active:
            actions.addWidget(
                make_button("取消共享", icon=FIF.CANCEL, on_click=lambda: self._cancel(share))
            )
        actions.addWidget(
            make_button("删除", icon=FIF.DELETE, on_click=lambda: self._delete(share))
        )
        row.addLayout(actions)
        layout.addLayout(row)
        return frame

    # ------------------------------------------------------------------
    def _open_create(self) -> None:
        dialog = CreateShareDialog(self.ctx, self)
        dialog.share_created.connect(lambda share: self.refresh())
        dialog.exec()
        self.refresh()

    def _copy(self, share: dict) -> None:
        link = self.ctx.shares.public_link(share)
        if not link:
            self.ctx.notify("离线体验模式没有公网链接", "warning")
            return
        QApplication.clipboard().setText(link)
        self.ctx.notify("共享链接已复制", "success")

    def _cancel(self, share: dict) -> None:
        if not ask_confirm(
            self,
            "取消共享",
            f"确定取消共享「{share.get('name')}」？\n取消后链接立即失效，临时穿透服务将停止。",
        ):
            return
        self._run_action(self.ctx.shares.cancel_share, share, "共享已取消")

    def _delete(self, share: dict) -> None:
        if not ask_confirm(
            self,
            "删除共享",
            f"确定永久删除共享「{share.get('name')}」？\nOSS 缓存与访问记录会一并清理，此操作不可恢复。",
        ):
            return
        self._run_action(self.ctx.shares.delete_share, share, "共享已删除")

    def _run_action(self, fn, share: dict, success_message: str) -> None:
        if self._action_worker and self._action_worker.isRunning():
            return
        self._action_worker = FunctionWorker(fn, share, parent=self)
        self._action_worker.succeeded.connect(
            lambda result: (self.ctx.notify(success_message, "success"), self.refresh())
        )
        self._action_worker.failed.connect(
            lambda message: self.ctx.notify(f"操作失败：{message}", "error")
        )
        self._action_worker.start()
