/**
 * 午餐外卖抉择 · 规则引擎（微信小程序版）
 *
 * 逻辑移植自 lunch/engine.py，数据来自 data/lunch-data.json（由 Python 引擎导出）。
 * 四阶段流水线：
 *   0 硬过滤   忌口/过敏、排除标签、预算、餐型排重、单餐结构、营养红线
 *   1 配额过滤 自然月内组合次数 / 单品次数超限
 *   2 周级去重 本周已出现的组合（仅统计周一至周五）
 *   3 打分     可解释加权 + 极小随机扰动
 *   无解时报错并给出可执行诊断，绝不静默放宽硬规则。
 *
 * 零网络依赖，纯本地计算。
 */

// 数据以 JS 模块形式引入：实测 JSON 文件不会被 cli preview 打进包体
// （A/B 测试：有无该文件包体同为 38.9 KB，且破坏 JSON 编译不报错），
// 用 .js 模块可确保数据随代码一起打包。
const DATA = require('../data/lunch-data.js');

const NUT_KEYS = [
  'kcal', 'protein_g', 'fat_g', 'sat_fat_g', 'carb_g', 'fiber_g',
  'sodium_mg', 'added_sugar_g', 'trans_fat_g', 'veg_g', 'dark_veg_g',
];

// ---------------------------------------------------------------------------
// 日期工具（全部按本地时区处理，避免 UTC 偏移导致跨日）
// ---------------------------------------------------------------------------

