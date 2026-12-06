"""离屏 GUI 冒烟测试（开发用）。

运行：
    python tests/smoke_gui.py
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
CLIENT_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = CLIENT_ROOT.parent
DATA_DIR = PROJECT_ROOT / ".tmp" / "gui_data"
SHOT_DIR = PROJECT_ROOT / ".tmp" / "screenshots"
os.environ.setdefault("NEXHUB_DATA_DIR", str(DATA_DIR))
os.environ.setdefault("NEXHUB_NPC_AUTO_INSTALL", "0")
sys.path.insert(0, str(CLIENT_ROOT))

from PyQt6.QtGui import QFont, QFontDatabase  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from nexhub.app import MainWindow  # noqa: E402
from nexhub.config import AppConfig  # noqa: E402
from nexhub.context import AppContext  # noqa: E402
from nexhub.theme import ThemeManager  # noqa: E402


def pump(app: QApplication, seconds: float = 0.8) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)


def main() -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    for font_file in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "seguisb.ttf"):
        path = Path("C:/Windows/Fonts") / font_file
        if path.exists():
            QFontDatabase.addApplicationFont(str(path))
    app.setFont(QFont("Microsoft YaHei UI", 9))

    config = AppConfig.load()
    config.demo_mode = True
    config.username = "demo"
    config.display_name = "本地体验用户"
    config.theme = "dark"
    config.save()

    theme = ThemeManager(app, config)
    ctx = AppContext(config, theme)
    window = MainWindow(ctx)
    window.resize(1360, 880)
    window.show()
    window.navigationInterface.expand(useAni=False)
    pump(app, 2.0)

    pages = [
        "home",
        "my_shares",
        "square",
        "rdp",
        "plugin_market",
    ]
    for page in pages:
        window.navigate(page)
        pump(app, 0.9)
        window.grab().save(str(SHOT_DIR / f"{page}_dark.png"))
        print("captured", page, "dark")

    # 额外验证「我的网盘」填充数据后的渲染效果
    window.navigate("my_shares")
    pump(app, 0.4)
    shares_page = window._pages.get("my_shares")
    if shares_page is not None:
        old_demo_mode, old_token = config.demo_mode, config.token
        config.demo_mode = False
        config.token = "preview-token"
        shares_page._drive = {
            "used": int(2.2 * 1024 ** 3),
            "drive_used": int(1.4 * 1024 ** 3),
            "quota": 100 * 1024 ** 3,
            "items": [
                {"id": 1, "name": "v2rayN.exe", "path": "Clash Verge(代理)/v2rayN.exe", "size": 238_800_000, "created_at": "2026-12-05T08:00:00Z"},
                {"id": 2, "name": "jdk-21.zip", "path": "JDK/jdk-21.zip", "size": 847_800_000, "created_at": "2026-12-04T18:00:00Z"},
                {"id": 3, "name": "截图120402.jpg", "path": "截图120402.jpg", "size": 532_100, "created_at": "2026-12-05T01:00:00Z"},
            ],
        }
        shares_page._render_drive()
        shares_page._render()
        pump(app, 0.4)
        window.grab().save(str(SHOT_DIR / "my_shares_populated_dark.png"))
        config.demo_mode = old_demo_mode
        config.token = old_token

    theme.set_theme("light")
    pump(app, 1.0)
    for page in ("home", "my_shares"):
        window.navigate(page)
        pump(app, 0.6)
        window.grab().save(str(SHOT_DIR / f"{page}_light.png"))
        print("captured", page, "light")

    # 额外验证管理员「服务器管理」页面（原仪表盘）渲染与标签切换
    config.role = "admin"
    ctx.workspace.set_admin(True)
    ctx.workspace_changed.emit()
    pump(app, 0.4)
    window.navigate("dashboard")
    pump(app, 0.6)
    dash_page = window._pages.get("dashboard")
    assert dash_page is not None and dash_page.title == "服务器管理"
    dash_page._apply({
        "ok": True,
        "users_status": 200,
        "data": {
            "usage": {"oss_used": int(3.4 * 1024 ** 3), "oss_quota": 100 * 1024 ** 3, "oss_percent": 3, "active_shares": 11, "downloads": 97, "users": 7, "pending_users": 1, "drive_files": 28},
            "server": {"version": "0.1.9-beta", "uptime": "3天 14小时", "oss_mode": "oss"},
            "logs": [
                {"level": "info", "scope": "auth", "actor": "admin", "message": "用户登录：admin (客户端 v0.1.9-beta)", "created_at": "2026-12-05T10:15:00Z"},
                {"level": "warning", "scope": "admin", "actor": "admin", "message": "调整用户配额：demo -> 20 GB", "created_at": "2026-12-05T09:50:00Z"},
            ],
        },
        "users_resp": {
            "global_quota": 100 * 1024 ** 3,
            "auto_approve": False,
            "items": [
                {"id": 1, "username": "admin", "display_name": "Mosaicing", "role": "admin", "status": "approved", "enabled": True, "oss_used": int(2.2 * 1024 ** 3), "oss_quota": 100 * 1024 ** 3, "custom_quota": None, "share_count": 4, "drive_count": 12},
                {"id": 2, "username": "alice", "display_name": "Alice", "role": "user", "status": "pending", "enabled": True, "oss_used": 0, "oss_quota": 100 * 1024 ** 3, "custom_quota": None, "share_count": 0, "drive_count": 0},
                {"id": 3, "username": "demo", "display_name": "测试账号", "role": "user", "status": "approved", "enabled": True, "oss_used": int(1.2 * 1024 ** 3), "oss_quota": 20 * 1024 ** 3, "custom_quota": 20 * 1024 ** 3, "share_count": 2, "drive_count": 8},
                {"id": 4, "username": "banned_u", "display_name": "违规账号", "role": "user", "status": "approved", "enabled": False, "oss_used": 0, "oss_quota": 100 * 1024 ** 3, "custom_quota": None, "share_count": 0, "drive_count": 0},
            ],
        },
        "shares": [],
        "settings": {"oss_quota_gb": 100, "oss_network": "public", "registration_auto_approve": False, "oss_mode": "oss", "oss_bucket": "nexhub-prod", "oss_endpoint": "oss-cn-chengdu.aliyuncs.com", "nps_ready": True, "nps_server": "47.108.130.177:8024"},
    })
    pump(app, 0.3)
    window.grab().save(str(SHOT_DIR / "dashboard_light.png"))
    dash_page.tab_segment.setCurrentItem("users")
    pump(app, 0.3)
    window.grab().save(str(SHOT_DIR / "dashboard_users_light.png"))
    theme.set_theme("dark")
    pump(app, 0.6)
    dash_page.tab_segment.setCurrentItem("overview")
    pump(app, 0.3)
    window.grab().save(str(SHOT_DIR / "dashboard_dark.png"))
    dash_page.tab_segment.setCurrentItem("users")
    pump(app, 0.3)
    window.grab().save(str(SHOT_DIR / "dashboard_users_dark.png"))
    config.role = "user"
    ctx.workspace.set_admin(False)
    ctx.workspace_changed.emit()
    pump(app, 0.3)
    theme.set_theme("light")
    pump(app, 0.4)

    window._show_account_panel()
    pump(app, 0.5)
    print(
        "embedded account panel:",
        window.account_panel.isVisible()
        and window.account_panel.left_pane.isVisible(),
    )
    window.grab().save(str(SHOT_DIR / "account_login_light.png"))
    window.account_panel.auth_segment.setCurrentItem("register")
    pump(app, 0.3)
    print(
        "register form:",
        window.account_panel.auth_stack.currentWidget()
        is window.account_panel.register_form
        and bool(window.account_panel.register_username_edit.placeholderText()),
    )
    window.grab().save(str(SHOT_DIR / "account_register_light.png"))
    window.account_panel.auth_segment.setCurrentItem("login")
    theme.set_theme("dark")
    pump(app, 0.4)
    window.grab().save(str(SHOT_DIR / "account_login_dark.png"))

    # 验证「记住我」单账号快捷一键登录卡片
    from nexhub.services.credential_store import CredentialStore

    config.remember_me = True
    config.auto_login_enabled = False
    config.credential_enc = CredentialStore.save("admin", "AdminPass1234")
    config.saved_account = {
        "username": "admin",
        "display_name": "Mosaicing",
        "role": "admin",
        "server_url": "http://47.108.130.177:80",
    }
    window.open_account_panel()
    pump(app, 0.4)
    assert window.account_panel.quick_login_wrap.isVisible()
    window.grab().save(str(SHOT_DIR / "account_quick_login_dark.png"))
    config.clear_remembered_account()
    window.account_panel.close_panel()
    pump(app, 0.2)

    # 验证双栏设置中心：外观（深色）+ 下载与传输（深色）+ 搜索过滤 + 在线用户设置页
    window.open_settings("appearance")
    pump(app, 0.4)
    window.grab().save(str(SHOT_DIR / "settings_appearance_dark.png"))
    window.open_settings("transfer")
    pump(app, 0.4)
    window.grab().save(str(SHOT_DIR / "settings_transfer_dark.png"))
    window.settings_center.search_edit.setText("隧道")
    pump(app, 0.2)
    assert window.settings_center._nav_buttons["tunnels"].isVisible()
    assert not window.settings_center._nav_buttons["appearance"].isVisible()
    window.settings_center.search_edit.clear()
    pump(app, 0.2)
    old_demo, old_tok, old_role = config.demo_mode, config.token, config.role
    config.demo_mode = False
    config.token = "preview-token"
    config.role = "admin"
    window.open_account_panel()
    pump(app, 0.4)
    assert window.settings_center.isVisible() and not window.account_panel.isVisible()
    window.grab().save(str(SHOT_DIR / "settings_account_online_dark.png"))
    config.demo_mode, config.token, config.role = old_demo, old_tok, old_role
    window.settings_center.close_panel()
    pump(app, 0.4)
    print("pages:", sorted(window._pages))
    print("account nav removed:", "account" not in window._pages)
    print("settings nav merged:", "settings" not in window._pages)
    assert "settings" not in window._pages
    home_page = window._pages.get("home")
    print(
        "home widgets mounted:",
        bool(
            home_page
            and not home_page.banner_card.isHidden()
            and not home_page.profile_card.isHidden()
            and not home_page.drive_card.isHidden()
        ),
    )
    panel = window.navigationInterface.panel
    top_home_items = 0
    for idx in range(panel.topLayout.count()):
        item = panel.topLayout.itemAt(idx)
        widget = item.widget() if item is not None else None
        if widget is not None and callable(getattr(widget, "text", None)) and widget.text() == "主页":
            top_home_items += 1
    print("single home nav item:", top_home_items == 1)
    assert top_home_items == 1, f"Expected 1 home nav item, got {top_home_items}"
    assert home_page is not None and not home_page.banner_card.isHidden()
    assert not home_page.profile_card.isHidden()
    assert not home_page.drive_card.isHidden()
    print("user card:", bool(getattr(window, "user_card", None)))
    print("nps tunnel panel:", bool(getattr(window.settings_center, "nps_tunnel_panel", None)))
    print("settings nav buttons:", len(window.settings_center._nav_buttons))
    print("npc auto config button:", window.settings_center.npc_panel.auto_button.text())
    print("embedded:", ctx.embedded.running)

    from nexhub.views.my_shares import CreateShareDialog
    from nexhub.views.rdp import RdpHostDialog

    rdp_dialog = RdpHostDialog(ctx, window)
    rdp_dialog.resize(520, 480)
    rdp_dialog.show()
    pump(app, 0.2)
    rdp_dialog.grab().save(str(SHOT_DIR / "dialog_rdp_glass_dark.png"))
    rdp_dialog.hide()
    print("rdp dialog:", bool(rdp_dialog.name_edit.placeholderText()))
    assert config.surface_mode == "liquid_glass", f"Expected liquid_glass default, got {config.surface_mode}"
    share_dialog = CreateShareDialog(ctx, window)
    print("demo OSS locked:", not share_dialog.oss_radio.isEnabled())
    # 演示模式只锁定 OSS；这里仅验证两个单选框的互斥关系。
    share_dialog.oss_radio.setEnabled(True)
    share_dialog.oss_card.setEnabled(True)
    share_dialog.oss_radio.setChecked(True)
    exclusive = (
        share_dialog.oss_radio.isChecked()
        and not share_dialog.temp_radio.isChecked()
    )
    share_dialog.temp_radio.setChecked(True)
    exclusive = (
        exclusive
        and share_dialog.temp_radio.isChecked()
        and not share_dialog.oss_radio.isChecked()
    )
    print("storage modes exclusive:", exclusive)
    rdp_dialog.deleteLater()
    share_dialog.deleteLater()
    ctx.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
