# -*- coding: utf-8 -*-
"""绘世图片库：本地 HTTP 画廊，读取 output\\索引\\index.sqlite。

用法：
  python gallery_server.py            # http://127.0.0.1:8765
  python gallery_server.py --open     # 启动并打开浏览器（已在运行则只打开浏览器）
"""

import argparse
import base64
import io
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import weakref
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageOps

import local_auth as la

# 共享快捷键配置模块在 auto_director/，两个服务读写同一份 shortcuts.json
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT / "auto_director") not in sys.path:
    sys.path.insert(0, str(_ROOT / "auto_director"))
import shortcuts as scuts  # noqa: E402

HERE = Path(__file__).resolve().parent
OUTPUT = Path(r"D:\AI\ComfyUI\ComfyUI\output")
INDEX_DIR = OUTPUT / "索引"
DB = INDEX_DIR / "index.sqlite"
THUMBS = INDEX_DIR / "thumbs"
HTML = HERE / "gallery.html"
INDEX_SCRIPT = HERE / "index_output.py"
STATUSES = ["raw", "selected", "rejected", "exported", "archive"]
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

# 重绘队列：图片库写、工作台读，两张服务共用 index.sqlite（阶段 5）
REDRAW_QUEUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS redraw_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    image_id INTEGER DEFAULT 0,
    image_path TEXT DEFAULT '',
    image_name TEXT DEFAULT '',
    source_prompt TEXT DEFAULT '',
    source_negative TEXT DEFAULT '',
    zh_prompt TEXT DEFAULT '',
    target TEXT DEFAULT 'krea2',
    new_prompt TEXT DEFAULT '',
    new_negative TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    run_id INTEGER DEFAULT 0,
    note TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_redraw_queue_status ON redraw_queue(status);
"""

# 超分队列：图片库写、工作台读（与 redraw_queue 同库同 OUTPUT 根）
UPSCALE_QUEUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS upscale_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    image_id INTEGER DEFAULT 0,
    image_path TEXT DEFAULT '',
    image_name TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    run_id INTEGER DEFAULT 0,
    note TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_upscale_queue_status ON upscale_queue(status);
"""

# ---------- 切图工具（左右两半 + 原图，三张一起放进一个文件夹） ----------
SPLIT_ROOT = HERE / "切图结果"
SPLIT_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
SPLIT_EXTS_DESC = "PNG / JPG / JPEG / WebP / BMP"
SPLIT_MAX_BYTES = 200 * 1024 * 1024
# /api/split 允许读取的目录（防任意本地文件读取）。需要别的目录时设 HUISHI_SPLIT_ROOTS
SPLIT_ALLOWED_ROOTS = [OUTPUT, SPLIT_ROOT, Path.home()] + la.env_roots("HUISHI_SPLIT_ROOTS")
LIST_FIELDS = ["id", "path", "name", "folder", "size", "mtime", "width", "height", "model", "loras",
               "lora_names", "project", "character", "tags", "rating", "status", "note", "has_meta", "seed"]


def db():
    con = sqlite3.connect(str(DB), timeout=10)
    con.row_factory = sqlite3.Row
    try:
        # WAL：索引重建/打分写入与列表查询互不阻塞
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=10000")
        con.executescript(REDRAW_QUEUE_SCHEMA)
        con.executescript(UPSCALE_QUEUE_SCHEMA)
    except Exception:
        pass
    return con


# facets 结果缓存：按「行数 + 最大 id + 最新 updated_at」指纹失效。
# key/value 打包成一条整体替换，避免并发下出现 key 新、value 旧的错配中间态。
_FACETS_CACHE = {}


def row_summary(r):
    d = {k: r[k] for k in LIST_FIELDS}
    try:
        d["loras"] = json.loads(r["loras"] or "[]")
    except Exception:
        d["loras"] = []
    return d


def row_full(r):
    d = {k: r[k] for k in LIST_FIELDS + ["prompt", "negative", "steps", "cfg", "sampler", "scheduler", "denoise", "sha256"]}
    try:
        d["loras"] = json.loads(r["loras"] or "[]")
    except Exception:
        d["loras"] = []
    return d


