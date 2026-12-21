# -*- coding: utf-8 -*-
"""超分队列数据层。

- 全局配置：存 studio.sqlite 的 upscale_config 表（单行 JSON），只存 workflow_id。
- 超分队列：存 index.sqlite 的 upscale_queue 表 —— 图片库（8775）写、工作台（8766）读，
  与 redraw_queue 同库、同 OUTPUT 根。
- 历史归档：点「完成」把队列项连同结果图写入 upscale_history。
"""
import json
import time
from pathlib import Path

import studio_workflows as sw

HERE = Path(__file__).resolve().parent
STUDIO_DB = HERE / "studio.sqlite"
try:
    import comfy_runner as _cr
    OUTPUT = _cr.OUTPUT
except Exception:
    OUTPUT = Path(r"D:\AI\ComfyUI\ComfyUI\output")
INDEX_DB = OUTPUT / "索引" / "index.sqlite"

CONFIG_SCHEMA = """
CREATE TABLE IF NOT EXISTS upscale_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    data TEXT NOT NULL,
    updated_at TEXT
);
"""
QUEUE_SCHEMA = """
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
HISTORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS upscale_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    qid INTEGER DEFAULT 0,
    image_id INTEGER DEFAULT 0,
    image_path TEXT DEFAULT '',
    image_name TEXT DEFAULT '',
    result_path TEXT DEFAULT '',
    result_name TEXT DEFAULT '',
    run_id INTEGER DEFAULT 0,
    note TEXT DEFAULT '',
    queued_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_upscale_history_time ON upscale_history(finished_at);
"""

DEFAULT_CONFIG = {"workflow_id": 0}
CONFIG_ALLOWED = ("workflow_id",)
STATUS_FLOW = {"pending": "待超分", "running": "超分中", "done": "已完成", "failed": "失败"}


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _connect_studio():
    con = sw.connect()
    try:
        con.execute(CONFIG_SCHEMA)
        con.commit()
    except Exception:
        pass
    return con


def _connect_index():
    import sqlite3
    con = sqlite3.connect(str(INDEX_DB), timeout=10)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=10000")
        con.executescript(QUEUE_SCHEMA)
        con.executescript(HISTORY_SCHEMA)
        con.commit()
    except Exception:
        pass
    return con


# ---------------- 全局配置 ----------------

def get_config():
    con = _connect_studio()
    try:
        r = con.execute("SELECT data FROM upscale_config WHERE id=1").fetchone()
        data = {}
        if r:
            try:
                data = json.loads(r["data"] or "{}")
            except Exception:
                data = {}
    finally:
        con.close()
    out = dict(DEFAULT_CONFIG)
    out.update(data)
    # 未配置时自动选一个 kind=upscale 的就绪工作流；优先选 mapping 里带明确
    # 超分模型名的新工作流（避免误选早期导入、模型名缺失的旧超分模板）。
    if not out.get("workflow_id"):
        c = sw.connect()
        fallback = 0
        try:
            for row in c.execute("SELECT id,mapping_json FROM workflows WHERE ready=1 ORDER BY id DESC"):
                try:
                    mp = json.loads(row["mapping_json"] or "{}")
                except Exception:
                    mp = {}
                if mp.get("kind") != "upscale":
                    continue
                if not fallback:
                    fallback = row["id"]
                if (mp.get("upscale") or {}).get("model_name"):
                    out["workflow_id"] = row["id"]
                    break
        finally:
            c.close()
        if not out.get("workflow_id"):
            out["workflow_id"] = fallback
    return out


def save_config(patch):
    data = get_config()
    for k in CONFIG_ALLOWED:
        if k not in (patch or {}):
            continue
        v = patch[k]
        if k == "workflow_id":
            try:
                v = max(0, int(v))
            except Exception:
                v = 0
        data[k] = v
    wid = data.get("workflow_id") or 0
    if wid:
        wf = sw.get_workflow(wid)
        if not wf or not wf.get("ready") or (wf.get("mapping") or {}).get("kind") != "upscale":
            return None, "选中的工作流不可用：需已导入模板并标为就绪，且是超分（kind=upscale）工作流"
    con = _connect_studio()
    try:
        con.execute("INSERT OR REPLACE INTO upscale_config (id,data,updated_at) VALUES (1,?,?)",
                    (json.dumps(data, ensure_ascii=False), now()))
        con.commit()
    finally:
        con.close()
    return data, ""


