# -*- coding: utf-8 -*-
"""绘世出图工作台 · 画师库（可复用的画风标签收藏）。

Anima 美术特化模型支持 `@画师名` 直接调用画风。这里把常用的画师集中存一份，
创建自动化任务时勾选后批量填进矩阵画风行，不用每次手敲。

存储沿用 studio.sqlite（与工作流/任务同一个库），schema 只初始化一次。
"""

import base64
import re
import time
from pathlib import Path

import studio_workflows as sw

MAX_ARTISTS = 500
MAX_NAME = 80
MAX_IMAGE_BYTES = 12 * 1024 * 1024  # 单张示例图上限 12MB

HERE = Path(__file__).resolve().parent
IMAGE_DIR = HERE / "artist_images"
IMAGE_DIR.mkdir(exist_ok=True)

SCHEMA = """
CREATE TABLE IF NOT EXISTS artists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    trigger TEXT NOT NULL,
    note TEXT DEFAULT '',
    image TEXT DEFAULT '',
    favorite INTEGER DEFAULT 0,
    weight REAL DEFAULT 1.0,
    popularity INTEGER DEFAULT 0,
    created_at TEXT,
    updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_artists_trigger ON artists(trigger COLLATE NOCASE);
"""

# 旧库补列：image 是上一轮加的，favorite/weight/popularity 是本轮加的。
_MIGRATE_COLS = (
    ("image", "TEXT DEFAULT ''"),
    ("favorite", "INTEGER DEFAULT 0"),
    ("weight", "REAL DEFAULT 1.0"),
    ("popularity", "INTEGER DEFAULT 0"),
)


def _migrate(con):
    """旧库补列；已存在则跳过。ensure_schema 会在 migrate 后统一 commit。"""
    cols = {r[1] for r in con.execute("PRAGMA table_info(artists)")}
    for col, ddl in _MIGRATE_COLS:
        if col not in cols:
            con.execute("ALTER TABLE artists ADD COLUMN %s %s" % (col, ddl))


def image_path(aid):
    """画师示例图的绝对路径。文件名只用数字 id，杜绝路径注入。"""
    return IMAGE_DIR / ("%d.png" % int(aid))


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def connect():
    con = sw.connect()
    sw.ensure_schema(con, "artists", SCHEMA, migrate=_migrate, tables=("artists",))
    return con


def _clean(value):
    """去掉 @ 前缀和分隔标点，收敛到合法长度。"""
    s = str(value or "").strip()
    s = s.lstrip("@").strip()
    s = re.sub(r"^[@,，;；]+|[@,，;；]+$", "", s).strip()
    return s[:MAX_NAME]


def _key(value):
    return _clean(value).lower().replace(" ", "").replace("_", "")


def _trigger(value):
    return "@" + _clean(value)


def _weight(value):
    """权重收敛到 0.1~2.0，保留一位小数。"""
    try:
        w = float(value)
    except (TypeError, ValueError):
        return 1.0
    return min(2.0, max(0.1, round(w, 1)))


