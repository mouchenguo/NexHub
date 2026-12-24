"""内嵌账户登录面板：左侧登录/注册表单 + 右侧品牌特性宣传，不创建独立窗口。"""
from __future__ import annotations

import re

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QIntValidator,
    QKeyEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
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
    LineEdit,
    PasswordLineEdit,
    SegmentedWidget,
    StrongBodyLabel,
    Theme,
    TitleLabel,
    TransparentToolButton,
    isDarkTheme,
)

from ..config import build_server_url, split_server_url
from ..paths import VERSION, remembered_avatar_path, resource_path
from ..widgets.common import accent_icon_badge, build_default_avatar, make_button
from ..widgets.surface import (
    SurfaceCard,
    capture_widget_backdrop,
    connect_surface_changed,
    current_surface_mode,
    glass_control_qss,
    paint_ambient_backdrop,
    paint_glass_panel,
)


class _PromoShowcasePane(QFrame):
    """登录卡片右侧品牌宣传面板：深色蓝紫渐变 + 特性亮点卡片。"""

    close_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("LoginPromoPane")
        self._bg_pixmap = QPixmap()
        banner_file = resource_path("banners/banner_cloud.png")
        if banner_file.is_file():
            self._bg_pixmap.load(str(banner_file))
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 26, 24)
        layout.setSpacing(14)

        top_row = QHBoxLayout()
        badge = QLabelPill(f"NexHub v{VERSION}", self)
        top_row.addWidget(badge)
        top_row.addStretch(1)
        close_btn = TransparentToolButton(FIF.CLOSE.icon(Theme.DARK), self)
        close_btn.setFixedSize(32, 32)
        close_btn.setToolTip("关闭 (Esc)")
        close_btn.setStyleSheet(
            "TransparentToolButton {"
            "background-color: rgba(255, 255, 255, 18);"
            "border: 1px solid rgba(255, 255, 255, 32);"
            "border-radius: 16px;"
            "}"
            "TransparentToolButton:hover {"
            "background-color: rgba(255, 255, 255, 36);"
            "}"
        )
        close_btn.clicked.connect(self.close_requested.emit)
        top_row.addWidget(close_btn)
        layout.addLayout(top_row)

        title = BodyLabel("云端网盘、异地组网与远程桌面")
        title.setWordWrap(True)
        title.setTextColor(QColor("#f8fafc"), QColor("#f8fafc"))
        title.setStyleSheet("font-size: 20px; font-weight: 600; color: #f8fafc;")
        layout.addWidget(title)

        subtitle = CaptionLabel(
            "连接团队服务器节点，在同一工作台管理文件共享、直连组网与远程主机。"
        )
        subtitle.setWordWrap(True)
        subtitle.setTextColor(QColor(203, 213, 225, 220), QColor(203, 213, 225, 220))
        subtitle.setStyleSheet("font-size: 12px; color: rgba(203, 213, 225, 220);")
        layout.addWidget(subtitle)
        layout.addSpacing(8)

        features = (
            (
                FIF.CLOUD,
                "云端个人网盘与文件共享",
                "支持 OSS 长期存储与临时直传，网页与客户端均可按需下载",
            ),
            (
                FIF.CONNECT,
                "免配置异地组网与内网穿透",
                "自动分配虚拟 IP 与端口映射，局域网设备一键直连",
            ),
            (
                FIF.PROJECTOR,
                "本机加密 RDP 远程主机",
                "DPAPI 硬件级加密保存凭据，自动感知同账号在线设备",
            ),
        )
        for icon, heading, desc in features:
            card = QFrame(self)
            card.setObjectName("LoginFeatureCard")
            card.setStyleSheet(
                "QFrame#LoginFeatureCard {"
                "background-color: rgba(255, 255, 255, 12);"
                "border: 1px solid rgba(255, 255, 255, 24);"
                "border-radius: 12px;"
                "}"
            )
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 12, 12, 12)
            row.setSpacing(12)
            icon_box = QFrame(card)
            icon_box.setObjectName("LoginFeatureIcon")
            icon_box.setFixedSize(32, 32)
            icon_box.setStyleSheet(
                "QFrame#LoginFeatureIcon {"
                "background-color: rgba(255, 255, 255, 16);"
                "border: 1px solid rgba(255, 255, 255, 28);"
                "border-radius: 8px;"
                "}"
            )
            icon_wrap = QHBoxLayout(icon_box)
            icon_wrap.setContentsMargins(0, 0, 0, 0)
            ic = TransparentToolButton(icon.icon(Theme.DARK), icon_box)
            ic.setFixedSize(28, 28)
            ic.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            ic.setStyleSheet("background: transparent; border: none;")
            icon_wrap.addWidget(ic)
            row.addWidget(icon_box)

            text_col = QVBoxLayout()
            text_col.setSpacing(4)
            h_lbl = StrongBodyLabel(heading)
            h_lbl.setTextColor(QColor("#f8fafc"), QColor("#f8fafc"))
            h_lbl.setStyleSheet("font-size: 13px; color: #f8fafc; background: transparent; border: none;")
            d_lbl = CaptionLabel(desc)
            d_lbl.setWordWrap(True)
            d_lbl.setTextColor(QColor(203, 213, 225, 210), QColor(203, 213, 225, 210))
            d_lbl.setStyleSheet("font-size: 12px; color: rgba(203, 213, 225, 210); background: transparent; border: none;")
            text_col.addWidget(h_lbl)
            text_col.addWidget(d_lbl)
            row.addLayout(text_col, 1)
            layout.addWidget(card)

        layout.addStretch(1)

        footer = CaptionLabel("Ed25519 离线签名更新 · 客户端不保存云端密钥")
        footer.setTextColor(QColor(148, 163, 184, 210), QColor(148, 163, 184, 210))
        footer.setStyleSheet("font-size: 11px; color: rgba(148, 163, 184, 210);")
        layout.addWidget(footer)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        w, h = self.width(), self.height()
        path = QPainterPath()
        # 仅右侧圆角，左侧与表单区无缝拼接
        r = 16.0
        path.moveTo(0, 0)
        path.lineTo(w - r, 0)
        path.quadTo(w, 0, w, r)
        path.lineTo(w, h - r)
        path.quadTo(w, h, w - r, h)
        path.lineTo(0, h)
        path.closeSubpath()
        painter.setClipPath(path)

        grad = QLinearGradient(0, 0, w, h)
        grad.setColorAt(0.0, QColor("#0d1320"))
        grad.setColorAt(0.55, QColor("#121c30"))
        grad.setColorAt(1.0, QColor("#18294a"))
        painter.fillRect(0, 0, w, h, grad)

        if not self._bg_pixmap.isNull():
            painter.save()
            painter.setOpacity(0.18)
            scaled = self._bg_pixmap.scaled(
                w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
            )
            painter.drawPixmap(0, 0, scaled)
            painter.restore()


