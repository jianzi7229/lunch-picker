Page({
  data: {
    version: '0.1.0',
    recipeCount: 0,
    dishCount: 0,
  },
  onLoad() {
    const E = require('../../utils/engine.js');
    this.setData({
      recipeCount: E.DATA.recipes.length,
      dishCount: Object.keys(E.DATA.dishes).length,
    });
  },
});
