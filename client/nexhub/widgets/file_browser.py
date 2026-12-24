"""共享 / 远程主机文件浏览器（Fluent 组件）。"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ProgressBar,
    SingleDirectionScrollArea,
    StrongBodyLabel,
    TitleLabel,
)

from ..file_utils import human_size
from ..workers import DownloadWorker
from .common import icon_button, icon_widget, make_button, status_pill
from .surface import GlassDialog, InsetSurface, paint_glass_panel


class _ManifestRow(InsetSurface):
    activated = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(10, parent)
        self._hovered = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.selection_box: CheckBox | None = None
        self.selection_rows: list[_ManifestRow] = [self]
        self._drag_selecting = False
        self._drag_value = True
        self._drag_anchor = 0
        self._drag_initial: list[bool] = [False]

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QPainter

        painter = QPainter(self)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        paint_glass_panel(
            painter,
            rect,
            10.0,
            kind="card" if self._hovered else "inset",
            hovered=self._hovered,
        )

    def set_selection_box(self, box: CheckBox) -> None:
        self.selection_box = box
        box.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def _apply_selection_range(self, current: int) -> None:
        low = min(self._drag_anchor, current)
        high = max(self._drag_anchor, current)
        for index, row in enumerate(self.selection_rows):
            if row.selection_box is not None:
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
            while target is not None and not isinstance(target, _ManifestRow):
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
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit()
        super().mouseReleaseEvent(event)


class FileBrowserDialog(GlassDialog):
    download_completed = pyqtSignal()

    def __init__(
        self,
        ctx,
        *,
        title: str,
        subtitle: str,
        manifest: dict,
        job_factory: Callable[[list[dict]], tuple[list, list[str]]],
        storage_label: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.ctx = ctx
        self.job_factory = job_factory
        self.manifest = manifest
        self._updating = False
        self._worker: DownloadWorker | None = None
        self._folder = ""
        self._back_stack: list[str] = []
        self._forward_stack: list[str] = []
        self._selected_paths: set[str] = set()
        self._rows: list[_ManifestRow] = []
        self._checks: list[tuple[str, str, CheckBox]] = []
        self._title = title
        self._subtitle = subtitle
        self.setWindowTitle(f"NexHub · {title}")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.resize(880, 660)
        self._build(storage_label)

    # ------------------------------------------------------------------
    def _build(self, storage_label: str) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(10)
        text_box = QVBoxLayout()
        text_box.setSpacing(2)
        text_box.addWidget(TitleLabel(self._title))
        text_box.addWidget(BodyLabel(self._subtitle))
        header.addLayout(text_box)
        header.addStretch(1)
        if storage_label:
            header.addWidget(status_pill(storage_label, FIF.CLOUD))
        header.addWidget(
            status_pill(f"{self.manifest.get('file_count', 0)} 个文件", FIF.FOLDER)
        )
        header.addWidget(
            status_pill(f"共 {human_size(self.manifest.get('total_size', 0))}", FIF.INFO)
        )
        layout.addLayout(header)

        path_inset = InsetSurface(10, self)
        path_wrap = QHBoxLayout(path_inset)
        path_wrap.setContentsMargins(10, 5, 10, 5)
        path_wrap.setSpacing(6)
        self.path_host = QWidget()
        self.path_layout = QHBoxLayout(self.path_host)
        self.path_layout.setContentsMargins(0, 0, 0, 0)
        self.path_layout.setSpacing(4)
        path_wrap.addWidget(self.path_host, 1)
        layout.addWidget(path_inset)

        list_shell = InsetSurface(12, self)
        list_shell_layout = QVBoxLayout(list_shell)
        list_shell_layout.setContentsMargins(10, 10, 10, 10)
        list_shell_layout.setSpacing(0)

        self.files_scroll = SingleDirectionScrollArea(orient=Qt.Orientation.Vertical)
        self.files_scroll.setWidgetResizable(True)
        self.files_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.files_host = QWidget()
        self.files_host.setStyleSheet("background: transparent;")
        self.files_layout = QVBoxLayout(self.files_host)
        self.files_layout.setContentsMargins(2, 2, 2, 2)
        self.files_layout.setSpacing(6)
        self.files_scroll.setWidget(self.files_host)
        self.files_scroll.enableTransparentBackground()
        list_shell_layout.addWidget(self.files_scroll, 1)
        layout.addWidget(list_shell, 1)

        selection_row = QHBoxLayout()
        selection_row.setSpacing(6)
        self.select_all_box = CheckBox("全选")
        self.select_all_box.setTristate(True)
        self.select_all_box.stateChanged.connect(self._on_select_all_changed)
        self.select_all_button = self.select_all_box
        self.clear_button = make_button("取消全选", icon=FIF.CANCEL)
        self.clear_button.clicked.connect(lambda: self._set_all(False))
        selection_row.addWidget(self.select_all_box)
        selection_row.addWidget(self.clear_button)
        selection_row.addStretch(1)
        self.selection_label = CaptionLabel("已选择 0 个文件 · 0 B")
        selection_row.addWidget(self.selection_label)
        layout.addLayout(selection_row)

        target_row = QHBoxLayout()
        target_row.setSpacing(8)
        target_row.addWidget(StrongBodyLabel("保存到"))
        self.target_edit = LineEdit()
        self.target_edit.setText(str(self.ctx.config.download_path))
        target_row.addWidget(self.target_edit, 1)
        target_row.addWidget(
            make_button("浏览...", icon=FIF.FOLDER, on_click=self._choose_folder)
        )
        layout.addLayout(target_row)

        self.status = CaptionLabel("勾选需要下载的文件，可自定义保存位置。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.progress = ProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        layout.addWidget(self.progress)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.close_button = make_button("关闭", on_click=self.reject)
        self.download_button = make_button(
            "下载选中文件", primary=True, icon=FIF.DOWNLOAD, on_click=self._start_download
        )
        footer.addWidget(self.close_button)
        footer.addWidget(self.download_button)
        layout.addLayout(footer)
        self._populate()

    # ------------------------------------------------------------------
    def _populate(self) -> None:
        self._render_folder()

    def _manifest_files(self) -> list[dict]:
        files = self.manifest.get("files", [])
        return [item for item in files if isinstance(item, dict) and item.get("path")]

    def _folder_files(self, folder: str) -> list[dict]:
        if not folder:
            return self._manifest_files()
        prefix = folder + "/"
        return [
            item
            for item in self._manifest_files()
            if str(item["path"]).startswith(prefix)
        ]

    def _render_path(self) -> None:
        while self.path_layout.count():
            item = self.path_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        back_button = icon_button(
            FIF.LEFT_ARROW,
            tooltip="后退",
            on_click=self._go_back,
        )
        back_button.setFixedSize(28, 28)
        back_button.setEnabled(bool(self._back_stack))
        self.path_layout.addWidget(back_button)
        forward_button = icon_button(
            FIF.RIGHT_ARROW,
            tooltip="前进",
            on_click=self._go_forward,
        )
        forward_button.setFixedSize(28, 28)
        forward_button.setEnabled(bool(self._forward_stack))
        self.path_layout.addWidget(forward_button)
        self.path_layout.addSpacing(4)

        crumbs = [("全部文件", "")]
        accumulated = ""
        for part in self._folder.split("/") if self._folder else []:
            accumulated = f"{accumulated}/{part}" if accumulated else part
            crumbs.append((part, accumulated))
        for index, (label, path) in enumerate(crumbs):
            if index:
                self.path_layout.addWidget(CaptionLabel("/"))
            if index == len(crumbs) - 1:
                self.path_layout.addWidget(StrongBodyLabel(label))
            else:
                self.path_layout.addWidget(
                    make_button(
                        label,
                        transparent=True,
                        on_click=lambda _=None, value=path: self._open_folder(value),
                    )
                )
        self.path_layout.addStretch(1)

    def _open_folder(self, folder: str, remember: bool = True) -> None:
        target = str(folder or "")
        if target == self._folder:
            return
        if remember:
            self._back_stack.append(self._folder)
            self._forward_stack.clear()
        self._folder = target
        self._render_folder()

    def _go_back(self) -> None:
        if not self._back_stack:
            return
        self._forward_stack.append(self._folder)
        self._folder = self._back_stack.pop()
        self._render_folder()

    def _go_forward(self) -> None:
        if not self._forward_stack:
            return
        self._back_stack.append(self._folder)
        self._folder = self._forward_stack.pop()
        self._render_folder()

    def _render_folder(self) -> None:
        self._render_path()
        while self.files_layout.count():
            item = self.files_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self._rows = []
        self._checks = []

        folders: dict[str, dict] = {}
        files: list[dict] = []
        for item in self._folder_files(self._folder):
            relative = str(item["path"])
            if self._folder:
                relative = relative[len(self._folder) + 1 :]
            parts = relative.split("/")
            if len(parts) > 1:
                child_path = (
                    f"{self._folder}/{parts[0]}" if self._folder else parts[0]
                )
                folder = folders.setdefault(
                    child_path,
                    {"path": child_path, "name": parts[0], "count": 0, "size": 0},
                )
                folder["count"] += 1
                folder["size"] += int(item.get("size") or 0)
            else:
                files.append({**item, "display_path": relative})

        for folder in sorted(folders.values(), key=lambda value: value["name"].lower()):
            row = self._make_row(
                "folder",
                folder["path"],
                folder["name"],
                f"{folder['count']} 个文件 · {human_size(folder['size'])}",
                FIF.FOLDER,
            )
            row.activated.connect(
                lambda data=folder: self._open_folder(str(data["path"]))
            )
            self.files_layout.addWidget(row)
        for file in sorted(files, key=lambda value: value["display_path"].lower()):
            path = str(file["path"])
            row = self._make_row(
                "file",
                path,
                str(file["display_path"]).rsplit("/", 1)[-1],
                human_size(int(file.get("size") or 0)),
                FIF.DOCUMENT,
            )
            self.files_layout.addWidget(row)
        if not folders and not files:
            self.files_layout.addWidget(CaptionLabel("此文件夹为空"))
        self.files_layout.addStretch(1)

        for row in self._rows:
            row.selection_rows = self._rows
        self._update_summary()

    def _make_row(
        self,
        kind: str,
        path: str,
        name: str,
        meta: str,
        icon: FIF,
    ) -> _ManifestRow:
        row = _ManifestRow()
        row.setMinimumHeight(46)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 4, 10, 4)
        layout.setSpacing(10)
        check = CheckBox()
        check.setFixedWidth(22)
        check.setTristate(kind == "folder")
        check.setCheckState(self._path_check_state(kind, path))
        check.stateChanged.connect(
            lambda state, row_kind=kind, row_path=path: self._on_check_changed(
                row_kind, row_path, state
            )
        )
        row.set_selection_box(check)
        layout.addWidget(check)
        icon_widget_ = icon_widget(icon, 20)
        icon_widget_.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        layout.addWidget(icon_widget_)
        name_label = StrongBodyLabel(name)
        name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(name_label, 1)
        meta_label = CaptionLabel(meta)
        meta_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(meta_label)
        self._rows.append(row)
        self._checks.append((kind, path, check))
        return row

    def _path_check_state(self, kind: str, path: str) -> Qt.CheckState:
        if kind == "file":
            return (
                Qt.CheckState.Checked
                if path in self._selected_paths
                else Qt.CheckState.Unchecked
            )
        files = self._folder_files(path)
        selected = sum(
            1 for item in files if str(item["path"]) in self._selected_paths
        )
        if files and selected == len(files):
            return Qt.CheckState.Checked
        if selected:
            return Qt.CheckState.PartiallyChecked
        return Qt.CheckState.Unchecked

    def _on_check_changed(self, kind: str, path: str, state: int) -> None:
        if self._updating:
            return
        checked = state == Qt.CheckState.Checked.value
        self._updating = True
        try:
            if kind == "folder":
                paths = {
                    str(item["path"])
                    for item in self._folder_files(path)
                }
            else:
                paths = {path}
            if checked:
                self._selected_paths.update(paths)
            else:
                self._selected_paths.difference_update(paths)
        finally:
            self._updating = False
        self._update_summary()

    def _on_select_all_changed(self, _state: int) -> None:
        if self._updating:
            return
        checked = self.select_all_box.checkState() != Qt.CheckState.Unchecked
        self._set_all(checked)

    def _set_all(self, checked: bool) -> None:
        self._updating = True
        try:
            if checked:
                self._selected_paths = {
                    str(item["path"]) for item in self._manifest_files()
                }
            else:
                self._selected_paths.clear()
            for kind, path, check in self._checks:
                check.setChecked(checked)
            self.select_all_box.setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )
        finally:
            self._updating = False
        self._update_summary()

    def _selected_files(self) -> list[dict]:
        return [
            {"path": str(item["path"]), "size": int(item.get("size") or 0)}
            for item in self._manifest_files()
            if str(item["path"]) in self._selected_paths
        ]

    def _update_summary(self) -> None:
        self._updating = True
        try:
            for kind, path, check in self._checks:
                check.setCheckState(self._path_check_state(kind, path))
            total = len(self._manifest_files())
            selected = len(self._selected_paths)
            self.select_all_box.setCheckState(
                Qt.CheckState.Checked
                if total and selected == total
                else Qt.CheckState.PartiallyChecked
                if selected
                else Qt.CheckState.Unchecked
            )
        finally:
            self._updating = False
        files = self._selected_files()
        size = sum(item["size"] for item in files)
        self.selection_label.setText(f"已选择 {len(files)} 个文件 · {human_size(size)}")
        if self._worker and self._worker.isRunning():
            return
        self.download_button.setEnabled(bool(files))

    def _choose_folder(self) -> None:
        current = self.target_edit.text().strip() or str(self.ctx.config.download_path)
        folder = QFileDialog.getExistingDirectory(self, "选择下载保存目录", current)
        if folder:
            self.target_edit.setText(folder)

    # ------------------------------------------------------------------
    def _start_download(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self.download_button.setText("正在取消...")
            self.status.setText("正在取消下载任务...")
            return

        files = self._selected_files()
        if not files:
            self.status.setText("请先勾选需要下载的文件")
            return
        target = Path(self.target_edit.text().strip() or self.ctx.config.download_path)
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            InfoBar.error("无法创建目录", str(exc), parent=self, position=InfoBarPosition.TOP)
            return

        try:
            jobs, skipped = self.job_factory(files)
        except Exception as exc:  # noqa: BLE001
            InfoBar.error("准备下载失败", str(exc), parent=self, position=InfoBarPosition.TOP)
            return
        if not jobs:
            InfoBar.error(
                "没有可下载的文件",
                "文件可能已被取消共享。",
                parent=self,
                position=InfoBarPosition.TOP,
            )
            return

        self.ctx.config.download_dir = str(target)
        self.ctx.config.save()
        self.progress.setValue(0)
        self.progress.show()
        self.close_button.setEnabled(False)
        self.download_button.setText("取消下载")
        self.select_all_button.setEnabled(False)
        self.clear_button.setEnabled(False)
        self.status.setText(
            f"正在下载 {len(jobs)} 个文件"
            + (f"（{len(skipped)} 个文件不可用）" if skipped else "")
        )

        self._worker = DownloadWorker(jobs, str(target), parent=self)
        self._worker.progress_changed.connect(self._on_progress)
        self._worker.file_completed.connect(
            lambda path: self.status.setText(f"已保存：{path}")
        )
        self._worker.completed.connect(self._on_completed)
        self._worker.start()

    def _on_progress(self, done: int, total: int, current: str) -> None:
        self.progress.setValue(int(done / max(1, total) * 100))
        if current:
            name = current if len(current) <= 60 else "..." + current[-57:]
            self.status.setText(f"{human_size(done)} / {human_size(total)} · {name}")

    def _on_completed(self, errors: list) -> None:
        self.progress.setValue(100)
        self.close_button.setEnabled(True)
        self.download_button.setText("下载选中文件")
        self.select_all_button.setEnabled(True)
        self.clear_button.setEnabled(True)
        if errors:
            self.status.setText(f"下载完成，但有 {len(errors)} 个文件失败。")
            InfoBar.error(
                "部分文件下载失败",
                errors[0],
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4200,
            )
        else:
            self.status.setText(f"下载完成，文件已保存到 {self.target_edit.text()}")
            InfoBar.success(
                "下载完成",
                "文件已保存到指定目录。",
                parent=self,
                position=InfoBarPosition.TOP,
            )
        self.download_completed.emit()

    def closeEvent(self, event) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self.status.setText("下载任务仍在退出，请稍候再关闭窗口。")
            event.ignore()
            return
        super().closeEvent(event)
