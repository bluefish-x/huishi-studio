# -*- coding: utf-8 -*-
"""共享快捷键配置：工作台(8766)与图片库(8775)读写同一份 shortcuts.json。

组合键用规范化字符串表示，例如 "Ctrl+R" / "F5" / "S" / "ArrowLeft" / "+" / "1"。
前端用同一个 match 逻辑（在 HTML 里各有一份简洁实现）判断按键是否命中。
"""

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "shortcuts.json"

# 默认方案 = 当前硬编码的方案。每个动作一个可配置项。
# scope: studio = 工作台；gallery = 图片库看图弹窗。
DEFAULT = {
    "studio": {
        "reload": "F5",          # 刷新工作台（Ctrl+R 作为通用键始终保留，不在此配置）
    },
    "gallery": {
        "search": "/",           # 聚焦搜索框
        "prev": "ArrowLeft",     # 上一张
        "next": "ArrowRight",    # 下一张
        "zoomIn": "+",           # 放大
        "zoomOut": "-",          # 缩小
        "zoomReset": "0",        # 复位缩放（仅放大态）
        "rate1": "1",            # 评分 1
        "rate2": "2",
        "rate3": "3",
        "rate4": "4",
        "rate5": "5",
        "rate0": "0",            # 清除评分（非放大态，与 zoomReset 共用键，按状态分流）
        "favorite": "S",         # 精选
        "rejected": "X",         # 废片
        "raw": "R",              # 原始/未筛选
        "immersive": "F",        # 放大/沉浸模式
        "close": "Escape",       # 退出/关闭
    },
}

# 每个动作给出中文名和说明，供设置界面展示
LABELS = {
    "studio": {
        "reload": ("刷新工作台", "重新加载整个工作台页面"),
    },
    "gallery": {
        "search": ("聚焦搜索", "在图片库聚焦搜索框"),
        "prev": ("上一张", "看图时切换到上一张"),
        "next": ("下一张", "看图时切换到下一张"),
        "zoomIn": ("放大", "看图时放大（滚轮始终可用）"),
        "zoomOut": ("缩小", "看图时缩小"),
        "zoomReset": ("复位缩放", "放大状态下恢复 100%"),
        "rate1": ("评分：瞎眼", "给当前图片评 1 分"),
        "rate2": ("评分：差", "给当前图片评 2 分"),
        "rate3": ("评分：还行", "给当前图片评 3 分"),
        "rate4": ("评分：很好", "给当前图片评 4 分"),
        "rate5": ("评分：完美", "给当前图片评 5 分"),
        "rate0": ("清除评分", "设为未评分（非放大态）"),
        "favorite": ("精选", "切换精选状态"),
        "rejected": ("废片", "标记为废片"),
        "raw": ("原始", "标记为原始/未筛选"),
        "immersive": ("沉浸放大", "切换全屏沉浸模式"),
        "close": ("退出/关闭", "关闭弹窗或退出沉浸"),
    },
}


def _norm(v):
    """规范化组合键字符串：段首字母大写，常见别名统一。空值视为未设置。"""
    s = str(v or "").strip()
    if not s:
        return ""
    alias = {
        "esc": "Escape", "escape": "Escape", "delete": "Delete",
        "del": "Delete", "space": " ", "spacebar": " ", "enter": "Enter",
        "return": "Enter", "ctrl": "Ctrl", "control": "Ctrl",
        "alt": "Alt", "shift": "Shift", "meta": "Meta", "cmd": "Meta",
        "arrowleft": "ArrowLeft", "arrowright": "ArrowRight",
        "arrowup": "ArrowUp", "arrowdown": "ArrowDown",
    }
    parts = [p.strip() for p in s.split("+") if p.strip()]
    out = []
    for p in parts:
        low = p.lower()
        if low in alias:
            out.append(alias[low])
        elif len(p) == 1:
            out.append(p.upper() if p.isalpha() else p)
        else:
            out.append(p[:1].upper() + p[1:])
    return "+".join(out)


def load():
    """读取配置，缺失/损坏时回退默认值，并与默认值合并补全。"""
    cfg = {k: dict(v) for k, v in DEFAULT.items()}
    try:
        if CONFIG_PATH.exists():
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for scope in DEFAULT:
                if isinstance(raw.get(scope), dict):
                    for action, combo in raw[scope].items():
                        if action in cfg[scope]:
                            cfg[scope][action] = _norm(combo)
    except Exception:
        pass
    return cfg


def save(patch):
    """保存配置。patch 形如 {"studio": {...}, "gallery": {...}}，只覆盖已知动作。"""
    cfg = load()
    for scope in DEFAULT:
        if isinstance((patch or {}).get(scope), dict):
            for action, combo in patch[scope].items():
                if action in cfg[scope]:
                    cfg[scope][action] = _norm(combo)
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        return False, repr(e)
    return True, cfg


def reset():
    """恢复默认配置。"""
    try:
        if CONFIG_PATH.exists():
            CONFIG_PATH.unlink()
    except Exception as e:
        return False, repr(e)
    return True, load()


def public():
    """给前端的完整配置 + 标签说明。"""
    cfg = load()
    return {
        "config": cfg,
        "labels": LABELS,
        "defaults": DEFAULT,
    }