function toDateStr(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function parseDate(s) {
  const [y, m, d] = s.split('-').map(Number);
  return new Date(y, m - 1, d);
}

function addDays(d, n) {
  const x = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  x.setDate(x.getDate() + n);
  return x;
}

/** 周一=0 ... 周日=6 */
function weekdayMon0(d) {
  return (d.getDay() + 6) % 7;
}

// ---------------------------------------------------------------------------
// 默认画像
// ---------------------------------------------------------------------------

function defaultProfile() {
  return {
    excluded_allergens: [],
    excluded_tags: [],
    excluded_cuisines: [],
    budget_yuan: 40,
    energy_level: 'low',        // low | medium | high
    sex_male: true,
    include_weekend: false,     // 周级去重是否含周末（用户确认：不含）
    monthly_quota: 2,           // 每组合每月上限
    monthly_quota_dish: 2,      // 每单品每月上限（用户确认：两者都算）
    staple_quota: 6,            // 主食类独立上限
    quota_window: 'month',      // month=自然月 | rolling=滚动N天
    quota_window_days: 30,
    strict_weekday_dedup: true,
    strict_dish_quota: true,
    avoid_meal_types: [],       // 持久化偏好；单次排重用 recommend 的入参
  };
}

function lunchEnergyRange(profile) {
  const base = DATA.meta.energy_base[profile.sex_male ? 'male' : 'female'];
  const total = base * (DATA.meta.energy_factor[profile.energy_level] || 1.0);
  return [total * 0.30, total * 0.40];
}

// ---------------------------------------------------------------------------
// 引擎
// ---------------------------------------------------------------------------

class RecommendationError extends Error {
  constructor(message) {
    super(message);
    this.name = 'RecommendationError';
    this.diagnostic = message;
  }
}

class LunchEngine {
  constructor(profile) {
    this.dishes = DATA.dishes;
    this.recipes = DATA.recipes;
    this.profile = Object.assign(defaultProfile(), profile || {});
    this.byId = {};
    for (const r of this.recipes) this.byId[r.id] = r;
    this.history = [];
    this.proteinTypes = new Set(DATA.meta.protein_types);
  }

  // ---- 历史 ----
  loadHistory(entries) {
    this.history = Array.isArray(entries) ? entries.slice() : [];
  }

  record(day, rec) {
    this.history.push({
      date: toDateStr(day),
      weekday: weekdayMon0(day) + 1,
      recipe_id: rec.recipe.id,
      dish_ids: rec.recipe.items.slice(),
      meal_type: rec.recipe.meal_type,
    });
  }

  // ---- 点餐前：列出最近吃过的外卖类型 ----
  recentMealTypes(day, limit = 6, withinDays = 14) {
    const start = addDays(day, -withinDays);
    const agg = {};
    for (const h of this.history) {
      const d = parseDate(h.date);
      if (d < start || d > day) continue;
      let mt = h.meal_type;
      if (!mt && this.byId[h.recipe_id]) mt = this.byId[h.recipe_id].meal_type;
      if (!mt) continue;
      if (!agg[mt]) agg[mt] = { meal_type: mt, count: 0, last_date: h.date, recipes: [] };
      const a = agg[mt];
      a.count += 1;
      if (h.date > a.last_date) a.last_date = h.date;
      if (!a.recipes.includes(h.recipe_id)) a.recipes.push(h.recipe_id);
    }
    const out = Object.values(agg).sort((x, y) => {
      if (x.last_date !== y.last_date) return x.last_date < y.last_date ? 1 : -1;
      return y.count - x.count;
    });
    return out.slice(0, limit);
  }

  // ---- 统计窗口 ----
  _windowEntries(day) {
    const p = this.profile;
    const out = [];
    if (p.quota_window === 'rolling') {
      const start = addDays(day, -p.quota_window_days);
      for (const h of this.history) {
        const d = parseDate(h.date);
        if (d >= start && d <= day) out.push(h);
      }
      return out;
    }
    for (const h of this.history) {
      const d = parseDate(h.date);
      if (d.getFullYear() === day.getFullYear()
          && d.getMonth() === day.getMonth()
          && d <= day) out.push(h);
    }
    return out;
  }

  _weekEntries(day) {
    const monday = addDays(day, -weekdayMon0(day));
    const out = [];
    for (const h of this.history) {
      const d = parseDate(h.date);
      if (d < monday || d > day) continue;
      if (this.profile.include_weekend || weekdayMon0(d) < 5) out.push(h);
    }
    return out;
  }

  recipeCount(rid, day) {
    let n = 0;
    for (const h of this._windowEntries(day)) if (h.recipe_id === rid) n++;
    return n;
  }

  dishCount(dishId, day) {
    let n = 0;
    for (const h of this._windowEntries(day)) if (h.dish_ids.includes(dishId)) n++;
    return n;
  }

  // ---- 阶段 0：硬过滤 ----
  _hardFilter(r) {
    const p = this.profile;
    const H = DATA.meta.limits_hard;
    if (p.budget_yuan && r.price_yuan > p.budget_yuan) return '超预算';
    if (p.avoid_meal_types.includes(r.meal_type)) return `餐型已排除:${r.meal_type}`;
    for (const a of p.excluded_allergens) {
      if (r.allergens.includes(a)) return `命中忌口/过敏:${a}`;
    }
    for (const t of p.excluded_tags) {
      if (r.tags.includes(t)) return `命中排除标签:${t}`;
    }
    if (p.excluded_cuisines.length) {
      for (const i of r.items) {
        if (p.excluded_cuisines.includes(this.dishes[i].cuisine)) {
          return `命中排除菜系:${this.dishes[i].cuisine}`;
        }
      }
    }

    const cats = new Set(r.items.map(i => this.dishes[i].category));
    if (!cats.has('主食')) return '缺主食';
    if (!cats.has('蛋白')) return '缺蛋白';
    if (!cats.has('蔬菜')) return '缺蔬菜';

    let animal = 0;
    for (const i of r.items) {
      const d = this.dishes[i];
      if (this.proteinTypes.has(d.protein_type) && d.protein_type !== '豆制品') {
        animal += d.nutrition.protein_g;
      }
    }
    if (animal > H.animal_protein_g) return '动物蛋白超单餐上限';
    if (r.nutrition.veg_g < H.veg_g) return '蔬菜量不足';
    if (r.nutrition.protein_g < H.protein_g) return '总蛋白不足';
    if (r.nutrition.sodium_mg > H.sodium_mg) return '钠超单餐红线';
    if (r.nutrition.fat_g > H.fat_g) return '脂肪超单餐红线';
    if (r.nutrition.added_sugar_g > H.added_sugar_g) return '添加糖超单餐红线';
    if (r.nutrition.trans_fat_g > H.trans_fat_g) return '反式脂肪超单餐红线';
    return null;
  }

  // ---- 阶段 1：配额过滤 ----
  _quotaFilter(r, day) {
    const p = this.profile;
    const rc = this.recipeCount(r.id, day);
    if (rc >= p.monthly_quota) return `组合本月已出现${rc}次(上限${p.monthly_quota})`;
    for (const did of r.items) {
      const dc = this.dishCount(did, day);
      if (this.dishes[did].category === '主食') {
        if (dc >= p.staple_quota) return `主食${did}本月已出现${dc}次(上限${p.staple_quota})`;
        continue;
      }
      if (dc >= p.monthly_quota_dish) {
        return `单品${did}本月已出现${dc}次(上限${p.monthly_quota_dish})`;
      }
    }
    return null;
  }

  // ---- 阶段 2：周级去重 ----
  _weekDedup(r, day) {
    if (!this.profile.strict_weekday_dedup) return null;
    for (const h of this._weekEntries(day)) {
      if (h.recipe_id === r.id) return '本周已出现过该组合';
    }
    return null;
  }

  // ---- 阶段 3：打分（仅用于排序，不对外暴露数值与构成） ----
  _score(r, day, rng) {
    const S = DATA.meta.limits_soft;
    const [lo, hi] = lunchEnergyRange(this.profile);
    const kcal = r.nutrition.kcal;
    let energy;
    if (kcal >= lo && kcal <= hi) {
      energy = 1.0 - Math.abs(kcal - (lo + hi) / 2) / ((hi - lo) / 2) * 0.5;
    } else {
      const dev = kcal < lo ? (lo - kcal) : (kcal - hi);
      energy = Math.max(-1.0, 0.6 - dev / Math.max(hi - lo, 1) * 2);
    }

    const weekIng = new Set();
    for (const h of this._weekEntries(day)) {
      const rec = this.byId[h.recipe_id];
      if (rec) for (const x of rec.ingredients) weekIng.add(x);
    }
    let newCount = 0;
    for (const x of r.ingredients) if (!weekIng.has(x)) newCount++;
    const diversity = newCount / Math.max(r.ingredients.length, 1);

    let tasteSum = 0;
    for (const i of r.items) tasteSum += this.dishes[i].score_user;
    const taste = tasteSum / r.items.length / 5.0;

    let light = 0;
    for (const i of r.items) {
      const d = this.dishes[i];
      const cm = d.cooking_method;
      if (cm === '蒸' || cm === '煮' || cm === '炖' || cm === '凉拌' || d.tags.includes('清淡')) {
        light++;
      }
    }
    const lightScore = light / r.items.length;

    let repSum = 0;
    for (const i of r.items) {
      const c = this.dishCount(i, day);
      const lim = this.dishes[i].category === '主食'
        ? this.profile.staple_quota : this.profile.monthly_quota_dish;
      repSum += c / Math.max(lim, 1);
    }
    const repPen = Math.min(repSum / Math.max(r.items.length, 1), 1.5);

    let over = 0;
    over += Math.max(0, r.nutrition.sodium_mg - S.sodium_mg) / S.sodium_mg;
    over += Math.max(0, r.nutrition.fat_g - S.fat_g) / S.fat_g;
    over += Math.max(0, r.nutrition.added_sugar_g - S.added_sugar_g) / S.added_sugar_g;

    const jitter = (rng() * 2 - 1) * 0.03;
    const sourcePen = r.generated ? 0.06 : 0.0;

    // 权重直接求和，不再拼 parts 字典：那个字典只用于展示「得分构成」，
    // 展示层已按用户要求移除，保留它只会让人误以为还能取到。
    return 0.30 * energy
      + 0.25 * diversity
      + 0.15 * taste
      + 0.12 * lightScore
      - 0.10 * repPen
      - 0.12 * over
      - sourcePen
      + jitter;
  }

  _candidates(day) {
    const out = [];
    for (const r of this.recipes) {
      if (this._hardFilter(r)) continue;
      if (this.profile.strict_dish_quota) {
        let blocked = false;
        for (const did of r.items) {
          const dc = this.dishCount(did, day);
          if (this.dishes[did].category === '主食') {
            if (dc >= this.profile.staple_quota) { blocked = true; break; }
            continue;
          }
          if (dc >= this.profile.monthly_quota_dish) { blocked = true; break; }
        }
        if (blocked) continue;
      }
      if (this.recipeCount(r.id, day) >= this.profile.monthly_quota) continue;
      if (this._weekDedup(r, day)) continue;
      out.push(r);
    }
    return out;
  }

  // ---- 不可行诊断 ----
  _diagnose(day) {
    const reasons = {};
    const hardPass = [];
    for (const r of this.recipes) {
      const why = this._hardFilter(r);
      const key = why || '通过硬过滤';
      reasons[key] = (reasons[key] || 0) + 1;
      if (!why) hardPass.push(r);
    }
    const quotaReasons = {};
    let weekBlocked = 0;
    for (const r of hardPass) {
      const q = this._quotaFilter(r, day);
      if (q) {
        const k = q.split('(')[0];
        quotaReasons[k] = (quotaReasons[k] || 0) + 1;
      } else if (this._weekDedup(r, day)) {
        weekBlocked++;
      }
    }

    const lines = [];
    const hardSorted = Object.entries(reasons)
      .filter(([k]) => k !== '通过硬过滤')
      .sort((a, b) => b[1] - a[1]);
    if (hardSorted.length) {
      lines.push('硬过滤阻断：' + hardSorted.map(([k, v]) => `${k}×${v}`).join('、'));
    }
    const qSorted = Object.entries(quotaReasons).sort((a, b) => b[1] - a[1]);
    if (qSorted.length) {
      lines.push('配额阻断：' + qSorted.map(([k, v]) => `${k}×${v}`).join('、'));
    }
    if (weekBlocked) lines.push(`本周去重阻断：${weekBlocked} 个`);
    if (!lines.length) lines.push(`全部 ${this.recipes.length} 个组合均被阻断`);

    const p = this.profile;
    const tips = ['①提高预算', '②放开排除标签/餐型', '③提高每月次数上限'];
    if (p.avoid_meal_types.length) {
      tips.splice(1, 0, `④缩小避开餐型范围（当前避开 ${p.avoid_meal_types.length} 类：${p.avoid_meal_types.slice(0, 4).join('、')}）`);
    }
    tips.push('⑤补充低预算或低钠菜品');
    return `本月无合规选项。共 ${this.recipes.length} 个组合。`
      + lines.join(' | ') + '。'
      + ` 当前预算 ¥${p.budget_yuan}，组合上限 ${p.monthly_quota} 次/月，单品上限 ${p.monthly_quota_dish} 次/月。`
      + ' 建议：' + tips.join(' ') + '。';
  }

  _explain(r, day) {
    const [lo, hi] = lunchEnergyRange(this.profile);
    const bits = [];
    const k = Math.round(r.nutrition.kcal);
    if (r.nutrition.kcal >= lo && r.nutrition.kcal <= hi) {
      bits.push(`能量${k}kcal落在目标区间${Math.round(lo)}–${Math.round(hi)}`);
    } else {
      bits.push(`能量${k}kcal偏离目标区间${Math.round(lo)}–${Math.round(hi)}`);
    }
    bits.push(`蛋白${Math.round(r.nutrition.protein_g)}g`);
    bits.push(`蔬菜${Math.round(r.nutrition.veg_g)}g`);
    const weekIng = new Set();
    for (const h of this._weekEntries(day)) {
      const rec = this.byId[h.recipe_id];
      if (rec) for (const x of rec.ingredients) weekIng.add(x);
    }
    const fresh = r.ingredients.filter(x => !weekIng.has(x));
    if (fresh.length) bits.push(`新增食材${fresh.length}种(${fresh.slice(0, 3).join(',')})`);
    return bits.join('；');
  }

  // ---- 主接口 ----
  /**
   * @param {Date} day
   * @param {object} opts { n, avoidMealTypes, rng }
   *   avoidMealTypes: 本次点餐要避开的外卖类型（单次语义，传 undefined 则沿用 profile）
   */
  recommend(day, opts = {}) {
    const n = opts.n || 3;
    const rng = opts.rng || Math.random;
    let restored = false;
    if (opts.avoidMealTypes !== undefined) {
      this._savedAvoid = this.profile.avoid_meal_types;
      this.profile.avoid_meal_types = opts.avoidMealTypes.slice();
      restored = true;
    }
    try {
      const cands = this._candidates(day);
      if (!cands.length) throw new RecommendationError(this._diagnose(day));

      const scored = [];
      for (const r of cands) {
        scored.push({ s: this._score(r, day, rng), r });
      }
      scored.sort((a, b) => (b.s - a.s) || (a.r.id < b.r.id ? -1 : a.r.id > b.r.id ? 1 : 0));

      const results = [];
      for (const x of scored.slice(0, n)) {
        // 注意：不返回 score / breakdown。打分只是排序用的内部量。
        results.push({
          recipe: x.r,
          reason: this._explain(x.r, day),
          degraded: '',
        });
      }
      return results;
    } finally {
      if (restored) this.profile.avoid_meal_types = this._savedAvoid;
    }
  }

  /** 组合在本月的已出现次数与各单品次数，供界面解释 */
  explainUsage(recipe, day) {
    return {
      recipeCount: this.recipeCount(recipe.id, day),
      recipeLimit: this.profile.monthly_quota,
      dishes: recipe.items.map(did => {
        const d = this.dishes[did];
        const isStaple = d.category === '主食';
        return {
          id: did,
          name: d.name,
          category: d.category,
          count: this.dishCount(did, day),
          limit: isStaple ? this.profile.staple_quota : this.profile.monthly_quota_dish,
        };
      }),
    };
  }

  /** 候选池容量概览（调试/诊断用） */
  poolStats(day) {
    const byType = {};
    let pass = 0;
    for (const r of this.recipes) {
      if (this._hardFilter(r)) continue;
      pass++;
      byType[r.meal_type] = (byType[r.meal_type] || 0) + 1;
    }
    return { total: this.recipes.length, hardPass: pass, byType };
  }
}

// 菜品配图映射（缺图时返回空字符串，界面降级为纯文字）
const PHOTOS = require('../data/photos.js');

module.exports = {
  LunchEngine,
  PHOTOS,
  RecommendationError,
  defaultProfile,
  lunchEnergyRange,
  toDateStr,
  parseDate,
  addDays,
  weekdayMon0,
  DATA,
};
