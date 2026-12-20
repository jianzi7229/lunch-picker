#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 tabBar 图标（PNG）。

为什么自己写 PNG 编码器：
  本机没有 PIL / ImageMagick / rsvg-convert，装依赖属于环境变更。
  tabBar 只需 81x81 的简单几何图形，用 zlib + struct 手写 PNG 编码器
  零依赖、零外部素材，风格也能与现有漫画风严格对齐。

渲染方式：4 倍超采样后降采样，得到抗锯齿边缘（漫画风硬边但仍需基本平滑）。

坐标约定：全部用归一化坐标 [0,1]，由 px()/py() 换算到超采样画布。
      圆形/线段用实心几何叠加，不用描边近似，避免线宽失控。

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
WHITE = (255, 255, 255, 255)


class Canvas:
    """带透明背景的画布（RGBA）。"""

    def __init__(self, w, h):
        self.w = w
        self.h = h
        self.px = [[(0, 0, 0, 0)] * w for _ in range(h)]

    def set(self, x, y, color):
        if 0 <= x < self.w and 0 <= y < self.h:
            self.px[y][x] = color

    def blend(self, x, y, color):
        """半透明混合；alpha=0 时表示「擦除」。"""
        if not (0 <= x < self.w and 0 <= y < self.h):
            return
        r, g, b, a = color
        if a == 0:
            self.px[y][x] = (0, 0, 0, 0)
            return
        if a == 255:
            self.px[y][x] = (r, g, b, 255)
            return
        dr, dg, db, da = self.px[y][x]
        sa = a / 255.0
        daf = da / 255.0
        na = sa + daf * (1 - sa)
        if na == 0:
            self.px[y][x] = (0, 0, 0, 0)
            return
        nr = (r * sa + dr * daf * (1 - sa)) / na
        ng = (g * sa + dg * daf * (1 - sa)) / na
        nb = (b * sa + db * daf * (1 - sa)) / na
        self.px[y][x] = (int(nr), int(ng), int(nb), int(na * 255))

    def rect_t(self, cx, cy, w, h, color):
        """以中心定位的实心矩形。"""
        for y in range(int(cy - h / 2), int(cy + h / 2) + 1):
            for x in range(int(cx - w / 2), int(cx + w / 2) + 1):
                self.blend(x, y, color)

    def circle(self, cx, cy, r, color):
        r2 = r * r
        for y in range(int(cy - r) - 1, int(cy + r) + 2):
            dy2 = (y - cy) ** 2
            if dy2 > r2:
                continue
            dx = math.sqrt(max(r2 - dy2, 0.0))
            for x in range(int(cx - dx) - 1, int(cx + dx) + 2):
                if (x - cx) ** 2 + (y - cy) ** 2 <= r2:
                    self.blend(x, y, color)

    def poly(self, pts, color):
        """扫描线填充多边形（pts 为像素坐标）。"""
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
                    self.blend(x, y, color)

    def stroke(self, pts, width, color, closed=False):
        """折线描边：沿线段铺实心圆点。"""
        seq = list(pts) + ([pts[0]] if closed else [])
        r = width / 2.0
        for (x0, y0), (x1, y1) in zip(seq, seq[1:]):
            dx, dy = x1 - x0, y1 - y0
            length = math.hypot(dx, dy)
            steps = max(int(length / max(r * 0.4, 1)), 1)
            for i in range(steps + 1):
                t = i / steps
                self.circle(x0 + dx * t, y0 + dy * t, r, color)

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
                    out.px[y][x] = (0, 0, 0, 0)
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


def px(nx: float) -> float:
    return nx * W


def py(ny: float) -> float:
    return ny * W


# ---------- 图形 ----------

