#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""切换小程序 AppID（本地操作，不改版本控制里的 project.config.json）。

用法：
    python3 tools/set_appid.py wx1234567890abcdef
    python3 tools/set_appid.py --show
    python3 tools/set_appid.py --reset        # 恢复测试号

背景：
  `project.config.json` 是 git 跟踪文件，里面只放**测试号** AppID。
  正式 AppID 写在 `project.private.config.json`（已 gitignore），由微信开发者
  工具优先读取 —— 这样正式 AppID 不会进版本控制，也不用为了切 AppID 改 git 文件。

  注意：开发者工具的 private config 优先级更高，但它不覆盖 appid 字段；
  实际生效的是 project.config.json 里的 appid。因此：
  - 切正式 AppID 时同时写两处（private 记录 + 改 config），并提示 git 状态；
  - 用完可以用 --reset 改回测试号，保证公开仓库始终是测试号。
"""
import json
import os
import subprocess
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
CONFIG = os.path.join(ROOT, "project.config.json")
PRIVATE = os.path.join(ROOT, "project.private.config.json")
TEST_APPID = "wx2aff616cf984f45c"


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    """写 JSON。保留原文件是否有末尾换行，避免产生无意义的 git diff。"""
    had_newline = False
    if os.path.exists(path):
        with open(path, "rb") as f:
            had_newline = f.read().endswith(b"\n")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        if had_newline:
            f.write("\n")


def git_appid_state():
    try:
        out = subprocess.run(
            ["git", "diff", "--name-only", "--", "miniprogram/project.config.json"],
            capture_output=True, text=True, cwd=os.path.dirname(ROOT),
        ).stdout.strip()
        return out
    except Exception:
        return ""


def main(argv):
    if not argv:
        print(__doc__)
        return 1

    if argv[0] == "--show":
        cfg = read_json(CONFIG)
        print("project.config.json appid :", cfg.get("appid"))
        if os.path.exists(PRIVATE):
            print("private config 存在        :", PRIVATE)
        print("git 已修改的文件           :", git_appid_state() or "(无)")
        return 0

    if argv[0] == "--reset":
        cfg = read_json(CONFIG)
        cfg["appid"] = TEST_APPID
        write_json(CONFIG, cfg)
        print(f"已恢复测试号 {TEST_APPID}")
        print("提醒：若曾提交过正式 AppID，需 git checkout 还原版本控制里的文件")
        return 0

    appid = argv[0]
    if not appid.startswith("wx") or not (16 < len(appid) < 32):
        print(f"AppID 格式可疑: {appid}", file=sys.stderr)
        return 1

    cfg = read_json(CONFIG)
    old = cfg.get("appid")
    cfg["appid"] = appid
    write_json(CONFIG, cfg)

    priv = {}
    if os.path.exists(PRIVATE):
        priv = read_json(PRIVATE)
    priv["appid"] = appid
    priv.setdefault("description", "本地私有配置")
    write_json(PRIVATE, priv)

    print(f"appid: {old} -> {appid}")
    print(f"private 配置已记录: {PRIVATE}")

    changed = git_appid_state()
    if changed:
        print()
        print("⚠️  project.config.json 已被 git 跟踪，下面这条命令会把它改掉：")
        print("     git diff -- miniprogram/project.config.json")
        print("   提交前请确认不要把正式 AppID 推上去。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
