#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
午餐外卖抉择 · 规则引擎原型（MVP 第 1 周）

设计文档：调研/午餐外卖抉择小程序_产品与算法设计_20261215.md
营养依据：《中国居民膳食指南（2022）》平衡膳食八准则（中国营养学会）
数据说明：营养值为按《中国食物成分表》条目 + 常见外卖份量的人工【估算】，非实测值。

四阶段流水线：
  0 硬过滤   忌口/过敏、排除标签、预算、单餐结构（主食+蛋白+蔬菜）
  1 配额过滤 滚动窗口内 recipe 次数 >= quota，或 dish 次数 >= quota*2
  2 周级去重 本周已出现的 recipe 硬剔除；已出现的 dish 软降权
  3 打分     可解释加权 + 极小随机扰动
  4 兜底     逐级放宽；仍无解则明确报错，绝不随机兜底

零网络依赖，纯本地。
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass, field, asdict
from datetime import date, timedelta
from typing import Dict, List, Optional, Set, Tuple

# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

PROTEIN_TYPES = {"鱼虾", "禽", "瘦肉", "蛋", "豆制品"}


@dataclass
class Nutrition:
    kcal: float = 0.0
    protein_g: float = 0.0
    fat_g: float = 0.0
    sat_fat_g: float = 0.0
    carb_g: float = 0.0
    fiber_g: float = 0.0
    sodium_mg: float = 0.0
    added_sugar_g: float = 0.0
    trans_fat_g: float = 0.0
    veg_g: float = 0.0
    dark_veg_g: float = 0.0

    def __add__(self, other: "Nutrition") -> "Nutrition":
        return Nutrition(**{k: getattr(self, k) + getattr(other, k)
                            for k in self.__dataclass_fields__})

    def scaled(self, k: float) -> "Nutrition":
        return Nutrition(**{f: getattr(self, f) * k for f in self.__dataclass_fields__})


@dataclass
class Dish:
    dish_id: str
    name: str
    category: str          # 主食 | 蛋白 | 蔬菜 | 汤 | 水果 | 奶
    cuisine: str
    ingredients: List[str]
    protein_type: str = "无"
    nutrition: Nutrition = field(default_factory=Nutrition)
    allergens: List[str] = field(default_factory=list)
    cooking_method: str = "炒"
    price_yuan: float = 0.0
    tags: List[str] = field(default_factory=list)
    score_user: float = 3.0
    portion: float = 1.0      # 外卖实际份量相对「一人份基准」的倍数


@dataclass
class Recipe:
    recipe_id: str
    name: str
    items: List[str]        # dish_id 列表
    nutrition: Nutrition
    tags_union: List[str]
    allergens_union: List[str]
    price_yuan: float
    ingredients_union: List[str]
    meal_type: str = "套餐类"   # 外卖类型（餐型）：用户点餐前据此选择"最近吃过的类型"


@dataclass
class Profile:
    excluded_allergens: List[str] = field(default_factory=list)
    excluded_tags: List[str] = field(default_factory=list)
    excluded_cuisines: List[str] = field(default_factory=list)
    budget_yuan: float = 40.0
    energy_level: str = "low"          # low | medium | high
    sex_male: bool = True
    include_weekend: bool = False       # 周级去重是否含周末
    monthly_quota: int = 2              # 每月每个【组合】可出现次数（用户确认：组合与单品都算）
    monthly_quota_dish: int = 2         # 每月每个【单品】可出现次数（用户确认：两者都算）
    staple_quota: int = 6               # 主食类单品的独立上限（主食必然重复，见 §4.1 豁免说明）
    quota_window_days: int = 30         # quota_window="rolling" 时生效
    quota_window: str = "month"         # "month"=自然月（对应"每月"）| "rolling"=滚动N天
    strict_weekday_dedup: bool = True
    strict_dish_quota: bool = True      # 单品配额为硬约束（用户确认"两者都算"）
    avoid_meal_types: List[str] = field(default_factory=list)  # 本次点餐要避开的外卖类型


@dataclass
class HistoryEntry:
    date: str
    weekday: int          # 1..7 (周一=1)
    recipe_id: str
    dish_ids: List[str]
    meal_type: str = ""   # 外卖类型，点餐前据此排重


# ---------------------------------------------------------------------------
# 营养阈值（源自膳食指南 2022）
# ---------------------------------------------------------------------------

# 准则六：午餐能量占全天 30%~40%
# 准则二：成年人(18-49)低身体活动水平  男 2250kcal / 女 1800kcal
ENERGY_BASE = {"male": 2250.0, "female": 1800.0}
ENERGY_FACTOR = {"low": 1.0, "medium": 1.25, "high": 1.5}


def lunch_energy_range(profile: Profile) -> Tuple[float, float]:
    base = ENERGY_BASE["male" if profile.sex_male else "female"]
    total = base * ENERGY_FACTOR.get(profile.energy_level, 1.0)
    return total * 0.30, total * 0.40


# 准则五：盐 <=5g/天，油 25~30g/天，添加糖 <=50g/天（最好 <=25g），反式 <=2g/天
# 准则三：蔬菜 >=300g/天，深色蔬菜占 1/2
# 准则四：鱼禽蛋瘦肉 120~200g/天
# 硬上限：超出即从候选中剔除（不可协商）
# 依据指南的「每日量」按一餐的公平份额折算，并给外卖高油高钠留出必要余量
LIMITS_HARD = {
    "sodium_mg": 2000.0,        # 指南盐<=5g/天；外卖单餐钠普遍 1000~1500mg，2000mg 为红线
    "fat_g": 30.0,              # 指南烹调油 25~30g/天 + 食物自身脂肪，单餐总量红线 30g
    "added_sugar_g": 12.0,      # 指南添加糖<=50g/天（最好<=25g），单餐红线 12g
    "trans_fat_g": 1.0,         # 指南反式<=2g/天，单餐红线 1g
    "veg_g": 150.0,             # 指南蔬菜>=300g/天，一半
    "protein_g": 20.0,          # 指南鱼禽蛋瘦肉 120~200g/天 + 豆制品，单餐下限
    "animal_protein_g": 60.0,   # 指南 120~200g/天的餐次公平份额上限
}

# 软上限：不剔除，但扣分（用于引导推荐更清淡的组合）
LIMITS_SOFT = {
    "sodium_mg": 1500.0,
    "fat_g": 20.0,
    "added_sugar_g": 6.0,
}

# 兼容旧引用
LIMITS = LIMITS_HARD


# ---------------------------------------------------------------------------
# 菜品库（营养值为估算值，标注见文档 §来源清单）
# ---------------------------------------------------------------------------

def D(dish_id, name, category, cuisine, ingredients, protein_type="无",
      n=None, allergens=None, cooking="炒", price=10.0, tags=None, score=3.0,
      portion=1.0):
    """portion = 外卖实际售卖份量相对基准份量的倍数（营养值按此放大）"""
    nut = (n or Nutrition())
    if portion != 1.0:
        nut = nut.scaled(portion)
    return Dish(dish_id, name, category, cuisine, list(ingredients), protein_type,
                nut, list(allergens or []), cooking, price,
                list(tags or []), score, portion)