def _popularity(value):
    """热度（Danbooru 作品数）收敛到非负整数。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(1000000, n))


def _row(r):
    d = dict(r)
    d["artist"] = d["trigger"]
    d["has_image"] = bool(d.get("image")) and image_path(d["id"]).is_file()
    d["favorite"] = bool(d.get("favorite"))
    d["weight"] = _weight(d.get("weight", 1.0))
    d["popularity"] = _popularity(d.get("popularity", 0))
    return d


def list_artists(q="", con=None):
    own = con is None
    if own:
        con = connect()
    try:
        kw = str(q or "").strip()
        if kw:
            like = "%" + kw + "%"
            rows = con.execute(
                "SELECT * FROM artists WHERE name LIKE ? OR trigger LIKE ? OR note LIKE ? ORDER BY id",
                (like, like, like)).fetchall()
        else:
            rows = con.execute("SELECT * FROM artists ORDER BY id").fetchall()
        return [_row(r) for r in rows]
    finally:
        if own:
            con.close()


def split_names(value):
    """把粘贴进来的文本切成候选画师名：支持换行、逗号、分号、顿号。"""
    if isinstance(value, (list, tuple)):
        parts = []
        for x in value:
            parts.extend(split_names(x))
        return parts
    s = str(value or "")
    return [x.strip() for x in re.split(r"[\r\n,，;；、]+", s) if x.strip()]


def add_artists(value, note="", con=None):
    """批量新增。已存在的（按 trigger 去重）跳过，返回新增数量和列表。"""
    own = con is None
    if own:
        con = connect()
    try:
        names = split_names(value)
        added, skipped = [], []
        ts = now()
        have = set()
        for r in con.execute("SELECT name, trigger FROM artists"):
            have.add(_key(r["trigger"]))
            have.add(_key(r["name"]))
        for raw in names:
            name = _clean(raw)
            if not name:
                continue
            trig = _trigger(name)
            keys = {_key(name), _key(trig)}
            if keys & have:
                skipped.append(trig)
                continue
            if len(have) >= MAX_ARTISTS * 2:
                skipped.append(trig)
                continue
            con.execute(
                "INSERT INTO artists (name, trigger, note, created_at, updated_at) VALUES (?,?,?,?,?)",
                (name, trig, str(note or "")[:200], ts, ts))
            have.update(keys)
            added.append(trig)
        con.commit()
        return {"ok": True, "added": added, "skipped": skipped,
                "total": con.execute("SELECT COUNT(*) FROM artists").fetchone()[0],
                "limit": MAX_ARTISTS}
    finally:
        if own:
            con.close()


def update_artist(aid, data, con=None):
    own = con is None
    if own:
        con = connect()
    try:
        row = con.execute("SELECT * FROM artists WHERE id=?", (int(aid),)).fetchone()
        if not row:
            return None, "画师不存在"
        d = dict(data or {})
        name = _clean(d.get("name", row["name"])) or row["name"]
        trig = _trigger(d.get("trigger", row["trigger"]))
        if _key(trig) in ("",):
            return None, "画师名不能为空"
        dup = con.execute(
            "SELECT id FROM artists WHERE id<>? AND (trigger=? COLLATE NOCASE OR lower(replace(replace(name,' ',''),'_',''))=?)",
            (int(aid), trig, _key(name))).fetchone()
        if dup:
            return None, "这个画师已经在库里了"
        fav = 1 if d.get("favorite", bool(row["favorite"])) else 0
        wt = _weight(d.get("weight", row["weight"]))
        pop = _popularity(d.get("popularity", row["popularity"]))
        con.execute(
            "UPDATE artists SET name=?, trigger=?, note=?, favorite=?, weight=?, popularity=?, updated_at=? WHERE id=?",
            (name, trig, str(d.get("note", row["note"] or ""))[:200],
             fav, wt, pop, now(), int(aid)))
        con.commit()
        return _row(con.execute("SELECT * FROM artists WHERE id=?", (int(aid),)).fetchone()), ""
    finally:
        if own:
            con.close()


def delete_artist(aid, con=None):
    own = con is None
    if own:
        con = connect()
    try:
        con.execute("DELETE FROM artists WHERE id=?", (int(aid),))
        con.commit()
        try:
            p = image_path(aid)
            if p.exists():
                p.unlink()
        except Exception:
            pass
        return True
    finally:
        if own:
            con.close()


def save_image(aid, data, con=None):
    """保存画师示例图。data 为 PNG/JPEG 字节；只写固定文件名，目录内 containment。"""
    if not data or len(data) > MAX_IMAGE_BYTES:
        return False, "图片为空或超过 12MB"
    if not (data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff"):
        return False, "只支持 PNG 或 JPEG 图片"
    own = con is None
    con = con or connect()
    try:
        if not con.execute("SELECT 1 FROM artists WHERE id=?", (int(aid),)).fetchone():
            return False, "画师不存在"
        IMAGE_DIR.mkdir(exist_ok=True)
        tmp = IMAGE_DIR / ("%d.png.tmp" % int(aid))
        dst = image_path(aid)
        tmp.write_bytes(data)
        tmp.replace(dst)
        con.execute("UPDATE artists SET image=?, updated_at=? WHERE id=?",
                    ("1", now(), int(aid)))
        con.commit()
        return True, ""
    finally:
        if own:
            con.close()


def remove_image(aid, con=None):
    own = con is None
    con = con or connect()
    try:
        con.execute("UPDATE artists SET image='', updated_at=? WHERE id=?", (now(), int(aid)))
        con.commit()
        try:
            p = image_path(aid)
            if p.exists():
                p.unlink()
        except Exception:
            pass
        return True
    finally:
        if own:
            con.close()


def export_data(con=None):
    """导出文字元数据（不含图片），兼容参考工具的 {artists:[...]} 结构。"""
    return {
        "artists": [{
            "id": str(a["id"]),
            "name": a["name"],
            "trigger": a["trigger"],
            "count": a["popularity"],
            "favorite": a["favorite"],
            "weight": a["weight"],
            "note": a["note"] or "",
            "time": a["created_at"] or "",
        } for a in list_artists(con=con)],
        "selectedArtists": {},
        "currentTheme": "default",
    }


def import_data(payload, con=None):
    """导入参考工具 JSON（{artists:[...]} 或数组），兼容 name/count/time/image。

    image 为 data: URI 时一并保存到 artist_images；单图仍受 12MB / PNG|JPEG 限制。
    按规范化 name 与 trigger 双重去重，已有画师不会被覆盖。
    """
    rows = payload.get("artists") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return {"ok": False, "error": "JSON 格式不对：需要 artists 数组"}
    own = con is None
    if own:
        con = connect()
    try:
        added, skipped = [], []
        images = 0
        have = set()
        for r in con.execute("SELECT name, trigger FROM artists"):
            have.add(_key(r["trigger"]))
            have.add(_key(r["name"]))
        ts = now()
        for item in rows:
            if not isinstance(item, dict):
                continue
            name = _clean(item.get("name") or item.get("tag") or item.get("trigger"))
            if not name:
                continue
            trig = _trigger(name)
            keys = {_key(name), _key(trig)}
            if keys & have or len(have) >= MAX_ARTISTS * 2:
                skipped.append(trig)
                continue
            created = str(item.get("time") or "")[:19].replace("T", " ")
            if len(created) < 10:
                created = ts
            con.execute(
                "INSERT INTO artists (name, trigger, note, favorite, weight, popularity, image, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (name, trig, str(item.get("note") or "")[:200],
                 1 if item.get("favorite") else 0,
                 _weight(item.get("weight", 1.0)),
                 _popularity(item.get("count", item.get("popularity", 0))),
                 "", created, ts))
            aid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
            have.update(keys)
            added.append(trig)
            data = item.get("image") or item.get("imageUrl") or ""
            if isinstance(data, str) and data.startswith("data:"):
                try:
                    raw = base64.b64decode(data.split(",", 1)[1], validate=True)
                    ok, _ = save_image(aid, raw, con=con)
                    if ok:
                        images += 1
                except Exception:
                    pass
        if own:
            con.commit()
        return {"ok": True, "added": added, "skipped": skipped, "images": images,
                "total": con.execute("SELECT COUNT(*) FROM artists").fetchone()[0],
                "limit": MAX_ARTISTS}
    finally:
        if own:
            con.close()
