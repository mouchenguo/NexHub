"""Generate high-resolution Fluent glassmorphism banner images for HomePage.

Outputs to ``client/nexhub/resources/banners/``:
- ``banner_cloud.png``
- ``banner_rdp.png``
- ``banner_plugins.png``

No text is baked into the PNGs so Qt vector labels stay crisp on HiDPI screens.
"""
from __future__ import annotations

import math
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "client" / "nexhub" / "resources" / "banners"
WIDTH = 1280
HEIGHT = 560


def _new_canvas(c1: str, c2: str, c3: str) -> tuple[QImage, QPainter]:
    img = QImage(WIDTH, HEIGHT, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    bg = QLinearGradient(0, 0, WIDTH, HEIGHT)
    bg.setColorAt(0.0, QColor(c1))
    bg.setColorAt(0.55, QColor(c2))
    bg.setColorAt(1.0, QColor(c3))
    p.fillRect(0, 0, WIDTH, HEIGHT, bg)
    return img, p


def _draw_aurora_blob(
    p: QPainter, cx: float, cy: float, rx: float, ry: float, color: QColor
) -> None:
    p.save()
    p.translate(cx, cy)
    p.scale(1.0, ry / max(1.0, rx))
    grad = QRadialGradient(0, 0, rx)
    c_mid = QColor(color)
    c_mid.setAlpha(int(color.alpha() * 0.45))
    c_end = QColor(color)
    c_end.setAlpha(0)
    grad.setColorAt(0.0, color)
    grad.setColorAt(0.5, c_mid)
    grad.setColorAt(1.0, c_end)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawEllipse(QPointF(0, 0), rx, rx)
    p.restore()


def _draw_dot_grid(p: QPainter, x0: float, y0: float, cols: int, rows: int, step: float, alpha: int = 28) -> None:
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, alpha))
    for r in range(rows):
        for c in range(cols):
            p.drawEllipse(QPointF(x0 + c * step, y0 + r * step), 2.0, 2.0)
    p.restore()


def _draw_glass_card(
    p: QPainter,
    rect: QRectF,
    radius: float = 24.0,
    fill_top: QColor | None = None,
    fill_bottom: QColor | None = None,
    border_alpha: int = 70,
    angle: float = 0.0,
) -> None:
    p.save()
    center = rect.center()
    if angle:
        p.translate(center)
        p.rotate(angle)
        p.translate(-center)

    # Soft drop shadow
    shadow = rect.translated(0, 14)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(4, 9, 20, 95))
    p.drawRoundedRect(shadow, radius, radius)

    grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    grad.setColorAt(0.0, fill_top or QColor(255, 255, 255, 42))
    grad.setColorAt(1.0, fill_bottom or QColor(255, 255, 255, 14))
    p.setBrush(grad)
    p.setPen(QPen(QColor(255, 255, 255, border_alpha), 1.6))
    p.drawRoundedRect(rect, radius, radius)
    p.restore()


