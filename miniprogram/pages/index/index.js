const E = require('../../utils/engine.js');
const store = require('../../utils/store.js');
const ART = require('../../data/illustrations.js');
// 真实菜品配图（images/dishes/ -> data/photos.js）。缺图时为空串，降级为分类插画。
const PHOTOS = E.PHOTOS || {};

const WEEKDAY = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

Page({
  data: {
    dateStr: '',
    weekdayStr: '',
    isWeekend: false,
    includeWeekend: false,
    recentTypes: [],
    avoidTypes: [],
    recs: [],
    error: '',
    loading: false,
    pickedId: '',
  },

  onShow() {
    this.refresh();
  },

  refresh() {
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const wd = E.weekdayMon0(today);
    const eng = this._buildEngine();
    const recent = eng.recentMealTypes(today, 6, 14);
    const p = eng.profile;

    this.setData({
      dateStr: E.toDateStr(today),
      weekdayStr: WEEKDAY[wd],
      isWeekend: wd >= 5,
      recentTypes: recent.map(r => ({
        meal_type: r.meal_type,
        count: r.count,
        last_date: r.last_date,
        name: r.meal_type,
      })),
      recipeLimit: p.monthly_quota,
      // 去重口径随偏好走，首页文案必须跟着变，不能写死
      includeWeekend: !!p.include_weekend,
      avoidTypes: [],
      recs: [],
      error: '',
      pickedId: '',
    });
    this._today = today;
  },

  _buildEngine() {
    const profile = store.loadProfile();
    const eng = new E.LunchEngine(profile);
    eng.loadHistory(store.loadHistory());
    this._eng = eng;
    return eng;
  },

  onToggleAvoid(e) {
    const mt = e.currentTarget.dataset.mt;
    const cur = this.data.avoidTypes.slice();
    const i = cur.indexOf(mt);
    if (i >= 0) cur.splice(i, 1); else cur.push(mt);
    this.setData({ avoidTypes: cur });
  },

  onRecommend() {
    const eng = this._buildEngine();
    const today = this._today || new Date();
    this.setData({ loading: true, error: '' });

    try {
      const recs = eng.recommend(today, {
        n: 3,
        avoidMealTypes: this.data.avoidTypes,
      });
      this.setData({
        recs: recs.map(r => this._formatRec(r, eng, today)),
        loading: false,
        pickedId: '',
      });
    } catch (err) {
      this.setData({
        recs: [],
        error: err && err.diagnostic ? err.diagnostic : String(err),
        loading: false,
      });
    }
  },

  _formatRec(rec, eng, day) {
    const r = rec.recipe;
    const usage = eng.explainUsage(r, day);
    const nu = r.nutrition;
    // 小漫画分格：每道菜一格。
    // 优先用该菜品的真实配图（PHOTOS），没有真实图才回落到分类插画（ART）。
    // 两者性质不同，不能混为一谈：真实图是这道菜，分类图只是"蔬菜类"这种泛化图示。
    const panels = usage.dishes.map(d => ({
      id: d.id,
      name: d.name,
      category: d.category,
      count: d.count,
      limit: d.limit,
      photo: PHOTOS[d.id] || '',
      art: ART.art[d.category] || '',
    }));

    // 旁白按 recipe_id 确定性选取（不用随机，保证测试可复现）
    const captionIdx = r.id.split('').reduce((a, c) => a + c.charCodeAt(0), 0)
      % ART.captions.length;

    return {
      id: r.id,
      name: r.name,
      mealType: r.meal_type,
      panels,
      caption: ART.captions[captionIdx],
      price: r.price_yuan,
      generated: r.generated,
      kcal: Math.round(nu.kcal),
      protein: Math.round(nu.protein_g),
      fat: Math.round(nu.fat_g),
      carb: Math.round(nu.carb_g),
      sodium: Math.round(nu.sodium_mg),
      veg: Math.round(nu.veg_g),
      reason: rec.reason,
      recipeCount: usage.recipeCount,
      recipeLimit: usage.recipeLimit,
      dishes: panels,
    };
  },

  onPick(e) {
    const id = e.currentTarget.dataset.id;
    const rec = this.data.recs.find(r => r.id === id);
    if (!rec) return;

    const eng = this._eng;
    const today = this._today || new Date();
    const raw = eng.byId[id];
    eng.record(today, { recipe: raw });

    const history = store.loadHistory();
    history.push({
      date: E.toDateStr(today),
      weekday: E.weekdayMon0(today) + 1,
      recipe_id: raw.id,
      dish_ids: raw.items.slice(),
      meal_type: raw.meal_type,
    });
    store.saveHistory(history);

    this.setData({ pickedId: id });
    wx.showToast({ title: '已记录', icon: 'success' });
  },

  onGoProfile() {
    wx.switchTab({ url: '/pages/profile/profile' });
  },
});
