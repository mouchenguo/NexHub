"""纯 GPU OpenGL GLSL 液态玻璃折射引擎（iOS 26 物理透镜光学模型，零 NumPy 依赖）。

核心光学特性：
- 真实 3D 球面/超椭圆倒角高度场 + GLSL 内置 `refract()` 斯涅尔折射（RGB 三通道不同折射率 IOR 形成棱镜色散）
- iOS Vibrancy 鲜艳度提振 + 轻度 9 采样光学微雾（中央清透锐利，边缘强透镜拉弯背后文字与图标）
- 浅色模式（白色玻璃）双层光学边界：冷灰外轮廓 + 纯白 `#FFFFFF` 内菲涅尔镜面高光 + 底部微彩焦散反光 + 柔和外投影
- 圆角外部无缝绘制未折射原底图（彻底消除 QOpenGLWidget 圆角黑角），任何硬件不可用/离屏环境自动静默降级
"""
from __future__ import annotations

import array
import os

from PyQt6.QtCore import QPoint, QPointF, QSize, Qt
from PyQt6.QtGui import QImage, QSurfaceFormat
from PyQt6.QtWidgets import QWidget

try:
    from PyQt6.QtOpenGL import (
        QOpenGLBuffer,
        QOpenGLShader,
        QOpenGLShaderProgram,
        QOpenGLTexture,
        QOpenGLVersionFunctionsFactory,
        QOpenGLVersionProfile,
    )
    from PyQt6.QtOpenGLWidgets import QOpenGLWidget

    QT_OPENGL_AVAILABLE = True
except Exception:  # noqa: BLE001
    QOpenGLBuffer = QOpenGLShader = QOpenGLShaderProgram = None
    QOpenGLTexture = QOpenGLVersionFunctionsFactory = QOpenGLVersionProfile = None
    QOpenGLWidget = None
    QT_OPENGL_AVAILABLE = False

_GL_VERT_SRC = """
#version 120
attribute vec2 a_pos;
varying vec2 v_uv;
void main() {
    v_uv = a_pos * 0.5 + 0.5;
    gl_Position = vec4(a_pos, 0.0, 1.0);
}
"""