def escape_like(s):
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def get_image_row(iid):
    con = db()
    try:
        return con.execute("SELECT * FROM images WHERE id = ?", (iid,)).fetchone()
    finally:
        con.close()


def open_folder(path: Path):
    try:
        if os.name == "nt":
            os.startfile(str(path))
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True
    except Exception:
        return False


# ---------- 切图工具 ----------
def _safe_stem(name: str) -> str:
    """从文件名取一个安全的文件夹/文件名主干（保留中文）。"""
    stem = Path(str(name or "image")).stem or "image"
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .")
    return (stem[:60] or "image")


def _split_unique_folder(stem: str) -> Path:
    SPLIT_ROOT.mkdir(parents=True, exist_ok=True)
    base = f"{stem}_切图_{time.strftime('%Y%m%d_%H%M%S')}"
    folder = SPLIT_ROOT / base
    n = 2
    while folder.exists():
        folder = SPLIT_ROOT / f"{base}_{n}"
        n += 1
    return folder


def perform_split(raw: bytes, filename: str) -> dict:
    """把一张图从中间竖切为左右两半，输出到一个新文件夹：
    01_原图左边_<stem>.png  /  02_原图右边_<stem>.png  /  03_原图_<stem>.<ext>
    左右半以 PNG 保存（无重压缩损失）；原图原样复制（字节不变）。
    奇数宽度时左半 = floor(w/2)，右半多 1 像素。
    """
    ext = Path(str(filename)).suffix.lower()
    if ext not in SPLIT_EXTS:
        raise ValueError(f"只支持 {SPLIT_EXTS_DESC} 图片，当前是：{ext or '无扩展名'}")
    if not raw:
        raise ValueError("图片内容为空")
    if len(raw) > SPLIT_MAX_BYTES:
        raise ValueError("图片太大（上限 200MB）")
    stem = _safe_stem(filename)
    folder = _split_unique_folder(stem)
    created = False
    try:
        folder.mkdir(parents=True, exist_ok=False)
        created = True

        # 原图：原样复制（字节级一致）
        orig_name = f"03_原图_{stem}{ext}"
        orig_path = folder / orig_name
        orig_path.write_bytes(raw)

        # 左右半：解码后按中间裁切；不缩放、不重采样、PNG 无损保存
        im = Image.open(io.BytesIO(raw))
        try:
            if getattr(im, "n_frames", 1) > 1:
                im.seek(0)
        except Exception:
            pass
        im = ImageOps.exif_transpose(im)
        if im.mode in ("CMYK", "YCbCr", "HSV", "LAB"):
            im = im.convert("RGB")
        w, h = im.size
        if w < 2:
            raise ValueError("图片宽度不足 2 像素，无法左右切分")
        mid = w // 2
        left = im.crop((0, 0, mid, h))
        right = im.crop((mid, 0, w, h))
        left_name = f"01_原图左边_{stem}.png"
        right_name = f"02_原图右边_{stem}.png"
        left.save(folder / left_name, "PNG")
        right.save(folder / right_name, "PNG")

        def _f(name, label, role, iw, ih):
            p = folder / name
            return {"name": name, "label": label, "role": role, "width": iw, "height": ih, "size": p.stat().st_size}

        files = [
            _f(left_name, "原图左边", "left", left.size[0], left.size[1]),
            _f(right_name, "原图右边", "right", right.size[0], right.size[1]),
            _f(orig_name, "原图", "original", w, h),
        ]
        return {
            "ok": True,
            "folder": str(folder),
            "folder_name": folder.name,
            "source": Path(str(filename)).name,
            "width": w,
            "height": h,
            "left_width": mid,
            "right_width": w - mid,
            "format": ext.lstrip("."),
            "files": files,
            "note": "左右半为 PNG 无损保存；原图原样复制；奇数宽时右半多 1 像素。",
        }
    except Exception:
        if created:
            try:
                shutil.rmtree(folder, ignore_errors=True)
            except Exception:
                pass
        raise


