# -*- coding: utf-8 -*-
"""自动按 月/日 归档 output 里的图片。

规则：
  output/YYYY-MM/YYYY-MM-DD/<原文件名>
- 只处理还没在日期目录里的图片；不动 一年前/、索引/、selected/、exports/、rejected/。
- 根目录当前已有的图片也会被归档（这就是“现在 output 里的图片”）。
- 移动后自动重建索引（保留评分/标签/状态，按 sha256 继承）。
- 单实例运行（Windows 命名互斥量），可以被 ComfyUI 自定义节点在启动时拉起。
"""

import ctypes
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTPUT = Path(r"D:\AI\ComfyUI\ComfyUI\output")
INDEX_SCRIPT = HERE / "index_output.py"
LOG = HERE / "auto_date.log"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
SKIP_TOP = {"索引", "一年前", "selected", "exports", "rejected", "导出", "archive"}
MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STABLE_SECONDS = 1.5
REINDEX_DELAY = 5.0
POLL_INTERVAL = 2.0  # 每秒 rglob 整棵 output 树偏重；放宽到 2 秒，仍 > STABLE_SECONDS


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def acquire_mutex():
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        h = kernel32.CreateMutexW(None, False, "Local\\HuishiAutoDateFolders")
        if not h:
            return None
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return None
        return h
    except Exception:
        # 异常必须返回 None：main() 只判断 is None，返回 "" 会让单实例保护失效
        return None


def is_organized(parts):
    return len(parts) >= 3 and bool(MONTH_RE.match(parts[0])) and bool(DAY_RE.match(parts[1]))


def candidates():
    try:
        items = list(OUTPUT.rglob("*"))
    except Exception:
        return []
    out = []
    for p in items:
        try:
            if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
                continue
            parts = p.relative_to(OUTPUT).parts
        except Exception:
            continue
        if not parts or parts[0] in SKIP_TOP:
            continue
        if is_organized(parts):
            continue
        out.append(p)
    return out


def target_for(p):
    try:
        dt = datetime.fromtimestamp(p.stat().st_mtime)
    except Exception:
        dt = datetime.now()
    target_dir = OUTPUT / dt.strftime("%Y-%m") / dt.strftime("%Y-%m-%d")
    name = p.name
    target = target_dir / name
    if target.exists():
        stem, suffix = p.stem, p.suffix
        i = 1
        while True:
            cand = target_dir / ("%s_%d%s" % (stem, i, suffix))
            if not cand.exists():
                target = cand
                break
            i += 1
    return target


def run_reindex():
    try:
        subprocess.run(
            [sys.executable, str(INDEX_SCRIPT), "--output", str(OUTPUT)],
            cwd=str(HERE), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=900,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        log("index rebuilt")
    except Exception as e:
        log("reindex failed: %r" % (e,))


# ---------- 防重名：给 ComfyUI 的 SaveImage 计数器留“锚点” ----------
# 背景：归档器把 output 根目录的图移走后，ComfyUI 下一次 SaveImage 又从 _00001_ 开始；
# 历史/资产面板里的多个任务会指向同一个逻辑文件名（实际文件在日期目录里被改名成 __1/__2），
# 导致资产视角三张不同的图都显示成同一张。
# 做法：移动文件时在 output 根目录留一个 0 字节的 <前缀>_<计数>_.anchor 文件
# （隐藏属性；不是图片，图片库/日期归档器都会忽略）。ComfyUI 的
# get_save_image_path() 用 os.listdir 扫描 output 根目录匹配前缀计数，看到 anchor 后
# 下一次会自动递增计数，历史里的文件名就唯一了；文件仍然照常进日期文件夹。
ANCHOR_EXT = ".anchor"
NAME_RE = re.compile(r"^(.*)_(\d{5,})_")
TS_PREFIX_RE = re.compile(r"20\d{12}")


def parse_prefix_counter(name):
    """从 Anima_00001_.png / Anima_00001__1.png / xxx.anchor 解析出 (前缀, 计数)。"""
    m = NAME_RE.match(name)
    if not m:
        return None
    try:
        return m.group(1), int(m.group(2))
    except Exception:
        return None


def _set_hidden(path):
    try:
        if os.name == "nt":
            ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02)
    except Exception:
        pass


def anchor_name(prefix, counter):
    return "%s_%05d_%s" % (prefix, counter, ANCHOR_EXT)


