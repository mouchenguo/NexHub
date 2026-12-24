"""组网页面：EasyTier 虚拟局域网、成员邀请与虚拟 IP 远程桌面入口。"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import time
from typing import Any

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon as FIF,
    FluentStyleSheet,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    RoundMenu,
    SpinBox,
    StrongBodyLabel,
    SwitchButton,
    TitleLabel,
    isDarkTheme,
)

from ..services.easytier_service import (
    detect_local_lan_cidrs,
    runtime_telemetry,
    validate_lan_cidr,
    virtual_nic_counters,
)
from ..services.rdp_service import RdpError
from ..widgets.common import (
    Banner,
    EmptyState,
    accent_icon_badge,
    ask_confirm,
    clear_layout,
    form_field,
    icon_button,
    make_button,
    status_pill,
)
from ..widgets.surface import (
    GlassDialog,
    InsetSurface,
    SurfaceCard,
    current_surface_mode,
    paint_liquid_glass_button,
)
from ..workers import FunctionWorker
from .base import BasePage


def _local_time(value: Any) -> str:
    """把服务端 UTC ISO 时间转换为本机可读时间。"""
    text = str(value or "").strip()
    if not text:
        return "-"
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return text


def _selectable(label):
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _show_error(parent: QWidget, title: str, message: Any) -> None:
    InfoBar.error(
        title,
        str(message),
        parent=parent,
        position=InfoBarPosition.TOP_RIGHT,
        duration=6000,
    )


def _fmt_bytes(num: int) -> str:
    value = float(max(0, int(num)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return "0 B"


def _fmt_rate(bps: float) -> str:
    value = max(0.0, float(bps))
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if value < 1024.0 or unit == "GB/s":
            return f"{value:.0f} {unit}" if unit == "B/s" else f"{value:.1f} {unit}"
        value /= 1024.0
    return "0 B/s"


_MONO_FONT = '"Microsoft YaHei UI", "Segoe UI", sans-serif'


def _mono_style(color: str = "", size_px: int = 13, weight: int | None = None) -> str:
    parts = [f"font-family: {_MONO_FONT};", f"font-size: {size_px}px;"]
    if color:
        parts.append(f"color: {color};")
    if weight is not None:
        parts.append(f"font-weight: {weight};")
    return " ".join(parts)


class _StatusDot(QWidget):
    """简洁圆点状态指示器（可选柔和外光晕）。"""

    def __init__(self, size: int = 9, color: str = "#64748b", glow: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._size = size
        self._color = QColor(color)
        self._glow = glow
        box = size + 8 if glow else size + 2
        self.setFixedSize(box, box)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_state(self, color: str, glow: bool = False) -> None:
        self._color = QColor(color)
        self._glow = glow
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        r = self._size / 2.0
        if self._glow:
            halo = QColor(self._color)
            halo.setAlpha(46)
            p.setBrush(halo)
            p.drawEllipse(QPointF(cx, cy), r + 3.5, r + 3.5)
        p.setBrush(self._color)
        p.drawEllipse(QPointF(cx, cy), r, r)


class _PowerToggleButton(QAbstractButton):
    """方向一核心大号电源式一键连接/断开开关（56×56 圆角）。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._connected = False
        self._hovered = False
        self._mouse_pos: QPointF | None = None
        self.setFixedSize(56, 56)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_connected(self, connected: bool) -> None:
        self._connected = bool(connected)
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self._mouse_pos = event.position()
        self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._mouse_pos = None
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        rect = QRectF(0.0, 0.0, float(self.width()), float(self.height()))

        if current_surface_mode() == "liquid_glass":
            if not self.isEnabled():
                body = paint_liquid_glass_button(
                    p, rect, variant="secondary", radius=16.0, enabled=False, dark=dark
                )
                fg = QColor("#64748b")
            elif self._connected:
                body = paint_liquid_glass_button(
                    p,
                    rect,
                    variant="tinted",
                    tint=QColor("#10b981"),
                    radius=16.0,
                    hovered=self._hovered,
                    pressed=self.isDown(),
                    mouse_pos=self._mouse_pos,
                    dark=dark,
                )
                fg = QColor("#ffffff") if not dark else QColor("#6ee7b7")
            else:
                body = paint_liquid_glass_button(
                    p,
                    rect,
                    variant="primary",
                    radius=16.0,
                    hovered=self._hovered,
                    pressed=self.isDown(),
                    mouse_pos=self._mouse_pos,
                    dark=dark,
                )
                fg = QColor("#ffffff")
            cx, cy = body.center().x(), body.center().y()
        else:
            inner = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
            if not self.isEnabled():
                bg, border, fg = QColor(148, 163, 184, 30), QColor(148, 163, 184, 52), QColor("#64748b")
            elif self._connected:
                bg = QColor(52, 211, 153, 44 if self._hovered else 30)
                border, fg = QColor(52, 211, 153, 140), QColor("#34d399" if dark else "#059669")
            else:
                bg = QColor("#6098ff" if self._hovered else "#4f8cff")
                border, fg = QColor(79, 140, 255, 160), QColor("#ffffff")
            p.setBrush(bg)
            p.setPen(QPen(border, 1.2))
            p.drawRoundedRect(inner, 15.0, 15.0)
            cx, cy = self.width() / 2.0, self.height() / 2.0

        # 绘制清晰电源矢量图标（短竖线 + 开口圆弧）
        pen = QPen(fg, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(cx, cy - 10.5), QPointF(cx, cy - 1.5))
        arc_rect = QRectF(cx - 9.0, cy - 8.5, 18.0, 18.0)
        p.drawArc(arc_rect, 130 * 16, 280 * 16)