def resolve_split_file(folder: str, fname: str):
    """把 (folder, file) 限定在 SPLIT_ROOT 内，返回安全路径或 None。"""
    folder = str(folder or "")
    fname = str(fname or "")
    if (not folder or not fname or folder in (".", "..") or fname in (".", "..")
            or "/" in folder or "\\" in folder or "/" in fname or "\\" in fname):
        return None
    root = SPLIT_ROOT.resolve()
    target = (root / folder / fname).resolve()
    try:
        target.relative_to(root)
    except Exception:
        return None
    return target


def resolve_split_folder(folder: str):
    folder = str(folder or "")
    if not folder or folder in (".", "..") or "/" in folder or "\\" in folder:
        return None
    root = SPLIT_ROOT.resolve()
    target = (root / folder).resolve()
    try:
        target.relative_to(root)
    except Exception:
        return None
    return target if target.is_dir() else None


def make_thumb(src: Path, dst: Path):
    try:
        im = Image.open(src)
        try:
            im.seek(0)
        except Exception:
            pass
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (20, 22, 28))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        im.thumbnail((420, 420), Image.LANCZOS)
        dst.parent.mkdir(parents=True, exist_ok=True)
        # 先写临时文件再原子替换：并发请求或中途失败都不会让浏览器读到半张图
        tmp = dst.with_name(dst.stem + ".%d.tmp" % threading.get_ident())
        try:
            im.save(tmp, "JPEG", quality=82, optimize=True)
            os.replace(tmp, dst)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except Exception:
                    pass
        return True
    except Exception:
        return False


# 缩略图按 id 加锁：同一张图被多个请求同时命中时只生成一次。
# 用弱引用字典：锁只在 with 期间被强引用，用完即回收，避免按 id 永久累积（图片上万后内存泄漏）。
_THUMB_LOCKS = weakref.WeakValueDictionary()
_THUMB_LOCKS_GUARD = threading.Lock()


def _thumb_lock(iid):
    with _THUMB_LOCKS_GUARD:
        lk = _THUMB_LOCKS.get(iid)
        if lk is None:
            lk = _THUMB_LOCKS[iid] = threading.Lock()
        return lk


