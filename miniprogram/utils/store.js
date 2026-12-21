/**
 * 本地存储封装。
 *
 * 全部数据存在本机 wx.setStorageSync，不发起任何网络请求。
 * 存储内容：用户偏好（忌口/预算/配额）、点餐历史。
 * 不采集设备信息、不上传任何数据。
 */

const K_PROFILE = 'lunch.profile.v1';
const K_HISTORY = 'lunch.history.v1';

function defaultProfile() {
  return {
    excluded_allergens: [],
    excluded_tags: [],
    excluded_cuisines: [],
    budget_yuan: 40,
    energy_level: 'low',
    sex_male: true,
    include_weekend: false,
    monthly_quota: 2,
    monthly_quota_dish: 2,
    staple_quota: 6,
    quota_window: 'month',
    quota_window_days: 30,
    strict_weekday_dedup: true,
    strict_dish_quota: true,
    avoid_meal_types: [],
  };
}

function loadProfile() {
  try {
    const v = wx.getStorageSync(K_PROFILE);
    if (v && typeof v === 'object') return Object.assign(defaultProfile(), v);
  } catch (e) { /* 读取失败按默认值处理 */ }
  return defaultProfile();
}

function saveProfile(profile) {
  try {
    wx.setStorageSync(K_PROFILE, profile);
    return true;
  } catch (e) {
    wx.showToast({ title: '保存失败', icon: 'none' });
    return false;
  }
}

function loadHistory() {
  try {
    const v = wx.getStorageSync(K_HISTORY);
    if (Array.isArray(v)) return v;
  } catch (e) { /* ignore */ }
  return [];
}

function saveHistory(history) {
  try {
    wx.setStorageSync(K_HISTORY, history);
    return true;
  } catch (e) {
    wx.showToast({ title: '保存失败', icon: 'none' });
    return false;
  }
}

function clearHistory() {
  try {
    wx.removeStorageSync(K_HISTORY);
    return true;
  } catch (e) { return false; }
}

/**
 * 清空全部偏好设置，恢复默认值。
 * 隐私保护指引里承诺用户可删除全部偏好数据，这个入口就是承诺的落点。
 */
function clearProfile() {
  try {
    wx.removeStorageSync(K_PROFILE);
    return true;
  } catch (e) { return false; }
}

module.exports = {
  defaultProfile,
  loadProfile,
  saveProfile,
  loadHistory,
  saveHistory,
  clearHistory,
  clearProfile,
};