class QLabelPill(CaptionLabel):
    """宣传区顶部半透徽章。"""

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setText(text)
        self.setTextColor(QColor("#e2ecff"), QColor("#e2ecff"))
        self.setStyleSheet(
            "background-color: rgba(255, 255, 255, 28);"
            "border: 1px solid rgba(255, 255, 255, 48);"
            "border-radius: 11px;"
            "padding: 3px 10px;"
            "font-size: 11px;"
            "font-weight: 600;"
        )


class _RememberedAccountCard(QFrame):
    """登录按钮下方的单账号快捷一键登录玻璃卡片。"""

    clicked = pyqtSignal()
    remove_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._hovered = False
        self.setFixedHeight(66)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击使用本机保存的凭据一键登录")

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 10, 10)
        row.setSpacing(10)

        self.avatar = AvatarWidget(self)
        self.avatar.setRadius(20)
        row.addWidget(self.avatar)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self.name_label = StrongBodyLabel("")
        top_row.addWidget(self.name_label)
        self.role_badge = CaptionLabel("管理员")
        self.role_badge.setStyleSheet(
            "background-color: rgba(59, 130, 246, 36);"
            "color: #60a5fa;"
            "border: 1px solid rgba(96, 165, 250, 64);"
            "border-radius: 6px;"
            "padding: 1px 6px;"
            "font-size: 11px;"
        )
        self.role_badge.hide()
        top_row.addWidget(self.role_badge)
        top_row.addStretch(1)
        text_col.addLayout(top_row)

        self.sub_label = CaptionLabel("")
        text_col.addWidget(self.sub_label)
        row.addLayout(text_col, 1)

        self.action_label = CaptionLabel("一键登录 →")
        self.action_label.setStyleSheet(
            "color: #60a5fa; font-size: 11px; font-weight: 600; background: transparent; border: none;"
        )
        row.addWidget(self.action_label)

        self.remove_btn = TransparentToolButton(FIF.CLOSE, self)
        self.remove_btn.setFixedSize(26, 26)
        self.remove_btn.setToolTip("移除已记住的账号")
        self.remove_btn.clicked.connect(self.remove_requested.emit)
        row.addWidget(self.remove_btn)

    def set_account(self, display_name: str, username: str, role: str, server_url: str) -> None:
        self.name_label.setText(display_name or username)
        self.role_badge.setVisible(role == "admin")
        _, host, port = split_server_url(server_url or "")
        server_txt = f"{host}:{port}" if host else ""
        self.sub_label.setText(f"@{username} · {server_txt}" if server_txt else f"@{username}")

        avatar_file = remembered_avatar_path()
        pix = QPixmap(str(avatar_file)) if avatar_file.is_file() else QPixmap()
        if not pix.isNull():
            self.avatar.setImage(pix)
        else:
            self.avatar.setImage(build_default_avatar(display_name or username, 96))
        self.avatar.setRadius(20)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.pos())
            and not self.remove_btn.geometry().contains(event.pos())
            and self.isEnabled()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        rect = QRectF(0.6, 0.6, self.width() - 1.2, self.height() - 1.2)
        paint_glass_panel(
            painter,
            rect,
            12.0,
            kind="card",
            hovered=self._hovered,
            selected=self._hovered,
        )


