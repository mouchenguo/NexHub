"""内网穿透页面：单节点状态 + 60 秒自动测速 + 本地/外部端口映射与占用自动识别。"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import random

from PyQt6.QtCore import QPointF, QRectF, QTimer, Qt
from PyQt6.QtGui import QColor, QFont, QIntValidator, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    FluentStyleSheet,
    LineEdit,
    StrongBodyLabel,
    TitleLabel,
    isDarkTheme,
)

from ..widgets.common import (
    EmptyState,
    accent_icon_badge,
    ask_confirm,
    clear_layout,
    form_field,
    icon_button,
    latency_text,
    make_button,
    make_card,
    section_header,
    status_pill,
)
from ..widgets.surface import GlassDialog, InsetSurface
from ..workers import FunctionWorker
from .base import BasePage


class IntranetTunnelEditDialog(GlassDialog):
    """编辑穿透隧道的名称、本地端口与外部端口。"""

    def __init__(self, ctx, tunnel: dict, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.tunnel = tunnel
        self._worker: FunctionWorker | None = None
        FluentStyleSheet.DIALOG.apply(self)
        self.setWindowTitle("NexHub · 编辑穿透隧道")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(460)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        layout.addWidget(TitleLabel("编辑穿透隧道"))
        layout.addWidget(BodyLabel("修改隧道名称、本机端口或外部公网端口。"))
        layout.addSpacing(4)

        self.name_edit = LineEdit()
        self.name_edit.setText(str(self.tunnel.get("name", "")))
        layout.addLayout(form_field("隧道名称", self.name_edit))

        port_row = QHBoxLayout()
        port_row.setSpacing(12)
        self.local_port_edit = LineEdit()
        self.local_port_edit.setValidator(QIntValidator(1, 65535, self))
        self.local_port_edit.setText(str(self.tunnel.get("local_port") or 8080))
        port_row.addLayout(form_field("本地端口", self.local_port_edit), 1)

        self.public_port_edit = LineEdit()
        self.public_port_edit.setValidator(QIntValidator(1, 65535, self))
        self.public_port_edit.setText(str(self.tunnel.get("public_port") or ""))
        port_row.addLayout(form_field("外部端口", self.public_port_edit), 1)
        layout.addLayout(port_row)

        self.note = CaptionLabel("")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        layout.addStretch(1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(make_button("取消", on_click=self.reject))
        self.save_button = make_button(
            "保存", primary=True, icon=FIF.SAVE, on_click=self._save
        )
        footer.addWidget(self.save_button)
        layout.addLayout(footer)

    def _save(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        name = self.name_edit.text().strip()
        local_raw = self.local_port_edit.text().strip()
        public_raw = self.public_port_edit.text().strip()
        if not name or not local_raw.isdigit() or not public_raw.isdigit():
            self.note.setText("请填写有效的隧道名称、本地端口与外部端口（1-65535）")
            return
        local_port = int(local_raw)
        public_port = int(public_raw)
        if not (1 <= local_port <= 65535 and 1 <= public_port <= 65535):
            self.note.setText("端口范围必须为 1-65535")
            return
        self.save_button.setEnabled(False)
        self.save_button.setText("保存中...")
        self._worker = FunctionWorker(
            self.ctx.tunnels.update_tunnel,
            self.tunnel,
            name,
            str(self.tunnel.get("local_host") or "127.0.0.1"),
            local_port,
            public_port,
            parent=self,
        )
        self._worker.succeeded.connect(lambda _t: self.accept())
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_failed(self, message: str) -> None:
        self.save_button.setEnabled(True)
        self.save_button.setText("保存")
        self.note.setText(f"保存失败：{message}")


class _LatencySparkline(QWidget):
    """60s 历史延迟曲线（青蓝渐变面积 + 发丝参考线），静止零开销。"""

    MAX_POINTS = 20

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._samples: deque[float] = deque(maxlen=self.MAX_POINTS)
        self.setMinimumSize(220, 74)
        self.setFixedHeight(74)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def push(self, latency_ms: float) -> None:
        self._samples.append(max(0.0, float(latency_ms)))
        self.update()

    def stats(self) -> tuple[float, float] | None:
        if not self._samples:
            return None
        return (max(self._samples), sum(self._samples) / len(self._samples))

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        w, h = self.width(), self.height()
        if w < 24 or h < 24:
            return
        dark = isDarkTheme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        bg = QColor(11, 17, 30, 140) if dark else QColor(15, 23, 42, 9)
        border = QColor(255, 255, 255, 16) if dark else QColor(15, 23, 42, 20)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, 10.0, 10.0)

        pad_x, pad_top, pad_bot = 10.0, 10.0, 8.0
        plot_w = max(10.0, w - pad_x * 2)
        plot_h = max(10.0, h - pad_top - pad_bot)

        grid_c = QColor(255, 255, 255, 16) if dark else QColor(15, 23, 42, 16)
        painter.setPen(QPen(grid_c, 1.0, Qt.PenStyle.DashLine))
        for frac in (0.33, 0.66):
            gy = pad_top + plot_h * frac
            painter.drawLine(QPointF(pad_x, gy), QPointF(w - pad_x, gy))

        if not self._samples:
            painter.setPen(QColor(255, 255, 255, 96) if dark else QColor(15, 23, 42, 100))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "等待首次测速采样")
            return

        vals = list(self._samples)
        if len(vals) == 1:
            vals = [vals[0], vals[0]]
        peak = max(max(vals), 40.0) * 1.25
        base_y = pad_top + plot_h
        step = plot_w / max(1, len(vals) - 1)

        line = QPainterPath()
        fill = QPainterPath()
        last_pt = QPointF(pad_x, base_y)
        for i, val in enumerate(vals):
            x = pad_x + i * step
            y = base_y - min(1.0, val / peak) * plot_h
            last_pt = QPointF(x, y)
            if i == 0:
                line.moveTo(x, y)
                fill.moveTo(x, base_y)
                fill.lineTo(x, y)
            else:
                line.lineTo(x, y)
                fill.lineTo(x, y)
        fill.lineTo(pad_x + (len(vals) - 1) * step, base_y)
        fill.closeSubpath()

        grad = QLinearGradient(0, pad_top, 0, base_y)
        grad.setColorAt(0.0, QColor(56, 189, 248, 64 if dark else 48))
        grad.setColorAt(1.0, QColor(56, 189, 248, 0))
        painter.fillPath(fill, grad)
        painter.setPen(QPen(QColor("#38bdf8"), 2.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(line)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#38bdf8"))
        painter.drawEllipse(last_pt, 3.0, 3.0)


class IntranetPage(BasePage):
    page_id = "intranet"
    title = "内网穿透"
    subtitle = "唯一穿透节点实时测速（每 60s）与本地/外部端口映射"

    PROBE_INTERVAL_SEC = 60

    def __init__(self, ctx, parent=None):
        self._node_worker: FunctionWorker | None = None
        self._port_worker: FunctionWorker | None = None
        self._list_worker: FunctionWorker | None = None
        self._action_worker: FunctionWorker | None = None
        self._tunnels: list[dict] = []
        self._node_info: dict = {}
        self._countdown = self.PROBE_INTERVAL_SEC
        self._port_available = True
        self._suggested_port: int | None = None
        super().__init__(ctx, parent)

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._on_second_tick)
        self._tick_timer.start()

        self._port_debounce = QTimer(self)
        self._port_debounce.setSingleShot(True)
        self._port_debounce.setInterval(350)
        self._port_debounce.timeout.connect(self.check_ports_now)

        self.ctx.connection_changed.connect(lambda _on: self.refresh())

    # ------------------------------------------------------------------ UI
    def build(self) -> None:
        self.add_header_action(
            make_button("立即测速", transparent=True, icon=FIF.SPEED_HIGH, on_click=self.probe_node)
        )
        self.add_header_action(
            make_button("刷新", transparent=True, icon=FIF.SYNC, on_click=self.refresh)
        )

        # 1) 顶部：左栏单节点在线状态 + 当前延迟 + 倒计时 / 右栏 60s 历史延迟曲线
        node_card, node_layout = make_card(20, 14)
        node_row = QHBoxLayout()
        node_row.setSpacing(16)

        left_col = QVBoxLayout()
        left_col.setSpacing(8)
        node_head = QHBoxLayout()
        node_head.setSpacing(12)
        node_head.addWidget(accent_icon_badge(FIF.VPN, "#06b6d4", 40, 20))

        info_col = QVBoxLayout()
        info_col.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.node_name_label = StrongBodyLabel("官方穿透节点")
        node_font = QFont(self.node_name_label.font())
        node_font.setPixelSize(16)
        node_font.setWeight(QFont.Weight.DemiBold)
        self.node_name_label.setFont(node_font)
        title_row.addWidget(self.node_name_label)
        self.node_state_pill = status_pill("测速中", FIF.INFO)
        title_row.addWidget(self.node_state_pill)
        self.npc_state_label = CaptionLabel("NPC 检测中")
        title_row.addWidget(self.npc_state_label)
        title_row.addStretch(1)
        info_col.addLayout(title_row)

        self.node_addr_label = CaptionLabel("节点地址：正在读取")
        self.node_addr_label.setWordWrap(True)
        info_col.addWidget(self.node_addr_label)
        node_head.addLayout(info_col, 1)
        left_col.addLayout(node_head)

        lat_row = QHBoxLayout()
        lat_row.setSpacing(14)
        lat_row.addWidget(CaptionLabel("当前延迟"))
        self.latency_value = StrongBodyLabel("-- ms")
        lat_font = QFont(self.latency_value.font())
        lat_font.setPixelSize(18)
        lat_font.setWeight(QFont.Weight.DemiBold)
        self.latency_value.setFont(lat_font)
        lat_row.addWidget(self.latency_value)
        self.countdown_label = CaptionLabel("60s 自动测速 · 下次 60s")
        lat_row.addWidget(self.countdown_label)
        lat_row.addStretch(1)
        left_col.addLayout(lat_row)
        node_row.addLayout(left_col, 1)

        # 右栏：60s 历史延迟曲线嵌槽
        chart_box = InsetSurface(12, node_card)
        chart_box.setMinimumWidth(290)
        chart_layout = QVBoxLayout(chart_box)
        chart_layout.setContentsMargins(14, 10, 14, 10)
        chart_layout.setSpacing(6)
        chart_top = QHBoxLayout()
        chart_top.addWidget(CaptionLabel("历史延迟曲线 · 60s 采样"))
        chart_top.addStretch(1)
        self.latency_stats_label = CaptionLabel("峰值 -- · 平均 --")
        stats_font = QFont(self.latency_stats_label.font())
        stats_font.setPixelSize(11)
        self.latency_stats_label.setFont(stats_font)
        chart_top.addWidget(self.latency_stats_label)
        chart_layout.addLayout(chart_top)
        self.latency_sparkline = _LatencySparkline(chart_box)
        chart_layout.addWidget(self.latency_sparkline)
        node_row.addWidget(chart_box, 1)

        node_layout.addLayout(node_row)
        self.content_layout.addWidget(node_card)

        # 2) 中部：创建穿透隧道（仅需本地端口 + 外部端口，自动识别占用）
        create_card, create_layout = make_card(20, 14)
        c_header, c_actions = section_header(
            "创建穿透隧道",
            "只需填写本地服务端口与外部公网端口，输入时自动识别端口是否被占用",
        )
        self.port_check_pill = status_pill("等待检测", FIF.INFO)
        c_actions.addWidget(self.port_check_pill)
        self.pick_port_btn = make_button(
            "随机可用端口", transparent=True, icon=FIF.SYNC, on_click=self._pick_random_port
        )
        c_actions.addWidget(self.pick_port_btn)
        create_layout.addWidget(c_header)

        form_row = QHBoxLayout()
        form_row.setSpacing(12)

        self.local_port_edit = LineEdit()
        self.local_port_edit.setValidator(QIntValidator(1, 65535, self))
        self.local_port_edit.setText("8080")
        self.local_port_edit.setPlaceholderText("例如 8080 / 3389")
        self.local_port_edit.textChanged.connect(self._schedule_port_check)
        form_row.addLayout(form_field("本地端口", self.local_port_edit), 2)

        arrow = CaptionLabel("→")
        arrow.setFixedHeight(32)
        arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        form_row.addWidget(arrow, 0, Qt.AlignmentFlag.AlignBottom)

        self.public_port_edit = LineEdit()
        self.public_port_edit.setValidator(QIntValidator(1, 65535, self))
        self.public_port_edit.setText("30010")
        self.public_port_edit.setPlaceholderText("例如 30010（1024-65535）")
        self.public_port_edit.textChanged.connect(self._schedule_port_check)
        form_row.addLayout(form_field("外部端口", self.public_port_edit), 2)

        self.name_edit = LineEdit()
        self.name_edit.setPlaceholderText("备注名称（可选，留空自动命名）")
        form_row.addLayout(form_field("隧道备注", self.name_edit), 3)

        self.create_btn = make_button(
            "创建穿透", primary=True, icon=FIF.ADD, on_click=self._create_tunnel
        )
        form_row.addWidget(self.create_btn, 0, Qt.AlignmentFlag.AlignBottom)
        create_layout.addLayout(form_row)

        status_row = QHBoxLayout()
        status_row.setSpacing(14)
        self.local_port_hint = CaptionLabel("正在检测本机端口监听状态...")
        self.public_port_hint = CaptionLabel("正在检测外部端口是否被占用...")
        self.public_port_hint.setWordWrap(True)
        status_row.addWidget(self.local_port_hint, 1)
        status_row.addWidget(self.public_port_hint, 2)
        create_layout.addLayout(status_row)

        self.content_layout.addWidget(create_card)

        # 3) 底部：我的穿透隧道列表
        list_card, list_outer = make_card(20, 14)
        l_header, l_actions = section_header(
            "我的穿透隧道",
            "自动绑定本机 NPC 服务与唯一穿透节点，支持一键复制公网访问地址",
        )
        self.tunnel_count_pill = CaptionLabel("0 条")
        count_font = QFont(self.tunnel_count_pill.font())
        count_font.setPixelSize(12)
        self.tunnel_count_pill.setFont(count_font)
        l_actions.addWidget(self.tunnel_count_pill)
        list_outer.addWidget(l_header)

        self.list_header_host = QWidget()
        th = QHBoxLayout(self.list_header_host)
        th.setContentsMargins(14, 0, 14, 6)
        th.setSpacing(12)
        th.addWidget(CaptionLabel("隧道与状态"), 1)
        th_local = CaptionLabel("本地端口")
        th_local.setFixedWidth(136)
        th.addWidget(th_local)
        th_pub = CaptionLabel("公网地址")
        th_pub.setFixedWidth(176)
        th.addWidget(th_pub)
        th_act = CaptionLabel("操作")
        th_act.setFixedWidth(240)
        th_act.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        th.addWidget(th_act)
        list_outer.addWidget(self.list_header_host)

        self.list_host = QWidget()
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(8)
        list_outer.addWidget(self.list_host)

        self.empty = EmptyState(
            "还没有穿透隧道",
            "在上方填写本地端口与外部端口，即可创建第一条内网穿透映射。",
            FIF.VPN,
        )
        self.empty.hide()
        list_outer.addWidget(self.empty)

        self.content_layout.addWidget(list_card)
        self.content_layout.addStretch(1)

    # ------------------------------------------------------------------ 定时测速与刷新
    def on_show(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        self.probe_node()
        self.refresh_tunnels()
        self.check_ports_now()

    def _on_second_tick(self) -> None:
        if not self.isVisible():
            return
        self._countdown -= 1
        if self._countdown <= 0:
            self._countdown = self.PROBE_INTERVAL_SEC
            self.probe_node()
        else:
            last_txt = self._node_info.get("checked_at") or "--"
            self.countdown_label.setText(
                f"60s 自动测速 · 下次 {self._countdown}s · 上次 {last_txt}"
            )

    def probe_node(self) -> None:
        if self._node_worker and self._node_worker.isRunning():
            return
        self._countdown = self.PROBE_INTERVAL_SEC
        self._node_worker = FunctionWorker(self.ctx.tunnels.probe_node, parent=self)
        self._node_worker.succeeded.connect(self._on_node_probed)
        self._node_worker.failed.connect(self._on_node_probe_failed)
        self._node_worker.start()

    def _on_node_probed(self, info: dict) -> None:
        info = info if isinstance(info, dict) else {}
        info["checked_at"] = datetime.now().strftime("%H:%M:%S")
        self._node_info = info
        self.node_name_label.setText(str(info.get("name") or "官方穿透节点"))
        addr = str(info.get("server_addr") or "--")
        port = info.get("server_port") or 8024
        msg = str(info.get("message") or "")
        self.node_addr_label.setText(f"节点地址：{addr}:{port} · {msg}")

        online = bool(info.get("online"))
        self.node_state_pill.setText("节点在线" if online else ("离线演示" if not self.ctx.online else "节点离线"))
        self.node_state_pill.set_tone("success" if online else ("warning" if not self.ctx.online else "danger"))

        npc = info.get("npc") or {}
        if npc.get("running"):
            self.npc_state_label.setText("● 本机 NPC 运行中")
        elif npc.get("installed"):
            self.npc_state_label.setText("○ 本机 NPC 未启动")
        else:
            self.npc_state_label.setText("本机 NPC 未安装")

        lat = info.get("latency_ms")
        lat_str, lat_color = latency_text(lat)
        self.latency_value.setText(lat_str if lat is not None else "-- ms")
        if lat is not None:
            self.latency_value.setTextColor(lat_color, lat_color)
            self.latency_sparkline.push(float(lat))
            st = self.latency_sparkline.stats()
            if st:
                self.latency_stats_label.setText(f"峰值 {st[0]:.0f} ms · 平均 {st[1]:.0f} ms")

        self.countdown_label.setText(
            f"60s 自动测速 · 下次 {self._countdown}s · 上次 {info['checked_at']}"
        )

    def _on_node_probe_failed(self, message: str) -> None:
        self.node_state_pill.setText("测速失败")
        self.node_state_pill.set_tone("danger")
        self.node_addr_label.setText(f"节点测速异常：{message}")

    # ------------------------------------------------------------------ 端口占用检测
    def _schedule_port_check(self) -> None:
        self._port_debounce.start()

    def _pick_random_port(self) -> None:
        candidate = self._suggested_port or random.randint(30000, 39999)
        self.public_port_edit.setText(str(candidate))
        self.check_ports_now()

    def check_ports_now(self) -> None:
        local_raw = self.local_port_edit.text().strip()
        public_raw = self.public_port_edit.text().strip()
        if not local_raw.isdigit() or not public_raw.isdigit():
            self._port_available = False
            self.create_btn.setEnabled(False)
            self.port_check_pill.setText("端口无效")
            self.port_check_pill.set_tone("warning")
            self.public_port_hint.setText("请输入 1-65535 之间的有效端口号")
            return
        local_port = int(local_raw)
        public_port = int(public_raw)
        if not (1 <= local_port <= 65535 and 1 <= public_port <= 65535):
            self._port_available = False
            self.create_btn.setEnabled(False)
            self.port_check_pill.setText("端口超限")
            self.port_check_pill.set_tone("warning")
            return
        if self._port_worker and self._port_worker.isRunning():
            return
        self.port_check_pill.setText("检测中...")
        self.port_check_pill.set_tone("accent")
        self._port_worker = FunctionWorker(
            self.ctx.tunnels.check_ports, local_port, public_port, parent=self
        )
        self._port_worker.succeeded.connect(self._on_ports_checked)
        self._port_worker.failed.connect(self._on_port_check_failed)
        self._port_worker.start()

    def _on_ports_checked(self, result: dict) -> None:
        local_port = int(result.get("local_port") or 0)
        public_port = int(result.get("public_port") or 0)
        if result.get("local_listening"):
            self.local_port_hint.setText(f"● 本机 127.0.0.1:{local_port} 正在监听（可直接穿透）")
        else:
            self.local_port_hint.setText(f"○ 本机 127.0.0.1:{local_port} 暂未监听（可预创建映射）")

        available = bool(result.get("public_available"))
        self._port_available = available
        self._suggested_port = result.get("suggested_port")
        self.create_btn.setEnabled(available)
        if available:
            self.port_check_pill.setText("外部端口空闲")
            self.port_check_pill.set_tone("success")
            addr = self._node_info.get("server_addr") or "服务器IP"
            self.public_port_hint.setText(f"公网访问地址预览：{addr}:{public_port}")
        else:
            self.port_check_pill.setText("已被占用")
            self.port_check_pill.set_tone("danger")
            reason = str(result.get("reason") or "端口不可用")
            sug = f"（建议空闲端口：{self._suggested_port}，可点击右上角随机填入）" if self._suggested_port else ""
            self.public_port_hint.setText(f"外部端口 {public_port} 不可用：{reason}{sug}")

    def _on_port_check_failed(self, message: str) -> None:
        self._port_available = True
        self.create_btn.setEnabled(True)
        self.port_check_pill.setText("待提交校验")
        self.port_check_pill.set_tone("")
        self.public_port_hint.setText(f"端口预检失败（提交时将再次校验）：{message}")

    # ------------------------------------------------------------------ 隧道列表 CRUD
    def refresh_tunnels(self) -> None:
        if self._list_worker and self._list_worker.isRunning():
            return
        self._list_worker = FunctionWorker(self.ctx.tunnels.list_tunnels, parent=self)
        self._list_worker.succeeded.connect(self._on_tunnels_loaded)
        self._list_worker.failed.connect(
            lambda msg: self.ctx.notify(f"加载穿透隧道失败：{msg}", "error")
        )
        self._list_worker.start()

    def _on_tunnels_loaded(self, items: list[dict]) -> None:
        self._tunnels = list(items or [])
        self._render_tunnels()

    def _create_tunnel(self) -> None:
        if self._action_worker and self._action_worker.isRunning():
            return
        local_raw = self.local_port_edit.text().strip()
        public_raw = self.public_port_edit.text().strip()
        if not local_raw.isdigit() or not public_raw.isdigit():
            self.ctx.notify("请填写有效的本地端口与外部端口", "warning")
            return
        local_port = int(local_raw)
        public_port = int(public_raw)
        name = self.name_edit.text().strip()
        self.create_btn.setEnabled(False)
        self.create_btn.setText("创建中...")
        self._action_worker = FunctionWorker(
            self.ctx.tunnels.create_tunnel,
            name,
            "127.0.0.1",
            local_port,
            False,
            None,
            public_port,
            parent=self,
        )
        self._action_worker.succeeded.connect(self._on_tunnel_created)
        self._action_worker.failed.connect(self._on_create_failed)
        self._action_worker.finished.connect(self._reset_create_btn)
        self._action_worker.start()

    def _on_tunnel_created(self, tunnel: dict) -> None:
        if not self.ctx.online:
            self.ctx.notify("离线演示：模拟穿透隧道已创建", "info")
        elif tunnel.get("local_error"):
            self.ctx.notify(
                f"穿透隧道已创建，但本机 NPC 同步失败：{tunnel['local_error']}",
                "warning",
            )
        else:
            pub = tunnel.get("public_address") or f":{tunnel.get('public_port')}"
            self.ctx.notify(f"穿透隧道已创建并同步 NPC：{pub}", "success")
        self.name_edit.clear()
        self.refresh_tunnels()
        self.check_ports_now()

    def _on_create_failed(self, message: str) -> None:
        self.ctx.notify(f"创建穿透失败：{message}", "error")
        self.check_ports_now()

    def _reset_create_btn(self) -> None:
        self.create_btn.setEnabled(self._port_available)
        self.create_btn.setText("创建穿透")

    def _render_tunnels(self) -> None:
        clear_layout(self.list_layout)
        count = len(self._tunnels)
        self.tunnel_count_pill.setText(f"{count} 条")
        self.empty.setVisible(count == 0)
        self.list_header_host.setVisible(count > 0)
        self.list_host.setVisible(count > 0)

        mono_font = QFont(self.font())
        mono_font.setPixelSize(12)

        for tunnel in self._tunnels:
            row_card = InsetSurface(12, self.list_host)
            row = QHBoxLayout(row_card)
            row.setContentsMargins(14, 10, 14, 10)
            row.setSpacing(12)

            name_wrap = QHBoxLayout()
            name_wrap.setSpacing(10)
            name_wrap.addWidget(accent_icon_badge(FIF.CONNECT, "#3b82f6", 32, 16))
            col = QVBoxLayout()
            col.setSpacing(2)
            col.addWidget(StrongBodyLabel(str(tunnel.get("name") or "未命名隧道")))
            enabled = bool(tunnel.get("enabled", True))
            status_row = QHBoxLayout()
            status_row.setSpacing(6)
            status_row.addWidget(
                status_pill(
                    "运行中" if enabled else "已停用",
                    FIF.ACCEPT if enabled else FIF.PAUSE,
                    tone="success" if enabled else "warning",
                )
            )
            status_row.addStretch(1)
            col.addLayout(status_row)
            name_wrap.addLayout(col, 1)
            row.addLayout(name_wrap, 1)

            pub_addr = str(
                tunnel.get("public_address")
                or (
                    f"{tunnel.get('server_addr') or self._node_info.get('server_addr') or '公网'}:{tunnel.get('public_port')}"
                    if tunnel.get("public_port")
                    else "待分配"
                )
            )
            local_lbl = CaptionLabel(
                f"{tunnel.get('local_host', '127.0.0.1')}:{tunnel.get('local_port')}"
            )
            local_lbl.setFont(mono_font)
            local_lbl.setFixedWidth(136)
            local_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row.addWidget(local_lbl)

            pub_lbl = CaptionLabel(pub_addr)
            pub_lbl.setFont(mono_font)
            pub_lbl.setFixedWidth(176)
            pub_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row.addWidget(pub_lbl)

            actions_host = QWidget()
            actions_host.setFixedWidth(240)
            actions = QHBoxLayout(actions_host)
            actions.setContentsMargins(0, 0, 0, 0)
            actions.setSpacing(4)
            actions.addStretch(1)
            actions.addWidget(
                make_button(
                    "复制",
                    transparent=True,
                    icon=FIF.COPY,
                    tooltip="复制公网地址",
                    on_click=lambda _=False, addr=pub_addr: self._copy_address(addr),
                )
            )
            actions.addWidget(
                make_button(
                    "同步",
                    transparent=True,
                    icon=FIF.SYNC,
                    tooltip="同步到本机 NPC 服务",
                    on_click=lambda _=False, t=tunnel: self._apply_tunnel(t),
                )
            )
            actions.addWidget(
                make_button(
                    "停用" if enabled else "启用",
                    transparent=True,
                    on_click=lambda _=False, t=tunnel, nxt=not enabled: self._toggle_tunnel(t, nxt),
                )
            )
            actions.addWidget(
                icon_button(
                    FIF.EDIT,
                    tooltip="编辑端口与名称",
                    on_click=lambda _=False, t=tunnel: self._edit_tunnel(t),
                )
            )
            actions.addWidget(
                icon_button(
                    FIF.DELETE,
                    tooltip="删除隧道",
                    on_click=lambda _=False, t=tunnel: self._delete_tunnel(t),
                )
            )
            row.addWidget(actions_host)
            self.list_layout.addWidget(row_card)

    def _copy_address(self, address: str) -> None:
        QApplication.clipboard().setText(address)
        self.ctx.notify(f"已复制公网地址：{address}", "success")

    def _apply_tunnel(self, tunnel: dict) -> None:
        if not self.ctx.online:
            self.ctx.notify("离线演示模式不会写入本机 npc.conf", "info")
            return
        if self._action_worker and self._action_worker.isRunning():
            return
        self._action_worker = FunctionWorker(self.ctx.tunnels.apply_tunnel, tunnel, parent=self)
        self._action_worker.succeeded.connect(
            lambda _r: self.ctx.notify("已同步到本机 NPC 服务", "success")
        )
        self._action_worker.failed.connect(
            lambda msg: self.ctx.notify(f"同步 NPC 失败：{msg}", "error")
        )
        self._action_worker.start()

    def _toggle_tunnel(self, tunnel: dict, enabled: bool) -> None:
        if self._action_worker and self._action_worker.isRunning():
            return
        self._action_worker = FunctionWorker(
            self.ctx.tunnels.set_enabled, tunnel, enabled, parent=self
        )
        self._action_worker.succeeded.connect(lambda _r: self.refresh_tunnels())
        self._action_worker.failed.connect(
            lambda msg: self.ctx.notify(f"切换状态失败：{msg}", "error")
        )
        self._action_worker.start()

    def _edit_tunnel(self, tunnel: dict) -> None:
        dlg = IntranetTunnelEditDialog(self.ctx, tunnel, self)
        if dlg.exec():
            self.ctx.notify("穿透隧道已更新", "success")
            self.refresh_tunnels()
            self.check_ports_now()

    def _delete_tunnel(self, tunnel: dict) -> None:
        if not ask_confirm(
            self, "删除穿透隧道", f"确定删除「{tunnel.get('name')}」并释放外部端口？"
        ):
            return
        if self._action_worker and self._action_worker.isRunning():
            return
        self._action_worker = FunctionWorker(self.ctx.tunnels.delete_tunnel, tunnel, parent=self)
        self._action_worker.succeeded.connect(self._on_deleted)
        self._action_worker.failed.connect(
            lambda msg: self.ctx.notify(f"删除失败：{msg}", "error")
        )
        self._action_worker.start()

    def _on_deleted(self, _res: dict) -> None:
        self.ctx.notify("穿透隧道已删除", "success")
        self.refresh_tunnels()
        self.check_ports_now()
