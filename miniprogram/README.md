# 午餐外卖抉择 · 微信小程序（MVP）

纯本地单机版：不发起任何网络请求，数据只存在本机。

## 目录

```
miniprogram/
├── app.js / app.json / app.wxss    全局配置
├── data/lunch-data.js              菜品与组合（由 Python 引擎导出，310 KB）
├── data/illustrations.js           分类小漫画插画（6 张 SVG base64 内联）+ 8 句旁白
├── data/photos.js                  真实菜品图映射（当前为空，缺图时降级为纯文字）
├── utils/engine.js                 规则引擎（移植自 lunch/engine.py）
├── utils/store.js                  本地存储封装
├── pages/
│   ├── index/                      今天吃什么（推荐 + 餐型排重 + 记录 + 小漫画分格）
│   ├── profile/                    我的偏好（忌口/预算/配额/活动水平）
│   ├── history/                    点餐记录
│   └── about/                      关于与数据来源
├── images/dishes/                  真实菜品图目录（当前为空）
└── tools/                          校验脚本（不打包进小程序）
    ├── make_baseline.py            生成 py-baseline.json（改 Python 引擎后必须重跑）
    ├── build_illustrations.py      生成分类插画
    └── build_photos.py             扫描 images/dishes 生成 photos.js

项目级文档：`../CLAUDE.md`（长期规则）、`../项目知识库.md`（事实清单与现存问题）。
```

## AppID

`wx2aff616cf984f45c`（小程序测试号），已写入 `project.config.json`。

## 怎么预览

```bash
CLI=/Applications/wechatwebdevtools.app/Contents/MacOS/cli
"$CLI" preview --project "$PWD" --qr-format image --qr-output "$PWD/preview-qr.png"
```

⚠️ `--qr-output` **必须写在项目目录内**，写到项目外会报
`local path is invalid or not allowed (code 10)`。

二维码有效期有限，过期后重跑上面的命令即可。

⚠️ 打包前先删掉上一次的二维码，否则它会被一起打进包体（实测 38.9 → 85.2 KB）：

```bash
rm -f preview-qr.png preview-info.json
```

## 怎么打开

1. 微信开发者工具 → 导入项目
2. 目录选本文件夹
3. 即可预览

前提：开发者工具「设置→安全设置」已开启服务端口（当前 28935）。

## 已实现的规则

对应你确认的 5 项决策：

| 决策 | 实现 |
|---|---|
| 微信小程序 | 工具类，无需版号，个人主体可做 |
| 周末不参与去重 | `include_weekend=false`，仅周一至周五参与周级去重 |
| 组合与单品都算月度配额 | `monthly_quota=2` + `monthly_quota_dish=2`，均硬约束；主食单独 `staple_quota=6` |
| 不接外卖下单跳转 | 零网络请求，代码中无任何平台跳转 API |
| 点餐前选最近吃过的外卖类型排重 | 首页列出近 14 天吃过的类型，勾选后本次避开 |

硬规则不做静默放宽：候选耗尽时抛出诊断（列出全量阻断原因 + 处置建议），不随机兜底。

## 验证

三份结果都落盘，可复现：

| 脚本 | 内容 | 结果 |
|---|---|---|
| `node tools/parity.js` | JS 引擎与 Python 引擎行为一致性（不再比对分数值） | **27/27** |
| `node tools/check.js` | 工程结构、require 路径、事件函数、WXML 标签、零网络、零跳转、体积、数据格式 | **65/65** |
| `node tools/smoke.js` | 页面逻辑运行时冒烟（wx mock） | **85/85** |

Python 侧原始测试（`../lunch/test_engine.py`）：**68/68**。

### 一致性验证为什么重要

Python 的 68 条断言是在 Python 引擎上跑的。移植到 JS 后如果行为不一致，那些结论就失效了。`parity.js` 用同一批输入对比两端：

- 数据：菜品 91、组合 504、热量总和 318655、价格总和 15805 —— 完全一致
- 候选池：4 个场景下合格候选数完全一致（204 / 228 / 97 / 204）
- 推荐：去随机扰动后推荐的组合 ID 完全一致
- 分数：最大差异 3.33e-7，属浮点舍入噪声

另外 JS 侧独立跑了连续 30 个工作日的零违规断言（T01/T02/T03/T04/T05/T06/T07/T09/T13/T14）。

### 重新生成数据

改 Python 引擎的菜品/组合后必须重跑，否则小程序用的是旧数据：

```bash
cd .. && python3 lunch/export_data.py
# 已导出 91 菜品 / 504 组合 -> .../miniprogram/data/lunch-data.js
```

改完引擎逻辑后还要重建基准并重跑 `node tools/parity.js`，确认 JS 与 Python 仍然一致：

```bash
python3 tools/make_baseline.py   # 重建 py-baseline.json（Node 无法直接 spawn python3）
node tools/parity.js
```

`make_baseline.py` 与 `parity.js` 的场景配置必须一一对应（改一处必须同时改另一处）。

### ⚠️ 数据文件必须是 `.js`，不能是 `.json`

实测踩坑：`.json` 文件**不会被 `cli preview` 打进包体**。三个证据：

1. A/B 测试：有该文件与移走该文件，包体同为 **38.9 KB**
2. 故意把 JSON 改成 `{ broken json`，编译**仍然通过**不报错
3. `packOptions.include` 显式声明该文件，包体仍不变

改成 `module.exports = {...}` 的 `.js` 模块后，包体 **313.5 KB**，数据确认入包。
`tools/check.js` 已加断言：必须存在 `lunch-data.js`，且不得存在 `lunch-data.json`。

## 数据说明

- 91 个菜品、504 个组合（144 手工设计 + 360 程序生成）
- **营养值为按《中国食物成分表》条目与常见外卖份量的人工估算，非实测值**
- 营养规则依据《中国居民膳食指南（2022）》平衡膳食八准则
- 程序生成的组合打 `程序生成` 标记并固定扣分 0.06，手工组合优先推荐

## 已知局限

- 程序生成的组合在菜品搭配的真实度上不如手工设计（如「白切鸡胸 + 蒸土豆 + 拍黄瓜」外卖平台上未必存在），仅作兜底池
- 组合以「主食 + 蛋白 + 蔬菜」三件套为主，汤、奶、水果覆盖较少
- 营养数据为估算，不用于医疗或疾病管理用途
- **已通过真实打包**：`cli preview` 成功，包体 901.2 KB / 922853 字节（appid `wx2aff616cf984f45c`），含 10 张真实菜品配图
- 真机表现仍需扫码确认——打包成功不等于界面渲染正确
- 引擎仍支持但**界面没有入口**的偏好项：两个 strict 开关（`strict_weekday_dedup` / `strict_dish_quota`）

## 后续

- 主体、类目、隐私政策确认后提交审核
- 若要接广告（流量主），需补信息标识页与广告位规范
- 暂不接外卖下单跳转；后续接入需单独处理开放平台资质与位置权限