class AccountPanel(QWidget):
    """左侧登录/注册表单 + 右侧品牌宣传的双栏登录面板。"""

    settings_requested = pyqtSignal()

    CARD_WIDTH = 880

    def __init__(self, ctx, parent: QWidget):
        super().__init__(parent)
        self.ctx = ctx
        self._worker = None
        self.setObjectName("AccountPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._build()
        self.ctx.theme.theme_changed.connect(self._sync_background)
        connect_surface_changed(self._sync_background)
        self._sync_background()
        self._sync_state()
        self.hide()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 20)
        outer.addStretch(1)

        row = QHBoxLayout()
        row.addStretch(1)
        self.card = SurfaceCard(self, radius=16)
        self.card.setObjectName("AccountCard")
        self.card.setFixedWidth(self.CARD_WIDTH)
        self.card.setMinimumHeight(560)

        card_layout = QHBoxLayout(self.card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        # 左栏：登录 / 注册表单
        self.left_pane = QWidget(self.card)
        self.left_pane.setFixedWidth(410)
        self.login_page = self.left_pane
        left_layout = QVBoxLayout(self.left_pane)
        left_layout.setContentsMargins(28, 24, 28, 22)
        left_layout.setSpacing(10)

        head = QHBoxLayout()
        self.auth_title = TitleLabel("登录 NexHub")
        head.addWidget(self.auth_title)
        head.addStretch(1)
        self.auth_segment = SegmentedWidget()
        self.auth_segment.addItem("login", "登录")
        self.auth_segment.addItem("register", "注册")
        self.auth_segment.setFixedWidth(148)
        self.auth_segment.currentItemChanged.connect(self._on_auth_mode_changed)
        head.addWidget(self.auth_segment)
        left_layout.addLayout(head)

        left_layout.addWidget(CaptionLabel("服务器 IP / 域名与端口"))
        server_row = QHBoxLayout()
        server_row.setSpacing(8)
        self.server_host_edit = LineEdit()
        self.server_host_edit.setPlaceholderText("例如 47.108.130.177")
        server_row.addWidget(self.server_host_edit, 1)
        self.server_port_edit = LineEdit()
        self.server_port_edit.setValidator(QIntValidator(1, 65535, self))
        self.server_port_edit.setPlaceholderText("80")
        self.server_port_edit.setFixedWidth(74)
        server_row.addWidget(self.server_port_edit)
        left_layout.addLayout(server_row)

        self.protocol_segment = SegmentedWidget()
        self.protocol_segment.addItem("http", "HTTP")
        self.protocol_segment.addItem("https", "HTTPS")
        left_layout.addWidget(self.protocol_segment)
        left_layout.addSpacing(2)

        self.auth_stack = QStackedWidget()
        self.login_form = self._build_login_form()
        self.register_form = self._build_register_form()
        self.auth_stack.addWidget(self.login_form)
        self.auth_stack.addWidget(self.register_form)
        left_layout.addWidget(self.auth_stack, 1)

        bottom_row = QHBoxLayout()
        bottom_row.addWidget(
            make_button(
                "系统设置",
                transparent=True,
                icon=FIF.SETTING,
                on_click=self._open_settings,
            )
        )
        bottom_row.addStretch(1)
        bottom_row.addWidget(
            make_button("暂不登录，先体验", transparent=True, on_click=self.close_panel)
        )
        left_layout.addLayout(bottom_row)

        card_layout.addWidget(self.left_pane)

        # 右栏：品牌宣传区
        self.promo_pane = _PromoShowcasePane(self.card)
        self.promo_pane.close_requested.connect(self.close_panel)
        card_layout.addWidget(self.promo_pane, 1)

        row.addWidget(self.card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

    def _build_login_form(self) -> QWidget:
        form = QWidget()
        layout = QVBoxLayout(form)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        layout.addWidget(CaptionLabel("账号或昵称"))
        self.username_edit = LineEdit()
        self.username_edit.setPlaceholderText("请输入用户名或昵称")
        layout.addWidget(self.username_edit)

        layout.addWidget(CaptionLabel("密码"))
        self.password_edit = PasswordLineEdit()
        self.password_edit.setPlaceholderText("请输入密码")
        self.password_edit.returnPressed.connect(self._login)
        layout.addWidget(self.password_edit)

        self.remember_check = CheckBox("记住我（本机 DPAPI 加密保存）")
        layout.addWidget(self.remember_check)

        self.login_status = CaptionLabel("")
        self.login_status.setWordWrap(True)
        layout.addWidget(self.login_status)

        self.login_button = make_button(
            "登录 NexHub", primary=True, on_click=self._login
        )
        layout.addWidget(self.login_button)

        self.quick_login_wrap = QWidget(form)
        qw_layout = QVBoxLayout(self.quick_login_wrap)
        qw_layout.setContentsMargins(0, 6, 0, 0)
        qw_layout.setSpacing(6)
        qw_layout.addWidget(CaptionLabel("已记住的账号 · 点击卡片一键登录"))
        self.quick_login_card = _RememberedAccountCard(self.quick_login_wrap)
        self.quick_login_card.clicked.connect(self._quick_login)
        self.quick_login_card.remove_requested.connect(self._forget_saved_account)
        qw_layout.addWidget(self.quick_login_card)
        self.quick_login_wrap.hide()
        layout.addWidget(self.quick_login_wrap)

        layout.addStretch(1)
        return form

    def _build_register_form(self) -> QWidget:
        form = QWidget()
        layout = QVBoxLayout(form)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)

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

        self.register_button = make_button(
            "提交注册", primary=True, icon=FIF.ADD, on_click=self._register
        )
        layout.addWidget(self.register_button)
        layout.addStretch(1)
        return form

    # ------------------------------------------------------------------
    def _on_auth_mode_changed(self, route_key: str) -> None:
        registering = route_key == "register"
        self.auth_stack.setCurrentWidget(
            self.register_form if registering else self.login_form
        )
        self.auth_title.setText("注册 NexHub" if registering else "登录 NexHub")
        if registering:
            self.register_username_edit.setFocus()
        else:
            self.username_edit.setFocus()

    def _open_settings(self) -> None:
        self.close_panel()
        self.settings_requested.emit()

    def _sync_server_fields(self) -> None:
        scheme, host, port = split_server_url(self.ctx.config.server_url)
        self.server_host_edit.setText(host)
        self.server_port_edit.setText(str(port))
        self.protocol_segment.setCurrentItem(scheme)

    def _server_port(self) -> int | None:
        text = self.server_port_edit.text().strip()
        if not text.isdigit():
            return None
        port = int(text)
        return port if 1 <= port <= 65535 else None

    def _sync_state(self) -> None:
        self.remember_check.setChecked(bool(self.ctx.config.remember_me))
        self._sync_remembered_card()

    def _sync_remembered_card(self) -> None:
        if not hasattr(self, "quick_login_wrap"):
            return
        cfg = self.ctx.config
        saved = cfg.saved_account if isinstance(cfg.saved_account, dict) else {}
        username = str(saved.get("username") or "").strip()
        has_saved = bool(cfg.remember_me and cfg.credential_enc and username)
        if has_saved:
            self.quick_login_card.set_account(
                str(saved.get("display_name") or username),
                username,
                str(saved.get("role") or "user"),
                str(saved.get("server_url") or cfg.server_url),
            )
            if not self.username_edit.text().strip():
                self.username_edit.setText(username)
        self.quick_login_wrap.setVisible(has_saved)

    def _sync_background(self, *_args) -> None:
        dark = isDarkTheme()
        glass = current_surface_mode() == "liquid_glass"
        if glass:
            card_bg = "rgba(16, 22, 38, 236)" if dark else "rgba(255, 255, 255, 242)"
            border = "rgba(255, 255, 255, 42)" if dark else "rgba(24, 54, 108, 28)"
            card_css = (
                f"QWidget#AccountCard {{"
                f"background-color: {card_bg};"
                f"border: 1px solid {border};"
                f"border-radius: 16px;"
                f"}}"
            )
        else:
            card_bg = "#161b24" if dark else "#ffffff"
            border = "rgba(255, 255, 255, 26)" if dark else "rgba(15, 23, 42, 22)"
            card_css = (
                f"QWidget#AccountCard {{"
                f"background-color: {card_bg};"
                f"border: 1px solid {border};"
                f"border-radius: 16px;"
                f"}}"
            )
        self.setStyleSheet(
            f"QWidget#AccountPanel {{ background-color: transparent; }}"
            + card_css
            + glass_control_qss()
        )
        self.card.update()
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        alpha = 196 if current_surface_mode() == "liquid_glass" else 228
        paint_ambient_backdrop(painter, self.width(), self.height(), alpha=alpha)

    def sync_geometry(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        title_bar = getattr(parent, "titleBar", None)
        top = title_bar.height() if title_bar is not None else 32
        self.setGeometry(0, top, parent.width(), max(0, parent.height() - top))
        card_w = min(self.CARD_WIDTH, max(680, parent.width() - 48))
        self.card.setFixedWidth(card_w)
        show_promo = parent.width() >= 760
        self.promo_pane.setVisible(show_promo)
        if not show_promo:
            self.card.setFixedWidth(min(440, max(340, parent.width() - 36)))

    def open_panel(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.sync_geometry()
        self._sync_background()
        self._sync_server_fields()
        self._sync_state()
        self.card.set_custom_backdrop(None)
        self.show()
        self.raise_()
        title_bar = getattr(parent, "titleBar", None)
        if title_bar is not None:
            title_bar.raise_()
        if self.auth_segment.currentRouteKey() == "register":
            self.register_username_edit.setFocus()
        else:
            self.username_edit.setFocus()

    def close_panel(self) -> None:
        self.card.set_custom_backdrop(None)
        self.hide()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt 命名
        if event.key() == Qt.Key.Key_Escape:
            self.close_panel()
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ 登录与注册
    def _server_url_or_error(self) -> tuple[str, str]:
        host = self.server_host_edit.text().strip()
        if not host:
            return "", "请填写服务器 IP 或域名"
        port = self._server_port()
        if port is None:
            return "", "请填写有效的端口号（1-65535）"
        scheme = self.protocol_segment.currentRouteKey() or "http"
        server_url = build_server_url(scheme, host, port)
        if not server_url:
            return "", "服务器地址无效"
        return server_url, ""

    def _login(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        username = self.username_edit.text().strip()
        password = self.password_edit.text()
        if not username or not password:
            self.login_status.setText("请填写账号/昵称与密码")
            return
        server_url, error = self._server_url_or_error()
        if error:
            self.login_status.setText(error)
            return
        self.ctx.config.server_url = server_url
        self.ctx.config.save()
        self._sync_server_fields()
        self.login_button.setEnabled(False)
        self.login_button.setText("正在登录...")
        self.quick_login_card.setEnabled(False)
        self.login_status.setText("正在连接服务器...")
        from ..workers import FunctionWorker

        self._worker = FunctionWorker(
            self.ctx.login, username, password, self.remember_check.isChecked(), parent=self
        )
        self._worker.succeeded.connect(self._on_login_success)
        self._worker.failed.connect(self._on_login_failed)
        self._worker.start()

    def _quick_login(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        saved = self.ctx.config.saved_account if isinstance(self.ctx.config.saved_account, dict) else {}
        saved_url = str(saved.get("server_url") or "").strip()
        if saved_url:
            scheme, host, port = split_server_url(saved_url)
            self.server_host_edit.setText(host)
            self.server_port_edit.setText(str(port))
            self.protocol_segment.setCurrentItem(scheme)
        self.login_button.setEnabled(False)
        self.login_button.setText("正在一键登录...")
        self.quick_login_card.setEnabled(False)
        self.login_status.setText("正在使用已记住凭据登录...")
        from ..workers import FunctionWorker

        self._worker = FunctionWorker(self.ctx.quick_login_remembered, parent=self)
        self._worker.succeeded.connect(self._on_login_success)
        self._worker.failed.connect(self._on_login_failed)
        self._worker.start()

    def _forget_saved_account(self) -> None:
        self.ctx.forget_remembered_account()
        self.remember_check.setChecked(False)
        self._sync_remembered_card()
        self.login_status.setText("已移除记住的账号")

    def _on_login_success(self, _user: dict) -> None:
        self.login_button.setEnabled(True)
        self.login_button.setText("登录 NexHub")
        self.quick_login_card.setEnabled(True)
        self.password_edit.clear()
        self.username_edit.setText(self.ctx.config.username)
        self._sync_remembered_card()
        self.login_status.setText("登录成功")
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
        self.quick_login_card.setEnabled(True)
        self._sync_remembered_card()
        self.login_status.setText(f"登录失败：{message}")

    def _register(self) -> None:
        if self._worker and self._worker.isRunning():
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
        server_url, error = self._server_url_or_error()
        if error:
            self.register_status.setText(error)
            return
        self.ctx.config.server_url = server_url
        self.ctx.config.save()
        self._sync_server_fields()
        self.register_button.setEnabled(False)
        self.register_button.setText("正在提交...")
        self.register_status.setText("正在提交注册信息...")
        from ..workers import FunctionWorker

        self._worker = FunctionWorker(
            self.ctx.register, username, password, display_name, parent=self
        )
        self._worker.succeeded.connect(self._on_register_success)
        self._worker.failed.connect(self._on_register_failed)
        self._worker.start()

    def _on_register_success(self, result: dict) -> None:
        self.register_button.setEnabled(True)
        self.register_button.setText("提交注册")
        result = result if isinstance(result, dict) else {}
        message = str(result.get("message") or "注册成功")
        self.register_password_edit.clear()
        self.register_confirm_edit.clear()
        if result.get("token"):
            self.register_status.setText(message)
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