def build_dishes() -> Dict[str, Dish]:
    d: Dict[str, Dish] = {}

    # ---- 主食 ----
    d["rice"] = D("rice", "米饭", "主食", "中式快餐", ["大米"],
                  n=Nutrition(kcal=232, protein_g=4.6, fat_g=0.5, carb_g=51.0,
                              fiber_g=0.6, sodium_mg=2.0),
                  cooking="蒸", price=2.0, tags=["干饭"], score=3.2)
    d["brown_rice"] = D("brown_rice", "糙米饭", "主食", "中式快餐", ["糙米"],
                        n=Nutrition(kcal=218, protein_g=4.8, fat_g=1.6, carb_g=45.0,
                                    fiber_g=3.2, sodium_mg=3.0),
                        cooking="蒸", price=3.0, tags=["干饭", "粗细搭配"], score=3.4)
    d["mixed_rice"] = D("mixed_rice", "杂粮饭", "主食", "中式快餐", ["大米", "糙米", "藜麦", "红豆"],
                        n=Nutrition(kcal=215, protein_g=6.4, fat_g=1.4, carb_g=44.0,
                                    fiber_g=4.1, sodium_mg=4.0),
                        cooking="蒸", price=4.0, tags=["干饭", "粗细搭配"], score=3.5)
    d["noodle"] = D("noodle", "面条", "主食", "面食", ["小麦粉"],
                    n=Nutrition(kcal=284, protein_g=8.4, fat_g=1.2, carb_g=57.0,
                                fiber_g=1.8, sodium_mg=320.0),
                    allergens=["小麦/麸质"], cooking="煮", price=5.0, tags=["干饭"], score=3.3)
    d["fried_rice"] = D("fried_rice", "蛋炒饭", "主食", "中式快餐", ["大米", "鸡蛋", "葱", "胡萝卜"],
                        n=Nutrition(kcal=420, protein_g=9.5, fat_g=15.0, sat_fat_g=4.0,
                                    carb_g=58.0, fiber_g=1.5, sodium_mg=1150.0,
                                    added_sugar_g=2.0, veg_g=25.0),
                        allergens=["蛋", "大豆"], cooking="炒", price=14.0,
                        tags=["干饭", "重口"], score=3.4)
    d["congee"] = D("congee", "皮蛋瘦肉粥", "主食", "中式快餐", ["大米", "瘦肉", "皮蛋", "姜"],
                    protein_type="瘦肉",
                    n=Nutrition(kcal=210, protein_g=9.0, fat_g=4.5, carb_g=31.0,
                                fiber_g=0.8, sodium_mg=980.0, veg_g=15.0),
                    cooking="煮", price=12.0, tags=["清淡", "汤水"], score=3.1)
    d["potato"] = D("potato", "蒸土豆", "主食", "中式快餐", ["土豆"],
                    n=Nutrition(kcal=81, protein_g=2.6, fat_g=0.2, carb_g=17.8,
                                fiber_g=2.2, sodium_mg=5.0),
                    cooking="蒸", price=3.0, tags=["清淡", "粗细搭配"], score=3.0)
    d["sweet_potato"] = D("sweet_potato", "蒸红薯", "主食", "中式快餐", ["红薯"],
                          n=Nutrition(kcal=90, protein_g=1.6, fat_g=0.2, carb_g=20.7,
                                      fiber_g=3.0, sodium_mg=8.0),
                          cooking="蒸", price=3.0, tags=["清淡", "粗细搭配"], score=3.2)

    # ---- 蛋白 ----
    d["tomato_egg"] = D("tomato_egg", "番茄炒蛋", "蛋白", "中式快餐", ["番茄", "鸡蛋", "葱"],
                        protein_type="蛋",
                        n=Nutrition(kcal=196, protein_g=10.4, fat_g=13.2, sat_fat_g=3.4,
                                    carb_g=5.6, fiber_g=1.2, sodium_mg=640.0,
                                    added_sugar_g=2.5, veg_g=120.0, dark_veg_g=60.0),
                        allergens=["蛋"], cooking="炒", price=12.0, tags=["家常"], score=4.3)
    d["braised_chicken"] = D("braised_chicken", "黄焖鸡", "蛋白", "中式快餐", ["鸡肉", "香菇", "青椒", "姜"],
                             protein_type="禽",
                             n=Nutrition(kcal=385, protein_g=26.0, fat_g=24.0, sat_fat_g=7.0,
                                         carb_g=11.0, fiber_g=1.6, sodium_mg=1380.0,
                                         added_sugar_g=5.0, veg_g=60.0),
                             cooking="炖", price=22.0, tags=["重口", "下饭"], score=4.0)
    d["steam_fish"] = D("steam_fish", "清蒸鱼", "蛋白", "中式快餐", ["鲈鱼", "姜", "葱"],
                         protein_type="鱼虾",
                         n=Nutrition(kcal=210, protein_g=32.0, fat_g=8.0, sat_fat_g=2.0,
                                     carb_g=1.0, fiber_g=0.2, sodium_mg=520.0,
                                     veg_g=20.0),
                         allergens=["鱼"], cooking="蒸", price=26.0, tags=["清淡"], score=4.2)
    d["tomato_beef"] = D("tomato_beef", "番茄牛腩", "蛋白", "中式快餐", ["牛肉", "番茄", "土豆", "洋葱"],
                         protein_type="瘦肉",
                         n=Nutrition(kcal=395, protein_g=27.0, fat_g=22.0, sat_fat_g=9.0,
                                     carb_g=18.0, fiber_g=2.0, sodium_mg=1420.0,
                                     added_sugar_g=4.0, veg_g=130.0, dark_veg_g=40.0),
                         cooking="炖", price=28.0, tags=["重口", "下饭"], score=3.9)
    d["mapo_tofu"] = D("mapo_tofu", "麻婆豆腐", "蛋白", "中式快餐", ["豆腐", "猪肉末", "辣椒", "花椒"],
                       protein_type="豆制品",
                       n=Nutrition(kcal=310, protein_g=15.0, fat_g=22.0, sat_fat_g=7.5,
                                   carb_g=9.0, fiber_g=1.5, sodium_mg=1520.0,
                                   added_sugar_g=2.0, veg_g=40.0),
                       allergens=["大豆"], cooking="炒", price=16.0, tags=["辣", "重口"], score=3.8)
    d["gongbao"] = D("gongbao", "宫保鸡丁", "蛋白", "中式快餐", ["鸡肉", "花生", "黄瓜", "干辣椒"],
                     protein_type="禽",
                     n=Nutrition(kcal=395, protein_g=24.0, fat_g=26.0, sat_fat_g=7.0,
                                 carb_g=13.0, fiber_g=2.0, sodium_mg=1480.0,
                                 added_sugar_g=8.0, veg_g=60.0),
                     allergens=["花生", "大豆"], cooking="炒", price=20.0,
                     tags=["辣", "重口", "下饭"], score=3.7)
    d["braised_ribs"] = D("braised_ribs", "红烧排骨", "蛋白", "中式快餐", ["猪排骨", "姜", "八角"],
                          protein_type="瘦肉",
                          n=Nutrition(kcal=520, protein_g=28.0, fat_g=40.0, sat_fat_g=14.0,
                                      carb_g=8.0, fiber_g=0.3, sodium_mg=1750.0,
                                      added_sugar_g=10.0),
                          cooking="炖", price=32.0, tags=["重口", "下饭"], score=3.5)
    d["scrambled_egg_shrimp"] = D("scrambled_egg_shrimp", "虾仁炒蛋", "蛋白", "中式快餐", ["虾仁", "鸡蛋", "葱"],
                                  protein_type="鱼虾",
                                  n=Nutrition(kcal=225, protein_g=24.0, fat_g=13.0, sat_fat_g=3.2,
                                              carb_g=2.6, fiber_g=0.4, sodium_mg=690.0,
                                              veg_g=25.0),
                                  allergens=["蛋", "甲壳类"], cooking="炒", price=24.0,
                                  tags=["清淡", "高蛋白"], score=4.0)
    d["steamed_egg"] = D("steamed_egg", "蒸蛋羹", "蛋白", "中式快餐", ["鸡蛋", "温水"],
                         protein_type="蛋",
                         n=Nutrition(kcal=130, protein_g=12.0, fat_g=8.5, sat_fat_g=2.8,
                                     carb_g=1.5, fiber_g=0, sodium_mg=320.0),
                         allergens=["蛋"], cooking="蒸", price=8.0, tags=["清淡", "高蛋白"], score=3.6)
    d["tofu_stew"] = D("tofu_stew", "豆腐炖白菜", "蛋白", "中式快餐", ["豆腐", "白菜"],
                        protein_type="豆制品",
                        n=Nutrition(kcal=165, protein_g=12.0, fat_g=9.0, sat_fat_g=1.6,
                                    carb_g=8.0, fiber_g=2.0, sodium_mg=680.0, veg_g=150.0,
                                    dark_veg_g=40.0),
                        allergens=["大豆"], cooking="炖", price=12.0, tags=["清淡"], score=3.5)
    d["chicken_leg"] = D("chicken_leg", "卤鸡腿", "蛋白", "中式快餐", ["鸡腿"],
                          protein_type="禽",
                          n=Nutrition(kcal=330, protein_g=26.0, fat_g=23.0, sat_fat_g=8.0,
                                      carb_g=2.0, fiber_g=0, sodium_mg=1380.0),
                          cooking="炖", price=15.0, tags=["下饭"], score=3.6)
    d["fried_chicken_steak"] = D("fried_chicken_steak", "炸鸡排", "蛋白", "西式", ["鸡胸肉", "面包糠", "鸡蛋"],
                                 protein_type="禽",
                                 n=Nutrition(kcal=430, protein_g=27.0, fat_g=28.0, sat_fat_g=7.5,
                                             carb_g=21.0, fiber_g=0.8, sodium_mg=1250.0,
                                             trans_fat_g=1.2),
                                 allergens=["蛋", "小麦/麸质"], cooking="炸", price=22.0,
                                 tags=["重口"], score=3.0)
    d["beef_noodle"] = D("beef_noodle", "红烧牛肉面", "主食", "面食", ["牛肉", "面条", "小白菜", "姜"],
                         protein_type="瘦肉",
                         n=Nutrition(kcal=520, protein_g=26.0, fat_g=18.0, sat_fat_g=6.0,
                                     carb_g=62.0, fiber_g=3.0, sodium_mg=1980.0,
                                     added_sugar_g=3.0, veg_g=90.0),
                         allergens=["小麦/麸质", "大豆"], cooking="煮", price=26.0,
                         tags=["汤水", "下饭"], score=4.1)
    d["fried_rice_shrimp"] = D("fried_rice_shrimp", "虾仁炒饭", "蛋白", "中式快餐", ["大米", "虾仁", "鸡蛋", "青豆"],
                               protein_type="鱼虾",
                               n=Nutrition(kcal=395, protein_g=18.0, fat_g=13.0, sat_fat_g=3.2,
                                           carb_g=51.0, fiber_g=1.8, sodium_mg=1150.0,
                                           added_sugar_g=2.0, veg_g=50.0),
                               allergens=["蛋", "甲壳类", "大豆"], cooking="炒", price=22.0,
                               tags=["干饭"], score=3.6)

    # ---- 蔬菜 ----
    d["garlic_bokchoy"] = D("garlic_bokchoy", "蒜蓉青菜", "蔬菜", "中式快餐", ["小白菜", "蒜"],
                            n=Nutrition(kcal=95, protein_g=2.5, fat_g=6.5, sat_fat_g=1.0,
                                        carb_g=4.0, fiber_g=2.2, sodium_mg=620.0,
                                        veg_g=180.0, dark_veg_g=110.0),
                            cooking="炒", price=9.0, tags=["清淡", "深色蔬菜"], score=3.8)
    d["stir_fried_shredded_pork"] = D("stir_fried_shredded_pork", "鱼香肉丝配菜", "蔬菜", "中式快餐",
                                      ["木耳", "胡萝卜", "青椒", "笋丝"],
                                      n=Nutrition(kcal=120, protein_g=2.8, fat_g=7.0, sat_fat_g=1.2,
                                                  carb_g=10.0, fiber_g=3.4, sodium_mg=780.0,
                                                  added_sugar_g=3.0, veg_g=160.0, dark_veg_g=45.0),
                                      cooking="炒", price=10.0, tags=["重口"], score=3.4)
    d["cucumber_salad"] = D("cucumber_salad", "拍黄瓜", "蔬菜", "中式快餐", ["黄瓜", "蒜", "香醋"],
                            n=Nutrition(kcal=60, protein_g=1.2, fat_g=3.5, sat_fat_g=0.5,
                                        carb_g=5.0, fiber_g=1.6, sodium_mg=520.0,
                                        added_sugar_g=2.0, veg_g=150.0, dark_veg_g=60.0),
                            cooking="凉拌", price=8.0, tags=["清淡", "凉菜"], score=3.7)
    d["sauteed_eggplant"] = D("sauteed_eggplant", "红烧茄子", "蔬菜", "中式快餐", ["茄子", "青椒", "蒜"],
                              n=Nutrition(kcal=185, protein_g=2.2, fat_g=14.0, sat_fat_g=2.0,
                                          carb_g=12.0, fiber_g=3.0, sodium_mg=880.0,
                                          added_sugar_g=6.0, veg_g=170.0, dark_veg_g=90.0),
                              cooking="炒", price=11.0, tags=["重口", "下饭"], score=3.5)
    d["steamed_spinach"] = D("steamed_spinach", "清炒菠菜", "蔬菜", "中式快餐", ["菠菜", "蒜"],
                             n=Nutrition(kcal=105, protein_g=3.4, fat_g=6.8, sat_fat_g=1.1,
                                         carb_g=5.0, fiber_g=3.8, sodium_mg=610.0,
                                         veg_g=190.0, dark_veg_g=175.0),
                             cooking="炒", price=9.0, tags=["清淡", "深色蔬菜"], score=3.6)
    d["broccoli"] = D("broccoli", "白灼西兰花", "蔬菜", "中式快餐", ["西兰花", "胡萝卜"],
                      n=Nutrition(kcal=75, protein_g=4.2, fat_g=2.0, sat_fat_g=0.4,
                                  carb_g=8.0, fiber_g=3.4, sodium_mg=330.0,
                                  veg_g=190.0, dark_veg_g=120.0),
                      cooking="煮", price=10.0, tags=["清淡", "深色蔬菜"], score=3.5)
    d["eggplant_bean"] = D("eggplant_bean", "茄子豆角", "蔬菜", "中式快餐", ["茄子", "豆角", "蒜"],
                            n=Nutrition(kcal=155, protein_g=3.4, fat_g=10.5, sat_fat_g=1.5,
                                        carb_g=11.0, fiber_g=4.0, sodium_mg=760.0,
                                        veg_g=190.0, dark_veg_g=100.0),
                            cooking="炒", price=11.0, tags=["清淡"], score=3.4)
    d["wood_ear"] = D("wood_ear", "凉拌木耳", "蔬菜", "中式快餐", ["木耳", "黄瓜", "香菜"],
                      n=Nutrition(kcal=70, protein_g=2.0, fat_g=3.0, sat_fat_g=0.4,
                                  carb_g=8.0, fiber_g=4.6, sodium_mg=480.0,
                                  veg_g=140.0, dark_veg_g=80.0),
                      cooking="凉拌", price=9.0, tags=["清淡", "凉菜"], score=3.4)
    d["pumpkin"] = D("pumpkin", "蒸南瓜", "蔬菜", "中式快餐", ["南瓜"],
                     n=Nutrition(kcal=60, protein_g=1.2, fat_g=0.3, carb_g=12.0,
                                 fiber_g=2.4, sodium_mg=4.0, veg_g=200.0, dark_veg_g=180.0),
                     cooking="蒸", price=6.0, tags=["清淡"], score=3.2)
    d["cabbage"] = D("cabbage", "手撕包菜", "蔬菜", "中式快餐", ["包菜", "干辣椒", "蒜"],
                     n=Nutrition(kcal=120, protein_g=2.0, fat_g=8.5, sat_fat_g=1.3,
                                 carb_g=7.0, fiber_g=2.6, sodium_mg=720.0,
                                 added_sugar_g=3.0, veg_g=180.0, dark_veg_g=100.0),
                     cooking="炒", price=9.0, tags=["辣"], score=3.3)
    d["kelp_soup"] = D("kelp_soup", "紫菜蛋花汤", "蔬菜", "中式快餐", ["紫菜", "鸡蛋", "葱"],
                       n=Nutrition(kcal=45, protein_g=3.2, fat_g=2.4, sat_fat_g=0.8,
                                   carb_g=1.8, fiber_g=0.6, sodium_mg=560.0, veg_g=15.0),
                       allergens=["蛋"], cooking="煮", price=4.0, tags=["清淡", "汤水"], score=3.5)
    d["tofu_skin_veg"] = D("tofu_skin_veg", "豆皮拌菠菜", "蔬菜", "中式快餐", ["豆皮", "菠菜", "芝麻"],
                           n=Nutrition(kcal=160, protein_g=9.0, fat_g=10.0, sat_fat_g=1.4,
                                       carb_g=8.0, fiber_g=4.2, sodium_mg=520.0,
                                       added_sugar_g=1.5, veg_g=170.0, dark_veg_g=140.0),
                           allergens=["大豆", "芝麻"], cooking="凉拌", price=10.0,
                           tags=["清淡", "深色蔬菜"], score=3.3)

    # ---- 低钠菜品（扩充合格组合池用）----
    d["boiled_shrimp"] = D("boiled_shrimp", "白灼虾", "蛋白", "中式快餐", ["虾", "姜", "葱"],
                            protein_type="鱼虾",
                            n=Nutrition(kcal=150, protein_g=26.0, fat_g=3.0, sat_fat_g=0.8,
                                        carb_g=1.0, fiber_g=0, sodium_mg=420.0),
                            allergens=["甲壳类"], cooking="煮", price=32.0,
                            tags=["清淡", "高蛋白"], score=4.1)
    d["steamed_chicken"] = D("steamed_chicken", "清蒸鸡胸", "蛋白", "中式快餐", ["鸡胸肉", "姜", "葱"],
                             protein_type="禽",
                             n=Nutrition(kcal=165, protein_g=31.0, fat_g=3.5, sat_fat_g=1.0,
                                         carb_g=1.0, fiber_g=0, sodium_mg=380.0),
                             cooking="蒸", price=18.0, tags=["清淡", "高蛋白"], score=3.8)
    d["cold_tofu"] = D("cold_tofu", "凉拌豆腐", "蛋白", "中式快餐", ["豆腐", "黄瓜", "芝麻", "香醋"],
                       protein_type="豆制品",
                       n=Nutrition(kcal=145, protein_g=11.0, fat_g=8.0, sat_fat_g=1.3,
                                   carb_g=6.0, fiber_g=1.6, sodium_mg=380.0,
                                   added_sugar_g=1.5, veg_g=80.0),
                       allergens=["大豆", "芝麻"], cooking="凉拌", price=10.0,
                       tags=["清淡", "凉菜"], score=3.5)
    d["steamed_egg_flower"] = D("steamed_egg_flower", "蛋花蒸蛋", "蛋白", "中式快餐", ["鸡蛋", "温水", "虾仁"],
                                protein_type="蛋",
                                n=Nutrition(kcal=155, protein_g=17.0, fat_g=9.0, sat_fat_g=2.9,
                                            carb_g=1.8, fiber_g=0, sodium_mg=340.0),
                                allergens=["蛋", "甲壳类"], cooking="蒸", price=13.0,
                                tags=["清淡", "高蛋白"], score=3.7)
    d["steamed_corn"] = D("steamed_corn", "蒸玉米", "主食", "中式快餐", ["玉米"],
                          n=Nutrition(kcal=112, protein_g=4.0, fat_g=1.2, carb_g=22.8,
                                      fiber_g=2.9, sodium_mg=15.0, veg_g=120.0, dark_veg_g=40.0),
                          cooking="蒸", price=5.0, tags=["清淡", "粗细搭配"], score=3.3)
    d["steamed_yam"] = D("steamed_yam", "蒸山药", "主食", "中式快餐", ["山药"],
                         n=Nutrition(kcal=57, protein_g=1.9, fat_g=0.2, carb_g=12.4,
                                     fiber_g=0.8, sodium_mg=4.0),
                         cooking="蒸", price=6.0, tags=["清淡"], score=3.2)
    d["lettuce"] = D("lettuce", "生菜沙拉", "蔬菜", "中式快餐", ["生菜", "番茄", "橄榄油"],
                     n=Nutrition(kcal=70, protein_g=1.6, fat_g=4.5, sat_fat_g=0.6,
                                 carb_g=6.0, fiber_g=1.8, sodium_mg=160.0,
                                 veg_g=180.0, dark_veg_g=60.0),
                     cooking="凉拌", price=10.0, tags=["清淡", "凉菜"], score=3.4)
    d["bokchoy_soup"] = D("bokchoy_soup", "上汤娃娃菜", "蔬菜", "中式快餐", ["娃娃菜", "皮蛋", "枸杞"],
                          n=Nutrition(kcal=95, protein_g=4.5, fat_g=5.5, sat_fat_g=1.0,
                                      carb_g=5.0, fiber_g=1.8, sodium_mg=580.0,
                                      veg_g=200.0, dark_veg_g=150.0),
                          cooking="煮", price=11.0, tags=["清淡", "汤水"], score=3.5)
    d["cucumber_wood_ear"] = D("cucumber_wood_ear", "黄瓜拌木耳", "蔬菜", "中式快餐", ["黄瓜", "木耳", "蒜"],
                               n=Nutrition(kcal=65, protein_g=2.2, fat_g=3.0, sat_fat_g=0.4,
                                           carb_g=7.0, fiber_g=4.2, sodium_mg=420.0,
                                           veg_g=170.0, dark_veg_g=100.0),
                               cooking="凉拌", price=9.0, tags=["清淡", "凉菜"], score=3.4)
    d["seafood_potato"] = D("seafood_potage", "海鲜砂锅粥", "主食", "面食", ["大米", "虾", "鱿鱼", "芹菜"],
                             protein_type="鱼虾",
                             n=Nutrition(kcal=255, protein_g=16.0, fat_g=5.0, sat_fat_g=1.2,
                                         carb_g=38.0, fiber_g=1.2, sodium_mg=980.0,
                                         veg_g=60.0),
                             allergens=["甲壳类", "鱼"], cooking="煮", price=22.0,
                             tags=["清淡", "汤水"], score=3.8)
    d["chicken_congee"] = D("chicken_congee", "鸡丝香菇粥", "主食", "中式快餐", ["大米", "鸡胸肉", "香菇", "姜"],
                             protein_type="禽",
                             n=Nutrition(kcal=225, protein_g=14.0, fat_g=4.0, sat_fat_g=1.0,
                                         carb_g=32.0, fiber_g=1.6, sodium_mg=820.0,
                                         veg_g=45.0),
                             cooking="煮", price=15.0, tags=["清淡", "汤水"], score=3.6)

    # ---- 扩充菜品（支撑单品配额硬约束所需容量）----
    d["braised_tofu"] = D("braised_tofu", "红烧豆腐", "蛋白", "中式快餐", ["豆腐", "青椒", "姜"],
                          protein_type="豆制品",
                          n=Nutrition(kcal=180, protein_g=13.0, fat_g=11.0, sat_fat_g=1.6,
                                      carb_g=7.0, fiber_g=1.4, sodium_mg=760.0,
                                      added_sugar_g=3.0, veg_g=50.0),
                          allergens=["大豆"], cooking="炖", price=11.0, tags=["家常"], score=3.5)
    d["stewed_beef"] = D("stewed_beef", "萝卜炖牛肉", "蛋白", "中式快餐", ["牛肉", "白萝卜", "姜"],
                         protein_type="瘦肉",
                         n=Nutrition(kcal=330, protein_g=28.0, fat_g=17.0, sat_fat_g=7.0,
                                     carb_g=12.0, fiber_g=2.4, sodium_mg=1180.0,
                                     added_sugar_g=2.5, veg_g=120.0, dark_veg_g=40.0),
                         cooking="炖", price=28.0, tags=["清淡", "下饭"], score=3.7)
    d["braised_eggplant_beef"] = D("braised_eggplant_beef", "茄子烧肉", "蛋白", "中式快餐", ["猪肉", "茄子", "青椒"],
                                   protein_type="瘦肉",
                                   n=Nutrition(kcal=340, protein_g=20.0, fat_g=25.0, sat_fat_g=9.0,
                                               carb_g=10.0, fiber_g=2.6, sodium_mg=1350.0,
                                               added_sugar_g=6.0, veg_g=160.0, dark_veg_g=85.0),
                                   cooking="炒", price=22.0, tags=["重口", "下饭"], score=3.6)
    d["steamed_pork"] = D("steamed_pork", "粉蒸肉", "蛋白", "中式快餐", ["猪肉", "土豆", "米粉"],
                          protein_type="瘦肉",
                          n=Nutrition(kcal=470, protein_g=22.0, fat_g=34.0, sat_fat_g=12.0,
                                      carb_g=22.0, fiber_g=1.4, sodium_mg=1620.0,
                                      added_sugar_g=4.0, veg_g=80.0),
                          cooking="蒸", price=24.0, tags=["重口", "下饭"], score=3.3)
    d["garlic_shrimp"] = D("garlic_shrimp", "蒜蓉虾", "蛋白", "中式快餐", ["虾", "蒜", "粉丝"],
                           protein_type="鱼虾",
                           n=Nutrition(kcal=215, protein_g=24.0, fat_g=9.0, sat_fat_g=2.2,
                                       carb_g=8.0, fiber_g=0.4, sodium_mg=890.0,
                                       veg_g=20.0),
                           allergens=["甲壳类"], cooking="蒸", price=28.0,
                           tags=["清淡", "高蛋白"], score=3.9)
    d["sichuan_bean"] = D("sichuan_bean", "干煸四季豆", "蔬菜", "中式快餐", ["豆角", "猪肉末", "干辣椒"],
                          n=Nutrition(kcal=195, protein_g=8.0, fat_g=12.0, sat_fat_g=3.5,
                                      carb_g=9.0, fiber_g=4.4, sodium_mg=980.0,
                                      added_sugar_g=3.0, veg_g=170.0, dark_veg_g=80.0),
                          cooking="炒", price=11.0, tags=["辣", "下饭"], score=3.4)
    d["dry_beans"] = D("dry_beans", "干煸豇豆", "蔬菜", "中式快餐", ["豇豆", "蒜", "干辣椒"],
                       n=Nutrition(kcal=140, protein_g=5.0, fat_g=8.0, sat_fat_g=2.0,
                                   carb_g=9.0, fiber_g=4.8, sodium_mg=820.0,
                                   added_sugar_g=2.0, veg_g=180.0, dark_veg_g=90.0),
                       cooking="炒", price=10.0, tags=["辣"], score=3.3)
    d["garlic_broccoli"] = D("garlic_broccoli", "蒜蓉西兰花", "蔬菜", "中式快餐", ["西兰花", "蒜"],
                             n=Nutrition(kcal=105, protein_g=4.8, fat_g=6.0, sat_fat_g=0.8,
                                         carb_g=7.0, fiber_g=3.8, sodium_mg=560.0,
                                         veg_g=195.0, dark_veg_g=130.0),
                             cooking="炒", price=10.0, tags=["清淡", "深色蔬菜"], score=3.6)
    d["stir_fried_chinese"] = D("stir_fried_chinese", "清炒上海青", "蔬菜", "中式快餐", ["上海青", "蒜"],
                                 n=Nutrition(kcal=90, protein_g=2.6, fat_g=5.8, sat_fat_g=0.9,
                                             carb_g=5.0, fiber_g=2.4, sodium_mg=540.0,
                                             veg_g=185.0, dark_veg_g=115.0),
                                 cooking="炒", price=9.0, tags=["清淡", "深色蔬菜"], score=3.6)
    d["tomato_salad"] = D("tomato_salad", "番茄沙拉", "蔬菜", "中式快餐", ["番茄", "黄瓜", "橄榄油"],
                          n=Nutrition(kcal=65, protein_g=1.4, fat_g=4.2, sat_fat_g=0.6,
                                      carb_g=6.0, fiber_g=1.8, sodium_mg=180.0,
                                      veg_g=190.0, dark_veg_g=110.0),
                          cooking="凉拌", price=10.0, tags=["清淡", "凉菜"], score=3.4)
    d["winter_melon"] = D("winter_melon", "清炒冬瓜", "蔬菜", "中式快餐", ["冬瓜", "蒜"],
                           n=Nutrition(kcal=45, protein_g=0.8, fat_g=3.0, sat_fat_g=0.4,
                                       carb_g=4.0, fiber_g=1.0, sodium_mg=430.0,
                                       veg_g=200.0, dark_veg_g=60.0),
                           cooking="炒", price=8.0, tags=["清淡"], score=3.1)
    d["mushroom_soup"] = D("mushroom_soup", "菌菇汤", "蔬菜", "中式快餐", ["香菇", "金针菇", "枸杞"],
                           n=Nutrition(kcal=50, protein_g=3.2, fat_g=2.2, sat_fat_g=0.4,
                                       carb_g=4.0, fiber_g=1.6, sodium_mg=620.0,
                                       veg_g=120.0, dark_veg_g=60.0),
                           cooking="煮", price=7.0, tags=["清淡", "汤水"], score=3.4)
    d["duck_soup"] = D("duck_soup", "老鸭汤", "汤", "中式快餐", ["鸭肉", "酸萝卜", "姜"],
                        protein_type="禽",
                        n=Nutrition(kcal=205, protein_g=17.0, fat_g=13.0, sat_fat_g=4.5,
                                    carb_g=3.0, fiber_g=1.0, sodium_mg=1180.0,
                                    veg_g=60.0),
                        cooking="炖", price=16.0, tags=["汤水"], score=3.4)
    d["tomato_beef_soup"] = D("tomato_beef_soup", "番茄牛肉汤", "汤", "中式快餐", ["牛肉", "番茄", "洋葱"],
                               protein_type="瘦肉",
                               n=Nutrition(kcal=185, protein_g=19.0, fat_g=9.0, sat_fat_g=3.4,
                                           carb_g=8.0, fiber_g=1.6, sodium_mg=1080.0,
                                           veg_g=90.0, dark_veg_g=40.0),
                               cooking="炖", price=15.0, tags=["汤水"], score=3.5)
    d["egg_flower_soup"] = D("egg_flower_soup", "紫菜蛋花汤", "汤", "中式快餐", ["紫菜", "鸡蛋", "虾皮"],
                             n=Nutrition(kcal=55, protein_g=4.2, fat_g=2.6, sat_fat_g=0.9,
                                         carb_g=2.0, fiber_g=1.0, sodium_mg=640.0, veg_g=15.0),
                             allergens=["蛋", "甲壳类"], cooking="煮", price=4.0,
                             tags=["清淡", "汤水"], score=3.4)

    # ---- 第三批：蛋白类扩容（单品配额硬约束所需容量）----
    d["steamed_chicken_leg"] = D("steamed_chicken_leg", "香菇蒸鸡腿", "蛋白", "中式快餐", ["鸡腿肉", "香菇", "姜"],
                                 protein_type="禽",
                                 n=Nutrition(kcal=225, protein_g=25.0, fat_g=10.0, sat_fat_g=3.2,
                                             carb_g=6.0, fiber_g=1.4, sodium_mg=760.0,
                                             veg_g=30.0),
                                 cooking="蒸", price=16.0, tags=["清淡", "高蛋白"], score=3.6)
    d["tomato_tofu"] = D("tomato_tofu", "番茄豆腐", "蛋白", "中式快餐", ["豆腐", "番茄", "青椒"],
                         protein_type="豆制品",
                         n=Nutrition(kcal=155, protein_g=13.0, fat_g=8.0, sat_fat_g=1.3,
                                     carb_g=8.0, fiber_g=1.8, sodium_mg=680.0,
                                     added_sugar_g=1.5, veg_g=110.0, dark_veg_g=45.0),
                         allergens=["大豆"], cooking="炒", price=11.0, tags=["家常", "清淡"], score=3.5)
    d["onion_egg"] = D("onion_egg", "洋葱炒蛋", "蛋白", "中式快餐", ["洋葱", "鸡蛋", "葱"],
                       protein_type="蛋",
                       n=Nutrition(kcal=180, protein_g=11.0, fat_g=13.0, sat_fat_g=3.4,
                                   carb_g=5.0, fiber_g=1.0, sodium_mg=620.0, veg_g=60.0),
                       allergens=["蛋"], cooking="炒", price=10.0, tags=["家常"], score=3.4)
    d["chive_egg"] = D("chive_egg", "韭菜炒蛋", "蛋白", "中式快餐", ["韭菜", "鸡蛋", "姜"],
                       protein_type="蛋",
                       n=Nutrition(kcal=175, protein_g=12.0, fat_g=12.5, sat_fat_g=3.3,
                                   carb_g=4.5, fiber_g=1.2, sodium_mg=640.0, veg_g=55.0),
                       allergens=["蛋"], cooking="炒", price=10.0, tags=["家常"], score=3.4)
    d["tofu_shrimp"] = D("tofu_shrimp", "虾仁豆腐", "蛋白", "中式快餐", ["虾仁", "豆腐", "青豆"],
                         protein_type="鱼虾",
                         n=Nutrition(kcal=195, protein_g=22.0, fat_g=8.0, sat_fat_g=1.8,
                                     carb_g=7.0, fiber_g=1.2, sodium_mg=760.0, veg_g=45.0),
                         allergens=["甲壳类", "大豆"], cooking="炒", price=22.0,
                         tags=["清淡", "高蛋白"], score=3.9)
    d["squid_egg"] = D("squid_egg", "鱿鱼蒸蛋", "蛋白", "中式快餐", ["鱿鱼", "鸡蛋", "温水"],
                       protein_type="蛋",
                       n=Nutrition(kcal=185, protein_g=20.0, fat_g=9.0, sat_fat_g=2.8,
                                   carb_g=4.0, fiber_g=0, sodium_mg=600.0, veg_g=15.0),
                       allergens=["蛋", "甲壳类"], cooking="蒸", price=20.0,
                       tags=["清淡", "高蛋白"], score=3.7)
    d["lu_san_rou"] = D("lu_san_rou", "卤牛肉", "蛋白", "中式快餐", ["牛肉", "姜", "八角"],
                        protein_type="瘦肉",
                        n=Nutrition(kcal=290, protein_g=30.0, fat_g=13.0, sat_fat_g=5.5,
                                    carb_g=2.0, fiber_g=0, sodium_mg=1450.0),
                        cooking="炖", price=26.0, tags=["下饭"], score=3.7)
    d["steamed_rib"] = D("steamed_rib", "清蒸排骨", "蛋白", "中式快餐", ["猪排骨", "姜", "葱"],
                         protein_type="瘦肉",
                         n=Nutrition(kcal=330, protein_g=26.0, fat_g=24.0, sat_fat_g=9.0,
                                     carb_g=1.5, fiber_g=0, sodium_mg=900.0),
                         cooking="蒸", price=24.0, tags=["清淡"], score=3.5)
    d["chicken_cabbage"] = D("chicken_cabbage", "白菜炒鸡肉", "蛋白", "中式快餐", ["鸡胸肉", "白菜", "姜"],
                             protein_type="禽",
                             n=Nutrition(kcal=195, protein_g=24.0, fat_g=9.0, sat_fat_g=2.8,
                                         carb_g=5.0, fiber_g=1.8, sodium_mg=780.0, veg_g=90.0),
                             cooking="炒", price=17.0, tags=["清淡", "高蛋白"], score=3.6)
    d["tofu_chicken"] = D("tofu_chicken", "豆腐炖鸡", "蛋白", "中式快餐", ["豆腐", "鸡腿肉", "香菇"],
                          protein_type="禽",
                          n=Nutrition(kcal=245, protein_g=21.0, fat_g=13.0, sat_fat_g=4.0,
                                      carb_g=6.0, fiber_g=1.6, sodium_mg=1020.0, veg_g=45.0),
                          allergens=["大豆"], cooking="炖", price=19.0, tags=["清淡", "下饭"], score=3.6)
    d["boiled_chicken_breast"] = D("boiled_chicken_breast", "白切鸡胸", "蛋白", "中式快餐", ["鸡胸肉", "姜", "葱"],
                                   protein_type="禽",
                                   n=Nutrition(kcal=150, protein_g=30.0, fat_g=3.0, sat_fat_g=0.8,
                                               carb_g=1.0, fiber_g=0, sodium_mg=400.0),
                                   cooking="煮", price=15.0, tags=["清淡", "高蛋白"], score=3.5)

    # ---- 蔬菜类扩容 ----
    d["garlic_lettuce"] = D("garlic_lettuce", "蒜蓉油麦菜", "蔬菜", "中式快餐", ["油麦菜", "蒜"],
                            n=Nutrition(kcal=85, protein_g=2.2, fat_g=5.5, sat_fat_g=0.8,
                                        carb_g=4.0, fiber_g=2.0, sodium_mg=520.0,
                                        veg_g=185.0, dark_veg_g=120.0),
                            cooking="炒", price=9.0, tags=["清淡", "深色蔬菜"], score=3.5)
    d["garlic_eggplant"] = D("garlic_eggplant", "蒜蓉蒸茄子", "蔬菜", "中式快餐", ["茄子", "蒜", "小米椒"],
                             n=Nutrition(kcal=110, protein_g=2.0, fat_g=6.5, sat_fat_g=1.0,
                                         carb_g=10.0, fiber_g=3.2, sodium_mg=560.0,
                                         added_sugar_g=1.0, veg_g=190.0, dark_veg_g=100.0),
                             cooking="蒸", price=10.0, tags=["清淡"], score=3.4)
    d["blanched_lettuce"] = D("blanched_lettuce", "白灼生菜", "蔬菜", "中式快餐", ["生菜", "姜"],
                              n=Nutrition(kcal=45, protein_g=1.8, fat_g=1.2, sat_fat_g=0.2,
                                          carb_g=4.5, fiber_g=1.6, sodium_mg=260.0,
                                          veg_g=195.0, dark_veg_g=95.0),
                              cooking="煮", price=8.0, tags=["清淡", "深色蔬菜"], score=3.4)
    d["kelp_salad"] = D("kelp_salad", "凉拌海带丝", "蔬菜", "中式快餐", ["海带", "胡萝卜", "蒜"],
                        n=Nutrition(kcal=55, protein_g=1.6, fat_g=2.5, sat_fat_g=0.3,
                                    carb_g=5.0, fiber_g=2.2, sodium_mg=620.0,
                                    veg_g=160.0, dark_veg_g=60.0),
                        cooking="凉拌", price=9.0, tags=["清淡", "凉菜"], score=3.3)
    d["stir_fried_radish"] = D("stir_fried_radish", "清炒白萝卜", "蔬菜", "中式快餐", ["白萝卜", "蒜"],
                               n=Nutrition(kcal=50, protein_g=1.0, fat_g=3.5, sat_fat_g=0.5,
                                           carb_g=5.0, fiber_g=1.8, sodium_mg=430.0,
                                           veg_g=195.0, dark_veg_g=70.0),
                               cooking="炒", price=8.0, tags=["清淡"], score=3.1)
    d["garlic_napa"] = D("garlic_napa", "蒜蓉娃娃菜", "蔬菜", "中式快餐", ["娃娃菜", "蒜"],
                         n=Nutrition(kcal=75, protein_g=2.0, fat_g=4.8, sat_fat_g=0.7,
                                     carb_g=4.5, fiber_g=1.8, sodium_mg=480.0,
                                     veg_g=195.0, dark_veg_g=140.0),
                         cooking="炒", price=9.0, tags=["清淡", "深色蔬菜"], score=3.5)

    # ---- 汤 / 水果 / 奶扩容 ----
    d["tomato_mushroom_soup"] = D("tomato_mushroom_soup", "番茄菌菇汤", "汤", "中式快餐", ["番茄", "香菇", "金针菇"],
                                  n=Nutrition(kcal=55, protein_g=3.0, fat_g=2.2, sat_fat_g=0.4,
                                              carb_g=5.0, fiber_g=1.4, sodium_mg=560.0,
                                              veg_g=80.0, dark_veg_g=35.0),
                                  cooking="煮", price=6.0, tags=["清淡", "汤水"], score=3.4)
    d["corn_rib_soup"] = D("corn_rib_soup", "玉米排骨汤", "汤", "中式快餐", ["玉米", "排骨", "胡萝卜"],
                            protein_type="瘦肉",
                            n=Nutrition(kcal=190, protein_g=14.0, fat_g=11.0, sat_fat_g=3.8,
                                        carb_g=7.0, fiber_g=1.2, sodium_mg=1050.0,
                                        veg_g=70.0),
                            cooking="炖", price=12.0, tags=["汤水"], score=3.4)
    d["pear"] = D("pear", "梨", "水果", "自选", ["梨"],
                  n=Nutrition(kcal=50, protein_g=0.4, fat_g=0.2, carb_g=13.3,
                              fiber_g=3.1, sodium_mg=1.0, added_sugar_g=0.0, veg_g=150.0),
                  cooking="凉拌", price=4.0, tags=["清淡", "水果"], score=3.2)

    # ---- 低价主食扩容（支撑低预算场景的组合宽度）----
    d["millet_congee"] = D("millet_congee", "小米粥", "主食", "中式快餐", ["小米"],
                           n=Nutrition(kcal=46, protein_g=1.4, fat_g=0.7, carb_g=8.4,
                                       fiber_g=0.3, sodium_mg=3.0),
                           cooking="煮", price=4.0, tags=["清淡", "汤水"], score=3.2)
    d["mantou"] = D("mantou", "杂粮馒头", "主食", "中式快餐", ["面粉", "玉米粉", "燕麦粉"],
                    n=Nutrition(kcal=223, protein_g=7.5, fat_g=1.5, carb_g=46.0,
                                fiber_g=3.2, sodium_mg=280.0),
                    allergens=["小麦/麸质"], cooking="蒸", price=3.0,
                    tags=["清淡", "粗细搭配"], score=3.3)
    d["purple_rice"] = D("purple_rice", "紫米饭", "主食", "中式快餐", ["紫米"],
                         n=Nutrition(kcal=215, protein_g=5.0, fat_g=1.5, carb_g=45.0,
                                     fiber_g=3.0, sodium_mg=3.0),
                         cooking="蒸", price=4.0, tags=["干饭", "粗细搭配"], score=3.4)
    d["oat_rice"] = D("oat_rice", "燕麦饭", "主食", "中式快餐", ["大米", "燕麦"],
                      n=Nutrition(kcal=212, protein_g=5.6, fat_g=1.8, carb_g=43.0,
                                  fiber_g=3.6, sodium_mg=4.0),
                      cooking="蒸", price=4.0, tags=["干饭", "粗细搭配"], score=3.4)

    # ---- 汤 / 水果 / 奶 ----
    d["tomato_egg_soup"] = D("tomato_egg_soup", "番茄蛋汤", "汤", "中式快餐", ["番茄", "鸡蛋"],
                             n=Nutrition(kcal=60, protein_g=3.5, fat_g=3.5, sat_fat_g=1.0,
                                         carb_g=3.5, fiber_g=0.8, sodium_mg=520.0,
                                         veg_g=60.0, dark_veg_g=25.0),
                             allergens=["蛋"], cooking="煮", price=4.0, tags=["清淡", "汤水"], score=3.4)
    d["seaweed_soup"] = D("seaweed_soup", "紫菜虾皮汤", "汤", "中式快餐", ["紫菜", "虾皮", "葱"],
                          n=Nutrition(kcal=40, protein_g=4.0, fat_g=1.2, sat_fat_g=0.3,
                                      carb_g=2.0, fiber_g=1.0, sodium_mg=720.0, veg_g=12.0),
                          allergens=["甲壳类"], cooking="煮", price=4.0, tags=["清淡", "汤水"], score=3.2)
    d["winter_melon_soup"] = D("winter_melon_soup", "冬瓜排骨汤", "汤", "中式快餐", ["冬瓜", "排骨", "姜"],
                               protein_type="瘦肉",
                               n=Nutrition(kcal=165, protein_g=9.0, fat_g=11.0, sat_fat_g=3.2,
                                           carb_g=6.0, fiber_g=1.0, sodium_mg=880.0,
                                           veg_g=150.0),
                               cooking="炖", price=9.0, tags=["清淡", "汤水"], score=3.3)
    # 建模修正：整个水果的糖是【天然糖】，不属于膳食指南口径下的「添加糖」
    # （添加糖指烹调时额外加入的糖）。原实现把总糖当添加糖，会误杀所有含水果的组合。
    d["apple"] = D("apple", "苹果", "水果", "自选", ["苹果"],
                   n=Nutrition(kcal=53, protein_g=0.2, fat_g=0.2, carb_g=13.5,
                               fiber_g=1.7, sodium_mg=1.0, added_sugar_g=0.0, veg_g=150.0),
                   cooking="凉拌", price=4.0, tags=["清淡", "水果"], score=3.2)
    d["orange"] = D("orange", "橙子", "水果", "自选", ["橙子"],
                    n=Nutrition(kcal=48, protein_g=0.8, fat_g=0.2, carb_g=11.1,
                                fiber_g=0.6, sodium_mg=1.0, added_sugar_g=0.0, veg_g=140.0),
                    cooking="凉拌", price=4.0, tags=["清淡", "水果"], score=3.1)
    d["milk"] = D("milk", "牛奶", "奶", "自选", ["牛奶"],
                  n=Nutrition(kcal=130, protein_g=3.0, fat_g=5.0, sat_fat_g=3.2,
                              carb_g=6.0, fiber_g=0, sodium_mg=40.0),
                  allergens=["奶"], cooking="凉拌", price=5.0, tags=["清淡"], score=3.0)
    d["yogurt"] = D("yogurt", "无糖酸奶", "奶", "自选", ["牛奶", "乳酸菌"],
                    n=Nutrition(kcal=85, protein_g=3.5, fat_g=2.8, sat_fat_g=1.8,
                                carb_g=11.0, fiber_g=0, sodium_mg=60.0),
                    allergens=["奶"], cooking="凉拌", price=6.0, tags=["清淡"], score=3.2)

    # 外卖实际售卖份量相对「一人份基准」的倍数（仅外卖场景份量偏大，
    # 米饭类最典型：外卖米饭约 200g，是家庭一人份基准的约 2 倍）
    portions = {
        "rice": 2.0, "brown_rice": 2.0, "mixed_rice": 1.8,
        "noodle": 1.6, "potato": 2.5, "sweet_potato": 2.0,
        "milk": 1.25, "apple": 1.0, "orange": 1.0, "yogurt": 1.0,
        "congee": 1.5, "beef_noodle": 1.4, "seaweed_soup": 1.0,
        "tomato_egg_soup": 1.0, "winter_melon_soup": 1.0, "kelp_soup": 1.0,
    }
    for did, k in portions.items():
        if did in d:
            d[did].nutrition = d[did].nutrition.scaled(k)
            d[did].portion = k

    return d