def upscale_workflows():
    """列出可作为超分的工作流：ready 且 kind=upscale。"""
    con = sw.connect()
    try:
        rows = con.execute("SELECT * FROM workflows WHERE ready=1").fetchall()
    finally:
        con.close()
    out = []
    for r in rows:
        try:
            mp = json.loads(r["mapping_json"] or "{}")
        except Exception:
            mp = {}
        if mp.get("kind") != "upscale":
            continue
        out.append({"id": r["id"], "name": r["display_name"] or r["name"]})
    return out


# ---------------- 队列 ----------------

def _row(r):
    d = dict(r)
    d["status_label"] = STATUS_FLOW.get(d.get("status"), d.get("status"))
    return d


def queue_list(status="", limit=200):
    con = _connect_index()
    try:
        sync_running_status()
        if status:
            rows = con.execute("SELECT * FROM upscale_queue WHERE status=? ORDER BY id DESC LIMIT ?",
                               (status, int(limit))).fetchall()
        else:
            rows = con.execute("SELECT * FROM upscale_queue ORDER BY id DESC LIMIT ?",
                               (int(limit),)).fetchall()
        out = []
        for r in rows:
            d = _row(r)
            d["results"] = _results_of_run(r["run_id"], r["image_path"])
            out.append(d)
        return out
    finally:
        con.close()