class _TrafficSparkline(QWidget):
    """实时双轨流量示波图（青蓝下行填充 / 淡紫上行折线），静止零开销。"""

    MAX_POINTS = 40

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._rx: deque[float] = deque([0.0] * self.MAX_POINTS, maxlen=self.MAX_POINTS)
        self._tx: deque[float] = deque([0.0] * self.MAX_POINTS, maxlen=self.MAX_POINTS)
        self.setMinimumSize(240, 108)
        self.setFixedHeight(108)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def push(self, rx_bps: float, tx_bps: float) -> None:
        self._rx.append(max(0.0, float(rx_bps)))
        self._tx.append(max(0.0, float(tx_bps)))
        self.update()

    def peak_bps(self) -> float:
        return max(max(self._rx), max(self._tx), 16 * 1024.0) * 1.15

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        w, h = self.width(), self.height()
        if w < 24 or h < 24:
            return
        dark = isDarkTheme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        bg = QColor(11, 17, 30, 148) if dark else QColor(15, 23, 42, 10)
        border = QColor(255, 255, 255, 18) if dark else QColor(15, 23, 42, 22)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, 11.0, 11.0)

        pad_x, pad_top, pad_bot = 10.0, 10.0, 8.0
        plot_w = max(10.0, w - pad_x * 2)
        plot_h = max(10.0, h - pad_top - pad_bot)

        grid_c = QColor(255, 255, 255, 16) if dark else QColor(15, 23, 42, 16)
        painter.setPen(QPen(grid_c, 1.0, Qt.PenStyle.DashLine))
        for frac in (0.33, 0.66):
            gy = pad_top + plot_h * frac
            painter.drawLine(QPointF(pad_x, gy), QPointF(w - pad_x, gy))

        peak = self.peak_bps()

        def _build_path(series: deque[float]) -> tuple[QPainterPath, QPainterPath]:
            line = QPainterPath()
            fill = QPainterPath()
            n = len(series)
            step = plot_w / max(1, n - 1)
            base_y = pad_top + plot_h
            for i, val in enumerate(series):
                x = pad_x + i * step
                y = base_y - min(1.0, val / peak) * plot_h
                if i == 0:
                    line.moveTo(x, y)
                    fill.moveTo(x, base_y)
                    fill.lineTo(x, y)
                else:
                    line.lineTo(x, y)
                    fill.lineTo(x, y)
            fill.lineTo(pad_x + (n - 1) * step, base_y)
            fill.closeSubpath()
            return line, fill

        rx_line, rx_fill = _build_path(self._rx)
        rx_grad = QLinearGradient(0, pad_top, 0, pad_top + plot_h)
        rx_grad.setColorAt(0.0, QColor(56, 189, 248, 62 if dark else 48))
        rx_grad.setColorAt(1.0, QColor(56, 189, 248, 0))
        painter.fillPath(rx_fill, rx_grad)
        painter.setPen(QPen(QColor("#38bdf8"), 2.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(rx_line)

        tx_line, _ = _build_path(self._tx)
        painter.setPen(QPen(QColor("#a78bfa"), 1.6))
        painter.drawPath(tx_line)


class _PowerConsoleCard(SurfaceCard):
    """方向一左侧主控台（40%）：电源式一键开关 + 本机身份卡 + 链路直连摘要。"""

    def __init__(self, on_power, on_copy_ip, on_reconnect, parent: QWidget | None = None):
        super().__init__(parent, radius=16)
        self.setMinimumWidth(330)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(14)

        top = QHBoxLayout()
        top.setSpacing(12)
        state_col = QVBoxLayout()
        state_col.setSpacing(4)

        headline = QHBoxLayout()
        headline.setSpacing(6)
        self.live_dot = _StatusDot(9, "#64748b", glow=False, parent=self)
        self.state_title = StrongBodyLabel("组网未连接")
        st_font = QFont(self.state_title.font())
        st_font.setPixelSize(17)
        st_font.setWeight(QFont.Weight.DemiBold)
        self.state_title.setFont(st_font)
        headline.addWidget(self.live_dot)
        headline.addWidget(self.state_title)
        headline.addStretch(1)
        state_col.addLayout(headline)

        self.state_sub = CaptionLabel("点击右侧开关一键启用虚拟局域网，自动建立加密直连")
        self.state_sub.setWordWrap(True)
        state_col.addWidget(self.state_sub)
        top.addLayout(state_col, 1)

        self.power_btn = _PowerToggleButton(self)
        self.power_btn.setToolTip("一键连接 / 断开组网")
        self.power_btn.clicked.connect(on_power)
        top.addWidget(self.power_btn, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)

        # 本机身份嵌槽
        identity = InsetSurface(11, self)
        id_row = QHBoxLayout(identity)
        id_row.setContentsMargins(14, 10, 12, 10)
        id_row.setSpacing(10)
        id_text = QVBoxLayout()
        id_text.setSpacing(2)
        self.self_name_label = StrongBodyLabel("本机 · -")
        self.self_ip_label = _selectable(CaptionLabel("-"))
        self.self_ip_label.setStyleSheet(_mono_style("#38bdf8", 13))
        id_text.addWidget(self.self_name_label)
        id_text.addWidget(self.self_ip_label)
        id_row.addLayout(id_text, 1)

        self.copy_ip_btn = make_button("复制 IP", on_click=on_copy_ip)
        self.copy_ip_btn.setFixedHeight(30)
        id_row.addWidget(self.copy_ip_btn)
        layout.addWidget(identity)

        # 底部链路摘要行
        meta = QHBoxLayout()
        meta.setSpacing(10)
        self.route_label = CaptionLabel("已断开")
        self.lat_label = CaptionLabel("延迟 -")
        self.lat_label.setStyleSheet(_mono_style("", 12))
        self.reconnect_btn = make_button("重连", on_click=on_reconnect, tooltip="重新拉取密钥并刷新本机连接")
        self.reconnect_btn.setFixedHeight(28)
        meta.addWidget(self.route_label)
        meta.addStretch(1)
        meta.addWidget(self.lat_label)
        meta.addWidget(self.reconnect_btn)
        layout.addLayout(meta)

    def update_console(
        self,
        *,
        connected: bool,
        disabled: bool,
        not_joined: bool,
        device_name: str,
        virtual_ip: str,
        link_mode: str = "idle",
        lat_ms: float | None = None,
    ) -> None:
        dark = isDarkTheme()
        ok_color = "#34d399" if dark else "#059669"
        accent_color = "#60a5fa" if dark else "#2563eb"
        muted_color = "#64748b"
        warn_color = "#d29922"

        self.self_name_label.setText(f"本机 · {device_name or '当前设备'}")
        self.self_ip_label.setText(virtual_ip or "未分配虚拟 IP")
        self.self_ip_label.setStyleSheet(_mono_style("#38bdf8" if dark else "#0284c7", 13))
        self.copy_ip_btn.setEnabled(bool(virtual_ip))

        if disabled:
            self.live_dot.set_state(warn_color, glow=False)
            self.state_title.setText("本机已停用")
            self.state_sub.setText("此设备已被网络所有者停用，请联系所有者重新启用。")
            self.power_btn.setEnabled(False)
            self.power_btn.set_connected(False)
            self.route_label.setText("设备停用")
            self.route_label.setStyleSheet(f"color: {warn_color}; font-weight: 600;")
            self.lat_label.setText("延迟 -")
            self.reconnect_btn.setVisible(False)
            return

        if not_joined:
            self.live_dot.set_state(warn_color, glow=False)
            self.state_title.setText("本机未加入")
            self.state_sub.setText("请点击右上角「加入」，使用该组网的邀请码绑定当前设备。")
            self.power_btn.setEnabled(False)
            self.power_btn.set_connected(False)
            self.route_label.setText("未绑定设备")
            self.route_label.setStyleSheet(f"color: {warn_color}; font-weight: 600;")
            self.lat_label.setText("延迟 -")
            self.reconnect_btn.setVisible(False)
            return

        self.power_btn.setEnabled(True)
        self.power_btn.set_connected(connected)
        self.reconnect_btn.setVisible(connected)

        if connected:
            self.live_dot.set_state(ok_color, glow=True)
            self.state_title.setText("已直连组网" if link_mode == "p2p" else "已连接组网")
            self.state_sub.setText("本机与在线设备已互通，随时可发起远程桌面")
            self.power_btn.setToolTip("点击断开当前组网")
            if link_mode == "p2p":
                self.route_label.setText("P2P 直连")
                self.route_label.setStyleSheet(f"color: {ok_color}; font-weight: 600;")
            elif link_mode == "relay":
                self.route_label.setText("中继转发")
                self.route_label.setStyleSheet(f"color: {accent_color}; font-weight: 600;")
            else:
                self.route_label.setText("链路已就绪")
                self.route_label.setStyleSheet(f"color: {ok_color}; font-weight: 600;")
            self.lat_label.setText(f"延迟 {lat_ms} ms" if lat_ms is not None else "延迟 -")
        else:
            self.live_dot.set_state(muted_color, glow=False)
            self.state_title.setText("组网未连接")
            self.state_sub.setText("点击右侧开关一键启用虚拟局域网，自动建立加密直连")
            self.power_btn.setToolTip("一键连接当前组网（首次将自动安装 EasyTier 服务）")
            self.route_label.setText("已断开")
            self.route_label.setStyleSheet(f"color: {muted_color};")
            self.lat_label.setText("延迟 -")


class _TrafficScopeCard(SurfaceCard):
    """方向一右侧实时流量示波器（60%）：双轨速率大数字 + 108px 高挑示波图。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, radius=16)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(16)

        def _speed_col(title: str, color: str) -> tuple[QVBoxLayout, StrongBodyLabel, CaptionLabel]:
            col = QVBoxLayout()
            col.setSpacing(2)
            lbl_row = QHBoxLayout()
            lbl_row.setSpacing(6)
            dot = _StatusDot(8, color, glow=False, parent=self)
            lbl_row.addWidget(dot)
            lbl_row.addWidget(CaptionLabel(title))
            lbl_row.addStretch(1)
            val = StrongBodyLabel("0 B/s")
            val.setStyleSheet(_mono_style(color, 20, 600))
            total = CaptionLabel("累计 0 B")
            total.setStyleSheet(_mono_style("", 11))
            col.addLayout(lbl_row)
            col.addWidget(val)
            col.addWidget(total)
            return col, val, total

        rx_col, self.rx_rate_label, self.rx_total_label = _speed_col("下行速率", "#38bdf8")
        tx_col, self.tx_rate_label, self.tx_total_label = _speed_col("上行速率", "#a78bfa")
        head.addLayout(rx_col)
        head.addSpacing(12)
        head.addLayout(tx_col)
        head.addStretch(1)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(4)
        meta_col.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        self.scale_label = CaptionLabel("量程 18.4 KB/s · 实时 2s")
        self.scale_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.scale_label.setStyleSheet(_mono_style("", 11))
        self.nic_label = CaptionLabel("虚拟网卡待机")
        self.nic_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        meta_col.addWidget(self.scale_label)
        meta_col.addWidget(self.nic_label)
        head.addLayout(meta_col)
        layout.addLayout(head)

        self.sparkline = _TrafficSparkline(self)
        layout.addWidget(self.sparkline)
        self._apply_speed_styles()

    def _apply_speed_styles(self) -> None:
        dark = isDarkTheme()
        rx_c = "#38bdf8" if dark else "#0284c7"
        tx_c = "#a78bfa" if dark else "#7c3aed"
        self.rx_rate_label.setStyleSheet(f"StrongBodyLabel {{ {_mono_style(rx_c, 21, 600)} }}")
        self.tx_rate_label.setStyleSheet(f"StrongBodyLabel {{ {_mono_style(tx_c, 21, 600)} }}")

    def update_traffic(
        self,
        *,
        rx_bps: float,
        tx_bps: float,
        rx_total: int,
        tx_total: int,
        peer_count: int,
        nic_name: str,
        running: bool,
    ) -> None:
        self._apply_speed_styles()
        self.sparkline.push(rx_bps, tx_bps)
        self.rx_rate_label.setText(_fmt_rate(rx_bps))
        self.tx_rate_label.setText(_fmt_rate(tx_bps))
        self.rx_total_label.setText(f"累计 {_fmt_bytes(rx_total)}")
        self.tx_total_label.setText(f"累计 {_fmt_bytes(tx_total)}")
        self.scale_label.setText(f"量程 {_fmt_rate(self.sparkline.peak_bps())} · 实时 2s")
        if running and nic_name:
            self.nic_label.setText(f"实时曲线 · 在线对端 {peer_count} 台")
            self.nic_label.setToolTip(f"虚拟网卡：{nic_name}")
        elif running:
            self.nic_label.setText("实时曲线 · 虚拟网卡已就绪")
            self.nic_label.setToolTip("")
        else:
            self.nic_label.setText("虚拟网卡待机")
            self.nic_label.setToolTip("")


class MeshCreateDialog(GlassDialog):
    """创建组网：服务端自动分配 10.126.x.x/24 私有网段。"""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.created: dict[str, Any] | None = None
        self._worker: FunctionWorker | None = None
        FluentStyleSheet.DIALOG.apply(self)
        self.setWindowTitle("NexHub · 创建组网")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(480)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        layout.addWidget(TitleLabel("创建 EasyTier 组网"))
        hint = BodyLabel("创建一个私有虚拟局域网。创建后你会成为网络所有者，可生成邀请码邀请成员加入。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addSpacing(4)

        self.name_edit = LineEdit()
        self.name_edit.setPlaceholderText("例如：研发部、家里到公司")
        self.name_edit.setMaxLength(40)
        self.name_edit.returnPressed.connect(self._submit)
        layout.addLayout(form_field("组网名称", self.name_edit, "1-40 个字符；成员会在列表中看到这个名称。"))

        self.note = CaptionLabel("")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        layout.addStretch(1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(make_button("取消", on_click=self.reject))
        self.save_button = make_button(
            "创建组网", primary=True, icon=FIF.ADD, on_click=self._submit
        )
        footer.addWidget(self.save_button)
        layout.addLayout(footer)

    def _submit(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        name = self.name_edit.text().strip()
        if not name:
            self.note.setText("请输入组网名称")
            return
        if len(name) > 40:
            self.note.setText("组网名称不能超过 40 个字符")
            return
        self.note.setText("")
        self.save_button.setEnabled(False)
        self.save_button.setText("创建中...")
        self._worker = FunctionWorker(self.ctx.mesh.create_network, name, parent=self)
        self._worker.succeeded.connect(self._on_created)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_created(self, result: Any) -> None:
        if isinstance(result, dict):
            network = result.get("network")
            self.created = network if isinstance(network, dict) else result
        self.accept()

    def _on_failed(self, message: str) -> None:
        self.save_button.setEnabled(True)
        self.save_button.setText("创建组网")
        self.note.setText(f"创建失败：{message}")


class MeshJoinDialog(GlassDialog):
    """输入邀请码，把当前设备加入已有组网。"""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.joined: dict[str, Any] | None = None
        self._worker: FunctionWorker | None = None
        FluentStyleSheet.DIALOG.apply(self)
        self.setWindowTitle("NexHub · 加入组网")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(480)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        layout.addWidget(TitleLabel("加入 EasyTier 组网"))
        hint = BodyLabel("输入网络所有者分享的邀请码。加入成功后，本机会自动获得该组网内的虚拟 IP。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addSpacing(4)

        self.code_edit = LineEdit()
        self.code_edit.setPlaceholderText("例如 NH-ABCD-EFGH-IJKL")
        self.code_edit.setMaxLength(64)
        self.code_edit.returnPressed.connect(self._submit)
        layout.addLayout(form_field("邀请码", self.code_edit, "不区分大小写；可包含空格或短横线。"))

        self.note = CaptionLabel("")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        layout.addStretch(1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(make_button("取消", on_click=self.reject))
        self.save_button = make_button(
            "加入组网", primary=True, icon=FIF.LINK, on_click=self._submit
        )
        footer.addWidget(self.save_button)
        layout.addLayout(footer)

    def _submit(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        raw = self.code_edit.text().strip()
        normalized = "".join(ch for ch in raw.upper() if ch.isalnum())
        if len(normalized) < 8:
            self.note.setText("请输入完整的邀请码")
            return
        self.note.setText("")
        self.save_button.setEnabled(False)
        self.save_button.setText("正在加入...")
        self._worker = FunctionWorker(self.ctx.mesh.accept_invite, raw, parent=self)
        self._worker.succeeded.connect(self._on_joined)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_joined(self, result: Any) -> None:
        self.joined = result if isinstance(result, dict) else {}
        self.accept()

    def _on_failed(self, message: str) -> None:
        self.save_button.setEnabled(True)
        self.save_button.setText("加入组网")
        self.note.setText(f"加入失败：{message}")


class MeshConnectDialog(GlassDialog):
    """选择或自定义要共享的本机局域网段（优先提供自动识别的一键选项）。"""

    def __init__(
        self,
        ctx,
        network: dict[str, Any],
        parent: QWidget | None = None,
        candidates: list[dict[str, str]] | None = None,
    ):
        super().__init__(parent)
        self.ctx = ctx
        self.network = network
        self._candidates = candidates if candidates is not None else detect_local_lan_cidrs()
        self._worker: FunctionWorker | None = None
        FluentStyleSheet.DIALOG.apply(self)
        self.setWindowTitle("NexHub · 共享本机局域网")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(500)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        layout.addWidget(TitleLabel(f"共享本机局域网 ·「{self.network.get('name', '组网')}」"))
        hint = BodyLabel(
            "开启后，组网成员可直接访问你当前路由器/Wi-Fi 下的其他设备（如打印机、NAS、内网服务器）。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        if self._candidates:
            layout.addSpacing(2)
            layout.addWidget(CaptionLabel("检测到本机局域网（点击即可一键启用，无需手填）："))
            for cand in self._candidates:
                label = f"一键共享 {cand['iface']}（{cand['cidr']}）"
                layout.addWidget(
                    make_button(
                        label,
                        primary=True,
                        icon=FIF.WIFI,
                        on_click=lambda _c=False, cidr=cand["cidr"]: self._apply_cidr(cidr),
                    )
                )

        layout.addSpacing(4)
        self.lan_edit = LineEdit()
        self.lan_edit.setText(str(self.network.get("lan_cidr") or ""))
        self.lan_edit.setPlaceholderText("自动识别失败时可手动填写，例如 192.168.1.0/24")
        self.lan_edit.returnPressed.connect(self._submit)
        layout.addLayout(
            form_field(
                "自定义网段（高级，留空则关闭共享）",
                self.lan_edit,
                "普通用户直接点上方一键按钮即可，无需了解 /24 格式。",
            )
        )

        self.note = CaptionLabel("保存后将短暂重连 EasyTier 服务使局域网共享生效。")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        layout.addStretch(1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(make_button("取消", on_click=self.reject))
        self.connect_button = make_button(
            "保存并应用", primary=not self._candidates, icon=FIF.ACCEPT, on_click=self._submit
        )
        footer.addWidget(self.connect_button)
        layout.addLayout(footer)

    def _apply_cidr(self, cidr: str) -> None:
        self.lan_edit.setText(cidr)
        self._submit()

    def _own_member(self) -> dict[str, Any] | None:
        members = self.network.get("members") or []
        for member in members:
            if member.get("device_id") == self.ctx.mesh.device_id:
                return member
        return None

    def _submit(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        try:
            lan = validate_lan_cidr(self.lan_edit.text())
        except ValueError as exc:
            self.note.setText(f"局域网共享设置无效：{exc}")
            return
        self.note.setText("正在更新 EasyTier 组网配置，请稍候...")
        self.connect_button.setEnabled(False)
        self.connect_button.setText("应用中...")
        self._worker = FunctionWorker(
            self.ctx.mesh.connect, int(self.network["id"]), lan, parent=self
        )
        self._worker.succeeded.connect(lambda _result: self.accept())
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_failed(self, message: str) -> None:
        self.connect_button.setEnabled(True)
        self.connect_button.setText("保存并应用")
        hint = ""
        if "HTTPS" in message and (self.ctx.config.server_url or "").lower().startswith(
            "http://"
        ):
            hint = "\n请将登录页或设置中的服务器地址改为 HTTPS 地址后重试。"
        self.note.setText(f"设置失败：{message}{hint}")


class MeshInviteDialog(GlassDialog):
    """生成一次性/限次邀请码并管理已有邀请。"""

    EXPIRY_OPTIONS = (("1 小时", 1), ("24 小时", 24), ("7 天", 168))

    def __init__(self, ctx, network: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.network = network
        self._worker: FunctionWorker | None = None
        self._list_worker: FunctionWorker | None = None
        self._revoke_worker: FunctionWorker | None = None
        self._invites_seq = 0
        self._generated_code = ""
        FluentStyleSheet.DIALOG.apply(self)
        self.setWindowTitle("NexHub · 邀请成员")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(540)
        self._build()
        self._load_invites()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        layout.addWidget(TitleLabel(f"邀请成员加入「{self.network.get('name', '组网')}」"))
        hint = BodyLabel("把邀请码发给对方，对方在「组网」页面点击「加入组网」输入即可。邀请码只在生成时完整显示。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addSpacing(2)

        options = QHBoxLayout()
        options.setSpacing(12)
        self.expiry_combo = ComboBox()
        self.expiry_combo.addItems([label for label, _hours in self.EXPIRY_OPTIONS])
        self.expiry_combo.setCurrentIndex(1)
        options.addLayout(form_field("有效期", self.expiry_combo), 1)

        self.uses_spin = SpinBox()
        self.uses_spin.setRange(1, 20)
        self.uses_spin.setValue(1)
        options.addLayout(form_field("可使用次数", self.uses_spin), 1)
        layout.addLayout(options)

        generate_row = QHBoxLayout()
        generate_row.addStretch(1)
        self.generate_button = make_button(
            "生成邀请码", primary=True, icon=FIF.ADD, on_click=self._create
        )
        generate_row.addWidget(self.generate_button)
        layout.addLayout(generate_row)

        code_row = QHBoxLayout()
        code_row.setSpacing(8)
        self.code_edit = LineEdit()
        self.code_edit.setReadOnly(True)
        self.code_edit.setPlaceholderText("生成后在此显示完整邀请码")
        code_row.addWidget(self.code_edit, 1)
        self.copy_button = make_button(
            "复制", icon=FIF.COPY, on_click=self._copy_code
        )
        self.copy_button.setEnabled(False)
        code_row.addWidget(self.copy_button)
        layout.addLayout(code_row)

        self.note = CaptionLabel("")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)

        layout.addSpacing(4)
        layout.addWidget(StrongBodyLabel("已有邀请"))
        self.invites_scroll = QScrollArea()
        self.invites_scroll.setWidgetResizable(True)
        self.invites_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.invites_scroll.setMaximumHeight(190)
        self.invites_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        self.invites_host = QWidget()
        self.invites_layout = QVBoxLayout(self.invites_host)
        self.invites_layout.setContentsMargins(0, 0, 0, 0)
        self.invites_layout.setSpacing(4)
        self.invites_layout.addWidget(CaptionLabel("正在读取邀请..."))
        self.invites_layout.addStretch(1)
        self.invites_scroll.setWidget(self.invites_host)
        layout.addWidget(self.invites_scroll)

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(make_button("关闭", on_click=self.accept))
        layout.addLayout(footer)

    def _create(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        index = self.expiry_combo.currentIndex()
        hours = self.EXPIRY_OPTIONS[index][1] if 0 <= index < len(self.EXPIRY_OPTIONS) else 24
        max_uses = int(self.uses_spin.value())
        self.generate_button.setEnabled(False)
        self.generate_button.setText("生成中...")
        self.note.setText("")
        self._worker = FunctionWorker(
            self.ctx.mesh.create_invite,
            int(self.network["id"]),
            hours,
            max_uses,
            parent=self,
        )
        self._worker.succeeded.connect(self._on_created)
        self._worker.failed.connect(self._on_create_failed)
        self._worker.start()

    def _on_created(self, result: Any) -> None:
        self.generate_button.setEnabled(True)
        self.generate_button.setText("生成邀请码")
        code = str(result.get("code") or "") if isinstance(result, dict) else ""
        self._generated_code = code
        self.code_edit.setText(code)
        self.copy_button.setEnabled(bool(code))
        if code:
            self.ctx.notify("邀请码已生成", "success")
        self._load_invites()

    def _on_create_failed(self, message: str) -> None:
        self.generate_button.setEnabled(True)
        self.generate_button.setText("生成邀请码")
        self.note.setText(f"生成失败：{message}")

    def _copy_code(self) -> None:
        code = self._generated_code.strip()
        if not code:
            return
        QApplication.clipboard().setText(code)
        self.ctx.notify("邀请码已复制到剪贴板", "success")

    def _load_invites(self) -> None:
        self._invites_seq += 1
        seq = self._invites_seq
        worker = FunctionWorker(self.ctx.mesh.list_invites, int(self.network["id"]), parent=self)
        worker.succeeded.connect(lambda data, token=seq: self._on_invites_loaded(data, token))
        worker.failed.connect(lambda message, token=seq: self._on_invites_failed(message, token))
        self._list_worker = worker
        worker.start()

    def _clear_invites(self, placeholder: str) -> None:
        clear_layout(self.invites_layout)
        text = CaptionLabel(placeholder)
        text.setWordWrap(True)
        self.invites_layout.addWidget(text)
        self.invites_layout.addStretch(1)

    def _on_invites_loaded(self, data: Any, seq: int) -> None:
        if seq != self._invites_seq:
            return
        items = data.get("items") if isinstance(data, dict) else None
        items = items if isinstance(items, list) else []
        if not items:
            self._clear_invites("暂无邀请")
            return
        clear_layout(self.invites_layout)
        for item in items:
            try:
                invite_id = int(item["id"])
            except (KeyError, TypeError, ValueError):
                continue
            used = int(item.get("used_count") or 0)
            maximum = int(item.get("max_uses") or 1)
            active = bool(item.get("active"))
            if active:
                pill = status_pill("有效", FIF.ACCEPT, "success")
            elif item.get("revoked"):
                pill = status_pill("已撤销")
            elif used >= maximum:
                pill = status_pill("已用完")
            else:
                pill = status_pill("已过期")
            text = (
                f"#{invite_id} · 已使用 {used}/{maximum} · "
                f"有效至 {_local_time(item.get('expires_at'))}"
            )
            row = QHBoxLayout()
            row.setSpacing(6)
            label = _selectable(CaptionLabel(text))
            label.setWordWrap(True)
            row.addWidget(label, 1)
            row.addWidget(pill)
            if active:
                row.addWidget(
                    icon_button(
                        FIF.DELETE,
                        tooltip="撤销这条邀请",
                        on_click=lambda _checked=False, inv_id=invite_id: self._revoke(inv_id),
                    )
                )
            self.invites_layout.addLayout(row)
        self.invites_layout.addStretch(1)

    def _on_invites_failed(self, message: str, seq: int) -> None:
        if seq != self._invites_seq:
            return
        self._clear_invites(f"邀请列表读取失败：{message}")

    def _revoke(self, invite_id: int) -> None:
        if self._revoke_worker and self._revoke_worker.isRunning():
            return
        if not ask_confirm(
            self,
            "撤销邀请",
            "撤销后这条邀请码将立即失效，已加入的成员不会受影响。",
        ):
            return
        self._revoke_worker = FunctionWorker(self.ctx.mesh.revoke_invite, invite_id, parent=self)
        self._revoke_worker.succeeded.connect(lambda _result: self._on_revoked())
        self._revoke_worker.failed.connect(
            lambda message: _show_error(self, "撤销失败", message)
        )
        self._revoke_worker.start()

    def _on_revoked(self) -> None:
        self.ctx.notify("邀请已撤销", "success")
        self._load_invites()


class MeshRenameMemberDialog(GlassDialog):
    """网络所有者重命名成员设备。"""

    def __init__(
        self,
        ctx,
        network_id: int,
        member: dict[str, Any],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.ctx = ctx
        self.network_id = network_id
        self.member = member
        self.renamed = False
        self._worker: FunctionWorker | None = None
        FluentStyleSheet.DIALOG.apply(self)
        self.setWindowTitle("NexHub · 重命名成员设备")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(460)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        layout.addWidget(TitleLabel("重命名成员设备"))
        hint = BodyLabel("设备名称只用于成员列表展示，不会改变对方的虚拟 IP 或真实主机名。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addSpacing(4)

        self.name_edit = LineEdit()
        self.name_edit.setText(str(self.member.get("device_name") or ""))
        self.name_edit.setMaxLength(80)
        self.name_edit.returnPressed.connect(self._submit)
        layout.addLayout(form_field("设备名称", self.name_edit, "1-80 个字符。"))
        self.note = CaptionLabel("")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        layout.addStretch(1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(make_button("取消", on_click=self.reject))
        self.save_button = make_button(
            "保存", primary=True, icon=FIF.SAVE, on_click=self._submit
        )
        footer.addWidget(self.save_button)
        layout.addLayout(footer)

    def _submit(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        name = self.name_edit.text().strip()
        if not name:
            self.note.setText("请输入设备名称")
            return
        if len(name) > 80:
            self.note.setText("设备名称不能超过 80 个字符")
            return
        self.note.setText("")
        self.save_button.setEnabled(False)
        self.save_button.setText("保存中...")
        try:
            member_id = int(self.member["id"])
        except (KeyError, TypeError, ValueError):
            self.note.setText("成员信息无效，请刷新页面后重试")
            self.save_button.setEnabled(True)
            self.save_button.setText("保存")
            return
        self._worker = FunctionWorker(
            self.ctx.mesh.rename_member, self.network_id, member_id, name, parent=self
        )
        self._worker.succeeded.connect(self._on_saved)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_saved(self, _result: Any) -> None:
        self.renamed = True
        self.accept()

    def _on_failed(self, message: str) -> None:
        self.save_button.setEnabled(True)
        self.save_button.setText("保存")
        self.note.setText(f"保存失败：{message}")


class MeshPage(BasePage):
    page_id = "mesh"
    title = "组网"
    subtitle = "一键直连虚拟局域网，点选设备发起远程桌面"

    def __init__(self, ctx, parent: QWidget | None = None):
        self._data: dict[str, Any] = {"enabled": True, "items": [], "relay_peers": []}
        self._active_network_id: int | None = None
        self._cached_lan_candidates: list[dict[str, str]] = []
        self._peer_link_widgets: dict[str, tuple[_StatusDot, CaptionLabel]] = {}
        self._load_worker: FunctionWorker | None = None
        self._action_worker: FunctionWorker | None = None
        self._telemetry_worker: FunctionWorker | None = None
        self._telemetry: dict[str, Any] = {}
        self._last_tx: int | None = None
        self._last_rx: int | None = None
        self._last_ts: float = 0.0
        self._tick_count: int = 0
        self._my_device_id = ""
        super().__init__(ctx, parent)
        self.ctx.connection_changed.connect(self._on_connection_changed)
        self._traffic_timer = QTimer(self)
        self._traffic_timer.setInterval(2000)
        self._traffic_timer.timeout.connect(self._on_traffic_tick)

    # ------------------------------------------------------------------ UI
    def build(self) -> None:
        self.refresh_btn = icon_button(FIF.SYNC, tooltip="刷新组网状态", on_click=self.refresh)
        self.invite_header_btn = make_button(
            "邀请成员", icon=FIF.SHARE, on_click=self._invite_active
        )
        self.invite_header_btn.hide()
        self.join_header_btn = make_button("加入", icon=FIF.LINK, on_click=self._join)
        self.create_header_btn = make_button(
            "新建组网", primary=True, icon=FIF.ADD, on_click=self._create
        )
        # 按倒序插入 header_actions 头部，最终显示顺序：刷新 | 邀请成员 | 加入 | 新建组网
        self.add_header_action(self.create_header_btn)
        self.add_header_action(self.join_header_btn)
        self.add_header_action(self.invite_header_btn)
        self.add_header_action(self.refresh_btn)

        self.state_banner = Banner("", FIF.INFO)
        self.state_banner.label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.state_banner.hide()
        self.addWidget(self.state_banner)

        self.relay_banner = Banner(
            "服务端尚未配置 EasyTier 中继节点，当前无法建立组网连接。请联系管理员配置后重试。",
            FIF.INFO,
        )
        self.relay_banner.hide()
        self.addWidget(self.relay_banner)

        # 顶栏组网切换与安静的服务状态提示
        self.switcher_bar = QWidget()
        sw_row = QHBoxLayout(self.switcher_bar)
        sw_row.setContentsMargins(0, 0, 0, 0)
        sw_row.setSpacing(10)
        self.switcher_dot = _StatusDot(8, "#64748b", glow=False, parent=self.switcher_bar)
        self.network_combo = ComboBox(self.switcher_bar)
        self.network_combo.setMinimumWidth(200)
        self.network_combo.currentIndexChanged.connect(self._on_network_selected)
        sw_row.addWidget(self.switcher_dot)
        sw_row.addWidget(self.network_combo)
        self.summary_label = CaptionLabel("")
        sw_row.addWidget(self.summary_label)
        sw_row.addStretch(1)
        self.service_label = CaptionLabel("正在检查 EasyTier 服务...")
        sw_row.addWidget(self.service_label)
        self.switcher_bar.hide()
        self.addWidget(self.switcher_bar)

        self.empty = EmptyState(
            "还没有组网",
            "创建一个私有虚拟局域网并邀请朋友或同事加入，或使用邀请码加入已有组网。",
            FIF.GLOBE,
            make_button("新建组网", primary=True, icon=FIF.ADD, on_click=self._create),
        )
        self.empty.hide()
        self.addWidget(self.empty)

        # 主工作区：方向一「4:6 中心仪控台 + 全宽对端设备表 + 底部一键共享局域网条」
        self.workspace_host = QWidget()
        ws_layout = QVBoxLayout(self.workspace_host)
        ws_layout.setContentsMargins(0, 0, 0, 0)
        ws_layout.setSpacing(16)

        hero = QHBoxLayout()
        hero.setSpacing(16)
        self.power_card = _PowerConsoleCard(
            on_power=self._toggle_active_connection,
            on_copy_ip=self._copy_own_ip,
            on_reconnect=self._reconnect_active,
            parent=self.workspace_host,
        )
        self.scope_card = _TrafficScopeCard(self.workspace_host)
        hero.addWidget(self.power_card, 4)
        hero.addWidget(self.scope_card, 6)
        ws_layout.addLayout(hero)

        # 中部：可连接对端设备表
        self.devices_card = SurfaceCard(self.workspace_host, radius=16)
        dev_layout = QVBoxLayout(self.devices_card)
        dev_layout.setContentsMargins(20, 16, 20, 16)
        dev_layout.setSpacing(8)

        dev_head = QHBoxLayout()
        dev_head.setSpacing(8)
        dev_title = StrongBodyLabel("可连接设备")
        dt_font = QFont(dev_title.font())
        dt_font.setPixelSize(15)
        dt_font.setWeight(QFont.Weight.DemiBold)
        dev_title.setFont(dt_font)
        self.peer_count_caption = CaptionLabel("")
        dev_head.addWidget(dev_title)
        dev_head.addWidget(self.peer_count_caption)
        dev_head.addStretch(1)
        self.more_manage_btn = make_button(
            "更多管理 ⋯", transparent=True, on_click=self._open_network_menu
        )
        self.more_manage_btn.setFixedHeight(30)
        dev_head.addWidget(self.more_manage_btn)
        dev_layout.addLayout(dev_head)

        # 表头（与数据行严格等宽对齐）
        col_head = QWidget()
        ch_row = QHBoxLayout(col_head)
        ch_row.setContentsMargins(12, 6, 12, 6)
        ch_row.setSpacing(14)
        c_dev = CaptionLabel("设备与所属成员")
        c_ip = CaptionLabel("虚拟 IP")
        c_ip.setFixedWidth(136)
        c_link = CaptionLabel("链路状态")
        c_link.setFixedWidth(168)
        c_act = CaptionLabel("快捷操作")
        c_act.setFixedWidth(192)
        c_act.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        ch_row.addWidget(c_dev, 1)
        ch_row.addWidget(c_ip)
        ch_row.addWidget(c_link)
        ch_row.addWidget(c_act)
        dev_layout.addWidget(col_head)

        self._head_sep = self._hairline()
        dev_layout.addWidget(self._head_sep)

        self.peer_rows_host = QWidget()
        self.peer_rows_layout = QVBoxLayout(self.peer_rows_host)
        self.peer_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.peer_rows_layout.setSpacing(0)
        dev_layout.addWidget(self.peer_rows_host)

        # 底部提示条（固定端口直接用虚拟 IP + 端口访问）
        self.dev_footer = InsetSurface(10, self.devices_card)
        df_row = QHBoxLayout(self.dev_footer)
        df_row.setContentsMargins(14, 10, 12, 10)
        df_row.setSpacing(12)
        footer_tip = CaptionLabel(
            "连其他固定端口（如 SSH 22、Web 8080、游戏服）？直接访问对方的虚拟 IP + 端口，无需额外配隧道。"
        )
        footer_tip.setWordWrap(True)
        df_row.addWidget(footer_tip, 1)
        self.footer_invite_btn = make_button("+ 邀请新电脑加入", on_click=self._invite_active)
        self.footer_invite_btn.setFixedHeight(30)
        df_row.addWidget(self.footer_invite_btn)
        dev_layout.addSpacing(4)
        dev_layout.addWidget(self.dev_footer)
        ws_layout.addWidget(self.devices_card)

        # 底部单行：一键共享本机局域网
        self.lan_card = SurfaceCard(self.workspace_host, radius=16)
        lan_row = QHBoxLayout(self.lan_card)
        lan_row.setContentsMargins(20, 14, 20, 14)
        lan_row.setSpacing(14)
        lan_row.addWidget(accent_icon_badge(FIF.WIFI, "#4f8cff", 36, 18))
        lan_text = QVBoxLayout()
        lan_text.setSpacing(2)
        lan_text.addWidget(StrongBodyLabel("共享本机路由器下的设备（局域网共享）"))
        self.lan_desc_label = CaptionLabel("")
        self.lan_desc_label.setWordWrap(True)
        lan_text.addWidget(self.lan_desc_label)
        lan_row.addLayout(lan_text, 1)

        self.lan_switch = SwitchButton(self.lan_card)
        self.lan_switch.setOnText("已开启")
        self.lan_switch.setOffText("未开启")
        self.lan_switch.checkedChanged.connect(self._on_lan_switch_changed)
        lan_row.addWidget(self.lan_switch)
        ws_layout.addWidget(self.lan_card)

        self.workspace_host.hide()
        self.addWidget(self.workspace_host)
        self.add_stretch()

    def _hairline(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFixedHeight(1)
        color = "rgba(255, 255, 255, 0.08)" if isDarkTheme() else "rgba(15, 23, 42, 0.08)"
        line.setStyleSheet(f"background: {color}; border: none;")
        return line

    def addWidget(self, widget: QWidget) -> None:
        """向页面内容区追加控件（仅在本页面构建阶段使用）。"""
        self.content_layout.addWidget(widget)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if hasattr(self, "_traffic_timer") and not self._traffic_timer.isActive():
            self._traffic_timer.start()
            self._on_traffic_tick()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if hasattr(self, "_traffic_timer") and self._traffic_timer.isActive():
            self._traffic_timer.stop()
        super().hideEvent(event)

    def _active_network(self) -> dict[str, Any] | None:
        items = self._data.get("items") or []
        if not items:
            return None
        if self._active_network_id is not None:
            for item in items:
                if int(item.get("id") or 0) == self._active_network_id:
                    return item
        for item in items:
            if item.get("local_connected"):
                self._active_network_id = int(item.get("id") or 0)
                return item
        first = items[0]
        self._active_network_id = int(first.get("id") or 0)
        return first

    def _on_traffic_tick(self) -> None:
        if not self.isVisible() or not hasattr(self, "scope_card"):
            return
        tx, rx, nic = virtual_nic_counters()
        now = time.monotonic()
        rx_bps = 0.0
        tx_bps = 0.0
        if self._last_ts > 0 and self._last_tx is not None and self._last_rx is not None:
            dt = max(0.2, now - self._last_ts)
            rx_bps = max(0.0, (rx - self._last_rx) / dt)
            tx_bps = max(0.0, (tx - self._last_tx) / dt)
        self._last_tx, self._last_rx, self._last_ts = tx, rx, now

        try:
            status = self.ctx.mesh.status()
        except Exception:  # noqa: BLE001
            status = {}
        running = bool(status.get("running"))
        tel = self._telemetry

        self.scope_card.update_traffic(
            rx_bps=rx_bps,
            tx_bps=tx_bps,
            rx_total=rx or int(tel.get("rx_bytes") or 0),
            tx_total=tx or int(tel.get("tx_bytes") or 0),
            peer_count=int(tel.get("peer_count") or 0),
            nic_name=nic or str(tel.get("nic") or ""),
            running=running,
        )
        self._refresh_console_telemetry()

        # 每 3 个周期（6 秒）后台异步轮询一次 easytier-cli 链路延迟与 P2P/中继状态
        self._tick_count += 1
        if running and (self._tick_count == 1 or self._tick_count % 3 == 0):
            if self._telemetry_worker is None or not self._telemetry_worker.isRunning():
                worker = FunctionWorker(runtime_telemetry, parent=self)
                worker.succeeded.connect(self._on_telemetry_loaded)
                self._telemetry_worker = worker
                worker.start()

    def _on_telemetry_loaded(self, data: Any) -> None:
        if isinstance(data, dict):
            self._telemetry = data
            self._refresh_console_telemetry()

    def _refresh_console_telemetry(self) -> None:
        net = self._active_network()
        if not net:
            return
        own = self._own_member(net)
        disabled = bool(own is not None and not own.get("enabled", True))
        connected = bool(net.get("local_connected"))
        tel = self._telemetry
        vip = str((own or {}).get("virtual_ip") or tel.get("local_ip") or "")
        self.power_card.update_console(
            connected=connected,
            disabled=disabled,
            not_joined=own is None,
            device_name=str((own or {}).get("device_name") or getattr(self.ctx.config, "device_name", "") or "本机"),
            virtual_ip=vip,
            link_mode=str(tel.get("link_mode") or "idle"),
            lat_ms=tel.get("min_lat_ms"),
        )
        # 同步刷新对端表格中的实时链路模式与延迟
        peers_by_ip = tel.get("peers_by_ip") if isinstance(tel.get("peers_by_ip"), dict) else {}
        if not peers_by_ip or not connected:
            return
        dark = isDarkTheme()
        ok_c = "#34d399" if dark else "#059669"
        relay_c = "#60a5fa" if dark else "#2563eb"
        for ip, (dot, label) in self._peer_link_widgets.items():
            peer_info = peers_by_ip.get(ip)
            if not peer_info:
                continue
            mode = peer_info.get("mode")
            lat = peer_info.get("lat_ms")
            lat_suffix = f" · {lat} ms" if lat is not None else ""
            if mode == "p2p":
                dot.set_state(ok_c, glow=False)
                label.setText(f"P2P 直连{lat_suffix}")
                label.setStyleSheet(f"color: {ok_c};")
            elif mode == "relay":
                dot.set_state(relay_c, glow=False)
                label.setText(f"中继转发{lat_suffix}")
                label.setStyleSheet(f"color: {relay_c};")

    # ------------------------------------------------------------------ 数据
    def _on_connection_changed(self, _online: bool) -> None:
        self.refresh()

    def _sync_header(self, _theme: str | None = None) -> None:
        super()._sync_header(_theme)
        if hasattr(self, "workspace_host"):
            self.scope_card._apply_speed_styles()
            self._update_service_label()
            active = self._active_network()
            if active is not None and self.workspace_host.isVisible():
                self._render_active_network(active)

    def refresh(self) -> None:
        if not hasattr(self, "workspace_host"):
            return
        self._update_service_label()
        if not self.ctx.online:
            self._data = {"enabled": True, "items": [], "relay_peers": []}
            self._show_state("当前为离线体验模式，登录后才能管理 EasyTier 组网。")
            self.relay_banner.hide()
            self.switcher_bar.hide()
            self.empty.hide()
            self.workspace_host.hide()
            self.invite_header_btn.hide()
            return
        if self._load_worker is not None and self._load_worker.isRunning():
            return
        self._show_state("")
        worker = FunctionWorker(self.ctx.mesh.list_networks, parent=self)
        worker.succeeded.connect(self._on_loaded)
        worker.failed.connect(self._on_load_failed)
        self._load_worker = worker
        worker.start()

    def _on_loaded(self, data: Any) -> None:
        payload = data if isinstance(data, dict) else {}
        items = payload.get("items") if isinstance(payload.get("items"), list) else []
        self._data = {
            "enabled": bool(payload.get("enabled", True)),
            "items": items,
            "relay_peers": payload.get("relay_peers") or [],
        }
        if not self._data["enabled"]:
            self._show_state("服务端暂未启用 EasyTier 组网，请联系管理员开启后再试。")
            self.relay_banner.hide()
            self.switcher_bar.hide()
            self.empty.hide()
            self.workspace_host.hide()
            self.invite_header_btn.hide()
            return
        self._cached_lan_candidates = detect_local_lan_cidrs()
        self._show_state("")
        self._render()

    def _on_load_failed(self, message: str) -> None:
        self._show_state(f"组网列表读取失败：{message}")
        self.relay_banner.hide()
        self.switcher_bar.hide()
        self.empty.hide()
        self.workspace_host.hide()
        self.invite_header_btn.hide()

    def _show_state(self, text: str) -> None:
        if not hasattr(self, "state_banner"):
            return
        if text:
            self.state_banner.label.setText(text)
            self.state_banner.show()
        else:
            self.state_banner.hide()

    def _update_service_label(self) -> None:
        if not hasattr(self, "service_label"):
            return
        try:
            status = self.ctx.mesh.status()
        except Exception:  # noqa: BLE001
            status = {}
        dark = isDarkTheme()
        if not status.get("is_windows", True):
            text, color = "仅支持 Windows", "#94a3b8"
        elif status.get("running"):
            text, color = "EasyTier 服务运行中", "#34d399" if dark else "#059669"
        elif status.get("installed"):
            text, color = "EasyTier 服务待机", "#94a3b8"
        else:
            text, color = "首次连接自动安装 EasyTier", "#94a3b8"
        self.service_label.setText(text)
        self.service_label.setStyleSheet(f"color: {color};")

    # ------------------------------------------------------------------ 渲染
    def _render(self) -> None:
        items = self._data.get("items") or []
        self.empty.setVisible(not items)
        self.relay_banner.setVisible(bool(items) and not self._data.get("relay_peers"))
        if not items:
            self.switcher_bar.hide()
            self.workspace_host.hide()
            self.invite_header_btn.hide()
            return

        try:
            self._my_device_id = self.ctx.mesh.device_id
        except Exception:  # noqa: BLE001
            self._my_device_id = str(getattr(self.ctx.config, "device_id", "") or "")

        active = self._active_network()
        if active is None:
            return

        # 更新顶栏组网切换器
        self.network_combo.blockSignals(True)
        self.network_combo.clear()
        selected_idx = 0
        for idx, net in enumerate(items):
            net_id = int(net.get("id") or 0)
            label = f"组网 {net.get('name') or '未命名'}"
            if len(items) > 1 and net.get("local_connected"):
                label += " · 已连接"
            self.network_combo.addItem(label, userData=net_id)
            if net_id == int(active.get("id") or 0):
                selected_idx = idx
        self.network_combo.setCurrentIndex(selected_idx)
        self.network_combo.blockSignals(False)

        connected = bool(active.get("local_connected"))
        is_owner = str(active.get("role") or "member") == "owner"
        self.switcher_dot.set_state("#34d399" if connected else "#64748b", glow=False)
        self.network_combo.setToolTip(
            f"网段 {active.get('cidr', '-')} · 网络标识 {active.get('network_name', '-')}"
        )
        connected_total = sum(1 for item in items if item.get("local_connected"))
        self.summary_label.setText(
            f"共 {len(items)} 个组网 · 已连接 {connected_total} 个" if len(items) > 1 else ""
        )
        self.switcher_bar.show()
        self.invite_header_btn.setVisible(is_owner)
        self.footer_invite_btn.setVisible(is_owner)

        # 渲染主控台 + 设备表 + 局域网共享条
        self._render_active_network(active)
        self.workspace_host.show()

    def _on_network_selected(self, index: int) -> None:
        if index < 0:
            return
        net_id = self.network_combo.itemData(index)
        if net_id is not None:
            self._active_network_id = int(net_id)
            active = self._active_network()
            if active is not None:
                is_owner = str(active.get("role") or "member") == "owner"
                self.switcher_dot.set_state(
                    "#34d399" if active.get("local_connected") else "#64748b", glow=False
                )
                self.invite_header_btn.setVisible(is_owner)
                self.footer_invite_btn.setVisible(is_owner)
                self._render_active_network(active)

    def _render_active_network(self, network: dict[str, Any]) -> None:
        is_owner = str(network.get("role") or "member") == "owner"
        own = self._own_member(network)
        disabled = bool(own is not None and not own.get("enabled", True))
        connected = bool(network.get("local_connected"))

        self._refresh_console_telemetry()

        # 更新表头分割线深浅色
        sep_color = "rgba(255, 255, 255, 0.08)" if isDarkTheme() else "rgba(15, 23, 42, 0.08)"
        self._head_sep.setStyleSheet(f"background: {sep_color}; border: none;")

        # 过滤出「可连接的对端设备」（本机已在左侧主控台展示，不再重复占行）
        members = [m for m in (network.get("members") or []) if isinstance(m, dict)]
        peers = [m for m in members if not self._is_self_member(m)]
        online_peers = sum(1 for m in peers if m.get("enabled", True) and m.get("online"))
        self.peer_count_caption.setText(f"{online_peers} 台在线 · 共 {len(peers)} 台对端")

        clear_layout(self.peer_rows_layout)
        self._peer_link_widgets.clear()
        if not peers:
            empty_row = QWidget()
            er_layout = QHBoxLayout(empty_row)
            er_layout.setContentsMargins(12, 20, 12, 20)
            tip = CaptionLabel("暂无其他设备加入当前组网；点击下方「邀请新电脑加入」生成邀请码发给对方即可。")
            tip.setWordWrap(True)
            er_layout.addWidget(tip)
            self.peer_rows_layout.addWidget(empty_row)
        else:
            for idx, member in enumerate(peers):
                self.peer_rows_layout.addWidget(self._peer_row(network, member, is_owner, connected))
                if idx < len(peers) - 1:
                    self.peer_rows_layout.addWidget(self._hairline())

        # 更新底部局域网共享条
        lan = str(network.get("lan_cidr") or "").strip()
        show_lan = own is not None and not disabled
        self.lan_card.setVisible(show_lan)
        if show_lan:
            self.lan_switch.blockSignals(True)
            self.lan_switch.setChecked(bool(connected and lan))
            self.lan_switch.setEnabled(connected)
            self.lan_switch.blockSignals(False)
            if not connected:
                self.lan_desc_label.setText("请先点击上方电源开关连接组网，再开启本机局域网共享")
            elif lan:
                self.lan_desc_label.setText(
                    f"已共享本机局域网（{lan}）· 组网成员现可访问该路由器下的打印机、NAS 或内网设备"
                )
            elif len(self._cached_lan_candidates) == 1:
                c = self._cached_lan_candidates[0]
                self.lan_desc_label.setText(
                    f"当前关闭 · 开启后自动识别 {c['iface']}（{c['cidr']}），让组网成员访问打印机或 NAS，无需手填"
                )
            else:
                self.lan_desc_label.setText(
                    "当前关闭 · 开启后自动识别本机路由器局域网，让组网成员访问打印机或 NAS，无需手填网段"
                )

    def _is_self_member(self, member: dict[str, Any]) -> bool:
        same_device = bool(
            self._my_device_id and member.get("device_id") == self._my_device_id
        )
        if not same_device:
            return False
        if self.ctx.config.username and member.get("username"):
            return member.get("username") == self.ctx.config.username
        return True

    def _own_member(self, network: dict[str, Any]) -> dict[str, Any] | None:
        members = network.get("members") or []
        for member in members:
            if member.get("device_id") and member.get("device_id") == self._my_device_id:
                return member
        own = network.get("my_members") or []
        if self._my_device_id and len(own) == 1 and own[0].get("device_id") == self._my_device_id:
            return own[0]
        return None

    def _peer_row(
        self,
        network: dict[str, Any],
        member: dict[str, Any],
        is_owner: bool,
        connected: bool,
    ) -> QWidget:
        dark = isDarkTheme()
        enabled = bool(member.get("enabled", True))
        online = bool(member.get("online")) and enabled
        vip = str(member.get("virtual_ip") or "-")
        device_name = str(member.get("device_name") or "未命名设备")
        account = str(member.get("display_name") or member.get("username") or "成员")

        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(12, 13, 12, 13)
        row.setSpacing(14)

        # 列 1：设备图标 + 名称与所属成员
        dev_col = QHBoxLayout()
        dev_col.setSpacing(12)
        icon_color = "#38bdf8" if online else "#64748b"
        dev_col.addWidget(accent_icon_badge(FIF.PROJECTOR, icon_color, 36, 17))
        name_box = QVBoxLayout()
        name_box.setSpacing(2)
        name_lbl = StrongBodyLabel(device_name)
        if not online:
            name_lbl.setStyleSheet(f"color: {'#94a3b8' if dark else '#64748b'};")
        owner_tag = " · 所有者" if member.get("role") == "owner" else ""
        sub_lbl = CaptionLabel(f"成员 {account}{owner_tag}")
        name_box.addWidget(name_lbl)
        name_box.addWidget(sub_lbl)
        dev_col.addLayout(name_box, 1)
        row.addLayout(dev_col, 1)

        # 列 2：虚拟 IP（等宽字体，固定 136px）
        ip_lbl = _selectable(CaptionLabel(vip))
        ip_lbl.setFixedWidth(136)
        ip_color = ("#cbd5e1" if online else "#64748b") if dark else ("#334155" if online else "#94a3b8")
        ip_lbl.setStyleSheet(_mono_style(ip_color, 13))
        row.addWidget(ip_lbl)

        # 列 3：链路状态（固定 168px，可由遥测实时刷新延迟）
        link_wrap = QWidget()
        link_wrap.setFixedWidth(168)
        link_row = QHBoxLayout(link_wrap)
        link_row.setContentsMargins(0, 0, 0, 0)
        link_row.setSpacing(7)

        peers_by_ip = self._telemetry.get("peers_by_ip") if isinstance(self._telemetry.get("peers_by_ip"), dict) else {}
        live = peers_by_ip.get(vip) if (connected and online) else None
        ok_c = "#34d399" if dark else "#059669"
        relay_c = "#60a5fa" if dark else "#2563eb"
        off_c = "#64748b"
        err_c = "#f87171"

        if not enabled:
            dot_c, link_text = err_c, "已停用"
        elif live and live.get("mode") == "p2p":
            lat = live.get("lat_ms")
            dot_c = ok_c
            link_text = f"P2P 直连 · {lat} ms" if lat is not None else "P2P 直连"
        elif live and live.get("mode") == "relay":
            lat = live.get("lat_ms")
            dot_c = relay_c
            link_text = f"中继转发 · {lat} ms" if lat is not None else "中继转发"
        elif online:
            dot_c, link_text = ok_c, "在线"
        else:
            dot_c, link_text = off_c, "已离线"

        link_dot = _StatusDot(7, dot_c, glow=False, parent=link_wrap)
        link_lbl = CaptionLabel(link_text)
        link_lbl.setStyleSheet(f"color: {dot_c};")
        link_row.addWidget(link_dot)
        link_row.addWidget(link_lbl, 1)
        row.addWidget(link_wrap)
        if online and vip != "-":
            self._peer_link_widgets[vip] = (link_dot, link_lbl)

        # 列 4：快捷操作（固定 192px，右对齐）
        act_wrap = QWidget()
        act_wrap.setFixedWidth(192)
        act_row = QHBoxLayout(act_wrap)
        act_row.setContentsMargins(0, 0, 0, 0)
        act_row.setSpacing(6)
        act_row.addStretch(1)

        if online:
            rdp_btn = make_button(
                "远程桌面",
                primary=True,
                icon=FIF.PROJECTOR,
                on_click=lambda _c=False, net=network, m=member: self._rdp_member(net, m),
                tooltip=f"通过虚拟 IP {vip} 发起远程桌面",
            )
            rdp_btn.setFixedSize(108, 32)
        else:
            rdp_btn = make_button("设备离线" if enabled else "已停用")
            rdp_btn.setFixedSize(108, 32)
            rdp_btn.setEnabled(False)
        act_row.addWidget(rdp_btn)

        act_row.addWidget(
            icon_button(
                FIF.COPY,
                tooltip=f"复制虚拟 IP：{vip}",
                on_click=lambda _c=False, ip=vip: self._copy_ip(ip),
            )
        )

        can_manage = is_owner and member.get("role") != "owner"
        if can_manage:
            more_btn = icon_button(FIF.MORE, tooltip="设备管理")
            more_btn.clicked.connect(
                lambda _c=False, btn=more_btn, net=network, m=member: self._open_member_menu(btn, net, m)
            )
            act_row.addWidget(more_btn)
        row.addWidget(act_wrap)
        return row_widget

    # ------------------------------------------------------------------ 快捷动作与菜单
    def _copy_ip(self, ip: str) -> None:
        cleaned = (ip or "").strip()
        if not cleaned or cleaned == "-":
            return
        QApplication.clipboard().setText(cleaned)
        self.ctx.notify(f"已复制虚拟 IP：{cleaned}", "success")

    def _copy_own_ip(self) -> None:
        net = self._active_network()
        if not net:
            return
        own = self._own_member(net)
        ip = str((own or {}).get("virtual_ip") or self._telemetry.get("local_ip") or "")
        self._copy_ip(ip)

    def _toggle_active_connection(self) -> None:
        net = self._active_network()
        if not net:
            return
        if net.get("local_connected"):
            self._disconnect(net)
        else:
            self._connect_direct(net)

    def _reconnect_active(self) -> None:
        net = self._active_network()
        if net:
            self._connect_direct(net)

    def _invite_active(self) -> None:
        net = self._active_network()
        if net:
            self._invites(net)

    def _on_lan_switch_changed(self, checked: bool) -> None:
        net = self._active_network()
        if not net:
            return
        if not net.get("local_connected"):
            self.lan_switch.blockSignals(True)
            self.lan_switch.setChecked(False)
            self.lan_switch.blockSignals(False)
            self.ctx.notify("请先点击上方电源开关连接组网", "info")
            return
        if checked:
            self._toggle_lan_share(net)
        else:
            self._disable_lan_share(net)

    def _open_network_menu(self) -> None:
        net = self._active_network()
        if not net:
            return
        is_owner = str(net.get("role") or "member") == "owner"
        menu = RoundMenu(parent=self)
        if is_owner:
            menu.addAction(
                Action(FIF.SHARE, "邀请成员", triggered=lambda: self._invites(net))
            )
            menu.addAction(
                Action(FIF.CERTIFICATE, "轮换网络密钥", triggered=lambda: self._rotate(net))
            )
        menu.addAction(
            Action(
                FIF.INFO,
                f"网段 {net.get('cidr', '-')} · 标识 {net.get('network_name', '-')}",
                triggered=lambda: self._copy_ip(str(net.get("network_name") or "")),
            )
        )
        menu.addSeparator()
        if is_owner:
            menu.addAction(
                Action(FIF.DELETE, "删除组网", triggered=lambda: self._delete(net))
            )
        else:
            menu.addAction(
                Action(FIF.CLOSE, "退出组网", triggered=lambda: self._leave(net))
            )
        pos = self.more_manage_btn.mapToGlobal(self.more_manage_btn.rect().bottomLeft())
        menu.exec(pos)

    def _open_member_menu(self, anchor: QWidget, network: dict[str, Any], member: dict[str, Any]) -> None:
        enabled = bool(member.get("enabled", True))
        menu = RoundMenu(parent=self)
        menu.addAction(
            Action(FIF.EDIT, "重命名设备", triggered=lambda: self._rename_member(network, member))
        )
        menu.addAction(
            Action(
                FIF.POWER_BUTTON,
                "停用此设备" if enabled else "启用此设备",
                triggered=lambda: self._toggle_member(network, member),
            )
        )
        menu.addSeparator()
        menu.addAction(
            Action(FIF.DELETE, "移除成员", triggered=lambda: self._remove_member(network, member))
        )
        pos = anchor.mapToGlobal(anchor.rect().bottomLeft())
        menu.exec(pos)

    # ------------------------------------------------------------------ 对话框入口
    def _create(self) -> None:
        dialog = MeshCreateDialog(self.ctx, self)
        if dialog.exec():
            if isinstance(dialog.created, dict) and dialog.created.get("id"):
                self._active_network_id = int(dialog.created["id"])
            self.ctx.notify("组网已创建，点击电源开关一键连接本机组网", "success")
            self.refresh()

    def _join(self) -> None:
        dialog = MeshJoinDialog(self.ctx, self)
        if dialog.exec():
            result = dialog.joined or {}
            network = result.get("network") if isinstance(result.get("network"), dict) else {}
            if network.get("id"):
                self._active_network_id = int(network["id"])
            name = str(network.get("name") or "组网")
            if result.get("already_member"):
                self.ctx.notify(f"本机已在组网「{name}」中", "success")
            else:
                self.ctx.notify(f"已加入组网「{name}」，点击电源开关一键连接本机组网", "success")
            self.refresh()

    def _connect_direct(self, network: dict[str, Any]) -> None:
        network_id = int(network.get("id") or 0)
        name = str(network.get("name") or "组网")
        lan = str(network.get("lan_cidr") or "").strip()
        self.ctx.notify(f"正在连接「{name}」...", "info")
        self._run_action(
            lambda: self.ctx.mesh.connect(network_id, lan),
            f"已连接组网「{name}」",
        )

    def _toggle_lan_share(self, network: dict[str, Any]) -> None:
        candidates = detect_local_lan_cidrs()
        if len(candidates) == 1:
            cand = candidates[0]
            network_id = int(network.get("id") or 0)
            self.ctx.notify(
                f"已自动识别本机网络（{cand['iface']} · {cand['cidr']}），正在开启共享...",
                "info",
            )
            self._run_action(
                lambda: self.ctx.mesh.connect(network_id, cand["cidr"]),
                f"已开启局域网共享（{cand['iface']} · {cand['cidr']}）",
            )
            return
        dialog = MeshConnectDialog(self.ctx, network, self, candidates=candidates)
        if dialog.exec():
            self.ctx.notify("局域网共享设置已生效", "success")
            self.refresh()
        else:
            # 用户取消弹窗时把开关恢复为未开启
            self.lan_switch.blockSignals(True)
            self.lan_switch.setChecked(False)
            self.lan_switch.blockSignals(False)

    def _disable_lan_share(self, network: dict[str, Any]) -> None:
        network_id = int(network.get("id") or 0)
        self.ctx.notify("正在关闭局域网共享...", "info")
        self._run_action(
            lambda: self.ctx.mesh.connect(network_id, ""),
            "已关闭局域网共享",
        )

    def _connect_dialog(self, network: dict[str, Any]) -> None:
        dialog = MeshConnectDialog(self.ctx, network, self)
        if dialog.exec():
            self.ctx.notify("局域网共享设置已生效", "success")
            self.refresh()

    def _invites(self, network: dict[str, Any]) -> None:
        MeshInviteDialog(self.ctx, network, self).exec()
        self.refresh()

    def _rename_member(self, network: dict[str, Any], member: dict[str, Any]) -> None:
        dialog = MeshRenameMemberDialog(self.ctx, int(network.get("id") or 0), member, self)
        if dialog.exec() and dialog.renamed:
            self.ctx.notify("设备名称已更新", "success")
            self.refresh()

    def _rdp_member(self, network: dict[str, Any], member: dict[str, Any]) -> None:
        if not network.get("local_connected"):
            InfoBar.warning(
                "尚未连接组网",
                "请先点击左侧电源开关连接组网，再通过虚拟 IP 发起远程桌面。",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
            )
            return
        name = str(member.get("device_name") or "组网设备")
        try:
            self.ctx.rdp.connect_mesh(
                name,
                str(member.get("virtual_ip") or ""),
                str(member.get("username") or ""),
            )
        except RdpError as exc:
            _show_error(self, "远程桌面启动失败", exc)
            return
        self.ctx.notify(f"已启动 RDP：{name}", "success")

    # ------------------------------------------------------------------ 管理动作
    def _run_action(self, fn, success_text: str) -> None:
        if self._action_worker is not None and self._action_worker.isRunning():
            self.ctx.notify("上一个组网操作仍在进行，请稍候", "info")
            return
        worker = FunctionWorker(fn, parent=self)
        worker.succeeded.connect(lambda _result: self._on_action_done(success_text))
        worker.failed.connect(self._on_action_failed)
        self._action_worker = worker
        worker.start()

    def _on_action_done(self, success_text: str) -> None:
        self.ctx.notify(success_text, "success")
        self.refresh()

    def _on_action_failed(self, message: str) -> None:
        _show_error(self, "操作失败", message)
        self.refresh()

    def _disconnect(self, network: dict[str, Any]) -> None:
        if not ask_confirm(
            self,
            "断开组网",
            f"断开「{network.get('name', '组网')}」后，本机将无法访问该组网的虚拟 IP；"
            "其他已连接的组网不受影响。",
        ):
            return
        network_id = int(network.get("id") or 0)
        self._run_action(lambda: self.ctx.mesh.disconnect(network_id), "已断开组网")

    def _rotate(self, network: dict[str, Any]) -> None:
        if not ask_confirm(
            self,
            "轮换网络密钥",
            f"确定轮换「{network.get('name', '组网')}」的密钥吗？\n\n"
            "旧密钥将立即失效；所有成员（包括你）都需要在客户端点击「重连」才能继续通信。",
        ):
            return
        network_id = int(network.get("id") or 0)
        self._run_action(lambda: self.ctx.mesh.rotate_secret(network_id), "密钥已轮换，请通知成员重连")

    def _delete(self, network: dict[str, Any]) -> None:
        name = network.get("name", "组网")
        if not ask_confirm(
            self,
            "删除组网",
            f"确定删除「{name}」吗？\n\n组网、成员与邀请将全部删除且无法恢复；"
            "所有成员的本机连接也会随之失效。",
        ):
            return
        network_id = int(network.get("id") or 0)
        self._run_action(lambda: self.ctx.mesh.delete_network(network_id), f"组网「{name}」已删除")

    def _leave(self, network: dict[str, Any]) -> None:
        name = network.get("name", "组网")
        if not ask_confirm(
            self,
            "退出组网",
            f"确定退出「{name}」吗？\n\n退出后本机将断开该组网；如需再次加入，必须获得新的邀请码。",
        ):
            return
        network_id = int(network.get("id") or 0)
        self._run_action(lambda: self.ctx.mesh.leave_network(network_id), f"已退出组网「{name}」")

    def _toggle_member(self, network: dict[str, Any], member: dict[str, Any]) -> None:
        enabled = bool(member.get("enabled", True))
        action = "停用" if enabled else "启用"
        if enabled and not ask_confirm(
            self,
            "停用设备",
            f"停用「{member.get('device_name', '设备')}」后，该设备将无法拉取网络密钥或连接组网。",
        ):
            return
        network_id = int(network.get("id") or 0)
        member_id = int(member.get("id") or 0)
        self._run_action(
            lambda: self.ctx.mesh.set_member_enabled(network_id, member_id, not enabled),
            f"设备已{action}",
        )

    def _remove_member(self, network: dict[str, Any], member: dict[str, Any]) -> None:
        if not ask_confirm(
            self,
            "移除成员",
            f"确定把「{member.get('device_name', '设备')}」从组网中移除吗？\n\n"
            "若想立即吊销该设备已知的网络密钥，请在移除后轮换网络密钥。",
        ):
            return
        network_id = int(network.get("id") or 0)
        member_id = int(member.get("id") or 0)
        self._run_action(
            lambda: self.ctx.mesh.remove_member(network_id, member_id),
            "成员已移除；如需立即吊销密钥，请轮换网络密钥",
        )