# ---------------------------------------------------------------------------
# 组合库
# ---------------------------------------------------------------------------

def build_recipes(dishes: Dict[str, Dish]) -> List[Recipe]:
    spec = [
        # (id, 名称, [菜品], [标签])
        ("r01", "番茄炒蛋盖饭", ["tomato_egg", "rice", "garlic_bokchoy"], ["家常", "下饭"]),
        ("r02", "番茄炒蛋糙米饭 + 清炒菠菜", ["tomato_egg", "brown_rice", "steamed_spinach"], ["家常", "粗细搭配"]),
        ("r03", "番茄炒蛋 + 杂粮饭 + 拍黄瓜", ["tomato_egg", "mixed_rice", "cucumber_salad"], ["家常"]),
        ("r04", "黄焖鸡 + 米饭 + 蒜蓉青菜", ["braised_chicken", "rice", "garlic_bokchoy"], ["下饭"]),
        ("r05", "黄焖鸡 + 杂粮饭 + 清炒菠菜", ["braised_chicken", "mixed_rice", "steamed_spinach"], ["粗细搭配"]),
        ("r06", "黄焖鸡 + 米饭 + 凉拌木耳 + 紫菜汤", ["braised_chicken", "rice", "wood_ear", "seaweed_soup"], ["汤水"]),
        ("r07", "清蒸鱼 + 糙米饭 + 白灼西兰花", ["steam_fish", "brown_rice", "broccoli"], ["清淡"]),
        ("r08", "清蒸鱼 + 米饭 + 蒜蓉青菜 + 紫菜蛋花汤", ["steam_fish", "rice", "garlic_bokchoy", "kelp_soup"], ["清淡", "汤水"]),
        ("r09", "清蒸鱼 + 杂粮饭 + 茄子豆角 + 番茄蛋汤", ["steam_fish", "mixed_rice", "eggplant_bean", "tomato_egg_soup"], ["清淡"]),
        ("r10", "番茄牛腩 + 米饭 + 蒜蓉青菜", ["tomato_beef", "rice", "garlic_bokchoy"], ["下饭"]),
        ("r11", "番茄牛腩 + 糙米饭 + 凉拌木耳", ["tomato_beef", "brown_rice", "wood_ear"], ["粗细搭配"]),
        ("r12", "麻婆豆腐 + 米饭 + 清炒菠菜", ["mapo_tofu", "rice", "steamed_spinach"], ["辣", "下饭"]),
        ("r13", "麻婆豆腐 + 杂粮饭 + 蒜蓉青菜 + 紫菜汤", ["mapo_tofu", "mixed_rice", "garlic_bokchoy", "seaweed_soup"], ["辣", "汤水"]),
        ("r14", "宫保鸡丁 + 米饭 + 拍黄瓜", ["gongbao", "rice", "cucumber_salad"], ["辣", "下饭"]),
        ("r15", "宫保鸡丁 + 糙米饭 + 茄子豆角", ["gongbao", "brown_rice", "eggplant_bean"], ["辣", "粗细搭配"]),
        ("r16", "红烧排骨 + 米饭 + 蒜蓉青菜", ["braised_ribs", "rice", "garlic_bokchoy"], ["下饭"]),
        ("r17", "红烧排骨 + 糙米饭 + 清炒菠菜 + 番茄蛋汤", ["braised_ribs", "brown_rice", "steamed_spinach", "tomato_egg_soup"], ["汤水"]),
        ("r18", "虾仁炒蛋 + 米饭 + 白灼西兰花", ["scrambled_egg_shrimp", "rice", "broccoli"], ["清淡", "高蛋白"]),
        ("r19", "虾仁炒蛋 + 糙米饭 + 蒜蓉青菜 + 紫菜汤", ["scrambled_egg_shrimp", "brown_rice", "garlic_bokchoy", "seaweed_soup"], ["清淡", "汤水"]),
        ("r20", "蒸蛋羹 + 米饭 + 蒜蓉青菜 + 番茄蛋汤", ["steamed_egg", "rice", "garlic_bokchoy", "tomato_egg_soup"], ["清淡"]),
        ("r21", "豆腐炖白菜 + 糙米饭 + 拍黄瓜", ["tofu_stew", "brown_rice", "cucumber_salad"], ["清淡"]),
        ("r22", "豆腐炖白菜 + 杂粮饭 + 清炒菠菜 + 紫菜汤", ["tofu_stew", "mixed_rice", "steamed_spinach", "seaweed_soup"], ["清淡", "汤水"]),
        ("r23", "卤鸡腿 + 米饭 + 蒜蓉青菜", ["chicken_leg", "rice", "garlic_bokchoy"], ["下饭"]),
        ("r24", "卤鸡腿 + 糙米饭 + 凉拌木耳", ["chicken_leg", "brown_rice", "wood_ear"], ["粗细搭配"]),
        ("r25", "红烧牛肉面 + 拍黄瓜", ["beef_noodle", "cucumber_salad"], ["汤水"]),
        ("r26", "红烧牛肉面 + 蒸南瓜", ["beef_noodle", "pumpkin"], ["汤水", "清淡"]),
        ("r27", "虾仁炒饭 + 紫菜蛋花汤 + 水果", ["fried_rice_shrimp", "kelp_soup", "apple"], ["干饭", "汤水"]),
        ("r28", "虾仁炒饭 + 番茄蛋汤 + 橙子", ["fried_rice_shrimp", "tomato_egg_soup", "orange"], ["干饭", "汤水"]),
        ("r29", "蛋炒饭 + 凉拌木耳 + 紫菜汤", ["fried_rice", "wood_ear", "seaweed_soup"], ["干饭", "汤水"]),
        ("r30", "蛋炒饭 + 拍黄瓜 + 无糖酸奶", ["fried_rice", "cucumber_salad", "yogurt"], ["干饭"]),
        ("r31", "皮蛋瘦肉粥 + 拌菠菜 + 苹果", ["congee", "steamed_spinach", "apple"], ["清淡", "汤水"]),
        ("r32", "皮蛋瘦肉粥 + 凉拌木耳 + 牛奶", ["congee", "wood_ear", "milk"], ["清淡", "汤水"]),
        ("r33", "蒸红薯 + 蒸蛋羹 + 蒜蓉青菜", ["sweet_potato", "steamed_egg", "garlic_bokchoy"], ["清淡", "粗细搭配"]),
        ("r34", "蒸土豆 + 虾仁炒蛋 + 白灼西兰花", ["potato", "scrambled_egg_shrimp", "broccoli"], ["清淡", "高蛋白"]),
        ("r35", "蒸南瓜 + 豆腐炖白菜 + 糙米饭", ["pumpkin", "tofu_stew", "brown_rice"], ["清淡", "粗细搭配"]),
        ("r36", "红烧茄子 + 卤鸡腿 + 米饭", ["sauteed_eggplant", "chicken_leg", "rice"], ["下饭"]),
        ("r37", "红烧茄子 + 蒸蛋羹 + 杂粮饭", ["sauteed_eggplant", "steamed_egg", "mixed_rice"], ["家常"]),
        ("r38", "鱼香肉丝配菜 + 麻婆豆腐 + 米饭", ["stir_fried_shredded_pork", "mapo_tofu", "rice"], ["辣", "下饭"]),
        ("r39", "手撕包菜 + 清蒸鱼 + 糙米饭", ["cabbage", "steam_fish", "brown_rice"], ["辣", "清淡"]),
        ("r40", "手撕包菜 + 豆腐炖白菜 + 米饭", ["cabbage", "tofu_stew", "rice"], ["辣", "清淡"]),
        ("r41", "豆皮拌菠菜 + 卤鸡腿 + 糙米饭", ["tofu_skin_veg", "chicken_leg", "brown_rice"], ["清淡", "粗细搭配"]),
        ("r42", "冬瓜排骨汤 + 米饭 + 蒜蓉青菜", ["winter_melon_soup", "rice", "garlic_bokchoy"], ["汤水", "清淡"]),
        ("r43", "冬瓜排骨汤 + 糙米饭 + 蒸南瓜", ["winter_melon_soup", "brown_rice", "pumpkin"], ["汤水", "清淡"]),
        ("r44", "番茄牛腩 + 冬瓜排骨汤 + 糙米饭", ["tomato_beef", "winter_melon_soup", "brown_rice"], ["汤水"]),
        ("r45", "清蒸鱼 + 豆腐炖白菜 + 杂粮饭 + 苹果", ["steam_fish", "tofu_stew", "mixed_rice", "apple"], ["清淡", "粗细搭配"]),
        ("r46", "黄焖鸡 + 拍黄瓜 + 牛奶", ["braised_chicken", "cucumber_salad", "milk"], ["下饭"]),
        ("r47", "宫保鸡丁 + 白灼西兰花 + 糙米饭 + 牛奶", ["gongbao", "broccoli", "brown_rice", "milk"], ["辣", "粗细搭配"]),
        ("r48", "蒸蛋羹 + 白灼西兰花 + 杂粮饭 + 无糖酸奶", ["steamed_egg", "broccoli", "mixed_rice", "yogurt"], ["清淡", "高蛋白"]),
        ("r49", "虾仁炒蛋 + 茄子豆角 + 杂粮饭", ["scrambled_egg_shrimp", "eggplant_bean", "mixed_rice"], ["清淡", "高蛋白"]),
        ("r50", "红烧牛肉面 + 蒸南瓜 + 无糖酸奶", ["beef_noodle", "pumpkin", "yogurt"], ["汤水"]),
        ("r51", "番茄炒蛋 + 蒸红薯 + 蒜蓉青菜 + 牛奶", ["tomato_egg", "sweet_potato", "garlic_bokchoy", "milk"], ["家常", "粗细搭配"]),
        ("r52", "卤鸡腿 + 杂粮饭 + 豆皮拌菠菜 + 紫菜汤", ["chicken_leg", "mixed_rice", "tofu_skin_veg", "seaweed_soup"], ["清淡", "粗细搭配"]),
        # 低钠组合（合格池扩充）
        ("r53", "白灼虾 + 糙米饭 + 生菜沙拉", ["boiled_shrimp", "brown_rice", "lettuce"], ["清淡", "高蛋白"]),
        ("r54", "白灼虾 + 蒸玉米 + 蒜蓉青菜", ["boiled_shrimp", "steamed_corn", "garlic_bokchoy"], ["清淡", "高蛋白"]),
        ("r55", "清蒸鸡胸 + 糙米饭 + 上汤娃娃菜", ["steamed_chicken", "brown_rice", "bokchoy_soup"], ["清淡", "高蛋白"]),
        ("r56", "清蒸鸡胸 + 蒸玉米 + 黄瓜拌木耳", ["steamed_chicken", "steamed_corn", "cucumber_wood_ear"], ["清淡", "高蛋白"]),
        ("r57", "凉拌豆腐 + 糙米饭 + 生菜沙拉", ["cold_tofu", "brown_rice", "lettuce"], ["清淡", "凉菜"]),
        ("r58", "凉拌豆腐 + 蒸山药 + 蒜蓉青菜 + 紫菜汤", ["cold_tofu", "steamed_yam", "garlic_bokchoy", "seaweed_soup"], ["清淡", "汤水"]),
        ("r59", "蛋花蒸蛋 + 米饭 + 清炒菠菜", ["steamed_egg_flower", "rice", "steamed_spinach"], ["清淡", "高蛋白"]),
        ("r60", "蛋花蒸蛋 + 糙米饭 + 上汤娃娃菜", ["steamed_egg_flower", "brown_rice", "bokchoy_soup"], ["清淡", "高蛋白"]),
        ("r61", "海鲜砂锅粥 + 拍黄瓜", ["seafood_potato", "cucumber_salad"], ["清淡", "汤水"]),
        ("r62", "鸡丝香菇粥 + 黄瓜拌木耳 + 苹果", ["chicken_congee", "cucumber_wood_ear", "apple"], ["清淡", "汤水"]),
        ("r63", "白灼虾 + 蒸山药 + 生菜沙拉", ["boiled_shrimp", "steamed_yam", "lettuce"], ["清淡", "高蛋白"]),
        ("r64", "清蒸鸡胸 + 蒸山药 + 蒜蓉青菜", ["steamed_chicken", "steamed_yam", "garlic_bokchoy"], ["清淡", "高蛋白"]),
        ("r65", "凉拌豆腐 + 蒸玉米 + 清炒菠菜", ["cold_tofu", "steamed_corn", "steamed_spinach"], ["清淡", "粗细搭配"]),
        ("r66", "海鲜砂锅粥 + 蒸玉米 + 凉拌木耳", ["seafood_potato", "steamed_corn", "wood_ear"], ["清淡", "汤水"]),
        ("r67", "蛋花蒸蛋 + 杂粮饭 + 黄瓜拌木耳", ["steamed_egg_flower", "mixed_rice", "cucumber_wood_ear"], ["清淡", "高蛋白"]),
        ("r68", "白灼虾 + 杂粮饭 + 上汤娃娃菜 + 苹果", ["boiled_shrimp", "mixed_rice", "bokchoy_soup", "apple"], ["清淡", "高蛋白"]),
        ("r69", "清蒸鸡胸 + 杂粮饭 + 蒜蓉青菜", ["steamed_chicken", "mixed_rice", "garlic_bokchoy"], ["清淡", "高蛋白"]),
        ("r70", "凉拌豆腐 + 蒸山药 + 清炒菠菜 + 紫菜汤", ["cold_tofu", "steamed_yam", "steamed_spinach", "seaweed_soup"], ["清淡", "汤水"]),
        ("r71", "鸡丝香菇粥 + 蒜蓉青菜", ["chicken_congee", "garlic_bokchoy"], ["清淡", "汤水"]),
        ("r72", "海鲜砂锅粥 + 蒸山药 + 凉拌木耳", ["seafood_potato", "steamed_yam", "wood_ear"], ["清淡", "汤水"]),
        ("r73", "清蒸鸡胸 + 蒸玉米 + 上汤娃娃菜", ["steamed_chicken", "steamed_corn", "bokchoy_soup"], ["清淡", "高蛋白"]),
        ("r74", "蛋花蒸蛋 + 蒸玉米 + 蒜蓉青菜 + 牛奶", ["steamed_egg_flower", "steamed_corn", "garlic_bokchoy", "milk"], ["清淡", "高蛋白"]),
        ("r75", "凉拌豆腐 + 蒸玉米 + 黄瓜拌木耳", ["cold_tofu", "steamed_corn", "cucumber_wood_ear"], ["清淡", "凉菜"]),
        # --- 第二批：支撑单品配额硬约束所需的容量 ---
        ("r76", "红烧豆腐 + 糙米饭 + 清炒上海青", ["braised_tofu", "brown_rice", "stir_fried_chinese"], ["家常", "清淡"]),
        ("r77", "红烧豆腐 + 蒸玉米 + 蒜蓉西兰花", ["braised_tofu", "steamed_corn", "garlic_broccoli"], ["家常", "清淡"]),
        ("r78", "萝卜炖牛肉 + 糙米饭 + 蒜蓉西兰花", ["stewed_beef", "brown_rice", "garlic_broccoli"], ["清淡", "下饭"]),
        ("r79", "萝卜炖牛肉 + 米饭 + 菌菇汤", ["stewed_beef", "rice", "mushroom_soup"], ["汤水", "清淡"]),
        ("r80", "萝卜炖牛肉 + 蒸山药 + 清炒上海青", ["stewed_beef", "steamed_yam", "stir_fried_chinese"], ["清淡", "粗细搭配"]),
        ("r81", "茄子烧肉 + 米饭 + 干煸豇豆", ["braised_eggplant_beef", "rice", "dry_beans"], ["辣", "下饭"]),
        ("r82", "茄子烧肉 + 糙米饭 + 清炒上海青", ["braised_eggplant_beef", "brown_rice", "stir_fried_chinese"], ["家常"]),
        ("r83", "粉蒸肉 + 米饭 + 蒜蓉青菜", ["steamed_pork", "rice", "garlic_bokchoy"], ["下饭"]),
        ("r84", "粉蒸肉 + 蒸红薯 + 清炒上海青", ["steamed_pork", "sweet_potato", "stir_fried_chinese"], ["家常"]),
        ("r85", "蒜蓉虾 + 糙米饭 + 蒜蓉西兰花", ["garlic_shrimp", "brown_rice", "garlic_broccoli"], ["清淡", "高蛋白"]),
        ("r86", "蒜蓉虾 + 蒸玉米 + 番茄沙拉", ["garlic_shrimp", "steamed_corn", "tomato_salad"], ["清淡", "高蛋白"]),
        ("r87", "蒜蓉虾 + 杂粮饭 + 清炒上海青", ["garlic_shrimp", "mixed_rice", "stir_fried_chinese"], ["清淡", "高蛋白"]),
        ("r88", "干煸四季豆 + 番茄炒蛋 + 杂粮饭", ["sichuan_bean", "tomato_egg", "mixed_rice"], ["辣", "家常"]),
        ("r89", "干煸四季豆 + 蒸蛋羹 + 糙米饭", ["sichuan_bean", "steamed_egg", "brown_rice"], ["辣", "清淡"]),
        ("r90", "干煸豇豆 + 麻婆豆腐 + 米饭", ["dry_beans", "mapo_tofu", "rice"], ["辣", "下饭"]),
        ("r91", "清炒冬瓜 + 清蒸鸡胸 + 杂粮饭", ["winter_melon", "steamed_chicken", "mixed_rice"], ["清淡", "高蛋白"]),
        ("r92", "老鸭汤 + 糙米饭 + 蒜蓉青菜", ["duck_soup", "brown_rice", "garlic_bokchoy"], ["汤水", "清淡"]),
        ("r93", "老鸭汤 + 蒸山药 + 清炒上海青", ["duck_soup", "steamed_yam", "stir_fried_chinese"], ["汤水", "清淡"]),
        ("r94", "番茄牛肉汤 + 米饭 + 蒜蓉青菜", ["tomato_beef_soup", "rice", "garlic_bokchoy"], ["汤水", "清淡"]),
        ("r95", "番茄牛肉汤 + 杂粮饭 + 菌菇汤", ["tomato_beef_soup", "mixed_rice", "mushroom_soup"], ["汤水", "清淡"]),
        ("r96", "紫菜蛋花汤 + 清蒸鸡胸 + 糙米饭", ["egg_flower_soup", "steamed_chicken", "brown_rice"], ["清淡", "汤水"]),
        ("r97", "菌菇汤 + 蒸蛋羹 + 杂粮饭", ["mushroom_soup", "steamed_egg", "mixed_rice"], ["清淡", "汤水"]),
        ("r98", "番茄沙拉 + 白灼虾 + 糙米饭", ["tomato_salad", "boiled_shrimp", "brown_rice"], ["清淡", "高蛋白"]),
        ("r99", "干煸豇豆 + 蒸蛋羹 + 蒸玉米", ["dry_beans", "steamed_egg", "steamed_corn"], ["辣", "清淡"]),
        # --- 第三批：蛋白/蔬菜/汤扩容 ---
        ("r100", "香菇蒸鸡腿 + 糙米饭 + 蒜蓉油麦菜", ["steamed_chicken_leg", "brown_rice", "garlic_lettuce"], ["清淡", "高蛋白"]),
        ("r101", "香菇蒸鸡腿 + 杂粮饭 + 白灼生菜", ["steamed_chicken_leg", "mixed_rice", "blanched_lettuce"], ["清淡", "高蛋白"]),
        ("r102", "番茄豆腐 + 米饭 + 蒜蓉娃娃菜", ["tomato_tofu", "rice", "garlic_napa"], ["家常", "清淡"]),
        ("r103", "番茄豆腐 + 糙米饭 + 清炒白萝卜", ["tomato_tofu", "brown_rice", "stir_fried_radish"], ["清淡", "粗细搭配"]),
        ("r104", "洋葱炒蛋 + 米饭 + 蒜蓉油麦菜", ["onion_egg", "rice", "garlic_lettuce"], ["家常"]),
        ("r105", "洋葱炒蛋 + 杂粮饭 + 凉拌海带丝", ["onion_egg", "mixed_rice", "kelp_salad"], ["家常"]),
        ("r106", "韭菜炒蛋 + 糙米饭 + 白灼生菜", ["chive_egg", "brown_rice", "blanched_lettuce"], ["家常"]),
        ("r107", "韭菜炒蛋 + 蒸山药 + 蒜蓉娃娃菜", ["chive_egg", "steamed_yam", "garlic_napa"], ["家常", "清淡"]),
        ("r108", "虾仁豆腐 + 糙米饭 + 蒜蓉西兰花", ["tofu_shrimp", "brown_rice", "garlic_broccoli"], ["清淡", "高蛋白"]),
        ("r109", "虾仁豆腐 + 杂粮饭 + 清炒上海青", ["tofu_shrimp", "mixed_rice", "stir_fried_chinese"], ["清淡", "高蛋白"]),
        ("r110", "鱿鱼蒸蛋 + 米饭 + 蒜蓉油麦菜", ["squid_egg", "rice", "garlic_lettuce"], ["清淡", "高蛋白"]),
        ("r111", "鱿鱼蒸蛋 + 糙米饭 + 蒜蓉娃娃菜", ["squid_egg", "brown_rice", "garlic_napa"], ["清淡", "高蛋白"]),
        ("r112", "卤牛肉 + 糙米饭 + 凉拌海带丝", ["lu_san_rou", "brown_rice", "kelp_salad"], ["下饭"]),
        ("r113", "卤牛肉 + 杂粮饭 + 清炒白萝卜", ["lu_san_rou", "mixed_rice", "stir_fried_radish"], ["粗细搭配"]),
        ("r114", "清蒸排骨 + 米饭 + 蒜蓉油麦菜", ["steamed_rib", "rice", "garlic_lettuce"], ["清淡"]),
        ("r115", "清蒸排骨 + 糙米饭 + 蒜蓉娃娃菜", ["steamed_rib", "brown_rice", "garlic_napa"], ["清淡"]),
        ("r116", "白菜炒鸡肉 + 杂粮饭 + 蒜蓉西兰花", ["chicken_cabbage", "mixed_rice", "garlic_broccoli"], ["清淡", "高蛋白"]),
        ("r117", "白菜炒鸡肉 + 糙米饭 + 凉拌海带丝", ["chicken_cabbage", "brown_rice", "kelp_salad"], ["清淡", "高蛋白"]),
        ("r118", "豆腐炖鸡 + 米饭 + 清炒上海青", ["tofu_chicken", "rice", "stir_fried_chinese"], ["清淡", "下饭"]),
        ("r119", "豆腐炖鸡 + 杂粮饭 + 蒜蓉娃娃菜", ["tofu_chicken", "mixed_rice", "garlic_napa"], ["清淡", "粗细搭配"]),
        ("r120", "白切鸡胸 + 糙米饭 + 白灼生菜", ["boiled_chicken_breast", "brown_rice", "blanched_lettuce"], ["清淡", "高蛋白"]),
        ("r121", "白切鸡胸 + 蒸玉米 + 蒜蓉娃娃菜", ["boiled_chicken_breast", "steamed_corn", "garlic_napa"], ["清淡", "高蛋白"]),
        ("r122", "蒜蓉蒸茄子 + 米饭 + 凉拌海带丝", ["garlic_eggplant", "rice", "kelp_salad"], ["清淡"]),
        ("r123", "蒜蓉蒸茄子 + 杂粮饭 + 蒜蓉油麦菜", ["garlic_eggplant", "mixed_rice", "garlic_lettuce"], ["清淡", "粗细搭配"]),
        ("r124", "番茄菌菇汤 + 鸡丝香菇粥 + 蒜蓉娃娃菜", ["tomato_mushroom_soup", "chicken_congee", "garlic_napa"], ["清淡", "汤水"]),
        ("r125", "玉米排骨汤 + 米饭 + 蒜蓉油麦菜", ["corn_rib_soup", "rice", "garlic_lettuce"], ["汤水", "清淡"]),
        ("r126", "玉米排骨汤 + 糙米饭 + 清炒白萝卜", ["corn_rib_soup", "brown_rice", "stir_fried_radish"], ["汤水", "清淡"]),
        ("r127", "皮蛋瘦肉粥 + 蒜蓉娃娃菜 + 梨", ["congee", "garlic_napa", "pear"], ["清淡", "汤水"]),
        ("r128", "番茄牛肉汤 + 蒜蓉娃娃菜 + 梨", ["tomato_beef_soup", "garlic_napa", "pear"], ["汤水", "清淡"]),
        # --- 第四批：低价主食组合（支撑低预算场景）---
        ("r129", "番茄炒蛋 + 小米粥 + 蒜蓉油麦菜", ["tomato_egg", "millet_congee", "garlic_lettuce"], ["家常", "清淡"]),
        ("r130", "蒸蛋羹 + 小米粥 + 蒜蓉娃娃菜", ["steamed_egg", "millet_congee", "garlic_napa"], ["清淡"]),
        ("r131", "白切鸡胸 + 小米粥 + 白灼生菜", ["boiled_chicken_breast", "millet_congee", "blanched_lettuce"], ["清淡", "高蛋白"]),
        ("r132", "凉拌豆腐 + 小米粥 + 蒜蓉油麦菜", ["cold_tofu", "millet_congee", "garlic_lettuce"], ["清淡", "凉菜"]),
        ("r133", "番茄炒蛋 + 杂粮馒头 + 凉拌海带丝", ["tomato_egg", "mantou", "kelp_salad"], ["家常", "清淡"]),
        ("r134", "蒸蛋羹 + 杂粮馒头 + 白灼生菜", ["steamed_egg", "mantou", "blanched_lettuce"], ["清淡"]),
        ("r135", "白切鸡胸 + 杂粮馒头 + 蒜蓉娃娃菜", ["boiled_chicken_breast", "mantou", "garlic_napa"], ["清淡", "高蛋白"]),
        ("r136", "凉拌豆腐 + 杂粮馒头 + 蒜蓉油麦菜", ["cold_tofu", "mantou", "garlic_lettuce"], ["清淡", "凉菜"]),
        ("r137", "番茄炒蛋 + 紫米饭 + 清炒白萝卜", ["tomato_egg", "purple_rice", "stir_fried_radish"], ["家常", "粗细搭配"]),
        ("r138", "番茄炒蛋 + 燕麦饭 + 蒜蓉娃娃菜", ["tomato_egg", "oat_rice", "garlic_napa"], ["家常", "粗细搭配"]),
        ("r139", "蒸蛋羹 + 紫米饭 + 蒜蓉油麦菜", ["steamed_egg", "purple_rice", "garlic_lettuce"], ["清淡", "粗细搭配"]),
        ("r140", "白切鸡胸 + 燕麦饭 + 白灼生菜", ["boiled_chicken_breast", "oat_rice", "blanched_lettuce"], ["清淡", "高蛋白"]),
        ("r141", "凉拌豆腐 + 紫米饭 + 凉拌海带丝", ["cold_tofu", "purple_rice", "kelp_salad"], ["清淡", "凉菜"]),
        ("r142", "白切鸡胸 + 紫米饭 + 蒜蓉西兰花", ["boiled_chicken_breast", "purple_rice", "garlic_broccoli"], ["清淡", "高蛋白"]),
        ("r143", "白切鸡胸 + 燕麦饭 + 清炒上海青", ["boiled_chicken_breast", "oat_rice", "stir_fried_chinese"], ["清淡", "高蛋白"]),
        ("r144", "凉拌豆腐 + 燕麦饭 + 蒜蓉娃娃菜", ["cold_tofu", "oat_rice", "garlic_napa"], ["清淡", "粗细搭配"]),
    ]

    # 外卖类型（餐型）映射：用户在点餐前先选"最近吃过的外卖类型"，
    # 引擎据此排重。粒度对齐用户点外卖时的心理分类，不是营养分类。
    #
    # 分类依据【菜品】而非组合名字，这样新增菜品时餐型自动正确，
    # 不会出现"按名字硬编码 → 新组合漏标 / 重名 key 静默覆盖"的坑。
    # 早期版本就踩过：meal_type_map 里 "粥品类" 出现两次，
    # 后者覆盖前者，导致 7 个粥组合被静默误标成"盖饭类"。
    _MEAL_TYPE_RULES = (
        ("粥品类",     lambda nm, cats: "粥" in nm),
        ("炒饭类",     lambda nm, cats: "炒饭" in nm),
        ("面食类",     lambda nm, cats: "面" in nm and "馒头" not in nm),
        ("面点类",     lambda nm, cats: "馒头" in nm),
        ("粗粮主食类", lambda nm, cats: nm in ("紫米饭", "燕麦饭")),
    )

    def _classify_meal_type(items) -> str:
        """按组合所含菜品判定餐型。"""
        cats = {dishes[d].category for d in items}
        for d in items:
            nm = dishes[d].name
            for label, rule in _MEAL_TYPE_RULES:
                if rule(nm, cats):
                    return label
        # 有汤 = 汤煲类（连汤带主食一起送，典型煲/汤套餐）
        if "汤" in cats:
            return "汤煲类"
        # 有水果/奶 = 完整套餐
        if cats & {"水果", "奶"}:
            return "套餐类"
        # 有米饭类主食 = 盖饭类
        if any(dishes[d].name.endswith("饭") for d in items):
            return "盖饭类"
        # 其余（薯/芋/玉米/土豆等主食 + 蒸煮菜）= 轻食类
        return "蒸煮轻食类"

    rid2meal = {spec_row[0]: _classify_meal_type(spec_row[2]) for spec_row in spec}

    recipes: List[Recipe] = []
    for rid, name, ids, tags in spec:
        items = [dishes[i] for i in ids]
        total = Nutrition()
        ing: List[str] = []
        all_tags = list(tags)
        allergens: List[str] = []
        for it in items:
            total = total + it.nutrition
            for x in it.ingredients:
                if x not in ing:
                    ing.append(x)
            for x in it.tags:
                if x not in all_tags:
                    all_tags.append(x)
            for x in it.allergens:
                if x not in allergens:
                    allergens.append(x)
        price = sum(it.price_yuan for it in items)
        recipes.append(Recipe(rid, name, ids, total, all_tags, allergens, price, ing,
                               meal_type=rid2meal.get(rid, "盖饭类")))

    recipes.extend(_generate_balanced_recipes(dishes, recipes))
    return recipes