_GL_FRAG_SRC = """
#version 120
uniform sampler2D u_backdrop;
uniform vec2 u_size;
uniform vec2 u_backdrop_size;
uniform vec2 u_origin;
uniform float u_radius;
uniform vec2 u_mouse;
uniform float u_hover;
uniform float u_dark;

varying vec2 v_uv;

float sdRoundedBox(vec2 p, vec2 b, float r) {
    vec2 q = abs(p) - b + vec2(r);
    return min(max(q.x, q.y), 0.0) + length(max(q, 0.0)) - r;
}

vec2 pxToBackdropUV(vec2 px) {
    // QOpenGLTexture(QImage) 按图像顶行对应 v=0 存储，无需再做 1.0 - y 翻转
    vec2 uv = (u_origin + px) / max(u_backdrop_size, vec2(1.0));
    return clamp(uv, vec2(0.002), vec2(0.998));
}

// iOS Vibrancy 鲜艳度提振：避免玻璃发灰发脏
vec3 boostVibrancy(vec3 col, float amount) {
    float luma = dot(col, vec3(0.299, 0.587, 0.114));
    return clamp(mix(vec3(luma), col, amount), 0.0, 1.0);
}

// 9 采样光学轻磨砂（保持背后图形结构清晰可辨，不糊成灰泥）
vec3 sampleOpticalFrost(vec2 uv, vec2 texel, float blurPx) {
    vec2 r = texel * blurPx;
    vec3 acc = texture2D(u_backdrop, uv).rgb * 0.24;
    acc += texture2D(u_backdrop, clamp(uv + r * vec2( 1.0,  0.0), vec2(0.002), vec2(0.998))).rgb * 0.11;
    acc += texture2D(u_backdrop, clamp(uv + r * vec2(-1.0,  0.0), vec2(0.002), vec2(0.998))).rgb * 0.11;
    acc += texture2D(u_backdrop, clamp(uv + r * vec2( 0.0,  1.0), vec2(0.002), vec2(0.998))).rgb * 0.11;
    acc += texture2D(u_backdrop, clamp(uv + r * vec2( 0.0, -1.0), vec2(0.002), vec2(0.998))).rgb * 0.11;
    acc += texture2D(u_backdrop, clamp(uv + r * vec2( 0.72,  0.72), vec2(0.002), vec2(0.998))).rgb * 0.08;
    acc += texture2D(u_backdrop, clamp(uv + r * vec2(-0.72,  0.72), vec2(0.002), vec2(0.998))).rgb * 0.08;
    acc += texture2D(u_backdrop, clamp(uv + r * vec2( 0.72, -0.72), vec2(0.002), vec2(0.998))).rgb * 0.08;
    acc += texture2D(u_backdrop, clamp(uv + r * vec2(-0.72, -0.72), vec2(0.002), vec2(0.998))).rgb * 0.08;
    return acc;
}

void main() {
    vec2 px = vec2(v_uv.x * u_size.x, (1.0 - v_uv.y) * u_size.y);
    vec2 halfSize = u_size * 0.5;
    vec2 p = px - halfSize;
    float r = min(u_radius, min(halfSize.x, halfSize.y) - 1.0);
    vec2 baseUV = pxToBackdropUV(px);
    vec3 rawBg = texture2D(u_backdrop, baseUV).rgb;

    float d = sdRoundedBox(p, halfSize - vec2(0.8), r);
    float insideMask = 1.0 - smoothstep(-0.6, 0.75, d);

    // 圆角外部直接输出原底图（无黑角），并贴着边缘给极淡接触影
    if (insideMask <= 0.001) {
        float shadow = exp(-max(0.0, d) / 4.5) * mix(0.10, 0.22, u_dark);
        gl_FragColor = vec4(rawBg * (1.0 - shadow), 1.0);
        return;
    }

    // 1) SDF 倒角法线与真实 3D 圆弧高度场（iOS Liquid Glass 边缘水滴凸透镜曲线）
    float eps = 1.2;
    float dx = sdRoundedBox(p + vec2(eps, 0.0), halfSize - vec2(0.8), r)
             - sdRoundedBox(p - vec2(eps, 0.0), halfSize - vec2(0.8), r);
    float dy = sdRoundedBox(p + vec2(0.0, eps), halfSize - vec2(0.8), r)
             - sdRoundedBox(p - vec2(0.0, eps), halfSize - vec2(0.8), r);
    vec2 grad = normalize(vec2(dx, dy) + vec2(1e-5));

    float edgeDist = max(0.0, -d);
    float bevel = min(30.0, min(halfSize.x, halfSize.y) * 0.30);
    float t = clamp(edgeDist / max(bevel, 1.0), 0.0, 1.0);
    // 1/4 圆弧截面高度：中心平直 (height=1, slope=0)，边缘陡曲 (slope 显著增大)
    float height = sqrt(max(0.008, 1.0 - (1.0 - t) * (1.0 - t)));
    float slope = (1.0 - t) / max(height, 0.16);
    vec3 N = normalize(vec3(grad * slope * 0.88, 1.0));

    // 2) 真实斯涅尔折射 + RGB 棱镜色散（红 1.44 / 绿 1.51 / 蓝 1.58）
    vec3 I = vec3(0.0, 0.0, -1.0);
    vec3 refrR = refract(I, N, 1.0 / 1.44);
    vec3 refrG = refract(I, N, 1.0 / 1.51);
    vec3 refrB = refract(I, N, 1.0 / 1.58);

    vec2 texel = 1.0 / max(u_backdrop_size, vec2(1.0));
    float opticalDepth = 34.0 * (0.28 + 0.72 * height);
    vec2 offR = (refrR.xy / max(-refrR.z, 0.22)) * opticalDepth * texel;
    vec2 offG = (refrG.xy / max(-refrG.z, 0.22)) * opticalDepth * texel;
    vec2 offB = (refrB.xy / max(-refrB.z, 0.22)) * opticalDepth * texel;

    // 边缘更锐利透亮（展示水滴弯曲），中心轻柔微雾（保证表单文字极佳可读性）
    float frostRadius = mix(1.2, 3.2, smoothstep(0.0, 0.55, t));
    float rCh = sampleOpticalFrost(clamp(baseUV + offR, vec2(0.002), vec2(0.998)), texel, frostRadius).r;
    float gCh = sampleOpticalFrost(clamp(baseUV + offG, vec2(0.002), vec2(0.998)), texel, frostRadius).g;
    float bCh = sampleOpticalFrost(clamp(baseUV + offB, vec2(0.002), vec2(0.998)), texel, frostRadius).b;
    vec3 refracted = boostVibrancy(vec3(rCh, gCh, bCh), mix(1.20, 1.16, u_dark));

    // 3) 晶透玻璃体色调（浅色模式大幅降低乳白遮罩，靠通透 + 高光显玻璃感！）
    vec3 tintColor = mix(vec3(0.985, 0.992, 1.0), vec3(0.07, 0.10, 0.16), u_dark);
    // 边缘更通透，中心略增可读遮罩
    float baseTint = mix(0.28, 0.42, u_dark);
    float centerBoost = smoothstep(0.0, 0.75, t) * mix(0.22, 0.14, u_dark);
    vec3 col = mix(refracted, tintColor, clamp(baseTint + centerBoost, 0.0, 0.65));

    // 4) 顶部弯月面柔光 + 底部内部全反射焦散微彩（浅色模式下尤其显厚度）
    float topMeniscus = pow(clamp(1.0 - (px.y / max(u_size.y * 0.34, 1.0)), 0.0, 1.0), 2.1);
    col += vec3(1.0) * topMeniscus * mix(0.22, 0.075, u_dark);

    float bottomBand = (1.0 - smoothstep(0.0, 14.0, u_size.y - px.y)) * (1.0 - smoothstep(0.0, bevel, edgeDist));
    vec3 causticTint = mix(vec3(0.76, 0.88, 1.0), vec3(0.45, 0.65, 1.0), u_dark);
    col = mix(col, causticTint, bottomBand * mix(0.22, 0.12, u_dark));

    // 5) 双层菲涅尔镜面边界（白色玻璃最核心的立体信号：冷灰外轮廓 + 纯白高光内环 + 鼠标随动流光）
    float fresnel = pow(1.0 - clamp(N.z, 0.0, 1.0), 2.2);
    vec2 lightDir = normalize(vec2(-0.62, -0.78));
    float specDiag = pow(max(0.0, dot(grad, lightDir)), 1.6) + pow(max(0.0, dot(grad, -lightDir)), 2.2) * 0.65;

    vec2 mousePx = u_mouse * u_size;
    float mDist = length(px - mousePx);
    float mouseGlow = exp(-mDist / max(min(u_size.x, u_size.y) * 0.38, 70.0)) * u_hover;

    // 外 1.2px 极细冷色折射线（浅色下把玻璃从白底里清晰抠出来）
    float outerContour = 1.0 - smoothstep(0.0, 1.35, edgeDist);
    vec3 contourColor = mix(vec3(0.12, 0.22, 0.42), vec3(0.85, 0.92, 1.0), u_dark);
    col = mix(col, contourColor, outerContour * mix(0.18, 0.14, u_dark));

    // 内 1.2px~3.2px 纯白镜面高光环（iOS 26 标志性“液态亮边”）
    float innerRim = smoothstep(0.4, 1.5, edgeDist) * (1.0 - smoothstep(1.8, 4.2, edgeDist));
    float rimIntensity = innerRim * (mix(0.45, 0.24, u_dark) + specDiag * mix(0.55, 0.42, u_dark) + mouseGlow * 0.55);
    col = mix(col, vec3(1.0), clamp(rimIntensity + fresnel * mix(0.26, 0.18, u_dark), 0.0, 0.96));

    // 鼠标经过时的局部液态反光微晕
    col += vec3(0.85, 0.93, 1.0) * (mouseGlow * mix(0.07, 0.045, u_dark));

    vec3 finalRgb = mix(rawBg, col, insideMask);
    gl_FragColor = vec4(finalRgb, 1.0);
}
"""


