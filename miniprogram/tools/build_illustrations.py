#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成菜品分类插画（SVG -> base64 内联进 JS 模块）。

为什么用 base64 内联而不是图片文件：
  实测 .json 不会被 cli preview 打进包体，图片文件是否入包同样不确定。
  内联成 .js 模块可确保随代码一起打包（已验证 .js 可靠）。

风格：米白纸底 + 粗墨线 + 平涂色块，与 app.wxss 的漫画风一致。
全部为程序化几何图形，零外部素材。

用法：python3 tools/build_illustrations.py
"""
import base64
import json
import os
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
OUT = os.path.join(ROOT, "data", "illustrations.js")

INK = "#1A1A1A"
PAPER = "#FFF8E7"
ORANGE = "#FF6B35"
YELLOW = "#FFC93C"
GREEN = "#5CC469"
RED = "#FF4757"
CREAM = "#FFFFFF"
BLUE = "#4D96FF"
BROWN = "#C98A4B"

HEAD = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
        f'<rect width="120" height="120" fill="{PAPER}"/>')
TAIL = "</svg>"


def svg(body: str) -> str:
    return HEAD + body + TAIL


# 网点纸质感：右下角三角网点
DOTS = (f'<g fill="{INK}" opacity="0.10">'
        + "".join(f'<circle cx="{x}" cy="{y}" r="1.4"/>'
                  for x in range(78, 120, 8) for y in range(78, 120, 8))
        + "</g>")

STEAM = (f'<g stroke="{INK}" stroke-width="3" fill="none" stroke-linecap="round">'
         f'<path d="M46 34 q-7 -11 0 -22"/>'
         f'<path d="M60 30 q-7 -11 0 -22"/>'
         f'<path d="M74 34 q-7 -11 0 -22"/>'
         f"</g>")

ILLUSTRATIONS = {
    # 主食：冒热气的米饭碗
    "主食": svg(
        DOTS + STEAM +
        f'<path d="M30 64 q30 -32 60 0 z" fill="{CREAM}" stroke="{INK}" stroke-width="3.5" stroke-linejoin="round"/>'
        f'<path d="M20 64 h80 q-5 40 -40 40 q-35 0 -40 -40 z" fill="{ORANGE}" stroke="{INK}" stroke-width="3.5" stroke-linejoin="round"/>'
        f'<path d="M28 76 h64" stroke="{INK}" stroke-width="2.5" opacity="0.5"/>'
    ),
    # 蛋白：盘子里的太阳蛋
    "蛋白": svg(
        DOTS +
        f'<ellipse cx="60" cy="72" rx="42" ry="26" fill="{CREAM}" stroke="{INK}" stroke-width="3.5"/>'
        f'<path d="M38 70 q6 -18 24 -18 q22 0 22 16 q0 16 -22 18 q-20 2 -24 -16 z" fill="{CREAM}" stroke="{INK}" stroke-width="3"/>'
        f'<circle cx="62" cy="68" r="13" fill="{YELLOW}" stroke="{INK}" stroke-width="3"/>'
        f'<path d="M56 62 q4 -4 9 -1" stroke="{INK}" stroke-width="2.5" fill="none" stroke-linecap="round"/>'
    ),
    # 蔬菜：青梗菜
    "蔬菜": svg(
        DOTS +
        f'<path d="M60 100 q-22 -30 -14 -58 q8 -18 14 -18 q6 0 14 18 q8 28 -14 58 z" fill="{GREEN}" stroke="{INK}" stroke-width="3.5" stroke-linejoin="round"/>'
        f'<path d="M60 100 v-64" stroke="{INK}" stroke-width="3" stroke-linecap="round"/>'
        f'<path d="M60 78 q-10 -6 -12 -16" stroke="{INK}" stroke-width="2.5" fill="none" stroke-linecap="round"/>'
        f'<path d="M60 62 q10 -6 12 -16" stroke="{INK}" stroke-width="2.5" fill="none" stroke-linecap="round"/>'
        f'<path d="M46 100 h28 q-2 8 -14 8 q-12 0 -14 -8 z" fill="{CREAM}" stroke="{INK}" stroke-width="3" stroke-linejoin="round"/>'
    ),
    # 汤：汤碗 + 勺
    "汤": svg(
        DOTS + STEAM +
        f'<path d="M22 62 h76 q-4 42 -38 42 q-34 0 -38 -42 z" fill="{BLUE}" stroke="{INK}" stroke-width="3.5" stroke-linejoin="round"/>'
        f'<ellipse cx="60" cy="62" rx="38" ry="8" fill="{CREAM}" stroke="{INK}" stroke-width="3.5"/>'
        f'<path d="M84 44 l18 -18" stroke="{INK}" stroke-width="5" stroke-linecap="round"/>'
        f'<circle cx="44" cy="84" r="3" fill="{INK}" opacity="0.35"/>'
        f'<circle cx="58" cy="90" r="3" fill="{INK}" opacity="0.35"/>'
    ),
    # 水果：苹果
    "水果": svg(
        DOTS +
        f'<path d="M60 40 q-26 -8 -26 22 q0 26 26 34 q26 -8 26 -34 q0 -30 -26 -22 z" fill="{RED}" stroke="{INK}" stroke-width="3.5" stroke-linejoin="round"/>'
        f'<path d="M60 40 q0 -12 8 -18" stroke="{INK}" stroke-width="3.5" fill="none" stroke-linecap="round"/>'
        f'<path d="M62 28 q14 -8 20 2 q-12 8 -20 -2 z" fill="{GREEN}" stroke="{INK}" stroke-width="3" stroke-linejoin="round"/>'
        f'<path d="M44 54 q4 -8 12 -8" stroke="{CREAM}" stroke-width="4" fill="none" stroke-linecap="round" opacity="0.9"/>'
    ),
    # 奶：牛奶盒
    "奶": svg(
        DOTS +
        f'<path d="M38 46 h44 v52 h-44 z" fill="{CREAM}" stroke="{INK}" stroke-width="3.5" stroke-linejoin="round"/>'
        f'<path d="M38 46 l10 -18 h24 l10 18 z" fill="{BLUE}" stroke="{INK}" stroke-width="3.5" stroke-linejoin="round"/>'
        f'<rect x="44" y="58" width="32" height="20" fill="{YELLOW}" stroke="{INK}" stroke-width="3"/>'
        f'<path d="M50 68 h20" stroke="{INK}" stroke-width="3" stroke-linecap="round"/>'
    ),
}

# 旁白：每张推荐卡一句暖心话（按 recipe_id 确定性选取，避免随机导致测试不稳定）
CAPTIONS = [
    "热腾腾的一餐，慢慢吃。",
    "今天也要好好吃饭。",
    "吃饱了才有力气。",
    "这一份，照顾好了肚子也照顾好了心情。",
    "忙归忙，饭要按时吃。",
    "把今天过好，从这一顿开始。",
    "不凑合，也不将就。",
    "好好吃一顿，是对自己最实在的好。",
]


def main() -> int:
    art = {}
    for label, s in ILLUSTRATIONS.items():
        b64 = base64.b64encode(s.encode("utf-8")).decode("ascii")
        art[label] = f"data:image/svg+xml;base64,{b64}"

    with open(OUT, "w", encoding="utf-8") as f:
        f.write("/**\n")
        f.write(" * 菜品分类插画（SVG 内联为 base64 data URI）。\n")
        f.write(" *\n")
        f.write(" * 由 tools/build_illustrations.py 生成，请勿手改。\n")
        f.write(" * 全部为程序化几何图形，零外部素材。\n")
        f.write(" */\n")
        f.write("module.exports = {\n  art: ")
        json.dump(art, f, ensure_ascii=False, indent=2)
        f.write(",\n  captions: ")
        json.dump(CAPTIONS, f, ensure_ascii=False, indent=2)
        f.write(",\n};\n")

    size = os.path.getsize(OUT)
    print(f"已生成 {len(art)} 张分类插画 + {len(CAPTIONS)} 句旁白 -> {OUT}")
    print(f"体积 {size // 1024} KB（内联，无额外图片文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