# ---------------------------------------------------------------------------
# 程序化补库
# ---------------------------------------------------------------------------
#
# 为什么需要补库：手工维护 144 个组合时，容量分布严重失衡——
# "盖饭类"占了库的 47%。用户一旦在点餐前勾选"最近吃过的盖饭类"，
# 合格组合瞬间从 53 掉到 17，撑不满一个月 22 个工作日。
#
# 补库方式：**程序化生成**主食+蛋白+蔬菜三件套。
# 营养值不是估算的，而是由菜品营养值直接相加得出，与手工组合同一口径。
# 生成时按餐型配额均衡，保证"排除任意一类餐型"后仍有足够容量。
#
# 局限（需如实说明）：程序生成的组合在**菜品搭配的真实度**上不如手工设计，
# 例如"白切鸡胸 + 蒸土豆 + 拍黄瓜"外卖平台上并不存在。
# 这些组合的作用是保证容量与多样性，作为兜底池存在；
# 引擎会优先推荐手工设计的组合（见 _score 的来源权重）。

_GEN_MAX_PER_MEAL_TYPE = 90   # 每个餐型最多生成多少个补充组合
_GEN_MAX_PRICE = 35.0         # 生成组合价格上限（生成的是兜底池，不做高价款）


def _generate_balanced_recipes(dishes: Dict[str, Dish],
                               existing: List[Recipe]) -> List[Recipe]:
    """按餐型均衡生成补充组合，保证排除任意餐型后仍有容量。"""
    from itertools import product

    staples = [k for k, v in dishes.items() if v.category == "主食"]
    prots = [k for k, v in dishes.items() if v.category == "蛋白"]
    vegs = [k for k, v in dishes.items() if v.category == "蔬菜"]
    if not (staples and prots and vegs):
        return []

    existing_items = {frozenset(r.items) for r in existing}
    existing_ids = {r.recipe_id for r in existing}

    # 复用 build_recipes 里的分类规则
    rules = (
        ("粥品类", lambda nm: "粥" in nm),
        ("炒饭类", lambda nm: "炒饭" in nm),
        ("面食类", lambda nm: "面" in nm and "馒头" not in nm),
        ("面点类", lambda nm: "馒头" in nm),
        ("粗粮主食类", lambda nm: nm in ("紫米饭", "燕麦饭")),
    )

    def classify(items: List[str]) -> str:
        cats = {dishes[i].category for i in items}
        for i in items:
            nm = dishes[i].name
            for lab, rule in rules:
                if rule(nm):
                    return lab
        if "汤" in cats:
            return "汤煲类"
        if cats & {"水果", "奶"}:
            return "套餐类"
        if any(dishes[i].name.endswith("饭") for i in items):
            return "盖饭类"
        return "蒸煮轻食类"

    # 先算出候选池里每个餐型的现有数量，作为均衡基准
    cur_count: Dict[str, int] = {}
    for r in existing:
        cur_count[r.meal_type] = cur_count.get(r.meal_type, 0) + 1
    target = max(cur_count.values()) if cur_count else 0

    # 候选：主食 x 蛋白 x 蔬菜
    all_cands = []
    for st, pr, vg in product(staples, prots, vegs):
        items = [pr, st, vg]
        fs = frozenset(items)
        if fs in existing_items:
            continue
        all_cands.append((classify(items), items))
    if not all_cands:
        return []

    # 按餐型分组，组内做**负载均衡**分配。
    #
    # 关键约束（实测踩到的坑）：配额是按【单品】算的，不是按组合算。
    # 每月 22 个工作日、单品上限 2 次 → 每种蛋白最多贡献 2 餐，
    # 所以至少需要 11 种蛋白、11 种蔬菜。
    # 如果按"轮换去重"分配，会出现某个蛋白被 50 个组合共用的情况，
    # 结果是配额被它一个菜吃光，其余组合全部作废。
    # 正确做法：分配时跟踪每个蛋白/蔬菜的**已生成次数**，优先用次数少的。
    by_type: Dict[str, List[List[str]]] = {}
    for mt, items in all_cands:
        by_type.setdefault(mt, []).append(items)

    out: List[Recipe] = []
    seq = 0
    use_p: Dict[str, int] = {}
    use_v: Dict[str, int] = {}
    for mt in sorted(by_type, key=lambda x: -cur_count.get(x, 0)):
        want = min(_GEN_MAX_PER_MEAL_TYPE,
                   max(0, target - cur_count.get(mt, 0)))
        if want <= 0:
            continue
        pool = by_type[mt]
        # 价格过滤：生成组合是兜底池，超过常见外卖客单价（35 元）的意义不大
        pool = [it for it in pool
                if sum(dishes[i].price_yuan for i in it) <= _GEN_MAX_PRICE]
        if not pool:
            continue

        picked: List[List[str]] = []
        for _ in range(want):
            best = None
            best_key = None
            for items in pool:
                if items in picked:
                    continue
                pr = next(i for i in items if dishes[i].category == "蛋白")
                vg = next(i for i in items if dishes[i].category == "蔬菜")
                # 负载越低越优先；其次倾向多样化的蛋白/蔬菜（使用次数本身已覆盖）
                key = (use_p.get(pr, 0) + use_v.get(vg, 0),
                       use_p.get(pr, 0), use_v.get(vg, 0))
                if best_key is None or key < best_key:
                    best_key = key
                    best = items
                    best_pr, best_vg = pr, vg
            if best is None:
                break
            picked.append(best)
            use_p[best_pr] = use_p.get(best_pr, 0) + 1
            use_v[best_vg] = use_v.get(best_vg, 0) + 1

        for items in picked:
            seq += 1
            rid = f"g{seq:03d}"
            if rid in existing_ids:
                continue
            total = Nutrition()
            ing: List[str] = []
            all_tags: List[str] = []
            allergens: List[str] = []
            for i in items:
                total = total + dishes[i].nutrition
                for x in dishes[i].ingredients:
                    if x not in ing:
                        ing.append(x)
                for x in dishes[i].tags:
                    if x not in all_tags:
                        all_tags.append(x)
                for x in dishes[i].allergens:
                    if x not in allergens:
                        allergens.append(x)
            price = sum(dishes[i].price_yuan for i in items)
            name = " + ".join(dishes[i].name for i in items)
            all_tags = list(all_tags) + ["程序生成"]
            out.append(Recipe(rid, name, list(items), total, all_tags, allergens,
                               price, ing, meal_type=mt))
    return out


