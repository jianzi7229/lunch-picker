# lunch-picker · 午餐外卖抉择

一个微信小程序：按你的口味、营养、忌口、工作日去重和月度配额，从 91 个菜品 / 504 个组合里挑出今天该吃什么。

## 特点

- **受约束推荐**，不是随机：口味偏好、过敏原、忌口、钠油糖硬红线、热量与蛋白蔬菜主食搭配、周内不重复、组合与单品双月度配额，全部是硬规则。
- **无解就说清楚**：候选耗尽时明确报错并给出可执行诊断，不静默放宽规则。
- **引擎层不暴露评分**：内部打分只用于排序，`recommend()` 返回值不含 `score` / `breakdown`。
- **日漫风 UI**：菜品介绍是小漫画分格，有真实配图的优先用图，没有的回落分类插画。
- **离线优先**：零网络请求，不跳外卖平台，无用户数据外发。

## 目录

| 路径 | 说明 |
|---|---|
| `lunch/engine.py` | Python 参考实现 + 硬规则引擎 |
| `lunch/export_data.py` | 从 Python 导出小程序数据 |
| `lunch/test_engine.py` | Python 引擎测试（68 条断言） |
| `miniprogram/` | 微信小程序本体 |
| `miniprogram/utils/engine.js` | JS 移植版引擎（与 Python 行为一致） |
| `miniprogram/data/` | 数据、分类插画、真实配图映射 |
| `miniprogram/tools/` | 一致性校验与打包前检查脚本 |
| `项目知识库.md` | 决策记录、踩坑清单、验证口径 |
| `CLAUDE.md` | 给 AI 协作者的工程约束 |

## 验证

```bash
python3 lunch/test_engine.py                 # 68/68
python3 miniprogram/tools/make_baseline.py   # 重建 Python 侧基准
node miniprogram/tools/parity.js             # 27/27 JS↔Python 一致性
node miniprogram/tools/check.js              # 65/65 工程结构检查
node miniprogram/tools/smoke.js              # 85/85 页面逻辑冒烟
```

## 打包

需微信开发者工具并开启服务端口（默认 28935）：

```bash
CLI=/Applications/wechatwebdevtools.app/Contents/MacOS/cli
"$CLI" preview --project "$PWD/miniprogram" --qr-format image --qr-output "$PWD/preview-qr.png"
```

## 免责声明

营养值为按《中国食物成分表》条目与常见外卖份量的**人工估算**，非实测值，不用于医疗用途。504 个组合中多数为程序生成的兜底池，实际外卖平台上未必存在。