def ensure_anchor(name):
    """为刚移走的图留 anchor；静态前缀只保留最高计数，时间戳前缀保留短时。"""
    parsed = parse_prefix_counter(name)
    if not parsed:
        return
    prefix, counter = parsed
    try:
        anchor = OUTPUT / anchor_name(prefix, counter)
        if not anchor.exists():
            anchor.write_bytes(b"")
            _set_hidden(anchor)
        # 静态文件名（如 Anima、HUISHI_R...）：清理同前缀更小的 anchor，只留最高
        if not TS_PREFIX_RE.search(prefix):
            for fn in os.listdir(OUTPUT):
                if not fn.endswith(ANCHOR_EXT):
                    continue
                pa = parse_prefix_counter(fn)
                if pa and pa[0] == prefix and pa[1] < counter:
                    try:
                        os.unlink(OUTPUT / fn)
                    except Exception:
                        pass
    except Exception as e:
        log("anchor failed %s: %r" % (name, e))


def seed_anchors():
    """启动时：按日期目录里已有图片补 anchor，避免下一次同前缀又从 00001 开始。"""
    max_by_prefix = {}
    try:
        for p in OUTPUT.rglob("*"):
            try:
                if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
                    continue
                parts = p.relative_to(OUTPUT).parts
            except Exception:
                continue
            if not parts or parts[0] in SKIP_TOP or not is_organized(parts):
                continue
            parsed = parse_prefix_counter(p.name)
            if not parsed:
                continue
            prefix, counter = parsed
            if TS_PREFIX_RE.search(prefix):
                continue  # 时间戳前缀每次不同，不需要补
            if counter > max_by_prefix.get(prefix, 0):
                max_by_prefix[prefix] = counter
    except Exception as e:
        log("seed scan failed: %r" % (e,))
    n = 0
    for prefix, counter in max_by_prefix.items():
        try:
            anchor = OUTPUT / anchor_name(prefix, counter)
            if not anchor.exists():
                anchor.write_bytes(b"")
                _set_hidden(anchor)
                n += 1
        except Exception:
            pass
    if n:
        log("seeded %d counter anchors (avoid SaveImage filename reuse)" % n)
    return n


def cleanup_anchors(max_age=6 * 3600):
    """清掉时间戳前缀的旧 anchor（它们只用于同一轮里两个 SaveImage 防撞）；静态前缀保留。"""
    removed = 0
    try:
        now = time.time()
        for fn in os.listdir(OUTPUT):
            if not fn.endswith(ANCHOR_EXT):
                continue
            parsed = parse_prefix_counter(fn)
            if not parsed or not TS_PREFIX_RE.search(parsed[0]):
                continue
            try:
                p = OUTPUT / fn
                if now - p.stat().st_mtime > max_age:
                    p.unlink()
                    removed += 1
            except Exception:
                pass
    except Exception:
        pass
    if removed:
        log("cleaned %d old timestamp anchors" % removed)
    return removed


def main():
    mutex = acquire_mutex()
    if mutex is None:
        return 0  # 已有实例在跑
    log("watcher started (pid %d)" % os.getpid())
    seed_anchors()
    cleanup_anchors()
    pending = {}  # path -> [size, since, mtime]
    dirty = False
    last_move = 0.0
    last_cleanup = time.time()

    while True:
        try:
            now = time.time()
            if now - last_cleanup > 600:
                last_cleanup = now
                cleanup_anchors()
            cands = candidates()
            cand_set = set(cands)
            for p in list(pending.keys()):
                if p not in cand_set:
                    pending.pop(p, None)
            moved_any = False
            for p in cands:
                try:
                    st = p.stat()
                except Exception:
                    pending.pop(p, None)
                    continue
                size, mtime = st.st_size, st.st_mtime
                prev = pending.get(p)
                if prev is None or prev[0] != size:
                    pending[p] = [size, now, mtime]
                    continue
                if now - prev[1] < STABLE_SECONDS or now - mtime < 0.8:
                    continue
                if size <= 0:
                    continue
                try:
                    target = target_for(p)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    ensure_anchor(p.name)  # 先留计数锚点，再移动；防止 ComfyUI 下次重名
                    shutil.move(str(p), str(target))
                    pending.pop(p, None)
                    moved_any = True
                    last_move = now
                    log("moved %s -> %s" % (p.relative_to(OUTPUT).as_posix(), target.relative_to(OUTPUT).as_posix()))
                except Exception as e:
                    log("move failed %s: %r" % (p.name, e))
            if moved_any:
                dirty = True
                last_move = now
            if dirty and (now - last_move) >= REINDEX_DELAY and not pending:
                dirty = False
                run_reindex()
            time.sleep(POLL_INTERVAL)
        except KeyboardInterrupt:
            break
        except Exception as e:
            log("loop error: %r" % (e,))
            time.sleep(2.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
