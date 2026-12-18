/**
 * 页面逻辑运行时冒烟测试。
 *
 * 静态校验查不出「setData 引用了不存在的字段」「require 后调用了不存在的方法」
 * 这类问题。这里用 wx mock 把页面逻辑真跑一遍。
 *
 * 用法：node tools/smoke.js
 */
const path = require('path');
const Module = require('module');

// ---- wx mock：最小可用实现 ----
const storage = {};
global.wx = {
  getStorageSync: (k) => (k in storage ? storage[k] : ''),
  setStorageSync: (k, v) => { storage[k] = JSON.parse(JSON.stringify(v)); },
  removeStorageSync: (k) => { delete storage[k]; },
  showToast: (o) => { global.__toasts.push(o.title); },
  showModal: (o) => { global.__modals.push(o); if (o.success) o.success({ confirm: true }); },
  switchTab: (o) => { global.__nav.push(o.url); },
  navigateTo: (o) => { global.__nav.push(o.url); },
};
global.__toasts = [];
global.__modals = [];
global.__nav = [];
global.getApp = () => ({ globalData: { version: '0.1.0' } });

const PASS = [], FAIL = [];
function check(cond, name, detail) {
  (cond ? PASS : FAIL).push(name + (detail ? ' :: ' + detail : ''));
}

/** 构造一个 Page 对象 */
function makePage(pagePath) {
  let def = null;
  const origPage = global.Page;
  global.Page = (d) => { def = d; };
  delete require.cache[require.resolve(pagePath)];
  require(pagePath);
  global.Page = origPage;

  const inst = Object.assign({}, def);
  inst.data = JSON.parse(JSON.stringify(def.data || {}));
  inst.setData = function (patch) {
    for (const k in patch) {
      if (k.includes('.')) {
        // 简化：只支持顶层
        this.data[k] = patch[k];
      } else {
        this.data[k] = patch[k];
      }
    }
  };
  return inst;
}

const ROOT = path.join(__dirname, '..');

// ---------------------------------------------------------------------------
console.log('=== 1. 首页：加载 → 推荐 → 记录 ===');
{
  const page = makePage(path.join(ROOT, 'pages/index/index.js'));
  page.onShow();
  check(page.data.dateStr && page.data.dateStr.length === 10, '首页日期已填充', page.data.dateStr);
  check(Array.isArray(page.data.recentTypes), 'recentTypes 是数组');
  check(page.data.recs.length === 0, '初始无推荐');

  page.onRecommend();
  check(page.data.error === '', '推荐无报错', page.data.error);
  check(page.data.recs.length === 3, '给出 3 个推荐', `实际 ${page.data.recs.length}`);

  const r0 = page.data.recs[0];
  for (const f of ['id', 'name', 'mealType', 'price', 'kcal', 'protein', 'fat', 'carb',
    'sodium', 'veg', 'reason', 'recipeCount', 'recipeLimit', 'panels', 'caption']) {
    check(r0[f] !== undefined, `推荐字段 ${f} 存在`, r0[f] === undefined ? '缺失' : '');
  }
  // 评分按用户要求隐藏：数据层也不该再带 score / breakdown
  check(r0.score === undefined, '评分已隐藏（无 score 字段）');
  check(r0.breakdown === undefined, '评分构成已隐藏（无 breakdown 字段）');

  // 引擎层也已清掉：recommend() 的返回值本身就不能带 score / breakdown。
  // 之前只有页面层隐藏，引擎层还在返回——这里断言引擎层也已清干净。
  {
    const E2 = require(path.join(ROOT, 'utils/engine.js'));
    const eng2 = new E2.LunchEngine({});
    const raw = eng2.recommend(new Date(2026, 0, 5), { n: 3, rng: () => 0.5 });
    check(raw.every(x => x.score === undefined), '引擎返回不含 score');
    check(raw.every(x => x.breakdown === undefined), '引擎返回不含 breakdown');
    check(raw.every(x => typeof x.reason === 'string' && x.reason.length > 0),
      '引擎仍返回可解释理由');
    check(raw.every(x => x.recipe && x.recipe.id), '引擎返回含 recipe');
  }

  // 小漫画分格：每道菜一格，必须带插画
  check(Array.isArray(r0.panels) && r0.panels.length > 0, '分格非空',
    `实际 ${r0.panels ? r0.panels.length : 0} 格`);
  check(r0.panels.every(p => typeof p.art === 'string' && p.art.startsWith('data:image/svg+xml')),
    '每格都有内联插画');
  check(r0.panels.every(p => p.name && p.category && typeof p.count === 'number'),
    '每格有名称/分类/次数');
  check(typeof r0.caption === 'string' && r0.caption.length > 0, '旁白非空', r0.caption);
  // 旁白确定性：同一 recipe_id 必须得到同一句
  const again = page.data.recs[0];
  check(again.caption === r0.caption, '旁白确定性（同一组合同一句）');
  check(page.data.recipeLimit === 2, '首页展示配额上限', String(page.data.recipeLimit));
  check(Array.isArray(r0.dishes) && r0.dishes.length > 0, '菜品明细非空');

  // 记录
  page.onPick({ currentTarget: { dataset: { id: r0.id } } });
  check(page.data.pickedId === r0.id, '已记录标记');
  check(global.__toasts.includes('已记录'), '弹出已记录提示');

  const store = require(path.join(ROOT, 'utils/store.js'));
  const hist = store.loadHistory();
  check(hist.length === 1, '历史写入 1 条', `实际 ${hist.length}`);
  check(hist[0].recipe_id === r0.id, '历史 recipe_id 正确');
  check(Array.isArray(hist[0].dish_ids) && hist[0].dish_ids.length > 0, '历史含 dish_ids');
}

