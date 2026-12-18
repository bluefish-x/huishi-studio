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
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
OUTPUT = Path(r"D:\AI\ComfyUI\ComfyUI\output")
INDEX_DIR = OUTPUT / "索引"
DB = INDEX_DIR / "index.sqlite"
THUMBS = INDEX_DIR / "thumbs"
HTML = HERE / "gallery.html"
INDEX_SCRIPT = HERE / "index_output.py"
STATUSES = ["raw", "selected", "rejected", "exported", "archive"]
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

# ---------- 切图工具（左右两半 + 原图，三张一起放进一个文件夹） ----------
SPLIT_ROOT = HERE / "切图结果"
SPLIT_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
SPLIT_EXTS_DESC = "PNG / JPG / JPEG / WebP / BMP"
SPLIT_MAX_BYTES = 200 * 1024 * 1024
LIST_FIELDS = ["id", "path", "name", "folder", "size", "mtime", "width", "height", "model", "loras",
               "lora_names", "project", "character", "tags", "rating", "status", "note", "has_meta", "seed"]


def db():
    con = sqlite3.connect(str(DB), timeout=10)
    con.row_factory = sqlite3.Row
    return con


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
        im.save(dst, "JPEG", quality=82, optimize=True)
        return True
    except Exception:
        return False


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
        try:
            data = path.read_bytes()
        except Exception:
            self.send_error(404)
            return
        ctype = ctype or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if cache:
            self.send_header("Cache-Control", "public, max-age=604800")
        else:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        try:
            ln = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(ln) if ln else b""
            return json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            return {}

    # ---------- GET ----------
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path
        try:
            if path == "/" or path == "/index.html":
                self.send_file(HTML, "text/html; charset=utf-8", cache=False)
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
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
        con = db()
        try:
            rows = con.execute("SELECT model, lora_names, project, character, tags, status, folder, rating FROM images").fetchall()
        finally:
            con.close()
        models, loras, projects, characters, tags, folders, statuses = {}, {}, {}, {}, {}, {}, {}
        rating_stats = {"unrated": 0, "rated": 0, "stars": {str(i): 0 for i in range(1, 6)}}
        for r in rows:
            for m in [x.strip() for x in (r["model"] or "").split(",") if x.strip()]:
                models[m] = models.get(m, 0) + 1
            for l in [x for x in (r["lora_names"] or "").split("|") if x]:
                loras[l] = loras.get(l, 0) + 1
            for key, bucket in (("project", projects), ("character", characters), ("status", statuses), ("folder", folders)):
                v = (r[key] or "").strip()
                if v:
                    bucket[v] = bucket.get(v, 0) + 1
            for t in [x.strip() for x in (r["tags"] or "").replace("，", ",").split(",") if x.strip()]:
                tags[t] = tags.get(t, 0) + 1
            rv = int(r["rating"] or 0)
            if rv > 0:
                rating_stats["rated"] += 1
                rating_stats["stars"][str(max(1, min(rv, 5)))] += 1
            else:
                rating_stats["unrated"] += 1
        status_order = {s: i for i, s in enumerate(STATUSES)}
        self.send_json({
            "total": len(rows),
            "rating_stats": rating_stats,
            "models": sorted(models.items(), key=lambda kv: (-kv[1], kv[0])),
            "loras": sorted(loras.items(), key=lambda kv: (-kv[1], kv[0])),
            "projects": sorted(projects.items(), key=lambda kv: (-kv[1], kv[0])),
            "characters": sorted(characters.items(), key=lambda kv: (-kv[1], kv[0])),
            "tags": sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))[:80],
            "folders": sorted(folders.items(), key=lambda kv: (-kv[1], kv[0])),
            "statuses": sorted([(s, statuses.get(s, 0)) for s in statuses], key=lambda kv: status_order.get(kv[0], 99)),
        })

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
        con = db()
        try:
            rows = con.execute(sql, args).fetchall()
        finally:
            con.close()
        self.send_json({"ok": True, "total": len(rows), "items": [row_summary(r) for r in rows]})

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
        try:
            need = (not dst.exists()) or dst.stat().st_mtime < src.stat().st_mtime
        except Exception:
            need = True
        if need and not make_thumb(src, dst):
            self.send_error(500); return
        self.send_file(dst, "image/jpeg", cache=True)

    # ---------- POST ----------
    def do_POST(self):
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
        ok = open_folder((OUTPUT / r["path"]).resolve().parent)
        self.send_json({"ok": ok, "folder": str((OUTPUT / r["path"]).resolve().parent)})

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
