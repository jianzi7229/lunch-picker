const store = require('../../utils/store.js');
const E = require('../../utils/engine.js');

const ALLERGEN_OPTIONS = ['花生', '蛋', '大豆', '小麦/麸质', '鱼', '甲壳类', '芝麻', '奶'];
const TAG_OPTIONS = ['辣', '汤水', '重口'];
const ENERGY_OPTIONS = [
  { value: 'low', label: '久坐为主' },
  { value: 'medium', label: '中等活动量' },
  { value: 'high', label: '体力活动多' },
];

// 配额窗口口径：自然月 / 滚动 N 天
const QUOTA_WINDOW_OPTIONS = [
  { value: 'month', label: '自然月', hint: '每月 1 日重置' },
  { value: 'rolling', label: '滚动天数', hint: '按最近 N 天统计' },
];

/**
 * 菜系与餐型选项从数据里动态取，不在页面里硬编码。
 * 数据变了（比如新增菜系/餐型）选项自动跟着变，不会出现「界面选不到」。
 */
function buildCuisineOptions() {
  const set = new Set();
  for (const k in E.DATA.dishes) set.add(E.DATA.dishes[k].cuisine);
  return Array.from(set).sort();
}

function buildMealTypeOptions() {
  const set = new Set();
  for (const r of E.DATA.recipes) set.add(r.meal_type);
  return Array.from(set).sort();
}

Page({
  data: {
    profile: store.defaultProfile(),
    allergenOptions: ALLERGEN_OPTIONS,
    tagOptions: TAG_OPTIONS,
    energyOptions: ENERGY_OPTIONS,
    cuisineOptions: buildCuisineOptions(),
    mealTypeOptions: buildMealTypeOptions(),
    quotaWindowOptions: QUOTA_WINDOW_OPTIONS,
    budget: 40,
    monthlyQuota: 2,
    monthlyQuotaDish: 2,
    stapleQuota: 6,
    quotaWindowDays: 30,
  },

  onShow() {
    this.load();
  },

  load() {
    const p = store.loadProfile();
    this.setData({
      profile: p,
      budget: p.budget_yuan,
      monthlyQuota: p.monthly_quota,
      monthlyQuotaDish: p.monthly_quota_dish,
      stapleQuota: p.staple_quota,
      quotaWindowDays: p.quota_window_days,
    });
  },

  /**
   * 统一的写回入口。
   * 注意：Object.assign 是浅拷贝，直接 push/splice 数组字段会改动
   * this.data.profile 里的同一个数组引用。这里先深拷贝数组再改。
   */
  _apply(patch) {
    const p = Object.assign({}, this.data.profile, patch);
    p.excluded_allergens = (p.excluded_allergens || []).slice();
    p.excluded_tags = (p.excluded_tags || []).slice();
    p.excluded_cuisines = (p.excluded_cuisines || []).slice();
    p.avoid_meal_types = (p.avoid_meal_types || []).slice();
    this.setData({ profile: p });
    store.saveProfile(p);
    return p;
  },

  /** 数组字段的多选切换：命中则移除，未命中则追加 */
  _toggleArrayField(field, value) {
    const arr = (this.data.profile[field] || []).slice();
    const i = arr.indexOf(value);
    if (i >= 0) arr.splice(i, 1); else arr.push(value);
    const patch = {};
    patch[field] = arr;
    return this._apply(patch);
  },

  onToggleAllergen(e) {
    this._toggleArrayField('excluded_allergens', e.currentTarget.dataset.v);
  },

  onToggleTag(e) {
    this._toggleArrayField('excluded_tags', e.currentTarget.dataset.v);
  },

  onToggleCuisine(e) {
    this._toggleArrayField('excluded_cuisines', e.currentTarget.dataset.v);
  },

  onToggleMealType(e) {
    this._toggleArrayField('avoid_meal_types', e.currentTarget.dataset.v);
  },

  onBudgetChange(e) {
    const v = Number(e.detail.value);
    this.setData({ budget: v });
    this._apply({ budget_yuan: v });
  },

  onQuotaChange(e) {
    const v = Number(e.detail.value);
    this.setData({ monthlyQuota: v });
    this._apply({ monthly_quota: v });
  },

  onQuotaDishChange(e) {
    const v = Number(e.detail.value);
    this.setData({ monthlyQuotaDish: v });
    this._apply({ monthly_quota_dish: v });
  },

  onStapleQuotaChange(e) {
    const v = Number(e.detail.value);
    this.setData({ stapleQuota: v });
    this._apply({ staple_quota: v });
  },

  onQuotaWindowDaysChange(e) {
    const v = Number(e.detail.value);
    this.setData({ quotaWindowDays: v });
    this._apply({ quota_window_days: v });
  },

  onEnergyTap(e) {
    this._apply({ energy_level: e.currentTarget.dataset.v });
  },

  onQuotaWindowTap(e) {
    this._apply({ quota_window: e.currentTarget.dataset.v });
  },

  onSexChange(e) {
    // radio 的 value 在 wxml 里写的是字符串 "1"/"0"。
    // 直接赋值会把 "0" 当成真值，导致选「女」仍按男性能量基准计算。
    // 这里显式转成布尔：只有明确等于 "1" / "true" / 1 才算男性。
    const raw = e.detail.value;
    const male = raw === true || raw === 1 || raw === '1' || raw === 'true';
    this._apply({ sex_male: male });
  },

  // switch 的 e.detail.value 本身就是布尔，直接用
  onIncludeWeekendChange(e) {
    this._apply({ include_weekend: !!e.detail.value });
  },

  onGoAbout() {
    wx.navigateTo({ url: '/pages/about/about' });
  },

  /**
   * 重置全部偏好为默认值。
   * 隐私保护指引承诺用户可删除全部偏好数据，这个入口就是承诺的落点。
   */
  onResetProfile() {
    wx.showModal({
      title: '重置偏好',
      content: '会将全部偏好恢复为默认值（预算 40 元、每月每组合 2 次、每菜品 2 次、主食 6 次等）。你的点餐记录不受影响。此操作不可恢复。',
      confirmText: '重置',
      confirmColor: '#e53e3e',
      success: (res) => {
        if (!res.confirm) return;
        store.clearProfile();
        this.load();
        wx.showToast({ title: '已重置', icon: 'success' });
      },
    });
  },
});
