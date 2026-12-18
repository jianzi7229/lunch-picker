#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""扫描 images/dishes/ 生成 data/photos.js（dish_id -> 图片路径）。

用法：python3 tools/build_photos.py

约定：图片文件名即 dish_id，例如 images/dishes/tomato_egg.jpg
只收录菜品库里真实存在的 dish_id，孤儿图片会被报告出来。
"""
import json
import os
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
IMG_DIR = os.path.join(ROOT, "images", "dishes")
DATA = os.path.join(ROOT, "data", "lunch-data.js")
OUT = os.path.join(ROOT, "data", "photos.js")
EXTS = (".jpg", ".jpeg", ".png", ".webp")

# 主包体积预算：图片总量超过这个值就报警
BUDGET_KB = 900


def load_dishes():
    src = open(DATA, encoding="utf-8").read()
    start = src.index("module.exports = ") + len("module.exports = ")
    return json.loads(src[start:].rstrip().rstrip(";"))["dishes"]


def main() -> int:
    dishes = load_dishes()
    if not os.path.isdir(IMG_DIR):
        os.makedirs(IMG_DIR, exist_ok=True)

    mapping = {}
    orphans = []
    total = 0
    for fn in sorted(os.listdir(IMG_DIR)):
        stem, ext = os.path.splitext(fn)
        if ext.lower() not in EXTS:
            continue
        size = os.path.getsize(os.path.join(IMG_DIR, fn))
        if stem not in dishes:
            orphans.append(f"{fn}（菜品库无此 id）")
            continue
        mapping[stem] = f"/images/dishes/{fn}"
        total += size

    with open(OUT, "w", encoding="utf-8") as f:
        f.write("/**\n")
        f.write(" * 菜品配图映射：dish_id -> 图片路径。\n")
        f.write(" *\n")
        f.write(" * 由 tools/build_photos.py 生成，请勿手改。\n")
        f.write(" * 没有配图的菜品不写进来，界面会优雅降级为纯文字。\n")
        f.write(" */\n")
        f.write("module.exports = ")
        json.dump(mapping, f, ensure_ascii=False, indent=2)
        f.write(";\n")

    kb = total // 1024
    print(f"已收录 {len(mapping)}/{len(dishes)} 个菜品配图 -> {OUT}")
    print(f"图片总体积 {kb} KB（预算 {BUDGET_KB} KB）")
    if orphans:
        print("⚠ 孤儿图片（未计入映射）：")
        for o in orphans:
            print("   " + o)
    if kb > BUDGET_KB:
        print(f"⚠ 超出体积预算 {kb - BUDGET_KB} KB，建议压缩或改用 CDN")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