def queue_add(item):
    """图片库侧调用；这里提供同名函数便于测试/兼容。"""
    con = _connect_index()
    try:
        ts = now()
        con.execute(
            """INSERT INTO upscale_queue (image_id,image_path,image_name,status,note,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (int(item.get("image_id") or 0), str(item.get("image_path") or ""),
             str(item.get("image_name") or ""), "pending", str(item.get("note") or ""), ts, ts))
        con.commit()
        return con.execute("SELECT last_insert_rowid()").fetchone()[0], ""
    finally:
        con.close()


def queue_update(qid, patch):
    allowed = ("status", "note")
    con = _connect_index()
    try:
        r = con.execute("SELECT * FROM upscale_queue WHERE id=?", (int(qid),)).fetchone()
        if not r:
            return None, "队列项不存在"
        sets, args = [], []
        for k in allowed:
            if k in (patch or {}):
                sets.append("%s=?" % k)
                args.append(str(patch[k]))
        if sets:
            sets.append("updated_at=?")
            args.append(now())
            args.append(int(qid))
            con.execute("UPDATE upscale_queue SET %s WHERE id=?" % ",".join(sets), args)
            con.commit()
        return _row(con.execute("SELECT * FROM upscale_queue WHERE id=?", (int(qid),)).fetchone()), ""
    finally:
        con.close()


def queue_remove(qid):
    con = _connect_index()
    try:
        cur = con.execute("DELETE FROM upscale_queue WHERE id=?", (int(qid),))
        con.commit()
        return {"ok": True, "deleted": cur.rowcount}
    finally:
        con.close()


def queue_clear_done():
    con = _connect_index()
    try:
        cur = con.execute("DELETE FROM upscale_queue WHERE status IN ('done','failed')")
        con.commit()
        return {"ok": True, "deleted": cur.rowcount}
    finally:
        con.close()


def queue_mark_run(qid, run_id, status="running"):
    con = _connect_index()
    try:
        con.execute("UPDATE upscale_queue SET run_id=?, status=?, updated_at=? WHERE id=?",
                    (int(run_id), status, now(), int(qid)))
        con.commit()
    finally:
        con.close()


def _results_of_run(run_id, image_path=""):
    """从 run_jobs 取某次超分的结果图（source='upscale'），按文件名解析图片库当前路径。"""
    if not run_id:
        return []
    con = sw.connect()
    try:
        sql = ("SELECT output_path, output_name, input_image FROM run_jobs "
               "WHERE run_id=? AND status='success' AND COALESCE(output_path,'')<>''")
        args = [int(run_id)]
        sql += " ORDER BY id"
        rows = con.execute(sql, args).fetchall()
        if image_path:
            # 路径分隔符/大小写可能不同（图片库写入用反斜杠、手工提交用正斜杠），
            # 用规范化路径过滤，避免结果解析为空导致归档丢图。
            def _norm(s):
                return str(s or "").replace("\\", "/").lower()
            target = _norm(image_path)
            rows = [r for r in rows if _norm(r["input_image"]) == target]
    except Exception:
        return []
    finally:
        con.close()
    idx = _connect_index()
    try:
        out = []
        for r in rows:
            name = r["output_name"] or Path(r["output_path"]).name
            row = idx.execute("SELECT id, path FROM images WHERE name=? ORDER BY id DESC LIMIT 1",
                              (name,)).fetchone()
            out.append({"path": row["path"] if row else r["output_path"],
                        "name": name, "image_id": row["id"] if row else 0})
        return out
    finally:
        idx.close()


def sync_running_status():
    """worker 只更新 studio.sqlite 的 runs；读队列时把 stuck 的 running 对齐到 done/failed。"""
    con = _connect_index()
    try:
        stuck = con.execute("SELECT id, run_id FROM upscale_queue WHERE status='running' "
                            "AND COALESCE(run_id,0)>0").fetchall()
        if not stuck:
            return
        rc = sw.connect()
        changed = False
        try:
            for row in stuck:
                r = rc.execute("SELECT status FROM runs WHERE id=?", (int(row["run_id"]),)).fetchone()
                if not r:
                    continue
                if r["status"] == "completed":
                    con.execute("UPDATE upscale_queue SET status='done', updated_at=? WHERE id=?",
                                (now(), row["id"]))
                    changed = True
                elif r["status"] in ("failed", "stopped", "interrupted"):
                    con.execute("UPDATE upscale_queue SET status='failed', updated_at=? WHERE id=?",
                                (now(), row["id"]))
                    changed = True
        finally:
            rc.close()
        if changed:
            con.commit()
    finally:
        con.close()


def queue_finish(qid):
    """点「完成」：把队列项连同超分结果图归档到 upscale_history，并从队列移除。"""
    con = _connect_index()
    try:
        r = con.execute("SELECT * FROM upscale_queue WHERE id=?", (int(qid),)).fetchone()
        if not r:
            return None, "队列项不存在"
        results = _results_of_run(r["run_id"], r["image_path"])
        first = results[0] if results else {}
        con.execute(
            """INSERT INTO upscale_history
               (qid,image_id,image_path,image_name,result_path,result_name,run_id,note,queued_at,finished_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (r["id"], r["image_id"], r["image_path"], r["image_name"],
             first.get("path") or "", first.get("name") or "", r["run_id"],
             r["note"], r["created_at"], now()))
        con.execute("DELETE FROM upscale_queue WHERE id=?", (int(qid),))
        con.commit()
        return {"qid": r["id"], "results": len(results),
                "result_path": first.get("path") or ""}, ""
    finally:
        con.close()


def history_list(limit=200):
    con = _connect_index()
    try:
        rows = con.execute("SELECT * FROM upscale_history ORDER BY id DESC LIMIT ?",
                           (int(limit),)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            res = []
            if d.get("result_path"):
                res = [{"path": d["result_path"], "name": d["result_name"] or Path(d["result_path"]).name,
                        "image_id": 0}]
            d["results"] = res
            out.append(d)
        return out
    finally:
        con.close()


def history_remove(hid):
    con = _connect_index()
    try:
        con.execute("DELETE FROM upscale_history WHERE id=?", (int(hid),))
        con.commit()
    finally:
        con.close()


def history_clear():
    con = _connect_index()
    try:
        cur = con.execute("DELETE FROM upscale_history")
        con.commit()
        return cur.rowcount
    finally:
        con.close()
