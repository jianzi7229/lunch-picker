#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 Python 引擎的菜品库与组合库导出为小程序用的 JS 数据模块。

改完 engine.py 的菜品/组合后必须重跑本脚本，否则小程序用的是旧数据。

注意：输出的是 **.js 模块**（module.exports = ...）而不是 .json。
原因见下方写文件处的注释：实测 .json 不会被 cli preview 打进包体。

用法：python3 lunch/export_data.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine as E  # noqa: E402


def main() -> None:
    d = E.build_dishes()
    rs = E.build_recipes(d)

    def nut(n):
        return {k: round(getattr(n, k), 3) for k in n.__dataclass_fields__}

    dishes = {
        k: {
            "id": v.dish_id, "name": v.name, "category": v.category,
            "cuisine": v.cuisine, "ingredients": v.ingredients,
            "protein_type": v.protein_type, "nutrition": nut(v.nutrition),
            "allergens": v.allergens, "cooking_method": v.cooking_method,
            "price_yuan": v.price_yuan, "tags": v.tags,
            "score_user": v.score_user, "portion": v.portion,
        }
        for k, v in d.items()
    }
    recipes = [
        {
            "id": r.recipe_id, "name": r.name, "items": r.items,
            "nutrition": nut(r.nutrition), "tags": r.tags_union,
            "allergens": r.allergens_union, "price_yuan": r.price_yuan,
            "ingredients": r.ingredients_union, "meal_type": r.meal_type,
            "generated": "程序生成" in r.tags_union,
        }
        for r in rs
    ]
    meta = {
        "limits_hard": E.LIMITS_HARD,
        "limits_soft": E.LIMITS_SOFT,
        "energy_base": E.ENERGY_BASE,
        "energy_factor": E.ENERGY_FACTOR,
        "protein_types": sorted(E.PROTEIN_TYPES),
        "note": "营养值为按《中国食物成分表》条目+常见外卖份量的人工估算，非实测值",
    }

    # 注意变量名：这是要写成 JS 模块的对象，不是 JSON 文本
    out = {"meta": meta, "dishes": dishes, "recipes": recipes}
    here = os.path.dirname(os.path.abspath(__file__))
    datadir = os.path.normpath(os.path.join(here, "..", "miniprogram", "data"))
    os.makedirs(datadir, exist_ok=True)
    target = os.path.join(datadir, "lunch-data.js")

    # 必须导出为 .js 模块而非 .json：
    # 实测 .json 不会被 cli preview 打进包体——有无该文件包体同为 38.9 KB，
    # 且故意破坏 JSON 语法编译仍不报错，说明文件根本没被读取。
    # 用 .js 模块后包体 313.5 KB，数据确认入包。
    with open(target, "w", encoding="utf-8") as f:
        f.write("// 由 lunch/export_data.py 生成，请勿手改。\n")
        f.write("// 营养值为按《中国食物成分表》条目与常见外卖份量的人工估算，非实测值。\n")
        f.write("module.exports = ")
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")

    print(f"已导出 {len(dishes)} 菜品 / {len(recipes)} 组合 -> {target}")
    print(f"体积 {os.path.getsize(target) // 1024} KB")


if __name__ == "__main__":
    main()