def draw_bowl(c: Canvas, main, accent) -> None:
    """今天吃什么：一碗饭 + 热气。"""
    # 碗身：上宽下窄梯形
    c.poly(
        [
            (px(0.15), py(0.52)),
            (px(0.85), py(0.52)),
            (px(0.68), py(0.82)),
            (px(0.32), py(0.82)),
        ],
        main,
    )
    # 碗口（加粗一条线）
    c.stroke([(px(0.13), py(0.52)), (px(0.87), py(0.52))], W * 0.075, main)
    # 碗身高光（强调色）
    c.poly(
        [
            (px(0.40), py(0.60)),
            (px(0.60), py(0.60)),
            (px(0.545), py(0.74)),
            (px(0.455), py(0.74)),
        ],
        accent,
    )

    # 热气：三道短弧线（每道 1 个周期，幅度小，竖直向上）
    for sx, top, bot in ((0.33, 0.16, 0.44), (0.50, 0.10, 0.44), (0.67, 0.16, 0.44)):
        pts = []
        steps = 20
        for k in range(steps + 1):
            t = k / steps
            y = py(top + (bot - top) * t)
            x = px(sx) + math.sin(t * math.pi) * W * 0.028
            pts.append((x, y))
        c.stroke(pts, W * 0.042, main)


def draw_notebook(c: Canvas, main, accent) -> None:
    """记录：清单 + 勾。"""
    # 本子外框（圆角矩形用描边近似）
    c.stroke(
        [
            (px(0.26), py(0.13)),
            (px(0.78), py(0.13)),
            (px(0.78), py(0.87)),
            (px(0.26), py(0.87)),
        ],
        W * 0.055,
        main,
        closed=True,
    )
    # 装订线
    c.stroke([(px(0.34), py(0.10)), (px(0.34), py(0.90))], W * 0.05, main)

    # 三条记录线
    for i in range(3):
        y = py(0.34 + i * 0.17)
        c.stroke([(px(0.45), y), (px(0.69), y)], W * 0.042, main)

    # 第一个勾（强调色）
    c.stroke(
        [
            (px(0.375), py(0.31)),
            (px(0.44), py(0.39)),
            (px(0.565), py(0.22)),
        ],
        W * 0.055,
        accent,
    )


def draw_gear(c: Canvas, main, accent) -> None:
    """我的偏好：齿轮（环 + 中心轴 + 四个齿）。"""
    cx = cy = W * 0.5
    outer = W * 0.34

    # 齿：上下左右四个矩形凸起
    tooth_w = W * 0.13
    tooth_h = W * 0.10
    for cx_t, cy_t in (
        (cx, cy - outer), (cx, cy + outer),
        (cx - outer, cy), (cx + outer, cy),
    ):
        c.rect_t(cx_t, cy_t, tooth_w, tooth_h, main)

    # 齿轮主体圆
    c.circle(cx, cy, outer - tooth_h * 0.4, main)

    # 中心孔：擦除成透明
    c.circle(cx, cy, W * 0.115, (0, 0, 0, 0))
    # 中心轴（强调色实心小圆）
    c.circle(cx, cy, W * 0.055, accent)


def write_png(path: str, c: Canvas) -> None:
    small = c.downsample(SS)
    with open(path, "wb") as f:
        f.write(small.to_png())
    print(f"  {os.path.basename(path)}  {os.path.getsize(path)} bytes  {small.w}x{small.h}")


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    print("生成 tabBar 图标：")

    c = Canvas(W, W)
    draw_bowl(c, GRAY, WHITE)
    write_png(os.path.join(OUT, "home.png"), c)

    c = Canvas(W, W)
    draw_bowl(c, ORANGE, YELLOW)
    write_png(os.path.join(OUT, "home-active.png"), c)

    c = Canvas(W, W)
    draw_notebook(c, GRAY, WHITE)
    write_png(os.path.join(OUT, "history.png"), c)

    c = Canvas(W, W)
    draw_notebook(c, ORANGE, GREEN)
    write_png(os.path.join(OUT, "history-active.png"), c)

    c = Canvas(W, W)
    draw_gear(c, GRAY, WHITE)
    write_png(os.path.join(OUT, "profile.png"), c)

    c = Canvas(W, W)
    draw_gear(c, ORANGE, YELLOW)
    write_png(os.path.join(OUT, "profile-active.png"), c)

    print(f"输出目录：{OUT}")


if __name__ == "__main__":
    main()
