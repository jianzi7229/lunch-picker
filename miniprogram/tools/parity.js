/**
 * JS 引擎与 Python 引擎的一致性验证。
 *
 * 目的：Python 侧的 68 条断言是在 Python 引擎上跑的。移植到 JS 后，
 * 若行为不一致，那些结论就失效了。本脚本用同一批输入对比两端输出。
 *
 * 用法：node tools/parity.js
 */
const path = require('path');
const fs = require('fs');
const E = require('../utils/engine.js');

// Python 侧基准由 tools/make_baseline.py 生成（Node 无法直接 spawn python3）
const BASELINE = JSON.parse(
  fs.readFileSync(path.join(__dirname, 'py-baseline.json'), 'utf8'));

function mulberry32(a) {
  return function () {
    let t = (a += 0x6d2b79f5);
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// 1) 静态数据一致性：JS 加载的 JSON 是否就是 Python 导出的那份
const py = BASELINE.data;

const js = {
  dishes: Object.keys(E.DATA.dishes).length,
  recipes: E.DATA.recipes.length,
  sum_kcal: +E.DATA.recipes.reduce((s, r) => s + r.nutrition.kcal, 0).toFixed(3),
  sum_price: +E.DATA.recipes.reduce((s, r) => s + r.price_yuan, 0).toFixed(3),
};

const PASS = [], FAIL = [];
function check(cond, name, detail) {
  (cond ? PASS : FAIL).push(name + (detail ? ' :: ' + detail : ''));
}

console.log('=== 1. 数据一致性 ===');
for (const k of ['dishes', 'recipes', 'sum_kcal', 'sum_price']) {
  check(py[k] === js[k], `数据 ${k} 一致`, `py=${py[k]} js=${js[k]}`);
}

// 2) 行为一致性：同一配置下，两端是否给出相同的合格候选集合与排序
console.log('\n=== 2. 候选与排序一致性 ===');
const scenarios = BASELINE.scenarios;

for (const sc of scenarios) {
  const P = sc;
  const prof = {};
  if (sc.label.startsWith('A') || sc.label.startsWith('E')) {
    prof.excluded_allergens = ['花生'];
    prof.excluded_tags = ['辣'];
  }
  if (sc.label.startsWith('B')) prof.monthly_quota = 1;
  if (sc.label.startsWith('C')) { prof.budget_yuan = 30; prof.excluded_tags = ['汤水']; }
  const avoid = sc.label.startsWith('E') ? ['盖饭类'] : [];

  const eng = new E.LunchEngine(prof);
  const day = new Date(2026, 0, 5);
  // 固定随机扰动为 0：两端 RNG 实现不同，只有去掉扰动才能逐位比较排序
  const zeroRng = () => 0.5;
  const recs = eng.recommend(day, { n: 3, avoidMealTypes: avoid, rng: zeroRng });
  const J = {
    ids: recs.map(r => r.recipe.id),
    n_cands: eng._candidates(day).length,
  };

  check(P.n_cands === J.n_cands, `[${sc.label}] 合格候选数一致`,
    `py=${P.n_cands} js=${J.n_cands}`);
  // 推荐顺序本身就编码了排序结果：ids 逐位相同即说明打分与排序完全一致。
  // 引擎已按用户要求移除 score/breakdown，这里不再比对分数数值。
  check(JSON.stringify(P.ids) === JSON.stringify(J.ids),
    `[${sc.label}] 推荐组合与顺序一致`, `py=${P.ids} js=${J.ids}`);
}

// 3) 硬规则：两端在连续 30 个工作日上是否都零违规
console.log('\n=== 3. 连续 30 工作日零违规（JS 独立跑） ===');
{
  const eng = new E.LunchEngine({ excluded_allergens: ['花生'], excluded_tags: ['辣'] });
  const rng = mulberry32(20260105);
  let d = new Date(2026, 0, 5);
  let n = 0;
  const picks = [];
  while (n < 30) {
    if (E.weekdayMon0(d) < 5) {
      const recs = eng.recommend(d, { n: 3, rng });
      eng.record(d, recs[0]);
      picks.push([E.toDateStr(d), recs[0]]);
      n++;
    }
    d = E.addDays(d, 1);
  }

  // T01 周内不重复
  const byWeek = {};
  for (const [ds, rec] of picks) {
    const dt = E.parseDate(ds);
    const monday = E.toDateStr(E.addDays(dt, -E.weekdayMon0(dt)));
    (byWeek[monday] = byWeek[monday] || []).push(rec.recipe.id);
  }
  const dupWeeks = Object.entries(byWeek).filter(([, ids]) => ids.length !== new Set(ids).size);
  check(dupWeeks.length === 0, 'T01 周内组合不重复', dupWeeks.length ? JSON.stringify(dupWeeks) : '');

  // T02 自然月内组合次数 <= 配额
  const byMonth = {};
  for (const [ds, rec] of picks) {
    const m = ds.slice(0, 7);
    (byMonth[m] = byMonth[m] || []).push(rec.recipe.id);
  }
  const overRecipe = [];
  for (const [m, ids] of Object.entries(byMonth)) {
    const c = {};
    for (const i of ids) c[i] = (c[i] || 0) + 1;
    for (const [k, v] of Object.entries(c)) {
      if (v > eng.profile.monthly_quota) overRecipe.push(`${m}:${k}=${v}`);
    }
  }
  check(overRecipe.length === 0, `T02 自然月内组合次数 <= ${eng.profile.monthly_quota}`, overRecipe.join(','));

  // T03 自然月内单品次数
  const dishMonth = {};
  for (const [ds, rec] of picks) {
    const m = ds.slice(0, 7);
    dishMonth[m] = dishMonth[m] || {};
    for (const did of rec.recipe.items) {
      dishMonth[m][did] = (dishMonth[m][did] || 0) + 1;
    }
  }
  const overDish = [];
  for (const [m, c] of Object.entries(dishMonth)) {
    for (const [k, v] of Object.entries(c)) {
      const isStaple = eng.dishes[k].category === '主食';
      const lim = isStaple ? eng.profile.staple_quota : eng.profile.monthly_quota_dish;
      if (v > lim) overDish.push(`${m}:${k}=${v}>${lim}`);
    }
  }
  check(overDish.length === 0, 'T03 自然月内单品次数未超限', overDish.join(','));

  // T04/T05 忌口与排除标签
  const badA = [], badT = [];
  for (const [ds, rec] of picks) {
    for (const a of eng.profile.excluded_allergens) {
      if (rec.recipe.allergens.includes(a)) badA.push(`${ds}:${a}`);
    }
    for (const t of eng.profile.excluded_tags) {
      if (rec.recipe.tags.includes(t)) badT.push(`${ds}:${t}`);
    }
  }
  check(badA.length === 0, 'T04 不命中忌口/过敏', badA.slice(0, 3).join(','));
  check(badT.length === 0, 'T05 不命中排除标签', badT.slice(0, 3).join(','));

  // T06 预算
  const badB = picks.filter(([, r]) => r.recipe.price_yuan > eng.profile.budget_yuan);
  check(badB.length === 0, 'T06 不超预算', badB.map(([ds]) => ds).slice(0, 3).join(','));

  // T07 结构
  const badS = picks.filter(([, r]) => {
    const cats = new Set(r.recipe.items.map(i => eng.dishes[i].category));
    return !(cats.has('主食') && cats.has('蛋白') && cats.has('蔬菜'));
  });
  check(badS.length === 0, 'T07 含主食+蛋白+蔬菜', badS.map(([ds]) => ds).slice(0, 3).join(','));

  // T09 营养红线
  const H = E.DATA.meta.limits_hard;
  const badL = picks.filter(([, r]) => {
    const nu = r.recipe.nutrition;
    return nu.sodium_mg > H.sodium_mg || nu.fat_g > H.fat_g
      || nu.added_sugar_g > H.added_sugar_g || nu.trans_fat_g > H.trans_fat_g;
  });
  check(badL.length === 0, 'T09 钠/油/糖/反式不超限', badL.map(([ds]) => ds).slice(0, 3).join(','));

  // T13 全部产出
  check(picks.length === 30, 'T13 30 个工作日全部产出', `实际 ${picks.length}/30`);

  // T14 零静默降级
  const deg = picks.filter(([, r]) => r.degraded);
  check(deg.length === 0, 'T14 零静默降级', deg.map(([ds]) => ds).slice(0, 3).join(','));
}

// 4) 餐型排重：单次语义
console.log('\n=== 4. 餐型排重单次语义 ===');
{
  const eng = new E.LunchEngine({});
  const day = new Date(2026, 0, 5);
  const withAvoid = eng.recommend(day, { n: 3, avoidMealTypes: ['盖饭类'], rng: mulberry32(1) });
  check(withAvoid.every(r => r.recipe.meal_type !== '盖饭类'), 'T16 避开盖饭类后无盖饭',
    withAvoid.map(r => r.recipe.meal_type).join(','));
  check(eng.profile.avoid_meal_types.length === 0, 'T16b 单次排重不污染 profile',
    `profile.avoid_meal_types=${JSON.stringify(eng.profile.avoid_meal_types)}`);

  // recentMealTypes
  for (let i = 0; i < 5; i++) {
    const dd = E.addDays(day, i);
    if (E.weekdayMon0(dd) < 5) {
      eng.record(dd, eng.recommend(dd, { n: 1, rng: mulberry32(i) })[0]);
    }
  }
  const recent = eng.recentMealTypes(E.addDays(day, 7));
  check(recent.length > 0, 'T17 recentMealTypes 返回结果',
    `${recent.length} 类: ${recent.map(r => r.meal_type).join(',')}`);
}

// 5) 不可行配置给出诊断
console.log('\n=== 5. 不可行诊断 ===');
{
  const eng = new E.LunchEngine({ budget_yuan: 12 });
  let err = null;
  try {
    eng.recommend(new Date(2026, 0, 5), { n: 3 });
  } catch (e) { err = e; }
  check(err !== null && err.name === 'RecommendationError', '不可行配置抛 RecommendationError');
  check(err && err.diagnostic.includes('阻断') && err.diagnostic.includes('建议'),
    '诊断含原因与建议', err ? err.diagnostic.slice(0, 120) : '');
}

console.log('\n=== 汇总 ===');
for (const p of PASS) console.log('  ✅ ' + p);
for (const f of FAIL) console.log('  ❌ ' + f);
console.log(`\n通过 ${PASS.length} 条，未通过 ${FAIL.length} 条`);
process.exit(FAIL.length ? 1 : 0);