def gpu_glass_supported() -> bool:
    """是否允许启用 GPU GLSL 液态玻璃。

    默认关闭 QOpenGLWidget 浮层：在 Windows 混合显卡/核显上，纯 QPainter 主窗口弹出
    嵌套 QOpenGLWidget 的弹窗会触发 WGL 合成切换与数秒全屏闪白；矢量渐变+薄晶玻璃已
    在 <0.2ms 内完成渲染。如需实验性开启可设置 NEXHUB_ENABLE_GL_GLASS=1。
    """
    if not QT_OPENGL_AVAILABLE:
        return False
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    return os.environ.get("NEXHUB_ENABLE_GL_GLASS") == "1"


if QT_OPENGL_AVAILABLE:

    class GpuGlassBackdrop(QOpenGLWidget):
        """挂载在浮层/弹窗最底层的 GPU GLSL 真折射画布。"""

        def __init__(self, parent: QWidget | None = None, radius: float = 16.0):
            super().__init__(parent)
            fmt = QSurfaceFormat()
            fmt.setAlphaBufferSize(8)
            fmt.setSamples(4)
            self.setFormat(fmt)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.setAttribute(Qt.WidgetAttribute.WA_AlwaysStackOnTop, False)
            self.setUpdateBehavior(QOpenGLWidget.UpdateBehavior.PartialUpdate)

            self._radius = float(radius)
            self._dark = True
            self._hovered = False
            self._mouse_norm = QPointF(0.25, 0.15)
            self._origin = QPoint(0, 0)
            self._backdrop_size = QSize(1280, 800)
            self._pending_image: QImage | None = None
            self._texture: QOpenGLTexture | None = None
            self._program: QOpenGLShaderProgram | None = None
            self._vbo: QOpenGLBuffer | None = None
            self._gl = None
            self._ready = False
            self._failed = False

        @property
        def is_ready(self) -> bool:
            return self._ready and not self._failed and self.isVisible()

        def set_params(
            self,
            *,
            radius: float | None = None,
            dark: bool | None = None,
            hovered: bool | None = None,
            mouse_norm: QPointF | None = None,
            origin: QPoint | None = None,
        ) -> None:
            changed = False
            if radius is not None and abs(float(radius) - self._radius) > 0.1:
                self._radius = float(radius)
                changed = True
            if dark is not None and bool(dark) != self._dark:
                self._dark = bool(dark)
                changed = True
            if hovered is not None and bool(hovered) != self._hovered:
                self._hovered = bool(hovered)
                changed = True
            if mouse_norm is not None:
                self._mouse_norm = QPointF(mouse_norm)
                changed = True
            if origin is not None and origin != self._origin:
                self._origin = QPoint(origin)
                changed = True
            if changed and self.isVisible():
                self.update()

        def set_backdrop_image(self, image: QImage | None, origin: QPoint | None = None) -> None:
            if image is None or image.isNull():
                return
            dpr = max(1.0, float(image.devicePixelRatio()))
            converted = image.convertToFormat(QImage.Format.Format_RGBA8888)
            converted.setDevicePixelRatio(dpr)
            self._pending_image = converted
            self._backdrop_size = QSize(
                max(1, int(round(converted.width() / dpr))),
                max(1, int(round(converted.height() / dpr))),
            )
            if origin is not None:
                self._origin = QPoint(origin)
            if self.isVisible():
                self.update()

        def initializeGL(self) -> None:  # noqa: N802 - Qt 命名
            try:
                ctx = self.context()
                if ctx is None:
                    raise RuntimeError("OpenGL context unavailable")
                profile = QOpenGLVersionProfile()
                profile.setVersion(2, 1)
                gl = QOpenGLVersionFunctionsFactory.get(profile, ctx)
                if gl is None:
                    raise RuntimeError("OpenGL 2.1 functions unavailable")
                gl.initializeOpenGLFunctions()

                prog = QOpenGLShaderProgram(self)
                if not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, _GL_VERT_SRC):
                    raise RuntimeError(prog.log())
                if not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, _GL_FRAG_SRC):
                    raise RuntimeError(prog.log())
                if not prog.link():
                    raise RuntimeError(prog.log())

                verts = array.array("f", [-1.0, -1.0, 1.0, -1.0, -1.0, 1.0, 1.0, 1.0]).tobytes()
                vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
                if not vbo.create():
                    raise RuntimeError("VBO create failed")
                vbo.bind()
                vbo.allocate(verts, len(verts))
                vbo.release()

                self._gl = gl
                self._program = prog
                self._vbo = vbo
                self._ready = True
            except Exception:  # noqa: BLE001 - 自动回退到 QPainter 矢量玻璃
                self._failed = True
                self._ready = False
                self.hide()

        def _upload_pending_texture(self) -> None:
            if self._pending_image is None:
                return
            img = self._pending_image
            self._pending_image = None
            if self._texture is not None:
                self._texture.destroy()
                self._texture = None
            tex = QOpenGLTexture(img)
            tex.setMinMagFilters(
                QOpenGLTexture.Filter.Linear,
                QOpenGLTexture.Filter.Linear,
            )
            tex.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
            self._texture = tex

        def paintGL(self) -> None:  # noqa: N802 - Qt 命名
            if not self._ready or self._failed or self._gl is None or self._program is None or self._vbo is None:
                return
            gl = self._gl
            dpr = self.devicePixelRatioF()
            gl.glViewport(0, 0, max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr)))
            gl.glClearColor(0.0, 0.0, 0.0, 0.0)
            gl.glClear(gl.GL_COLOR_BUFFER_BIT)
            self._upload_pending_texture()
            if self._texture is None:
                return

            gl.glEnable(gl.GL_BLEND)
            gl.glBlendFunc(gl.GL_SRC_ALPHA, gl.GL_ONE_MINUS_SRC_ALPHA)

            self._program.bind()
            self._vbo.bind()
            self._texture.bind(0)

            self._program.setUniformValue("u_backdrop", 0)
            self._program.setUniformValue("u_size", float(self.width()), float(self.height()))
            self._program.setUniformValue(
                "u_backdrop_size",
                float(max(1, self._backdrop_size.width())),
                float(max(1, self._backdrop_size.height())),
            )
            self._program.setUniformValue("u_origin", float(self._origin.x()), float(self._origin.y()))
            self._program.setUniformValue("u_radius", float(self._radius))
            self._program.setUniformValue("u_mouse", float(self._mouse_norm.x()), float(self._mouse_norm.y()))
            self._program.setUniformValue("u_hover", 1.0 if self._hovered else 0.0)
            self._program.setUniformValue("u_dark", 1.0 if self._dark else 0.0)

            pos_loc = self._program.attributeLocation("a_pos")
            if pos_loc >= 0:
                self._program.enableAttributeArray(pos_loc)
                self._program.setAttributeBuffer(pos_loc, gl.GL_FLOAT, 0, 2, 0)
                gl.glDrawArrays(gl.GL_TRIANGLE_STRIP, 0, 4)
                self._program.disableAttributeArray(pos_loc)

            self._texture.release()
            self._vbo.release()
            self._program.release()

        def closeEvent(self, event) -> None:  # noqa: N802
            self.makeCurrent()
            if self._texture is not None:
                self._texture.destroy()
                self._texture = None
            if self._vbo is not None:
                self._vbo.destroy()
                self._vbo = None
            self.doneCurrent()
            super().closeEvent(event)

else:

    class GpuGlassBackdrop(QWidget):  # type: ignore[no-redef]
        """无 OpenGL 模块时的空占位类。"""

        def __init__(self, parent: QWidget | None = None, radius: float = 16.0):
            super().__init__(parent)
            self.hide()

        @property
        def is_ready(self) -> bool:
            return False

        def set_params(self, **_kwargs) -> None:
            pass

        def set_backdrop_image(self, _image=None, _origin=None) -> None:
            pass