# ---------------------------------------------------------------------------
# 引擎
# ---------------------------------------------------------------------------

class RecommendationError(RuntimeError):
    pass


@dataclass
class Recommendation:
    """推荐结果。

    注意：**不含 score 与 breakdown**。
    打分只是排序用的内部量，不对外暴露数值与构成（用户要求界面不展示评分）。
    排序逻辑仍需打分，见 `_score()`。
    """
    recipe: Recipe
    reason: str
    degraded: str = ""       # 记录是否走了兜底放宽


class LunchEngine:
    def __init__(self, dishes: Dict[str, Dish], recipes: List[Recipe], profile: Profile):
        self.dishes = dishes
        self.recipes = recipes
        self.profile = profile
        self.by_id = {r.recipe_id: r for r in recipes}
        self.history: List[HistoryEntry] = []

    # ---- 历史写入 ----
    def record(self, day: date, rec: Recommendation) -> None:
        self.history.append(HistoryEntry(
            date=day.isoformat(),
            weekday=day.weekday() + 1,
            recipe_id=rec.recipe.recipe_id,
            dish_ids=list(rec.recipe.items),
            meal_type=rec.recipe.meal_type,
        ))

    # ---- 点餐前：列出最近吃过的外卖类型（供用户勾选排重）----
    def recent_meal_types(self, day: date, limit: int = 6,
                           within_days: int = 14) -> List[Dict[str, object]]:
        """返回最近吃过外卖类型，按「最近一次出现的日期」倒序。

        用户在点餐前从这个列表里勾选"最近吃过的"，引擎据此排重。
        within_days 决定回溯窗口；默认 14 天（约两个工作周）。
        """
        start = day - timedelta(days=within_days)
        agg: Dict[str, Dict[str, object]] = {}
        for h in self.history:
            d = date.fromisoformat(h.date)
            if d < start or d > day:
                continue
            mt = h.meal_type or (self.by_id.get(h.recipe_id).meal_type
                                 if h.recipe_id in self.by_id else "")
            if not mt:
                continue
            a = agg.setdefault(mt, {"meal_type": mt, "count": 0, "last_date": h.date,
                                    "recipes": []})
            a["count"] = int(a["count"]) + 1
            if h.date > str(a["last_date"]):
                a["last_date"] = h.date
            if h.recipe_id not in a["recipes"]:
                a["recipes"].append(h.recipe_id)
        out = sorted(agg.values(), key=lambda x: (str(x["last_date"]), int(x["count"])),
                     reverse=True)
        return out[:limit]

    def load_history(self, entries: List[HistoryEntry]) -> None:
        self.history = list(entries)

    # ---- 统计 ----
    def _window_entries(self, day: date) -> List[HistoryEntry]:
        """配额统计窗口。

        默认 "month"（自然月）：与用户说的"每月可以重复 2-3 次"一致，
        月初配额重置。用滚动 30 天会导致跨月时同一组合在一个自然月内
        出现 4 次，违反"每月"的字面含义。
        """
        if self.profile.quota_window == "rolling":
            start = day - timedelta(days=self.profile.quota_window_days)
            out = []
            for h in self.history:
                d = date.fromisoformat(h.date)
                if start <= d <= day:
                    out.append(h)
            return out
        out = []
        for h in self.history:
            d = date.fromisoformat(h.date)
            if d.year == day.year and d.month == day.month and d <= day:
                out.append(h)
        return out

    def _week_entries(self, day: date) -> List[HistoryEntry]:
        monday = day - timedelta(days=day.weekday())
        out = []
        for h in self.history:
            d = date.fromisoformat(h.date)
            if monday <= d <= day:
                if self.profile.include_weekend or d.weekday() < 5:
                    out.append(h)
        return out

    def recipe_count(self, rid: str, day: date) -> int:
        return sum(1 for h in self._window_entries(day) if h.recipe_id == rid)

    def dish_count(self, dish_id: str, day: date) -> int:
        return sum(1 for h in self._window_entries(day) if dish_id in h.dish_ids)

    # ---- 阶段 0：硬过滤 ----
    def _hard_filter(self, r: Recipe) -> Optional[str]:
        p = self.profile
        if p.budget_yuan and r.price_yuan > p.budget_yuan:
            return "超预算"
        # 餐型排重：用户点餐前勾选"最近吃过的外卖类型"，本次直接避开
        if r.meal_type in p.avoid_meal_types:
            return f"餐型已排除:{r.meal_type}"
        for a in p.excluded_allergens:
            if a in r.allergens_union:
                return f"命中忌口/过敏:{a}"
        for t in p.excluded_tags:
            if t in r.tags_union:
                return f"命中排除标签:{t}"
        for c in p.excluded_cuisines:
            if any(self.dishes[i].cuisine == c for i in r.items):
                return f"命中排除菜系:{c}"

        cats = {self.dishes[i].category for i in r.items}
        if "主食" not in cats:
            return "缺主食"
        if not (cats & {"蛋白"}):
            return "缺蛋白"
        if not (cats & {"蔬菜"}):
            return "缺蔬菜"

        # 膳食指南：鱼禽蛋瘦肉 120~200g/天，单餐上限约 40g
        animal = sum(self.dishes[i].nutrition.protein_g for i in r.items
                     if self.dishes[i].protein_type in PROTEIN_TYPES
                     and self.dishes[i].protein_type != "豆制品")
        if animal > LIMITS["animal_protein_g"]:
            return "动物蛋白超单餐上限"
        if r.nutrition.veg_g < LIMITS_HARD["veg_g"]:
            return "蔬菜量不足"
        if r.nutrition.protein_g < LIMITS_HARD["protein_g"]:
            return "总蛋白不足"
        if r.nutrition.sodium_mg > LIMITS_HARD["sodium_mg"]:
            return "钠超单餐红线"
        if r.nutrition.fat_g > LIMITS_HARD["fat_g"]:
            return "脂肪超单餐红线"
        if r.nutrition.added_sugar_g > LIMITS_HARD["added_sugar_g"]:
            return "添加糖超单餐红线"
        if r.nutrition.trans_fat_g > LIMITS_HARD["trans_fat_g"]:
            return "反式脂肪超单餐红线"
        return None

    # ---- 阶段 1：配额过滤 ----
    def _quota_filter(self, r: Recipe, day: date) -> Optional[str]:
        rc = self.recipe_count(r.recipe_id, day)
        if rc >= self.profile.monthly_quota:
            return f"组合本月已出现{rc}次(上限{self.profile.monthly_quota})"
        for did in r.items:
            dc = self.dish_count(did, day)
            cat = self.dishes[did].category
            if cat == "主食":
                # 主食类走独立配额：每餐必有主食，用单品的低配额会数学上无解
                if dc >= self.profile.staple_quota:
                    return f"主食{did}本月已出现{dc}次(上限{self.profile.staple_quota})"
                continue
            if dc >= self.profile.monthly_quota_dish:
                return f"单品{did}本月已出现{dc}次(上限{self.profile.monthly_quota_dish})"
        return None

    # ---- 阶段 2：周级去重 ----
    def _week_dedup(self, r: Recipe, day: date) -> Optional[str]:
        if not self.profile.strict_weekday_dedup:
            return None
        for h in self._week_entries(day):
            if h.recipe_id == r.recipe_id:
                return "本周已出现过该组合"
        return None

    # ---- 阶段 3：打分 ----
    def _score(self, r: Recipe, day: date, rng: random.Random) -> float:
        """排序用打分。只返回数值，不返回构成明细。

        权重不再拼成 parts 字典：那个字典只用于展示「得分构成」，
        展示层已按用户要求移除，保留它只会让人误以为还能取到。
        """
        lo, hi = lunch_energy_range(self.profile)
        kcal = r.nutrition.kcal
        if lo <= kcal <= hi:
            energy = 1.0 - abs(kcal - (lo + hi) / 2) / ((hi - lo) / 2) * 0.5
        else:
            dev = (lo - kcal) if kcal < lo else (kcal - hi)
            energy = max(-1.0, 0.6 - dev / max(hi - lo, 1) * 2)

        week_ing: Set[str] = set()
        for h in self._week_entries(day):
            rec = self.by_id.get(h.recipe_id)
            if rec:
                week_ing.update(rec.ingredients_union)
        new_ing = [x for x in r.ingredients_union if x not in week_ing]
        diversity = len(new_ing) / max(len(r.ingredients_union), 1)

        taste = sum(self.dishes[i].score_user for i in r.items) / len(r.items) / 5.0

        light = sum(1 for i in r.items
                    if self.dishes[i].cooking_method in {"蒸", "煮", "炖", "凉拌"}
                    or "清淡" in self.dishes[i].tags)
        light_score = light / len(r.items)

        # 重复惩罚按单品配额口径（与 monthly_quota_dish 一致），主食单独算
        rep_terms = []
        for i in r.items:
            c = self.dish_count(i, day)
            lim = (self.profile.staple_quota if self.dishes[i].category == "主食"
                   else self.profile.monthly_quota_dish)
            rep_terms.append(c / max(lim, 1))
        rep_pen = min(sum(rep_terms) / max(len(rep_terms), 1), 1.5)

        over = 0.0
        over += max(0.0, r.nutrition.sodium_mg - LIMITS_SOFT["sodium_mg"]) / LIMITS_SOFT["sodium_mg"]
        over += max(0.0, r.nutrition.fat_g - LIMITS_SOFT["fat_g"]) / LIMITS_SOFT["fat_g"]
        over += max(0.0, r.nutrition.added_sugar_g - LIMITS_SOFT["added_sugar_g"]) / LIMITS_SOFT["added_sugar_g"]

        jitter = rng.uniform(-0.03, 0.03)

        # 来源权重：程序化生成的组合用于保证容量与多样性，
        # 但搭配真实度不如手工设计（如"白切鸡胸+蒸土豆+拍黄瓜"外卖平台上并不存在）。
        # 因此给生成组合一个固定扣分，让手工组合优先被推荐，
        # 生成组合只在手工池耗尽或被用户规则排除时才顶上。
        source_pen = 0.06 if "程序生成" in r.tags_union else 0.0

        return (0.30 * energy
                + 0.25 * diversity
                + 0.15 * taste
                + 0.12 * light_score
                - 0.10 * rep_pen
                - 0.12 * over
                - source_pen
                + jitter)

    # ---- 兜底链 ----
    def _candidates(self, day: date, skip_week: bool, relax_dish: bool):
        """relax_dish 保留为参数以兼容旧调用，但单品配额为硬约束，
        因此该分支不再生效（用户确认「组合与单品都算」）。"""
        out = []
        for r in self.recipes:
            if self._hard_filter(r):
                continue
            if not relax_dish and self.profile.strict_dish_quota:
                blocked = False
                for did in r.items:
                    cat = self.dishes[did].category
                    if cat == "主食":
                        if self.dish_count(did, day) >= self.profile.staple_quota:
                            blocked = True
                            break
                        continue
                    if self.dish_count(did, day) >= self.profile.monthly_quota_dish:
                        blocked = True
                        break
                if blocked:
                    continue
            if self.recipe_count(r.recipe_id, day) >= self.profile.monthly_quota:
                continue
            if not skip_week and self._week_dedup(r, day):
                continue
            out.append(r)
        return out

    # ---- 对外主接口 ----
    def recommend(self, day: date, rng: Optional[random.Random] = None,
                  n: int = 3,
                  avoid_meal_types: Optional[List[str]] = None) -> List[Recommendation]:
        """给出推荐。

        avoid_meal_types：**本次点餐**要避开的外卖类型（用户在点餐前勾选）。
        这是单次语义——用户今天不想再吃盖饭，不代表明天也不想吃。
        传 None 时沿用 profile.avoid_meal_types（便于 CLI / 持久化场景）。
        """
        rng = rng or random.Random(day.toordinal())
        if avoid_meal_types is not None:
            # 临时覆盖，不污染 profile（profile 里的那份用于持久化的用户偏好）
            saved = self.profile.avoid_meal_types
            self.profile.avoid_meal_types = list(avoid_meal_types)
            try:
                return self._recommend_inner(day, rng, n)
            finally:
                self.profile.avoid_meal_types = saved
        return self._recommend_inner(day, rng, n)

    def _recommend_inner(self, day: date, rng: random.Random,
                         n: int) -> List[Recommendation]:

        # 硬规则不可静默放宽：
        #   - 「周内不重复」是用户明确提出的规则
        #   - 「组合与单品都算月度配额」是用户确认的口径
        # 两者都宁可报错，也不把违规藏进 degraded 字段让用户看不见。
        cands = self._candidates(day, skip_week=False, relax_dish=False)
        degraded = ""
        if not cands:
            raise RecommendationError(self._diagnose(day))

        scored = []
        for r in cands:
            scored.append((self._score(r, day, rng), r))
        scored.sort(key=lambda x: (-x[0], x[1].recipe_id))

        results = []
        for s, r in scored[:n]:
            results.append(Recommendation(r, self._explain(r, day), degraded))
        return results

    # ---- 不可行诊断 ----
    def _diagnose(self, day: date) -> str:
        """候选耗尽时给出可执行诊断。

        关键设计：**报告全量阻断原因分布**，而不是只报 top1。
        早期版本只报最多的那个原因，用户看到"卡在超预算 144 个"，
        但真实情况往往是"餐型排除 61 + 组合配额 30 + 单品配额 40"同时发生，
        只看 top1 会把人引到错误的解法上。
        """
        reasons: Dict[str, int] = {}
        for r in self.recipes:
            why = self._hard_filter(r)
            key = why or "通过硬过滤"
            reasons[key] = reasons.get(key, 0) + 1

        # 区分「硬过滤就没过」和「硬过滤过了但配额/去重卡住」
        hard_pass = [r for r in self.recipes if not self._hard_filter(r)]
        quota_reasons: Dict[str, int] = {}
        week_blocked = 0
        for r in hard_pass:
            q = self._quota_filter(r, day)
            if q:
                quota_reasons[q.split("(")[0]] = quota_reasons.get(q.split("(")[0], 0) + 1
            elif self._week_dedup(r, day):
                week_blocked += 1

        lines = []
        hard_sorted = sorted(((k, v) for k, v in reasons.items() if k != "通过硬过滤"),
                             key=lambda x: -x[1])
        if hard_sorted:
            lines.append("硬过滤阻断：" + "、".join(f"{k}×{v}" for k, v in hard_sorted))
        if quota_reasons:
            lines.append("配额阻断：" + "、".join(
                f"{k}×{v}" for k, v in sorted(quota_reasons.items(), key=lambda x: -x[1])))
        if week_blocked:
            lines.append(f"本周去重阻断：{week_blocked} 个")
        if not lines:
            lines.append(f"全部 {len(self.recipes)} 个组合均被阻断")

        p = self.profile
        tips = ["①提高预算", "②放开排除标签/餐型", "③提高 monthly_quota 或 monthly_quota_dish"]
        if p.avoid_meal_types:
            tips.insert(1, f"④缩小避开餐型范围（当前避开 {len(p.avoid_meal_types)} 类："
                            f"{'、'.join(p.avoid_meal_types[:4])}）")
        tips.append("⑤补充低预算或低钠菜品")
        return ("本月无合规选项。诊断："
                f"共 {len(self.recipes)} 个组合。 " + " | ".join(lines) +
                f"。 当前预算 ¥{p.budget_yuan:.0f}，组合配额 {p.monthly_quota} 次/月，"
                f"单品配额 {p.monthly_quota_dish} 次/月。 建议：" + " ".join(tips) + "。")

    def _explain(self, r: Recipe, day: date) -> str:
        lo, hi = lunch_energy_range(self.profile)
        bits = []
        if lo <= r.nutrition.kcal <= hi:
            bits.append(f"能量{int(r.nutrition.kcal)}kcal落在目标区间{int(lo)}–{int(hi)}")
        else:
            bits.append(f"能量{int(r.nutrition.kcal)}kcal偏离目标区间{int(lo)}–{int(hi)}")
        bits.append(f"蛋白{int(r.nutrition.protein_g)}g")
        bits.append(f"蔬菜{int(r.nutrition.veg_g)}g")
        week_ing = set()
        for h in self._week_entries(day):
            rec = self.by_id.get(h.recipe_id)
            if rec:
                week_ing.update(rec.ingredients_union)
        new = [x for x in r.ingredients_union if x not in week_ing]
        if new:
            bits.append(f"新增食材{len(new)}种({','.join(new[:3])})")
        return "；".join(bits)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def default_profile() -> Profile:
    return Profile()