def _build_cloud_banner() -> QImage:
    img, p = _new_canvas("#09142b", "#0e244d", "#0b3b5c")
    _draw_aurora_blob(p, 980, 140, 420, 320, QColor(56, 189, 248, 120))
    _draw_aurora_blob(p, 1120, 440, 380, 300, QColor(99, 102, 241, 130))
    _draw_aurora_blob(p, 740, 460, 320, 240, QColor(16, 185, 129, 85))
    _draw_dot_grid(p, 690, 56, 16, 12, 36, alpha=22)

    # Concentric sync rings
    p.save()
    for radius, alpha in ((230, 34), (170, 46), (114, 62)):
        pen = QPen(QColor(125, 211, 252, alpha), 1.6)
        pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(985, 275), radius, radius)
    p.restore()

    # Back tilted card
    _draw_glass_card(
        p,
        QRectF(770, 96, 320, 210),
        radius=24,
        fill_top=QColor(56, 189, 248, 42),
        fill_bottom=QColor(30, 58, 138, 30),
        border_alpha=68,
        angle=-6.0,
    )

    # Main foreground glass card
    card = QRectF(800, 140, 380, 265)
    _draw_glass_card(
        p,
        card,
        radius=26,
        fill_top=QColor(255, 255, 255, 44),
        fill_bottom=QColor(148, 197, 255, 18),
        border_alpha=95,
    )

    # Cloud emblem + bars inside main card
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    badge = QLinearGradient(836, 174, 902, 240)
    badge.setColorAt(0.0, QColor("#38bdf8"))
    badge.setColorAt(1.0, QColor("#4f8cff"))
    p.setBrush(badge)
    p.drawRoundedRect(QRectF(836, 174, 64, 64), 18, 18)

    # Stylized cloud silhouette
    p.setBrush(QColor(255, 255, 255, 235))
    p.drawEllipse(QPointF(862, 206), 12, 12)
    p.drawEllipse(QPointF(876, 209), 10, 10)
    p.drawEllipse(QPointF(852, 211), 8, 8)
    p.drawRoundedRect(QRectF(848, 209, 34, 10), 5, 5)

    # Mock skeleton bars + progress bars
    p.setBrush(QColor(255, 255, 255, 185))
    p.drawRoundedRect(QRectF(920, 182, 160, 14), 7, 7)
    p.setBrush(QColor(255, 255, 255, 95))
    p.drawRoundedRect(QRectF(920, 208, 112, 10), 5, 5)

    # Multi-segment transfer progress bars
    for row_idx, (ratio, col_a, col_b) in enumerate(
        (
            (0.84, "#38bdf8", "#4f8cff"),
            (0.62, "#34d399", "#10b981"),
            (0.45, "#a78bfa", "#6366f1"),
        )
    ):
        y = 266 + row_idx * 40
        p.setBrush(QColor(255, 255, 255, 32))
        p.drawRoundedRect(QRectF(836, y, 308, 16), 8, 8)
        bar_grad = QLinearGradient(836, y, 836 + 308 * ratio, y)
        bar_grad.setColorAt(0.0, QColor(col_a))
        bar_grad.setColorAt(1.0, QColor(col_b))
        p.setBrush(bar_grad)
        p.drawRoundedRect(QRectF(836, y, 308 * ratio, 16), 8, 8)
    p.restore()

    # Floating bottom-left pill card
    _draw_glass_card(
        p,
        QRectF(725, 344, 210, 98),
        radius=20,
        fill_top=QColor(16, 185, 129, 52),
        fill_bottom=QColor(16, 185, 129, 18),
        border_alpha=90,
        angle=4.0,
    )
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#34d399"))
    p.drawEllipse(QPointF(762, 392), 11, 11)
    p.setBrush(QColor(255, 255, 255, 175))
    p.drawRoundedRect(QRectF(788, 381, 108, 12), 6, 6)
    p.setBrush(QColor(255, 255, 255, 85))
    p.drawRoundedRect(QRectF(788, 401, 72, 9), 4.5, 4.5)
    p.restore()

    p.end()
    return img


def _build_rdp_banner() -> QImage:
    img, p = _new_canvas("#11102a", "#1e1b4b", "#2a1959")
    _draw_aurora_blob(p, 980, 190, 420, 320, QColor(139, 92, 246, 130))
    _draw_aurora_blob(p, 1150, 420, 340, 280, QColor(59, 130, 246, 120))
    _draw_aurora_blob(p, 780, 440, 300, 220, QColor(236, 72, 153, 75))
    _draw_dot_grid(p, 700, 64, 15, 11, 36, alpha=20)

    # Encrypted tunnel arcs
    p.save()
    for idx, radius in enumerate((140, 200, 260)):
        pen = QPen(QColor(196, 181, 253, 85 - idx * 20), 2.2)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(
            QRectF(970 - radius, 285 - radius, radius * 2, radius * 2),
            20 * 16,
            145 * 16,
        )
    p.restore()

    # Remote display window glass frame
    _draw_glass_card(
        p,
        QRectF(760, 108, 420, 278),
        radius=24,
        fill_top=QColor(255, 255, 255, 38),
        fill_bottom=QColor(139, 92, 246, 20),
        border_alpha=90,
    )
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    # Title bar dots
    for i, c in enumerate(("#fb7185", "#fbbf24", "#34d399")):
        p.setBrush(QColor(c))
        p.drawEllipse(QPointF(792 + i * 22, 138), 6, 6)
    p.setBrush(QColor(255, 255, 255, 28))
    p.drawRoundedRect(QRectF(786, 166, 368, 194), 16, 16)

    # Inner terminal / screen glyphs
    grad = QLinearGradient(810, 190, 1040, 320)
    grad.setColorAt(0.0, QColor(167, 139, 250, 180))
    grad.setColorAt(1.0, QColor(96, 165, 250, 160))
    p.setBrush(grad)
    p.drawRoundedRect(QRectF(810, 194, 148, 96), 14, 14)

    p.setBrush(QColor(255, 255, 255, 160))
    p.drawRoundedRect(QRectF(980, 198, 144, 14), 7, 7)
    p.setBrush(QColor(255, 255, 255, 95))
    p.drawRoundedRect(QRectF(980, 226, 118, 10), 5, 5)
    p.drawRoundedRect(QRectF(980, 248, 92, 10), 5, 5)
    p.setBrush(QColor("#34d399"))
    p.drawRoundedRect(QRectF(980, 276, 86, 20), 10, 10)
    p.restore()

    # Floating node beacon
    _draw_glass_card(
        p,
        QRectF(710, 344, 245, 98),
        radius=20,
        fill_top=QColor(96, 165, 250, 48),
        fill_bottom=QColor(59, 130, 246, 20),
        border_alpha=95,
        angle=-3.5,
    )
    p.save()
    p.setPen(QPen(QColor("#60a5fa"), 2.5))
    p.setBrush(QColor("#34d399"))
    p.drawEllipse(QPointF(750, 393), 12, 12)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 190))
    p.drawRoundedRect(QRectF(778, 381, 140, 12), 6, 6)
    p.setBrush(QColor(255, 255, 255, 95))
    p.drawRoundedRect(QRectF(778, 402, 96, 9), 4.5, 4.5)
    p.restore()

    p.end()
    return img


