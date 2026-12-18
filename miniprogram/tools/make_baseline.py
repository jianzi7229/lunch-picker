#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 JS↔Python 一致性校验的 Python 基准（tools/py-baseline.json）。

为什么需要它：
  parity.js 在 Node 里跑，Node 无法直接 spawn python3（实测报
  `spawnSync python3 Unknown system error -86`），所以由本脚本先落盘
  Python 侧的输出，parity.js 再读取比对。
  **改了 Python 引擎后必须重跑本脚本**，否则 parity.js 比对的是旧基准。

关键口径（必须与 miniprogram/tools/parity.js 严格对齐）：
  - 场景配置：A 默认 / B 配额1 / C 预算30 / E 排除盖饭
  - 基准日期：2026-01-05（周一）
  - 随机扰动固定为 0：两端 RNG 实现不同，只有去掉扰动才能逐位比较排序
    （Python 侧用 FixedRNG.uniform 返回区间中点 0.0，等价于 JS 的 () => 0.5）

用法：python3 miniprogram/tools/make_baseline.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "lunch"))

import engine as E  # noqa: E402

DAY = E.date(2026, 1, 5)
OUT = os.path.join(HERE, "py-baseline.json")


class FixedRNG:
    """扰动恒为 0 的随机源，等价于 JS 侧的 ``() => 0.5``。

    JS 侧 jitter = (rng() * 2 - 1) * 0.03，rng 恒返回 0.5 → jitter = 0。
    Python 侧 rng.uniform(-0.03, 0.03) 返回区间中点 0.0 → jitter = 0。
    """

    def uniform(self, a, b):
        return (a + b) / 2.0

    def random(self):
        return 0.5


def profile_for(label):
    """与 parity.js 中的场景配置一一对应（改一处必须同时改另一处）。"""
    p = E.Profile()
    if label.startswith("A") or label.startswith("E"):
        p.excluded_allergens = ["花生"]
        p.excluded_tags = ["辣"]
    if label.startswith("B"):
        p.monthly_quota = 1
    if label.startswith("C"):
        p.budget_yuan = 30
        p.excluded_tags = ["汤水"]
    return p


def main() -> None:
    dishes = E.build_dishes()
    recipes = E.build_recipes(dishes)

    scenarios = []
    for label in ["A 默认", "B 配额1", "C 预算30", "E 排除盖饭"]:
        avoid = ["盖饭类"] if label.startswith("E") else None
        eng = E.LunchEngine(dishes, recipes, profile_for(label))
        recs = eng.recommend(DAY, rng=FixedRNG(), n=3, avoid_meal_types=avoid)
        n_cands = len(eng._candidates(DAY, skip_week=False, relax_dish=False))
        # 只记录推荐顺序与候选数，不记录分数：
        # 引擎已按用户要求移除 score/breakdown，顺序本身就编码了排序结果。
        scenarios.append({
            "label": label,
            "ids": [r.recipe.recipe_id for r in recs],
            "n_cands": n_cands,
        })

    out = {
        "data": {
            "dishes": len(dishes),
            "recipes": len(recipes),
            "sum_kcal": round(sum(r.nutrition.kcal for r in recipes), 3),
            "sum_price": round(sum(r.price_yuan for r in recipes), 3),
        },
        "scenarios": scenarios,
    }

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(f"已生成基准 -> {OUT}")
    print(f"数据 {out['data']['dishes']} 菜品 / {out['data']['recipes']} 组合")
    for s in scenarios:
        print(f"  {s['label']}: 候选 {s['n_cands']} | 推荐 {','.join(s['ids'])}")


if __name__ == "__main__":
    main()