def build_default() -> LunchEngine:
    dishes = build_dishes()
    recipes = build_recipes(dishes)
    return LunchEngine(dishes, recipes, default_profile())


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="午餐外卖抉择 · 命令行版")
    ap.add_argument("--date", default=None, help="YYYY-MM-DD，默认今天")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--quota", type=int, default=2)
    ap.add_argument("--budget", type=float, default=40.0)
    ap.add_argument("--exclude", default="", help="逗号分隔的排除标签")
    ap.add_argument("--allergen", default="", help="逗号分隔的忌口/过敏")
    ap.add_argument("--weekend", action="store_true", help="周级去重包含周末")
    ap.add_argument("--quota-dish", type=int, default=2,
                    help="每月每个单品可出现次数（默认 2）")
    ap.add_argument("--avoid-meal-type", default="",
                    help="逗号分隔的【最近吃过的外卖类型】，本次直接避开")
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()

    day = date.fromisoformat(args.date) if args.date else date.today()
    eng = build_default()
    eng.profile.monthly_quota = args.quota
    eng.profile.monthly_quota_dish = args.quota_dish
    eng.profile.budget_yuan = args.budget
    eng.profile.excluded_tags = [x for x in args.exclude.split(",") if x]
    eng.profile.excluded_allergens = [x for x in args.allergen.split(",") if x]
    eng.profile.include_weekend = args.weekend
    eng.profile.avoid_meal_types = [x for x in args.avoid_meal_type.split(",") if x]
    rng = random.Random(args.seed if args.seed is not None else day.toordinal())

    # 点餐前：列出最近吃过的外卖类型，供用户勾选排重
    recent = eng.recent_meal_types(day)
    if recent:
        print("【最近吃过的外卖类型】（点餐前勾选要避开的）")
        for r in recent:
            mark = "✓避开" if r["meal_type"] in eng.profile.avoid_meal_types else "  "
            print(f"  {mark} {r['meal_type']:8s} 最近 {r['last_date']}  共 {r['count']} 次")
        print()

    recs = eng.recommend(day, rng=rng, n=args.n)
    print(f"【{day.isoformat()} 周{'一二三四五六日'[day.weekday()]}】推荐 {len(recs)} 个")
    for i, rec in enumerate(recs, 1):
        r = rec.recipe
        print(f"\n{i}. {r.name}   ¥{r.price_yuan:.0f}   [{r.meal_type}]")
        print(f"   {rec.reason}")
        print(f"   热量 {int(r.nutrition.kcal)}kcal | 蛋白 {int(r.nutrition.protein_g)}g | "
              f"脂肪 {int(r.nutrition.fat_g)}g | 碳水 {int(r.nutrition.carb_g)}g | "
              f"钠 {int(r.nutrition.sodium_mg)}mg | 添加糖 {int(r.nutrition.added_sugar_g)}g")
        print(f"   标签 {','.join(r.tags_union)}")
        if rec.degraded:
            print(f"   ⚠ 已降级: {rec.degraded}")


if __name__ == "__main__":
    main()