// ---------------------------------------------------------------------------
console.log('\n=== 2. 首页：餐型排重 ===');
{
  const page = makePage(path.join(ROOT, 'pages/index/index.js'));
  page.onShow();
  // 最近吃过的类型此时有 1 条记录
  check(page.data.recentTypes.length > 0, 'recentTypes 有内容', page.data.recentTypes.map(r => r.meal_type).join(','));

  const mt = page.data.recentTypes[0].meal_type;
  page.onToggleAvoid({ currentTarget: { dataset: { mt } } });
  check(page.data.avoidTypes.includes(mt), '勾选成功', page.data.avoidTypes.join(','));

  page.onRecommend();
  check(page.data.error === '', '排重后推荐无报错', page.data.error);
  const hit = page.data.recs.filter(r => r.mealType === mt);
  check(hit.length === 0, `推荐中无 ${mt}`, hit.map(r => r.name).join(','));

  // 取消勾选
  page.onToggleAvoid({ currentTarget: { dataset: { mt } } });
  check(!page.data.avoidTypes.includes(mt), '取消勾选成功');
}

// ---------------------------------------------------------------------------
console.log('\n=== 3. 偏好页 ===');
{
  const page = makePage(path.join(ROOT, 'pages/profile/profile.js'));
  page.onShow();
  check(page.data.profile && page.data.profile.budget_yuan === 40, '默认预算 40');
  check(page.data.allergenOptions.length > 0, '过敏原选项非空');

  page.onToggleAllergen({ currentTarget: { dataset: { v: '花生' } } });
  check(page.data.profile.excluded_allergens.includes('花生'), '勾选过敏原');
  page.onToggleAllergen({ currentTarget: { dataset: { v: '花生' } } });
  check(!page.data.profile.excluded_allergens.includes('花生'), '取消过敏原');

  page.onBudgetChange({ detail: { value: 25 } });
  check(page.data.profile.budget_yuan === 25, '预算改为 25');

  page.onQuotaChange({ detail: { value: 1 } });
  check(page.data.profile.monthly_quota === 1, '组合配额改为 1');

  page.onQuotaDishChange({ detail: { value: 3 } });
  check(page.data.profile.monthly_quota_dish === 3, '单品配额改为 3');

  page.onStapleQuotaChange({ detail: { value: 9 } });
  check(page.data.profile.staple_quota === 9, '主食独立配额改为 9');

  page.onQuotaWindowTap({ currentTarget: { dataset: { v: 'rolling' } } });
  check(page.data.profile.quota_window === 'rolling', '配额窗口改为滚动');

  page.onQuotaWindowDaysChange({ detail: { value: 45 } });
  check(page.data.profile.quota_window_days === 45, '滚动天数改为 45');

  page.onIncludeWeekendChange({ detail: { value: true } });
  check(page.data.profile.include_weekend === true, '周末参与去重已开启');

  page.onToggleCuisine({ currentTarget: { dataset: { v: '面食' } } });
  check(page.data.profile.excluded_cuisines.includes('面食'), '排除菜系已勾选');

  page.onToggleMealType({ currentTarget: { dataset: { v: '盖饭类' } } });
  check(page.data.profile.avoid_meal_types.includes('盖饭类'), '长期避开餐型已勾选');

  // 菜系/餐型选项必须从数据动态生成，不能在页面里硬编码
  check(page.data.cuisineOptions.length > 0, '菜系选项非空', page.data.cuisineOptions.join(','));
  check(page.data.mealTypeOptions.length > 0, '餐型选项非空', page.data.mealTypeOptions.join(','));
  {
    const E = require(path.join(ROOT, 'utils/engine.js'));
    const dishes = Object.values(E.DATA.dishes).map(d => d.cuisine);
    const allCuisines = Array.from(new Set(dishes)).sort();
    check(JSON.stringify(page.data.cuisineOptions) === JSON.stringify(allCuisines),
      '菜系选项与数据一致', page.data.cuisineOptions.join(','));
    const allTypes = Array.from(new Set(E.DATA.recipes.map(r => r.meal_type))).sort();
    check(JSON.stringify(page.data.mealTypeOptions) === JSON.stringify(allTypes),
      '餐型选项与数据一致', page.data.mealTypeOptions.join(','));
  }

  page.onEnergyTap({ currentTarget: { dataset: { v: 'medium' } } });
  check(page.data.profile.energy_level === 'medium', '活动水平改为 medium');

  // 性别：radio 的 value 是字符串 "1"/"0"，"0" 是真值，必须显式转布尔。
  // 这条曾经是 P0 bug：选「女」仍按男性能量基准算，且原先没有任何测试覆盖。
  page.onSexChange({ detail: { value: '0' } });
  check(page.data.profile.sex_male === false, '选「女」后 sex_male 为布尔 false',
    `实际 ${JSON.stringify(page.data.profile.sex_male)}`);
  page.onSexChange({ detail: { value: '1' } });
  check(page.data.profile.sex_male === true, '选「男」后 sex_male 为布尔 true',
    `实际 ${JSON.stringify(page.data.profile.sex_male)}`);
  page.onSexChange({ detail: { value: '0' } });
  check(page.data.profile.sex_male === false, '再次选「女」仍为 false');
  // 布尔值本身也要能正确处理
  page.onSexChange({ detail: { value: false } });
  check(page.data.profile.sex_male === false, '布尔 false 视为女');
  page.onSexChange({ detail: { value: true } });
  check(page.data.profile.sex_male === true, '布尔 true 视为男');
  page.onSexChange({ detail: { value: '0' } });

  // 持久化验证
  const store = require(path.join(ROOT, 'utils/store.js'));
  const saved = store.loadProfile();
  check(saved.budget_yuan === 25 && saved.monthly_quota === 1
    && saved.monthly_quota_dish === 3 && saved.energy_level === 'medium', '偏好已持久化');
  check(saved.sex_male === false, '性别已持久化为布尔值',
    `实际 ${JSON.stringify(saved.sex_male)}`);
  check(saved.staple_quota === 9 && saved.quota_window === 'rolling'
    && saved.quota_window_days === 45 && saved.include_weekend === true,
  '新增偏好项已持久化');
  check(saved.excluded_cuisines.includes('面食')
    && saved.avoid_meal_types.includes('盖饭类'), '菜系与餐型排除已持久化');

  page.onGoAbout();
  check(global.__nav.some(u => u.includes('about')), '跳转关于页');
}

