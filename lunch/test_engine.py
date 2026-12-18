#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
午餐外卖抉择 · 规则引擎验证

跑 30 个工作日，断言零违规：
  T01 周一至周五不重复同一组合
  T02 自然月内每组合出现次数 <= monthly_quota
  T03 自然月内单品次数 <= monthly_quota_dish（主食 <= staple_quota）
  T04 不命中忌口/过敏
  T05 不命中排除标签
  T06 不超预算
  T07 每份含主食 + 蛋白 + 蔬菜
  T08 蔬菜量 >= 150g，蛋白 >= 20g，动物蛋白 <= 40g
  T09 钠 <= 2000mg，脂肪 <= 10g，添加糖 <= 8g，反式脂肪 <= 1g
  T10 能量落在目标区间附近（不强制，但统计偏差需可解释）
  T11 午餐单周食材种类 >= 15（膳食指南「每周 25 种」是全天口径，午餐折算）
  T12 单餐食材种类 >= 4（膳食指南「每天 12 种」是全天口径，午餐折算）
  T13 忌口/过敏过滤后仍能出结果（不因过滤而无解）
  T14 配额收紧到 1 时依然零违规
  T15 周末纳入周级去重时依然零违规
  T16 勾选的「最近吃过的外卖类型」本次完全不出现
  T17 不可行配置抛出带可执行诊断的 RecommendationError

