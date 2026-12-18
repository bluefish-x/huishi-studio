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
        return ""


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


def main():
    mutex = acquire_mutex()
    if mutex is None:
        return 0  # 已有实例在跑
    log("watcher started (pid %d)" % os.getpid())
    pending = {}  # path -> [size, since, mtime]
    dirty = False
    last_move = 0.0

    while True:
        try:
            now = time.time()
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
            time.sleep(1.0)
        except KeyboardInterrupt:
            break
        except Exception as e:
            log("loop error: %r" % (e,))
            time.sleep(2.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