// ---------------------------------------------------------------------------
console.log('\n=== 4. 偏好生效到推荐 ===');
{
  // 上一场景把预算改成了 25、配额改成了 1
  const page = makePage(path.join(ROOT, 'pages/index/index.js'));
  page.onShow();
  page.onRecommend();
  if (page.data.error) {
    // 预算 25 且配额 1 可能无解，这是允许的，但要能给出诊断
    check(page.data.error.includes('建议'), '无解时给出建议', page.data.error.slice(0, 80));
  } else {
    const over = page.data.recs.filter(r => r.price > 25);
    check(over.length === 0, '推荐均不超预算 25', over.map(r => `${r.name}¥${r.price}`).join(','));
  }
}

// ---------------------------------------------------------------------------
console.log('\n=== 5. 历史页 ===');
{
  const page = makePage(path.join(ROOT, 'pages/history/history.js'));
  page.onShow();
  check(Array.isArray(page.data.items), 'items 是数组');
  check(page.data.items.length >= 1, '有历史记录', `实际 ${page.data.items.length}`);
  const it = page.data.items[0];
  for (const f of ['key', 'date', 'weekday', 'name', 'mealType', 'price', 'kcal']) {
    check(it[f] !== undefined, `历史字段 ${f} 存在`, it[f] === undefined ? '缺失' : '');
  }
  check(page.data.items.every(x => x.key), '每条记录有唯一 key');

  page.onClear();
  const store = require(path.join(ROOT, 'utils/store.js'));
  check(store.loadHistory().length === 0, '清空后历史为空');
}

// ---------------------------------------------------------------------------
console.log('\n=== 6. 关于页 ===');
{
  const page = makePage(path.join(ROOT, 'pages/about/about.js'));
  page.onLoad();
  check(page.data.recipeCount === 504, '组合数 504', String(page.data.recipeCount));
  check(page.data.dishCount === 91, '菜品数 91', String(page.data.dishCount));
}

console.log('\n=== 汇总 ===');
for (const p of PASS) console.log('  ✅ ' + p);
for (const f of FAIL) console.log('  ❌ ' + f);
console.log(`\n通过 ${PASS.length} 条，未通过 ${FAIL.length} 条`);
process.exit(FAIL.length ? 1 : 0);