class Handler(BaseHTTPRequestHandler):
    server_version = "ComfyGallery/1.0"

    def log_message(self, fmt, *args):
        pass

    # ---------- helpers ----------
    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path: Path, ctype=None, cache=True):
        """发送文件：分块流式 + Range + 基于 mtime/size 的 ETag 协商缓存。

        旧实现有两个问题：一是整文件读进内存（200MB 切图会炸内存），二是
        `max-age=604800` 但 URL 里没有版本号——图片被重新生成或归档移动后，
        浏览器七天内一直显示旧图。现在改成 no-cache + ETag：内容变了 ETag 就变，
        浏览器会重新拉；没变则回 304 不传正文，既不占带宽也不会显示旧图。
        """
        try:
            st = path.stat()
        except Exception:
            self.send_error(404)
            return
        ctype = ctype or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        size = st.st_size
        etag = '"%x-%x"' % (st.st_mtime_ns, size)

        if cache:
            inm = self.headers.get("If-None-Match", "") or ""
            if etag in [x.strip() for x in inm.split(",")]:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return

        start, end, partial = 0, size - 1, False
        rng = self.headers.get("Range", "") or ""
        if rng.startswith("bytes=") and size > 0:
            try:
                spec = rng[6:].split(",")[0].strip()
                a, _, b = spec.partition("-")
                if a:
                    start = int(a)
                    end = int(b) if b else size - 1
                else:
                    start = max(0, size - int(b))
                    end = size - 1
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.end_headers()
                    return
                end = min(end, size - 1)
                partial = True
            except Exception:
                start, end, partial = 0, size - 1, False

        length = 0 if size == 0 else end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        if cache:
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
        else:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if length <= 0:
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(262144, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass  # 浏览器中途取消（切页/关标签），正常现象
        except Exception:
            pass

    def read_json(self):
        try:
            ln = int(self.headers.get("Content-Length", 0))
            if ln > 32 * 1024 * 1024:  # 请求体硬上限
                return {}
            body = self.rfile.read(ln) if ln else b""
            return json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            return {}

    def send_html(self, path: Path):
        """返回页面 HTML，并把一次性 token 注入 <head>，让页面里的 fetch 自动带上。"""
        try:
            data = la.inject_html(path.read_bytes())
        except Exception:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # ---------- GET ----------
    def do_GET(self):
        ok, why = la.check(self, write=False)
        if not ok:
            self.send_json({"ok": False, "error": "forbidden: %s" % why}, 403)
            return
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path
        try:
            if path == "/" or path == "/index.html":
                self.send_html(HTML)
            elif path == "/ui.css":
                self.send_file(HERE.parent / "huishi-ui.css", "text/css; charset=utf-8", cache=True)
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            elif path == "/api/ping":
                # 轻量健康检查：不做任何查询，供 gallery_app.server_ready() 用
                self.send_json({"ok": True})
            elif path == "/api/shortcuts":
                self.send_json({"ok": True, **scuts.public()})
            elif path == "/api/facets":
                self.api_facets()
            elif path == "/api/images":
                self.api_images(q)
            elif path == "/api/image":
                self.api_image(q)
            elif path in ("/media", "/thumb"):
                self.api_media(q, thumb=(path == "/thumb"))
            elif path == "/split-media":
                self.api_split_media(q)
            else:
                self.send_error(404)
        except Exception as e:
            try:
                self.send_json({"ok": False, "error": repr(e)}, 500)
            except Exception:
                pass

    def api_facets(self):
        """筛选项统计。

        旧实现把整表所有行读进 Python 再聚合（几万张图时每次几秒，而且
        gallery_app.server_ready() 拿它做健康检查，启动时会连着触发几十次）。
        现在：单值字段走 SQL GROUP BY，多值字段（model/lora/tags）只取这三列做拆分，
        并且整个结果按「行数 + 最大 id + 最新更新时间」指纹缓存，指纹不变直接复用。
        """
        con = db()
        try:
            fp = con.execute("SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(MAX(updated_at),'') FROM images").fetchone()
            fingerprint = (fp[0], fp[1], fp[2])
            cached = _FACETS_CACHE.get("entry")
            if cached and cached[0] == fingerprint:
                self.send_json(cached[1])
                return
            total = fp[0]
            # 单值字段：交给 SQL 聚合
            def group(col, extra=""):
                sql = ("SELECT TRIM(%s) AS v, COUNT(*) AS n FROM images WHERE COALESCE(%s,'') <> ''%s "
                       "GROUP BY TRIM(%s)" % (col, col, extra, col))
                return {r["v"]: r["n"] for r in con.execute(sql) if r["v"]}
            projects = group("project")
            characters = group("character")
            folders = group("folder")
            statuses = group("status")
            rating_stats = {"unrated": 0, "rated": 0, "stars": {str(i): 0 for i in range(1, 6)}}
            for r in con.execute("SELECT COALESCE(rating,0) AS rv, COUNT(*) AS n FROM images GROUP BY COALESCE(rating,0)"):
                rv, n = int(r["rv"] or 0), int(r["n"] or 0)
                if rv > 0:
                    rating_stats["rated"] += n
                    rating_stats["stars"][str(max(1, min(rv, 5)))] += n
                else:
                    rating_stats["unrated"] += n
            # 多值字段：只取这三列，拆分仍需 Python，但传输量小得多
            models, loras, tags = {}, {}, {}
            for r in con.execute("SELECT model, lora_names, tags FROM images "
                                 "WHERE COALESCE(model,'')<>'' OR COALESCE(lora_names,'')<>'' OR COALESCE(tags,'')<>''"):
                for m in [x.strip() for x in (r["model"] or "").split(",") if x.strip()]:
                    models[m] = models.get(m, 0) + 1
                for l in [x for x in (r["lora_names"] or "").split("|") if x]:
                    loras[l] = loras.get(l, 0) + 1
                for t in [x.strip() for x in (r["tags"] or "").replace("，", ",").split(",") if x.strip()]:
                    tags[t] = tags.get(t, 0) + 1
        finally:
            con.close()
        status_order = {s: i for i, s in enumerate(STATUSES)}
        value = {
            "total": total,
            "rating_stats": rating_stats,
            "models": sorted(models.items(), key=lambda kv: (-kv[1], kv[0])),
            "loras": sorted(loras.items(), key=lambda kv: (-kv[1], kv[0])),
            "projects": sorted(projects.items(), key=lambda kv: (-kv[1], kv[0])),
            "characters": sorted(characters.items(), key=lambda kv: (-kv[1], kv[0])),
            "tags": sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))[:80],
            "folders": sorted(folders.items(), key=lambda kv: (-kv[1], kv[0])),
            "statuses": sorted([(s, statuses.get(s, 0)) for s in statuses], key=lambda kv: status_order.get(kv[0], 99)),
        }
        _FACETS_CACHE["entry"] = (fingerprint, value)  # 一次性整体替换
        self.send_json(value)

    def api_images(self, q):
        def one(k):
            v = q.get(k, [""])
            return (v[0] if v else "").strip()

        where, args = [], []
        kw = one("q")
        if kw:
            like = "%" + escape_like(kw) + "%"
            where.append("(name LIKE ? ESCAPE '\\' OR prompt LIKE ? ESCAPE '\\' OR negative LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\' OR project LIKE ? ESCAPE '\\' OR character LIKE ? ESCAPE '\\' OR note LIKE ? ESCAPE '\\' OR model LIKE ? ESCAPE '\\' OR lora_names LIKE ? ESCAPE '\\')")
            args += [like] * 9
        for key, col in (("model", "model"), ("folder", "folder"), ("project", "project"), ("character", "character"), ("status", "status")):
            v = one(key)
            if not v:
                continue
            if key == "folder" and v == "__root__":
                where.append("folder = ''")
            elif key in ("project", "character") and v == "__none__":
                where.append("COALESCE(" + col + ", '') = ''")
            elif key in ("project", "character") and v == "__has__":
                where.append("COALESCE(" + col + ", '') <> ''")
            elif key == "model":
                where.append("model LIKE ? ESCAPE '\\'")
                args.append("%" + escape_like(v) + "%")
            else:
                where.append(col + " = ?")
                args.append(v)
        tag = one("tag")
        if tag:
            if tag == "__none__":
                where.append("COALESCE(tags, '') = ''")
            elif tag == "__has__":
                where.append("COALESCE(tags, '') <> ''")
            else:
                where.append("tags LIKE ? ESCAPE '\\'")
                args.append("%" + escape_like(tag) + "%")
        lora = one("lora")
        if lora:
            where.append("lora_names LIKE ? ESCAPE '\\'")
            args.append("%|" + escape_like(lora) + "|%")
        # 评分筛选：比较符 + 星数（rating_op / rating_n），兼容旧 min_rating
        rop = one("rating_op")
        rn = one("rating_n")
        if rop in ("unrated", "rated", "eq", "gte", "lte"):
            if rop == "unrated":
                where.append("(rating IS NULL OR rating = 0)")
            elif rop == "rated":
                where.append("rating >= 1")
            else:
                try:
                    n = max(1, min(5, int(rn or 1)))
                    if rop == "eq":
                        where.append("rating = ?")
                    elif rop == "gte":
                        where.append("rating >= ?")
                    else:  # lte：仅已评分的 1~n 星，未评分走 unrated 档
                        where.append("rating BETWEEN 1 AND ?")
                    args.append(n)
                except Exception:
                    pass
        else:
            mr = one("min_rating")
            if mr:
                if mr == "unrated":
                    where.append("(rating IS NULL OR rating = 0)")
                elif mr == "rated":
                    where.append("rating >= 1")
                else:
                    try:
                        where.append("rating >= ?")
                        args.append(int(mr))
                    except Exception:
                        pass
        sort = one("sort") or "new"
        order = {
            "new": "mtime DESC, id DESC",
            "rating": "rating DESC, mtime DESC, id DESC",
            "name": "name COLLATE NOCASE ASC, id DESC",
            "size": "size DESC, id DESC",
            "model": "model ASC, mtime DESC, id DESC",
        }.get(sort, "mtime DESC, id DESC")
        sql = "SELECT " + ",".join(LIST_FIELDS) + " FROM images"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY " + order

        # 分页：limit=0（默认）表示全部，兼容旧行为；前端会传 limit 做分批加载
        try:
            limit = max(0, min(2000, int(one("limit") or 0)))
        except Exception:
            limit = 0
        try:
            offset = max(0, int(one("offset") or 0))
        except Exception:
            offset = 0

        con = db()
        try:
            # total 用 COUNT(*) 单独查，不受 limit 影响，前端据此判断还有没有下一页
            count_sql = "SELECT COUNT(*) FROM images"
            if where:
                count_sql += " WHERE " + " AND ".join(where)
            total = con.execute(count_sql, args).fetchone()[0]
            if limit:
                sql += " LIMIT ? OFFSET ?"
                rows = con.execute(sql, args + [limit, offset]).fetchall()
            else:
                rows = con.execute(sql, args).fetchall()
        finally:
            con.close()
        self.send_json({
            "ok": True, "total": total, "offset": offset, "limit": limit,
            "has_more": bool(limit) and (offset + len(rows)) < total,
            "items": [row_summary(r) for r in rows],
        })

    def api_image(self, q):
        try:
            iid = int(q.get("id", ["0"])[0])
        except Exception:
            self.send_json({"ok": False, "error": "bad id"}, 400); return
        r = get_image_row(iid)
        if not r:
            self.send_json({"ok": False, "error": "not found"}, 404); return
        d = row_full(r)
        # 额外字段
        d["prompt_json"] = r["prompt_json"] or ""
        self.send_json({"ok": True, "item": d})

    def api_media(self, q, thumb=False):
        try:
            iid = int(q.get("id", ["0"])[0])
        except Exception:
            self.send_error(400); return
        r = get_image_row(iid)
        if not r:
            self.send_error(404); return
        src = (OUTPUT / r["path"]).resolve()
        try:
            src.relative_to(OUTPUT.resolve())
        except Exception:
            self.send_error(403); return
        if src.suffix.lower() not in IMAGE_EXTS or not src.exists():
            self.send_error(404); return
        if not thumb:
            self.send_file(src, cache=True)
            return
        THUMBS.mkdir(parents=True, exist_ok=True)
        dst = THUMBS / (str(r["id"]) + ".jpg")
        with _thumb_lock(r["id"]):
            try:
                need = (not dst.exists()) or dst.stat().st_mtime < src.stat().st_mtime
            except Exception:
                need = True
            if need and not make_thumb(src, dst):
                self.send_error(500); return
        self.send_file(dst, "image/jpeg", cache=True)

    # ---------- POST ----------
    def do_POST(self):
        ok, why = la.check(self, write=True)
        if not ok:
            self.send_json({"ok": False, "error": "forbidden: %s" % why}, 403)
            return
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/api/update":
                self.api_update()
            elif u.path == "/api/open_folder":
                self.api_open_folder()
            elif u.path == "/api/reindex":
                self.api_reindex()
            elif u.path == "/api/split":
                self.api_split()
            elif u.path == "/api/open_split_folder":
                self.api_open_split_folder()
            elif u.path == "/api/redraw/add":
                self.api_redraw_add()
            elif u.path == "/api/upscale/add":
                self.api_upscale_add()
            elif u.path == "/api/shortcuts":
                ok, res = scuts.save(self.read_json())
                self.send_json({"ok": ok, "error": res if not ok else None, **scuts.public()})
            elif u.path == "/api/shortcuts/reset":
                ok, res = scuts.reset()
                self.send_json({"ok": ok, "error": res if not ok else None, **scuts.public()})
            else:
                self.send_error(404)
        except Exception as e:
            try:
                self.send_json({"ok": False, "error": repr(e)}, 500)
            except Exception:
                pass

    def api_update(self):
        data = self.read_json()
        try:
            iid = int(data.get("id"))
        except Exception:
            self.send_json({"ok": False, "error": "bad id"}, 400); return
        sets, args = [], []
        for f in ("project", "character", "tags", "note"):
            if f in data:
                v = data[f]
                v = "" if v is None else str(v)
                sets.append(f + " = ?"); args.append(v[:5000])
        if "rating" in data:
            try:
                v = max(0, min(5, int(data["rating"])))
            except Exception:
                v = 0
            sets.append("rating = ?"); args.append(v)
        if "status" in data and data["status"] in STATUSES:
            sets.append("status = ?"); args.append(data["status"])
        if not sets:
            self.send_json({"ok": False, "error": "nothing to update"}, 400); return
        sets.append("updated_at = ?"); args.append(time.strftime("%Y-%m-%d %H:%M:%S"))
        args.append(iid)
        con = db()
        try:
            con.execute("UPDATE images SET " + ", ".join(sets) + " WHERE id = ?", args)
            con.commit()
            r = con.execute("SELECT * FROM images WHERE id = ?", (iid,)).fetchone()
        finally:
            con.close()
        if not r:
            self.send_json({"ok": False, "error": "not found"}, 404); return
        self.send_json({"ok": True, "item": row_summary(r)})

    def api_redraw_add(self):
        """把当前图加入重绘队列（工作台重绘页会读到）。支持按 image_id 或 image_path。"""
        data = self.read_json()
        iid = 0
        try:
            iid = int(data.get("id") or 0)
        except Exception:
            pass
        con = db()
        try:
            if iid:
                r = con.execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
            else:
                rel = str(data.get("path") or "").strip()
                r = con.execute("SELECT * FROM images WHERE path=?", (rel,)).fetchone() if rel else None
            if not r:
                self.send_json({"ok": False, "error": "图片不在索引里"}, 404); return
            src = (OUTPUT / r["path"]).resolve()
            try:
                src.relative_to(OUTPUT.resolve())
            except Exception:
                self.send_json({"ok": False, "error": "图片路径不在输出目录内"}, 403); return
            if not src.is_file():
                self.send_json({"ok": False, "error": "输入图文件不存在：%s" % src}); return
            prompt = r["prompt"] or ""
            negative = r["negative"] or ""
            target = str(data.get("target") or "krea2").lower()
            if target not in ("anima", "krea2"):
                target = "krea2"
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            con.execute(
                """INSERT INTO redraw_queue (image_id,image_path,image_name,source_prompt,source_negative,
                                              zh_prompt,target,new_prompt,new_negative,status,note,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (r["id"], str(src), r["name"] or src.name, prompt, negative,
                 "", target, "", "", "pending", str(data.get("note") or ""), ts, ts))
            con.commit()
            qid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
            self.send_json({"ok": True, "id": qid,
                            "message": "已加入重绘队列，去工作台「重绘」页处理"})
        finally:
            con.close()

    def api_upscale_add(self):
        """把当前图加入超分队列（工作台「超分」页会读到）。按 image_id 或 image_path。"""
        data = self.read_json()
        iid = 0
        try:
            iid = int(data.get("id") or 0)
        except Exception:
            pass
        con = db()
        try:
            if iid:
                r = con.execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
            else:
                rel = str(data.get("path") or "").strip()
                r = con.execute("SELECT * FROM images WHERE path=?", (rel,)).fetchone() if rel else None
            if not r:
                self.send_json({"ok": False, "error": "图片不在索引里"}, 404); return
            src = (OUTPUT / r["path"]).resolve()
            try:
                src.relative_to(OUTPUT.resolve())
            except Exception:
                self.send_json({"ok": False, "error": "图片路径不在输出目录内"}, 403); return
            if not src.is_file():
                self.send_json({"ok": False, "error": "输入图文件不存在：%s" % src}); return
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            con.execute(
                """INSERT INTO upscale_queue (image_id,image_path,image_name,status,note,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (r["id"], str(src), r["name"] or src.name, "pending", str(data.get("note") or ""), ts, ts))
            con.commit()
            qid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
            self.send_json({"ok": True, "id": qid,
                            "message": "已加入超分队列，去工作台「超分」页处理"})
        finally:
            con.close()

    def api_split_media(self, q):
        target = resolve_split_file((q.get("folder") or [""])[0], (q.get("file") or [""])[0])
        if not target or not target.is_file():
            self.send_error(404); return
        self.send_file(target)

    def api_split(self):
        """切图：接受 {path: 本地图片路径}（桌面端文件选择器）或
        {filename, data_base64}（浏览器上传）。"""
        data = self.read_json()
        path = str(data.get("path") or "").strip()
        b64 = str(data.get("data_base64") or "").strip()
        try:
            if path:
                src = Path(path).expanduser()
                if not la.path_allowed(src, SPLIT_ALLOWED_ROOTS):
                    raise ValueError("该路径不在允许的目录内（仅限 ComfyUI 输出目录、切图结果目录和用户主目录；"
                                     "其他目录请设置环境变量 HUISHI_SPLIT_ROOTS）")
                if not src.is_file():
                    raise ValueError(f"找不到图片：{path}")
                if src.suffix.lower() not in SPLIT_EXTS:
                    raise ValueError(f"只支持 {SPLIT_EXTS_DESC} 图片")
                if src.stat().st_size > SPLIT_MAX_BYTES:
                    raise ValueError("图片太大（上限 200MB）")
                raw = src.read_bytes()
                filename = src.name
            elif b64:
                if b64[:5].lower() == "data:" and "," in b64:
                    b64 = b64.split(",", 1)[1]
                filename = Path(str(data.get("filename") or "image.png")).name or "image.png"
                if Path(filename).suffix.lower() not in SPLIT_EXTS:
                    raise ValueError(f"只支持 {SPLIT_EXTS_DESC} 图片")
                try:
                    raw = base64.b64decode(b64)
                except Exception:
                    raise ValueError("上传的图片数据不完整，请重新选择")
                if len(raw) > SPLIT_MAX_BYTES:
                    raise ValueError("图片太大（上限 200MB）")
            else:
                raise ValueError("请先选择一张图片")
            res = perform_split(raw, filename)
        except ValueError as e:
            self.send_json({"ok": False, "error": str(e)}, 400); return
        except Exception as e:
            self.send_json({"ok": False, "error": f"切图失败：{e}"}, 500); return
        self.send_json(res)

    def api_open_split_folder(self):
        data = self.read_json()
        target = resolve_split_folder(data.get("folder", ""))
        if not target:
            self.send_json({"ok": False, "error": "folder not found"}, 404); return
        ok = open_folder(target)
        self.send_json({"ok": ok, "folder": str(target)})

    def api_open_folder(self):
        data = self.read_json()
        try:
            iid = int(data.get("id"))
        except Exception:
            self.send_json({"ok": False, "error": "bad id"}, 400); return
        r = get_image_row(iid)
        if not r:
            self.send_json({"ok": False, "error": "not found"}, 404); return
        # 与 api_media 同口径：限定路径必须落在 OUTPUT 内，防止被污染的库行打开任意目录
        target = (OUTPUT / r["path"]).resolve()
        try:
            target.relative_to(OUTPUT.resolve())
        except Exception:
            self.send_json({"ok": False, "error": "forbidden"}, 403); return
        folder = target.parent
        ok = open_folder(folder)
        self.send_json({"ok": ok, "folder": str(folder)})

    def api_reindex(self):
        try:
            p = subprocess.run([sys.executable, str(INDEX_SCRIPT), "--output", str(OUTPUT)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
            out = (p.stdout or "") + (p.stderr or "")
            self.send_json({"ok": p.returncode == 0, "output": out[-2000:]})
        except Exception as e:
            self.send_json({"ok": False, "error": repr(e)}, 500)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true", help="启动后打开浏览器；若已在运行则只打开浏览器")
    ap.add_argument("--no-open", action="store_true")
    args = ap.parse_args()
    url = f"http://{args.host}:{args.port}/"

    def open_browser():
        try:
            webbrowser.open(url)
        except Exception:
            pass

    if not DB.exists():
        print("index missing; building...")
        subprocess.run([sys.executable, str(INDEX_SCRIPT), "--output", str(OUTPUT)], check=False)

    try:
        httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError:
        # 端口被占用：视为已在运行，直接打开页面
        print("already running:", url)
        if args.open or not args.no_open:
            open_browser()
        return

    if args.open and not args.no_open:
        threading.Timer(0.8, open_browser).start()
    print("serving", url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
