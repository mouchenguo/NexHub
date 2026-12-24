"""共享广场：Fluent 卡片网格与选择性下载。"""
from __future__ import annotations

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    FluentIcon as FIF,
    SearchLineEdit,
    StrongBodyLabel,
    isDarkTheme,
)

from ..file_utils import human_size, relative_time
from ..widgets.common import (
    EmptyState,
    icon_button,
    icon_widget,
    make_button,
    make_card,
)
from ..widgets.file_browser import FileBrowserDialog
from ..widgets.info_popup import ClickableCard, ShareInfoPopup
from ..workers import FunctionWorker
from .base import BasePage


class _SourceDot(QWidget):
    """7px 实心来源状态圆点（OSS 光学蓝 / 临时穿透翡翠绿）。"""

    def __init__(self, color: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._color = QColor(color)
        self.setFixedSize(10, 10)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        p.drawEllipse(QPointF(5.0, 5.0), 3.5, 3.5)


class SquarePage(BasePage):
    page_id = "square"
    title = "共享广场"
    subtitle = "浏览所有用户公开的共享资源，按需下载"

    _COL_OWNER = 124
    _COL_SIZE = 96
    _COL_SOURCE = 92
    _COL_ACTIONS = 148

    def __init__(self, ctx, parent=None):
        self._shares: list[dict] = []
        self.compact = str(getattr(ctx.config, "drive_density", "comfortable")) == "compact"
        self._worker: FunctionWorker | None = None
        self._manifest_worker: FunctionWorker | None = None
        super().__init__(ctx, parent)

    def build(self) -> None:
        toolbar, toolbar_layout = make_card(16, 10)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText("搜索共享或发布者")
        self.search.setFixedWidth(220)
        self.search.textChanged.connect(self._render)
        row.addWidget(self.search)

        self.type_filter = ComboBox()
        self.type_filter.addItems(["全部类型", "OSS 长期缓存", "临时穿透"])
        self.type_filter.setFixedWidth(140)
        self.type_filter.currentIndexChanged.connect(self._render)
        row.addWidget(self.type_filter)

        self.sort_combo = ComboBox()
        self.sort_combo.addItems(["最新发布", "名称 A-Z", "文件最多"])
        self.sort_combo.setFixedWidth(110)
        self.sort_combo.currentIndexChanged.connect(self._render)
        row.addWidget(self.sort_combo)

        row.addStretch(1)
        self.summary = CaptionLabel("正在载入共享...")
        row.addWidget(self.summary)
        row.addSpacing(4)
        row.addWidget(
            make_button("刷新", transparent=True, icon=FIF.SYNC, on_click=self.refresh)
        )
        toolbar_layout.addLayout(row)
        self.content_layout.addWidget(toolbar)

        self.table_card, table_layout = make_card(16, 10)
        table_layout.setSpacing(0)

        head_row = QHBoxLayout()
        head_row.setContentsMargins(12, 4, 12, 10)
        head_row.setSpacing(12)
        h_name = CaptionLabel("名称与简介")
        h_owner = CaptionLabel("发布者")
        h_owner.setFixedWidth(self._COL_OWNER)
        h_size = CaptionLabel("体积")
        h_size.setFixedWidth(self._COL_SIZE)
        h_size.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        h_source = CaptionLabel("来源")
        h_source.setFixedWidth(self._COL_SOURCE)
        h_actions = CaptionLabel("操作")
        h_actions.setFixedWidth(self._COL_ACTIONS)
        h_actions.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        head_row.addWidget(h_name, 1)
        head_row.addWidget(h_owner)
        head_row.addWidget(h_size)
        head_row.addWidget(h_source)
        head_row.addWidget(h_actions)
        table_layout.addLayout(head_row)

        self._head_line = QFrame()
        self._head_line.setFixedHeight(1)
        self._sync_divider_style()
        table_layout.addWidget(self._head_line)

        self.grid_host = QWidget()
        self.grid = QVBoxLayout(self.grid_host)
        self.grid.setContentsMargins(0, 4, 0, 0)
        self.grid.setSpacing(4)
        table_layout.addWidget(self.grid_host)
        self.content_layout.addWidget(self.table_card)

        self.empty = EmptyState(
            "暂无公开共享",
            "还没有成员发布共享，可在“我的网盘”上传文件并创建共享。",
            FIF.GLOBE,
            make_button(
                "前往我的网盘",
                primary=True,
                icon=FIF.ADD,
                on_click=lambda: self.ctx.navigate("my_shares"),
            ),
        )
        self.empty.hide()
        self.content_layout.addWidget(self.empty)
        self.content_layout.addStretch(1)
        self.ctx.theme.theme_changed.connect(lambda _t: self._sync_divider_style())

    def _sync_divider_style(self) -> None:
        color = "rgba(255,255,255,0.08)" if isDarkTheme() else "rgba(15,23,42,0.09)"
        self._head_line.setStyleSheet(f"background: {color}; border: none;")

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        wanted = str(getattr(self.ctx.config, "drive_density", "comfortable")) == "compact"
        if wanted != self.compact:
            self.compact = wanted
            self._render()

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        self._worker = FunctionWorker(self.ctx.shares.list_public_shares, parent=self)
        self._worker.succeeded.connect(self._on_loaded)
        self._worker.failed.connect(self._on_error)
        self._worker.start()

    def _on_loaded(self, shares: list[dict]) -> None:
        self._shares = [item for item in shares if item.get("status", "active") == "active"]
        self._render()

    def _on_error(self, message: str) -> None:
        self.summary.setText(f"共享广场加载失败：{message}")
        self.ctx.notify(f"共享广场加载失败：{message}", "error")

    def _render(self) -> None:
        clear_grid(self.grid)
        query = self.search.text().strip().lower()
        type_index = self.type_filter.currentIndex()
        items = []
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
            items.append(share)
        sort_index = self.sort_combo.currentIndex()
        if sort_index == 1:
            items.sort(key=lambda item: item.get("name", "").lower())
        elif sort_index == 2:
            items.sort(key=lambda item: item.get("file_count", 0), reverse=True)
        else:
            items.sort(key=lambda item: item.get("created_at") or "", reverse=True)

        self.summary.setText(f"共 {len(self._shares)} 个 · 显示 {len(items)} 个")
        if not items:
            if self._shares:
                self.table_card.show()
                self.empty.hide()
                no_match = CaptionLabel("没有符合条件的共享")
                no_match.setContentsMargins(12, 20, 12, 20)
                self.grid.addWidget(no_match)
            else:
                self.table_card.hide()
                self.empty.show()
            return
        self.table_card.show()
        self.empty.hide()
        self.grid.setSpacing(2 if self.compact else 4)
        for share in items:
            self.grid.addWidget(self._table_row(share))

    def _table_row(self, share: dict) -> QWidget:
        """定宽单表行：名称与简介 | 发布者 | 体积 | 来源状态点 | 复制 + 浏览下载。"""
        is_oss = share.get("storage_type") == "oss"
        row_host = ClickableCard()
        row_host.setBorderRadius(10)
        row_host.setFixedHeight(50 if self.compact else 60)
        row = QHBoxLayout(row_host)
        row.setContentsMargins(12, 6, 12, 6)
        row.setSpacing(12)

        # 名称与简介
        name_box = QHBoxLayout()
        name_box.setSpacing(10)
        icon = icon_widget(FIF.CLOUD if is_oss else FIF.SYNC, 18)
        icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        name_box.addWidget(icon)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        title = StrongBodyLabel(str(share.get("name") or "未命名共享"))
        title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(title)
        raw_desc = str(share.get("description") or "").strip()
        sub_text = (
            f"{raw_desc} · {share.get('file_count', 0)} 个文件"
            if raw_desc
            else f"{share.get('file_count', 0)} 个文件 · 下载 {share.get('downloads', 0)} 次 · {relative_time(share.get('created_at'))}"
        )
        desc = CaptionLabel(sub_text)
        desc.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(desc)
        name_box.addLayout(text_col, 1)
        row.addLayout(name_box, 1)

        # 发布者
        owner = CaptionLabel(str(share.get("owner_display") or share.get("owner") or "未知用户"))
        owner.setFixedWidth(self._COL_OWNER)
        owner.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        row.addWidget(owner)

        # 体积（右对齐）
        size_lbl = CaptionLabel(human_size(share.get("total_size", 0)))
        mono_font = QFont(size_lbl.font())
        mono_font.setPixelSize(12)
        size_lbl.setFont(mono_font)
        size_lbl.setFixedWidth(self._COL_SIZE)
        size_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        size_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        row.addWidget(size_lbl)

        # 来源（7px 状态点 + 简洁文字）
        source_host = QWidget()
        source_host.setFixedWidth(self._COL_SOURCE)
        source_host.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        source_layout = QHBoxLayout(source_host)
        source_layout.setContentsMargins(0, 0, 0, 0)
        source_layout.setSpacing(6)
        source_layout.addWidget(_SourceDot("#4f8cff" if is_oss else "#34d399"))
        source_lbl = CaptionLabel("OSS 缓存" if is_oss else "临时穿透")
        source_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        source_layout.addWidget(source_lbl)
        source_layout.addStretch(1)
        row.addWidget(source_host)

        # 操作区
        actions_host = QWidget()
        actions_host.setFixedWidth(self._COL_ACTIONS)
        actions = QHBoxLayout(actions_host)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        actions.addStretch(1)
        copy_button = icon_button(
            FIF.COPY,
            tooltip="复制链接" if self.ctx.shares.public_link(share) else "离线体验模式不生成公网链接",
            on_click=lambda _=False, s=share: self._copy_link(s),
        )
        copy_button.setEnabled(bool(self.ctx.shares.public_link(share)))
        actions.addWidget(copy_button)

        browse = make_button("浏览下载", primary=True, icon=FIF.FOLDER)
        browse.setMinimumWidth(98)
        browse.setFixedHeight(30)
        browse.clicked.connect(lambda _=False, s=share, b=browse: self._browse(s, b))
        actions.addWidget(browse)
        row.addWidget(actions_host)

        row_host.point_clicked.connect(
            lambda position, s=share, r=row_host, b=browse: self._show_info(
                s,
                r,
                b,
                position=position,
            )
        )
        row_host.double_clicked.connect(lambda s=share, b=browse: self._browse(s, b))
        return row_host

    def _show_info(
        self,
        share: dict,
        anchor: QWidget,
        browse_button: QWidget,
        *,
        position=None,
    ) -> None:
        if getattr(self, "_info_popup", None) is None:
            self._info_popup = ShareInfoPopup(self)
        self._info_popup.show_for(
            share,
            anchor,
            on_copy=lambda: self._copy_link(share),
            on_browse=lambda: self._browse(share, browse_button),
            public_link=self.ctx.shares.public_link(share),
            position=position,
        )

    # ------------------------------------------------------------------
    def _browse(self, share: dict, button) -> None:
        if self._manifest_worker and self._manifest_worker.isRunning():
            self.ctx.notify("正在加载其他共享，请稍候", "warning")
            return
        button.setEnabled(False)
        button.setText("加载中...")
        self._manifest_worker = FunctionWorker(self.ctx.shares.manifest, share, parent=self)
        self._manifest_worker.succeeded.connect(
            lambda manifest: self._open_browser(share, manifest, button)
        )
        self._manifest_worker.failed.connect(
            lambda message: self._manifest_failed(message, button)
        )
        self._manifest_worker.start()

    def _open_browser(self, share: dict, manifest: dict, button) -> None:
        try:
            button.setEnabled(True)
            button.setText("浏览下载")
        except RuntimeError:
            pass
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

    def _manifest_failed(self, message: str, button) -> None:
        try:
            button.setEnabled(True)
            button.setText("浏览下载")
        except RuntimeError:
            pass
        self.ctx.notify(f"无法打开共享：{message}", "error")

    def _copy_link(self, share: dict) -> None:
        link = self.ctx.shares.public_link(share)
        if not link:
            self.ctx.notify("离线体验模式没有公网链接", "warning")
            return
        QApplication.clipboard().setText(link)
        self.ctx.notify("共享链接已复制", "success")


def clear_grid(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget:
            widget.deleteLater()