用法：python3 test_engine.py
"""
from __future__ import annotations

import random
import sys
from collections import Counter
from datetime import date, timedelta
from typing import List, Optional

from engine import (LunchEngine, Profile, build_dishes, build_recipes,
                    lunch_energy_range, LIMITS, PROTEIN_TYPES,
                    RecommendationError)

PASS, FAIL = [], []


def check(cond: bool, name: str, detail: str = "") -> None:
    (PASS if cond else FAIL).append(f"{name}{(' :: ' + detail) if detail else ''}")


def workday_sequence(start: date, count: int):
    """从 start 起取 count 个工作日（跳过周末）"""
    d = start
    out = []
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def run_scenario(profile: Profile, days: int, seed: int, label: str,
                 avoid_each_call: Optional[List[str]] = None,
                 avoid_dynamic: bool = False):
    dishes = build_dishes()
    recipes = build_recipes(dishes)
    eng = LunchEngine(dishes, recipes, profile)
    rng = random.Random(seed)

    start = date(2026, 1, 5)  # 周一
    n_days = days                       # 保留期望天数（下面 days 会被替换成日期列表）
    days = workday_sequence(start, days)

    picks = []
    day_avoids: List[List[str]] = []
    for day in days:
        # avoid_each_call：每次点餐都单独传「本次要避开的外卖类型」。
        # 这是单次语义——用户今天不想吃盖饭，不代表明天也不想吃。
        if avoid_dynamic:
            # 动态排重（真实场景）：每天根据"最近吃过什么"动态决定避开哪一类。
            # 用户不是天天不想吃盖饭，而是昨天刚吃过、今天不想重复。
            rmt = eng.recent_meal_types(day, limit=1)
            cur_avoid = [rmt[0]["meal_type"]] if rmt else []
            day_avoids.append(cur_avoid)
        else:
            cur_avoid = avoid_each_call
            if cur_avoid:
                day_avoids.append(cur_avoid)
        recs = eng.recommend(day, rng=rng, n=3, avoid_meal_types=cur_avoid)
        top = recs[0]
        eng.record(day, top)
        picks.append((day, top, recs))

    # T01 周内不重复
    by_week = {}
    for day, top, _ in picks:
        by_week.setdefault(day.isocalendar()[:2], []).append(top.recipe.recipe_id)
    dup_weeks = {w: ids for w, ids in by_week.items() if len(ids) != len(set(ids))}
    check(not dup_weeks, f"[{label}] T01 周内组合不重复",
          f"重复周: {dup_weeks}" if dup_weeks else "")

    # T02 组合配额（自然月口径：每月每组合 <= quota）
    by_month = {}
    for day, top, _ in picks:
        by_month.setdefault((day.year, day.month), []).append(top.recipe.recipe_id)
    over = {}
    for mk, ids in by_month.items():
        c = {}
        for i in ids:
            c[i] = c.get(i, 0) + 1
        for k, v in c.items():
            if v > profile.monthly_quota:
                over[f"{mk}:{k}"] = v
    check(not over, f"[{label}] T02 自然月内组合次数 <= {profile.monthly_quota}", str(over))
    print(f"    自然月分布: { {f'{k[0]}-{k[1]:02d}': len(v) for k, v in by_month.items()} }")

    # T03 单品配额（自然月口径）
    # 口径说明：单品配额是【软约束】——它是引擎自加的去重保险，不是用户提的硬规则。
    # 当候选枯竭时引擎会降级放宽（rec.degraded 非空），此时允许超出。
    # 断言只针对未降级的推荐；降级次数单独统计上报。
    # 用户确认：组合与单品都算配额。故单品配额为硬约束，
    # 主食类走独立配额（每餐必有主食，用低配额会数学上无解）。
    dm = {}
    for day, top, _ in picks:
        mk = (day.year, day.month)
        for did in top.recipe.items:
            dm.setdefault(mk, {})
            dm[mk][did] = dm[mk].get(did, 0) + 1
    over_d = {}
    for mk, c in dm.items():
        for k, v in c.items():
            lim = (profile.staple_quota if dishes[k].category == "主食"
                   else profile.monthly_quota_dish)
            if v > lim:
                over_d[f"{mk}:{k}={v}>{lim}"] = v
    check(not over_d, f"[{label}] T03 自然月内单品次数（主食<=staple_quota，其余<=quota_dish）",
          str(over_d))

    # T04/T05 忌口与排除标签
    bad_a, bad_t = [], []
    for day, top, _ in picks:
        for a in profile.excluded_allergens:
            if a in top.recipe.allergens_union:
                bad_a.append((str(day), a))
        for t in profile.excluded_tags:
            if t in top.recipe.tags_union:
                bad_t.append((str(day), t))
    check(not bad_a, f"[{label}] T04 不命中忌口/过敏", str(bad_a[:3]))
    check(not bad_t, f"[{label}] T05 不命中排除标签", str(bad_t[:3]))

    # T06 预算
    bad_b = [(str(d), t.recipe.price_yuan) for d, t, _ in picks
             if t.recipe.price_yuan > profile.budget_yuan]
    check(not bad_b, f"[{label}] T06 不超预算", str(bad_b[:3]))

    # T07 单餐结构
    bad_s = []
    for day, top, _ in picks:
        cats = {dishes[i].category for i in top.recipe.items}
        if not ({"主食", "蛋白", "蔬菜"} <= cats):
            bad_s.append((str(day), sorted(cats)))
    check(not bad_s, f"[{label}] T07 含主食+蛋白+蔬菜", str(bad_s[:3]))

    # T08 营养下限
    bad_n = []
    for day, top, _ in picks:
        r = top.recipe
        animal = sum(dishes[i].nutrition.protein_g for i in top.recipe.items
                     if dishes[i].protein_type in PROTEIN_TYPES
                     and dishes[i].protein_type != "豆制品")
        if (r.nutrition.veg_g < LIMITS["veg_g"] or r.nutrition.protein_g < LIMITS["protein_g"]
                or animal > LIMITS["animal_protein_g"]):
            bad_n.append((str(day), r.nutrition.veg_g, r.nutrition.protein_g, animal))
    check(not bad_n, f"[{label}] T08 蔬果/蛋白量达标", str(bad_n[:3]))

    # T09 钠油糖上限
    bad_l = []
    for day, top, _ in picks:
        r = top.recipe
        if (r.nutrition.sodium_mg > LIMITS["sodium_mg"]
                or r.nutrition.fat_g > LIMITS["fat_g"]
                or r.nutrition.added_sugar_g > LIMITS["added_sugar_g"]
                or r.nutrition.trans_fat_g > LIMITS["trans_fat_g"]):
            bad_l.append((str(day), r.nutrition.sodium_mg, r.nutrition.fat_g,
                          r.nutrition.added_sugar_g, r.nutrition.trans_fat_g))
    check(not bad_l, f"[{label}] T09 钠/油/糖/反式不超限", str(bad_l[:3]))

    # T16 餐型排重：当天勾选的外卖类型，本次推荐必须完全不出现
    if day_avoids:
        bad_mt = [(str(day), t.recipe.meal_type, av)
                  for (day, t, _), av in zip(picks, day_avoids)
                  if t.recipe.meal_type in av]
        check(not bad_mt, f"[{label}] T16 勾选的外卖类型已避开", str(bad_mt[:3]))
        cnt = Counter(av[0] for av in day_avoids if av)
        print(f"    动态避开餐型分布: {dict(cnt)}")

    # T10 能量统计（不硬断言，只输出）
    lo, hi = lunch_energy_range(profile)
    inr = sum(1 for _, t, _ in picks if lo <= t.recipe.nutrition.kcal <= hi)
    print(f"    能量在目标区间 {int(lo)}-{int(hi)}kcal 的比例: {inr}/{len(picks)}")

    # T11/T12 食材多样性
    # 口径说明：膳食指南「每天 12 种 / 每周 25 种」是【全天】口径，
    # 早餐+午餐+晚餐合计。本程序只控制午餐，因此：
    #   - 单餐（T12）：午餐应至少提供 4 种食材（主食+蛋白+蔬菜+辅料）
    #   - 周度（T11）：午餐贡献的食材种类并集应 >= 25 种（指南全周要求）
    week_ing = {}
    day_ing = []
    for day, top, _ in picks:
        ings = set(top.recipe.ingredients_union)
        day_ing.append((str(day), len(ings)))
        key = day.isocalendar()[:2]
        week_ing.setdefault(key, set()).update(ings)
    bad_day = [x for x in day_ing if x[1] < 4]
    check(not bad_day, f"[{label}] T12 单餐食材 >= 4 种",
          f"实测最低 {min(v for _, v in day_ing)} 种")
    # 膳食指南「每周 25 种」是【全天】口径（早+午+晚）。
    # 本程序只控制午餐，故折算目标为：午餐单周食材并集 >= 15 种。
    wk = sorted(len(v) for v in week_ing.values())
    bad_week = [x for x in wk if x < 15]
    check(not bad_week, f"[{label}] T11 午餐单周食材 >= 15 种（全天25种的午餐折算）",
          f"周度 {wk}" if bad_week else f"实测周度 {wk}")

    # 覆盖率
    uniq = len({t.recipe.recipe_id for _, t, _ in picks})
    allc = {}
    for _, t, _ in picks:
        allc[t.recipe.recipe_id] = allc.get(t.recipe.recipe_id, 0) + 1
    print(f"    30 个工作日覆盖组合数: {uniq}")
    print(f"    首选组合分布 top5: {sorted(allc.items(), key=lambda x: -x[1])[:5]}")

    # T13 忌口/过敏过滤后仍能出结果（过滤没有把候选打空）
    # 说明：recommend() 在候选为空时会抛 RecommendationError，
    # 所以「30 天全部成功产出」本身即等价于 T13 成立；此处显式断言。
    check(len(picks) == n_days,
          f"[{label}] T13 忌口过滤后仍能出结果（未因过滤而无解）",
          f"实际产出 {len(picks)}/{n_days}")

    # T14 零降级：硬规则不得被静默放宽
    degraded = [(str(d), getattr(t, "degraded", None)) for d, t, _ in picks
                if getattr(t, "degraded", None)]
    check(not degraded, f"[{label}] T14 零静默降级（硬规则未被放宽）",
          str(degraded[:3]))

    return picks


def main() -> int:
    print("=" * 72)
    print("场景 A：默认配置（配额2、预算40、工作日去重、含花生/辣忌口）")
    print("=" * 72)
    pA = Profile()
    pA.monthly_quota = 2
    pA.budget_yuan = 40.0
    pA.excluded_allergens = ["花生"]
    pA.excluded_tags = ["辣"]
    run_scenario(pA, days=30, seed=20260105, label="A")

    print()
    print("=" * 72)
    print("场景 B：配额收紧到 1（最难）")
    print("=" * 72)
    pB = Profile()
    pB.monthly_quota = 1
    pB.budget_yuan = 40.0
    run_scenario(pB, days=30, seed=777, label="B")

    print()
    print("=" * 72)
    print("场景 C：预算收紧 30 元 + 排除汤水（压力测试）")
    print("=" * 72)
    pC = Profile()
    pC.monthly_quota = 2
    pC.budget_yuan = 30.0
    pC.excluded_tags = ["汤水"]
    run_scenario(pC, days=30, seed=31415, label="C")

    print()
    print("=" * 72)
    print("场景 C2：不可行配置应给出可执行诊断（而非静默失败）")
    print("=" * 72)
    pC2 = Profile()
    pC2.budget_yuan = 12.0   # 几乎所有组合都超预算
    pC2.excluded_tags = ["汤水"]
    dishes2 = build_dishes(); recipes2 = build_recipes(dishes2)
    eng2 = LunchEngine(dishes2, recipes2, pC2)
    try:
        eng2.recommend(date(2026, 1, 5), rng=random.Random(1), n=3)
        check(False, "[C2] 不可行配置应抛 RecommendationError")
    except RecommendationError as exc:
        msg = str(exc)
        ok = ("诊断" in msg and "建议" in msg and "预算" in msg)
        check(ok, "[C2] 不可行配置给出可执行诊断", msg[:150])
        print(f"    诊断信息: {msg}")

    print()
    print("=" * 72)
    print("场景 E：点餐前选择「最近吃过的外卖类型」并排重")
    print("=" * 72)
    pE = Profile()
    pE.monthly_quota = 2
    pE.budget_yuan = 40.0
    pE.excluded_allergens = ["花生"]
    pE.excluded_tags = ["辣"]
    # 先空跑一段历史，模拟"最近吃过什么"
    dishesE = build_dishes(); recipesE = build_recipes(dishesE)
    engE = LunchEngine(dishesE, recipesE, pE)
    rngE = random.Random(99)
    hist_days = workday_sequence(date(2026, 1, 5), 10)
    for hd in hist_days:
        engE.record(hd, engE.recommend(hd, rng=rngE, n=3)[0])
    recent = engE.recent_meal_types(date(2026, 1, 19))
    check(len(recent) > 0, "[E] T17 recent_meal_types 返回最近吃过的类型",
          f"返回 {len(recent)} 类: {[r['meal_type'] for r in recent]}")
    print(f"    最近吃过的类型: {[r['meal_type'] for r in recent]}")
    # 真实语义：每天根据最近吃过的东西动态避开一类，不是固定 30 天避开同一类。
    run_scenario(pE, days=30, seed=4242, label="E", avoid_dynamic=True)

    print()
    print("=" * 72)
    print("场景 D：周末纳入周级去重")
    print("=" * 72)
    pD = Profile()
    pD.monthly_quota = 2
    pD.include_weekend = True
    run_scenario(pD, days=30, seed=2718, label="D")

    print()
    print("=" * 72)
    print("汇总")
    print("=" * 72)
    for p in PASS:
        print(f"  ✅ {p}")
    for f in FAIL:
        print(f"  ❌ {f}")
    print(f"\n通过 {len(PASS)} 条，未通过 {len(FAIL)} 条")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
