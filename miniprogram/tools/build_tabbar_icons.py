#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 tabBar 图标（PNG）。

为什么自己写 PNG 编码器：
  本机没有 PIL / ImageMagick / rsvg-convert，装依赖属于环境变更。
  tabBar 只需 81x81 的简单几何图形，用 zlib + struct 手写 PNG 编码器
  零依赖、零外部素材，风格也能与现有漫画风严格对齐。

渲染方式：4 倍超采样后降采样，得到抗锯齿边缘（漫画风硬边但仍需基本平滑）。

用法：python3 tools/build_tabbar_icons.py
"""
import math
import os
import struct
import zlib

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
OUT = os.path.join(ROOT, "images", "tabbar")

SIZE = 81          # 微信推荐尺寸
SS = 4             # 超采样倍数
W = SIZE * SS

# 配色：与 app.wxss 漫画风一致
INK = (26, 26, 26, 255)
GRAY = (138, 143, 153, 255)      # 未选中态，对齐 app.json tabBar color
ORANGE = (255, 107, 53, 255)     # 选中态，主色
YELLOW = (255, 201, 60, 255)
GREEN = (92, 196, 105, 255)
RED = (255, 71, 87, 255)
PAPER = (255, 248, 231, 255)
CLEAR = (0, 0, 0, 0)


class Canvas:
    """带透明背景的画布（RGBA）。"""

    def __init__(self, w, h):
        self.w = w
        self.h = h
        self.px = [[CLEAR] * w for _ in range(h)]

    def _blend(self, x, y, color):
        if not (0 <= x < self.w and 0 <= y < self.h):
            return
        r, g, b, a = color
        if a == 255:
            self.px[y][x] = (r, g, b, 255)
            return
        dr, dg, db, da = self.px[y][x]
        sa = a / 255.0
        na = sa + (da / 255.0) * (1 - sa)
        if na == 0:
            self.px[y][x] = CLEAR
            return
        nr = (r * sa + dr * (da / 255.0) * (1 - sa)) / na
        ng = (g * sa + dg * (da / 255.0) * (1 - sa)) / na
        nb = (b * sa + db * (da / 255.0) * (1 - sa)) / na
        self.px[y][x] = (int(nr), int(ng), int(nb), int(na * 255))

    def rect(self, x0, y0, x1, y1, color):
        for y in range(int(y0), int(y1)):
            for x in range(int(x0), int(x1)):
                self._blend(x, y, color)

    def circle(self, cx, cy, r, color):
        r2 = r * r
        for y in range(int(cy - r) - 1, int(cy + r) + 2):
            for x in range(int(cx - r) - 1, int(cx + r) + 2):
                if (x - cx) ** 2 + (y - cy) ** 2 <= r2:
                    self._blend(x, y, color)

    def ring(self, cx, cy, r, thick, color):
        ro = r + thick / 2.0
        ri = r - thick / 2.0
        for y in range(int(cy - ro) - 1, int(cy + ro) + 2):
            for x in range(int(cx - ro) - 1, int(cx + ro) + 2):
                d2 = (x - cx) ** 2 + (y - cy) ** 2
                if ri * ri <= d2 <= ro * ro:
                    self._blend(x, y, color)

    def line(self, x0, y0, x1, y1, thick, color):
        dx, dy = x1 - x0, y1 - y0
        steps = int(max(abs(dx), abs(dy))) + 1
        half = thick / 2.0
        for i in range(steps + 1):
            t = i / steps
            x = x0 + dx * t
            y = y0 + dy * t
            self.circle(x, y, half, color)

    def poly(self, pts, color):
        """扫描线填充多边形。"""
        if len(pts) < 3:
            return
        ys = [p[1] for p in pts]
        for y in range(int(min(ys)), int(max(ys)) + 1):
            xs = []
            n = len(pts)
            for i in range(n):
                x1, y1 = pts[i]
                x2, y2 = pts[(i + 1) % n]
                if (y1 <= y < y2) or (y2 <= y < y1):
                    xs.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
            xs.sort()
            for i in range(0, len(xs) - 1, 2):
                for x in range(int(math.ceil(xs[i])), int(xs[i + 1])):
                    self._blend(x, y, color)

    def downsample(self, factor):
        out = Canvas(self.w // factor, self.h // factor)
        n = factor * factor
        for y in range(out.h):
            for x in range(out.w):
                r = g = b = a = 0
                for dy in range(factor):
                    for dx in range(factor):
                        pr, pg, pb, pa = self.px[y * factor + dy][x * factor + dx]
                        r += pr * pa
                        g += pg * pa
                        b += pb * pa
                        a += pa
                if a == 0:
                    out.px[y][x] = CLEAR
                else:
                    out.px[y][x] = (r // a, g // a, b // a, a // n)
        return out

    def to_png(self):
        raw = bytearray()
        for row in self.px:
            raw.append(0)  # filter type 0
            for r, g, b, a in row:
                raw += bytes((r, g, b, a))

        def chunk(tag, data):
            return (
                struct.pack(">I", len(data))
                + tag
                + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
            )

        header = struct.pack(">IIBBBBB", self.w, self.h, 8, 6, 0, 0, 0)
        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b"")
        )


# ---------- 图形（在 0..1 归一化坐标里画，再乘 W） ----------

def draw_bowl(c: Canvas, main, accent) -> None:
    """今天吃什么：一碗饭 + 热气。"""
    S = W

    def P(x, y):
        return x * S, y * S

    # 碗身（上宽下窄的梯形）
    x0, y0 = P(0.16, 0.52)
    x1, y1 = P(0.84, 0.52)
    x2, y2 = P(0.68, 0.80)
    x3, y3 = P(0.32, 0.80)
    c.poly([(x0, y0), (x1, y1), (x2, y2), (x3, y3)], main)

    # 碗口
    c.line(x0, y0, x1, y1, S * 0.075, main)

    # 碗底高光（黄）
    hx0, hy0 = P(0.38, 0.60)
    hx1, hy1 = P(0.62, 0.60)
    hx2, hy2 = P(0.55, 0.72)
    hx3, hy3 = P(0.45, 0.72)
    c.poly([(hx0, hy0), (hx1, hy1), (hx2, hy2), (hx3, hy3)], accent)

    # 热气（三道弧线，用短线段近似）
    for i, (sx, top, bot) in enumerate(((0.34, 0.14, 0.44), (0.50, 0.08, 0.42), (0.66, 0.14, 0.44))):
        px, _ = P(sx, 0)
        ty0, _ = P(0, top)
        ty1, _ = P(0, bot)
        pts = []
        steps = 10
        for k in range(steps + 1):
            t = k / steps
            y = ty0 + (ty1 - ty0) * t
            x = px + math.sin(t * math.pi * 2) * S * 0.035
            pts.append((x, y))
        for a, b in zip(pts, pts[1:]):
            c.line(a[0], a[1], b[0], b[1], S * 0.035, main)


def draw_notebook(c: Canvas, main, accent) -> None:
    """记录：清单 + 勾。"""
    S = W

    def P(x, y):
        return x * S, y * S

    # 本子外框
    x0, y0 = P(0.24, 0.14)
    x1, y1 = P(0.78, 0.14)
    x2, y2 = P(0.78, 0.86)
    x3, y3 = P(0.24, 0.86)
    c.line(x0, y0, x1, y1, S * 0.055, main)
    c.line(x1, y1, x2, y2, S * 0.055, main)
    c.line(x2, y2, x3, y3, S * 0.055, main)
    c.line(x3, y3, x0, y0, S * 0.055, main)

    # 装订线
    bx0, by = P(0.32, 0.10)
    bx1, _ = P(0.32, 0.90)
    c.line(bx0, by, bx1, by, S * 0.05, main)

    # 三条记录线
    for i in range(3):
        ly0, _ = P(0, 0.34 + i * 0.16)
        ly1, _ = P(0, 0.34 + i * 0.16)
        lx0, _ = P(0.42, 0)
        lx1, _ = P(0.68, 0)
        c.line(lx0, ly0, lx1, ly1, S * 0.045, main)

    # 第一个勾（强调色）
    kx0, ky0 = P(0.36, 0.30)
    kx1, ky1 = P(0.43, 0.38)
    kx2, ky2 = P(0.54, 0.22)
    c.line(kx0, ky0, kx1, ky1, S * 0.055, accent)
    c.line(kx1, ky1, kx2, ky2, S * 0.055, accent)


def draw_gear(c: Canvas, main, accent) -> None:
    """我的偏好：齿轮。"""
    S = W
    cx = cy = S * 0.5
    teeth = 8
    outer = S * 0.34
    inner = S * 0.245

    pts = []
    for i in range(teeth * 2):
        ang = (i / (teeth * 2)) * math.pi * 2 - math.pi / 2
        # 每个齿：外半径出现 1/3 周期
        r = outer if (i % 4) in (0, 1) else inner
        pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
    c.poly(pts, main)

    # 中心孔
    c.circle(cx, cy, S * 0.085, CLEAR)
    c.ring(cx, cy, S * 0.085, S * 0.035, accent)


def write_png(path: str, c: Canvas) -> None:
    small = c.downsample(SS)
    with open(path, "wb") as f:
        f.write(small.to_png())
    print(f"  {os.path.basename(path)}  {os.path.getsize(path)} bytes  {small.w}x{small.h}")


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    print("生成 tabBar 图标：")

    c = Canvas(W, W)
    draw_bowl(c, GRAY, (255, 255, 255, 90))
    write_png(os.path.join(OUT, "home.png"), c)

    c = Canvas(W, W)
    draw_bowl(c, ORANGE, YELLOW)
    write_png(os.path.join(OUT, "home-active.png"), c)

    c = Canvas(W, W)
    draw_notebook(c, GRAY, (255, 255, 255, 90))
    write_png(os.path.join(OUT, "history.png"), c)

    c = Canvas(W, W)
    draw_notebook(c, ORANGE, GREEN)
    write_png(os.path.join(OUT, "history-active.png"), c)

    c = Canvas(W, W)
    draw_gear(c, GRAY, (255, 255, 255, 90))
    write_png(os.path.join(OUT, "profile.png"), c)

    c = Canvas(W, W)
    draw_gear(c, ORANGE, YELLOW)
    write_png(os.path.join(OUT, "profile-active.png"), c)

    print(f"输出目录：{OUT}")


if __name__ == "__main__":
    main()