def _build_plugins_banner() -> QImage:
    img, p = _new_canvas("#091c22", "#0f2e33", "#113d3f")
    _draw_aurora_blob(p, 980, 160, 410, 310, QColor(20, 184, 166, 125))
    _draw_aurora_blob(p, 1120, 430, 360, 280, QColor(59, 130, 246, 110))
    _draw_aurora_blob(p, 760, 440, 300, 220, QColor(245, 158, 11, 80))
    _draw_dot_grid(p, 690, 56, 16, 12, 36, alpha=20)

    # Modular bento tiles on right
    tiles = [
        (QRectF(748, 92, 200, 162), QColor(45, 212, 191, 48), QColor(15, 118, 110, 24), -3.0),
        (QRectF(974, 114, 216, 174), QColor(96, 165, 250, 48), QColor(37, 99, 235, 22), 2.5),
        (QRectF(786, 282, 222, 168), QColor(251, 191, 36, 44), QColor(217, 119, 6, 20), 2.0),
        (QRectF(1030, 312, 168, 146), QColor(167, 139, 250, 46), QColor(124, 58, 237, 22), -2.5),
    ]
    for rect, c_top, c_bot, ang in tiles:
        _draw_glass_card(p, rect, radius=24, fill_top=c_top, fill_bottom=c_bot, border_alpha=90, angle=ang)

    # Ring gauge inside top-left tile
    p.save()
    p.setPen(QPen(QColor(255, 255, 255, 45), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(846, 172), 42, 42)
    p.setPen(QPen(QColor("#2dd4bf"), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawArc(QRectF(804, 130, 84, 84), 90 * 16, -245 * 16)

    # Network nodes inside top-right tile
    pts = [QPointF(1028, 176), QPointF(1086, 152), QPointF(1134, 198), QPointF(1078, 234)]
    p.setPen(QPen(QColor(255, 255, 255, 120), 2.2))
    for a, b in ((0, 1), (1, 2), (2, 3), (3, 0), (0, 2)):
        p.drawLine(pts[a], pts[b])
    p.setPen(Qt.PenStyle.NoPen)
    for pt in pts:
        p.setBrush(QColor("#60a5fa"))
        p.drawEllipse(pt, 8, 8)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(pt, 3.5, 3.5)

    # Wave bars inside bottom-left tile
    for idx in range(7):
        h = 26 + int(24 * math.sin(idx * 0.9 + 0.5) + 24)
        x = 824 + idx * 22
        y = 408 - h
        p.setBrush(QColor("#fbbf24") if idx % 2 == 0 else QColor(255, 255, 255, 165))
        p.drawRoundedRect(QRectF(x, y, 12, h), 6, 6)
    p.restore()

    p.end()
    return img


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    builders = {
        "banner_cloud.png": _build_cloud_banner,
        "banner_rdp.png": _build_rdp_banner,
        "banner_plugins.png": _build_plugins_banner,
    }
    for name, fn in builders.items():
        target = OUT_DIR / name
        image = fn()
        if not image.save(str(target), "PNG"):
            raise RuntimeError(f"Failed to save {target}")
        print(f"generated {target} ({target.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
