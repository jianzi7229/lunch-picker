const E = require('../../utils/engine.js');
const store = require('../../utils/store.js');

const WEEKDAY = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

Page({
  data: {
    items: [],
    monthCount: 0,
    uniqueCount: 0,
  },

  onShow() {
    this.load();
  },

  load() {
    const history = store.loadHistory();
    const byId = {};
    for (const r of E.DATA.recipes) byId[r.id] = r;

    const items = history.slice().reverse().map(h => {
      const r = byId[h.recipe_id];
      return {
        key: h.date + ':' + h.recipe_id,
        date: h.date,
        weekday: WEEKDAY[(h.weekday - 1 + 7) % 7],
        isWeekend: (h.weekday - 1) >= 5,
        name: r ? r.name : h.recipe_id,
        mealType: h.meal_type || (r ? r.meal_type : ''),
        price: r ? r.price_yuan : 0,
        kcal: r ? Math.round(r.nutrition.kcal) : 0,
      };
    });

    const now = new Date();
    const ym = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
    const thisMonth = history.filter(h => h.date.startsWith(ym));

    this.setData({
      items,
      monthCount: thisMonth.length,
      uniqueCount: new Set(thisMonth.map(h => h.recipe_id)).size,
    });
  },

  onClear() {
    wx.showModal({
      title: '清空记录',
      content: '会删除全部点餐记录，配额与去重会重新开始计算。此操作不可恢复。',
      confirmText: '清空',
      confirmColor: '#e53e3e',
      success: (res) => {
        if (!res.confirm) return;
        store.clearHistory();
        this.load();
        wx.showToast({ title: '已清空', icon: 'success' });
      },
    });
  },
});
