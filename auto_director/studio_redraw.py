# -*- coding: utf-8 -*-
"""重绘闭环数据层（阶段 4/5）。

- 全局配置：存 studio.sqlite 的 redraw_config 表（单行 JSON）。
- 重绘队列：存 index.sqlite 的 redraw_queue 表 —— 图片库（8775）写、工作台（8766）读，
  两个 iframe 之间零通信，各自只跟自己的后端说话。
- 提示词转换：英文原提示词 → 中文（可编辑）→ 目标模型的提示词（pg.convert）。
"""
import json
import time
from pathlib import Path

import studio_workflows as sw
import studio_translate as stx
import prompt_generator as pg

HERE = Path(__file__).resolve().parent
STUDIO_DB = HERE / "studio.sqlite"
# 索引库必须与图片库/工作台共用同一个 OUTPUT 根，否则重绘队列会"读不到/对不上"。
# 单一来源：从 comfy_runner.OUTPUT 派生；仅当导入失败时回退到历史硬编码路径。
try:
    import comfy_runner as _cr
    OUTPUT = _cr.OUTPUT
except Exception:
    OUTPUT = Path(r"D:\AI\ComfyUI\ComfyUI\output")
INDEX_DB = OUTPUT / "索引" / "index.sqlite"

CONFIG_SCHEMA = """
CREATE TABLE IF NOT EXISTS redraw_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    data TEXT NOT NULL,
    updated_at TEXT
);
"""

QUEUE_SCHEMA = """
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

# 重绘历史：点「完成」时把队列项连同结果图归档到这里（与队列同库 index.sqlite）。
HISTORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS redraw_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    qid INTEGER DEFAULT 0,
    image_id INTEGER DEFAULT 0,
    image_path TEXT DEFAULT '',
    image_name TEXT DEFAULT '',
    source_prompt TEXT DEFAULT '',
    zh_prompt TEXT DEFAULT '',
    new_prompt TEXT DEFAULT '',
    new_negative TEXT DEFAULT '',
    target TEXT DEFAULT '',
    run_id INTEGER DEFAULT 0,
    result_path TEXT DEFAULT '',
    result_name TEXT DEFAULT '',
    note TEXT DEFAULT '',
    queued_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_redraw_history_time ON redraw_history(finished_at);
"""

DEFAULT_CONFIG = {
    "workflow_id": 0,      # 选哪个 I2I 工作流（须 ready 且带 LoadImage 映射）
    "target": "krea2",     # 提示词转换目标模型
    "denoise": 0.5,
    "per_image": 1,        # 每张输入图换 seed 出几张
    "seed_mode": "random",
    "seed_value": "",
    "megapixels": 1.0,
}

CONFIG_ALLOWED = ("workflow_id", "target", "denoise", "per_image",
                  "seed_mode", "seed_value", "megapixels")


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
        r = con.execute("SELECT data FROM redraw_config WHERE id=1").fetchone()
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
        elif k == "target":
            v = str(v or "krea2").lower()
            if v not in pg.TARGETS:
                return None, "目标模型只能是 anima / krea2"
        elif k == "denoise":
            try:
                v = max(0.0, min(1.0, float(v)))
            except Exception:
                v = 0.5
        elif k == "per_image":
            try:
                v = max(1, min(20, int(v)))
            except Exception:
                v = 1
        elif k == "megapixels":
            try:
                v = max(0.2, min(16.0, float(v)))
            except Exception:
                v = 1.0
        elif k in ("seed_mode", "seed_value"):
            v = str(v or "")
            if k == "seed_mode" and v not in ("random", "fixed", "list"):
                v = "random"
        data[k] = v
    # 选的工作流必须可用（ready + 带 LoadImage 映射）
    wid = data.get("workflow_id") or 0
    if wid:
        wf = sw.get_workflow(wid)
        if not wf or not wf.get("ready") or not (wf.get("mapping") or {}).get("image_inputs"):
            return None, "选中的工作流不可用：需已导入模板并标为就绪，且带 LoadImage 输入图映射"
    con = _connect_studio()
    try:
        con.execute("INSERT OR REPLACE INTO redraw_config (id,data,updated_at) VALUES (1,?,?)",
                    (json.dumps(data, ensure_ascii=False), now()))
        con.commit()
    finally:
        con.close()
    return data, ""


def i2i_workflows():
    """列出可作为 I2I 重绘的工作流：ready 且带 LoadImage 映射。

    排除 kind='upscale' 的纯超分工作流——它没有提示词/seed 节点，
    选中后会被「开始重绘」拒绝（提示词映射失效），不应出现在下拉框里。
    超分请用工作台「重绘 → 超分队列」入口。
    """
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
        if mp.get("kind") == "upscale":
            continue
        imgs = mp.get("image_inputs") or []
        if not imgs:
            continue
        out.append({
            "id": r["id"],
            "name": r["display_name"] or r["name"],
            "kind": mp.get("kind") or "",
            "image_nodes": [x.get("node") for x in imgs if x.get("node")],
        })
    return out


# ---------------- 重绘队列 ----------------

def _row(r):
    return {
        "id": r["id"], "image_id": r["image_id"], "image_path": r["image_path"],
        "image_name": r["image_name"], "source_prompt": r["source_prompt"],
        "source_negative": r["source_negative"], "zh_prompt": r["zh_prompt"],
        "target": r["target"], "new_prompt": r["new_prompt"], "new_negative": r["new_negative"],
        "status": r["status"], "run_id": r["run_id"], "note": r["note"],
        "created_at": r["created_at"], "updated_at": r["updated_at"],
    }


def queue_list(status="", limit=200):
    # 读队列前先把 stuck 的 running 项按 run 真实状态对齐（重绘完成不再卡在「重绘中」）
    try:
        sync_running_status()
    except Exception:
        pass
    con = _connect_index()
    try:
        if status:
            rows = con.execute("SELECT * FROM redraw_queue WHERE status=? ORDER BY id DESC LIMIT ?",
                               (status, int(limit))).fetchall()
        else:
            rows = con.execute("SELECT * FROM redraw_queue ORDER BY id DESC LIMIT ?",
                               (int(limit),)).fetchall()
        out = [_row(r) for r in rows]
        # 附结果图（相对 OUTPUT 路径），front-end 用 /api/redraw/result-image 展示
        for it in out:
            it["results"] = _results_of_run(it.get("run_id"), it.get("image_path"))
        return out
    finally:
        con.close()


def queue_add(item):
    """图片库「加入重绘」调用：写入一条 pending 项。"""
    image_path = str(item.get("image_path") or "").strip()
    if not image_path:
        return None, "缺少图片路径"
    p = Path(image_path)
    if not p.is_file():
        return None, "输入图不存在：%s" % image_path
    con = _connect_index()
    try:
        con.execute(
            """INSERT INTO redraw_queue (image_id,image_path,image_name,source_prompt,source_negative,
                                          zh_prompt,target,new_prompt,new_negative,status,note,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (int(item.get("image_id") or 0), image_path, item.get("image_name") or p.name,
             item.get("source_prompt") or "", item.get("source_negative") or "",
             "", str(item.get("target") or get_config().get("target") or "krea2").lower(),
             "", "", "pending", item.get("note") or "", now(), now()))
        con.commit()
        qid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
        r = con.execute("SELECT * FROM redraw_queue WHERE id=?", (qid,)).fetchone()
        return _row(r), ""
    finally:
        con.close()


def queue_update(qid, patch):
    allowed = ("zh_prompt", "target", "new_prompt", "new_negative", "status", "note")
    sets, args = [], []
    for k in allowed:
        if k in (patch or {}):
            v = patch[k]
            if k == "target":
                v = str(v or "krea2").lower()
                if v not in pg.TARGETS:
                    return None, "目标模型只能是 anima / krea2"
            elif k == "status":
                v = str(v or "")
                if v not in ("pending", "ready", "done", "failed", "removed"):
                    v = "pending"
            else:
                v = str(v or "")
            sets.append(k + "=?"); args.append(v)
    if not sets:
        return None, "没有要更新的字段"
    con = _connect_index()
    try:
        # 确认时校验「最终生效的 new_prompt」：请求里带了就用它，没带则读库里
        # 上一步「转目标模型」已存好的那份。前端 confirm 只发 zh_prompt+status，
        # 若只看 patch 会误判为空，导致「明明生成了却提示先生成」。
        if patch.get("status") == "ready":
            final_prompt = (patch.get("new_prompt") or "").strip()
            if not final_prompt:
                r0 = con.execute("SELECT new_prompt FROM redraw_queue WHERE id=?", (int(qid),)).fetchone()
                final_prompt = str((r0["new_prompt"] if r0 else "") or "").strip()
            if not final_prompt:
                return None, "确认前先生成目标模型提示词"
        sets.append("updated_at=?"); args.append(now())
        args.append(int(qid))
        con.execute("UPDATE redraw_queue SET " + ", ".join(sets) + " WHERE id=?", args)
        con.commit()
        r = con.execute("SELECT * FROM redraw_queue WHERE id=?", (int(qid),)).fetchone()
        return (_row(r) if r else None), ("" if r else "队列项不存在")
    finally:
        con.close()


def queue_remove(qid):
    con = _connect_index()
    try:
        con.execute("DELETE FROM redraw_queue WHERE id=?", (int(qid),))
        con.commit()
        return {"ok": True}
    finally:
        con.close()


def queue_clear_done():
    con = _connect_index()
    try:
        n = con.execute("DELETE FROM redraw_queue WHERE status IN ('done','removed')").rowcount
        con.commit()
        return {"ok": True, "deleted": n}
    finally:
        con.close()


def queue_mark_run(qid, run_id, status="running"):
    con = _connect_index()
    try:
        con.execute("UPDATE redraw_queue SET run_id=?, status=?, updated_at=? WHERE id=?",
                    (int(run_id), status, now(), int(qid)))
        con.commit()
        return True
    finally:
        con.close()


def _results_of_run(run_id, image_path=""):
    """从 run_jobs 取某次重绘的结果图，并用图片库索引解析出「当前」路径。

    重绘 job 的 input_image 就是队列项的 image_path，source='redraw'。
    一个队列项可能出多张（per_image），全部返回。
    注意：run_jobs.output_path 是归档前的相对路径，图会被日期归档器移动，
    所以按文件名去 images 表取最新 path + image_id；取不到才退回旧路径。
    """
    if not run_id:
        return []
    con = sw.connect()
    try:
        sql = ("SELECT output_path, output_name FROM run_jobs "
               "WHERE run_id=? AND status='success' AND COALESCE(output_path,'')<>''")
        args = [int(run_id)]
        if image_path:
            sql += " AND input_image=?"
            args.append(image_path)
        sql += " ORDER BY id"
        rows = con.execute(sql, args).fetchall()
    except Exception:
        return []
    finally:
        con.close()
    # 用图片库索引解析当前路径（归档器会移动文件并更新 index.sqlite）
    idx = _connect_index()
    try:
        out = []
        for r in rows:
            name = r["output_name"] or Path(r["output_path"]).name
            row = idx.execute("SELECT id, path FROM images WHERE name=? ORDER BY id DESC LIMIT 1",
                              (name,)).fetchone()
            out.append({
                "path": (row["path"] if row else r["output_path"]),
                "name": name,
                "image_id": (row["id"] if row else 0),
            })
        return out
    finally:
        idx.close()


def sync_running_status():
    """把 stuck 的 running 队列项按 run 真实状态收敛为 done/failed。

    worker 完成 run 后只更新 studio.sqlite 的 runs/run_jobs，从不碰 index.sqlite 的
    redraw_queue，导致状态永远停在「重绘中」。读队列时调本函数做一次状态对齐：
    run completed → done；run failed/stopped/interrupted → failed；仍在跑 → 不动。
    """
    con = _connect_index()
    try:
        stuck = con.execute("SELECT id, run_id FROM redraw_queue WHERE status='running' "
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
                st = r["status"]
                if st == "completed":
                    con.execute("UPDATE redraw_queue SET status='done', updated_at=? WHERE id=?",
                                (now(), row["id"]))
                    changed = True
                elif st in ("failed", "stopped", "interrupted"):
                    con.execute("UPDATE redraw_queue SET status='failed', updated_at=? WHERE id=?",
                                (now(), row["id"]))
                    changed = True
        finally:
            rc.close()
        if changed:
            con.commit()
    finally:
        con.close()


def queue_finish(qid):
    """点「完成」：把队列项连同重绘结果图归档到 redraw_history，并从队列移除。"""
    con = _connect_index()
    try:
        r = con.execute("SELECT * FROM redraw_queue WHERE id=?", (int(qid),)).fetchone()
        if not r:
            return None, "队列项不存在"
        results = _results_of_run(r["run_id"], r["image_path"])
        first = results[0] if results else {}
        con.execute(
            """INSERT INTO redraw_history
               (qid,image_id,image_path,image_name,source_prompt,zh_prompt,new_prompt,new_negative,
                target,run_id,result_path,result_name,note,queued_at,finished_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (r["id"], r["image_id"], r["image_path"], r["image_name"], r["source_prompt"],
             r["zh_prompt"], r["new_prompt"], r["new_negative"], r["target"], r["run_id"],
             first.get("path") or "", first.get("name") or "", r["note"], r["created_at"], now()))
        con.execute("DELETE FROM redraw_queue WHERE id=?", (int(qid),))
        con.commit()
        return {"qid": r["id"], "results": len(results),
                "result_path": first.get("path") or ""}, ""
    finally:
        con.close()


def history_list(limit=200):
    con = _connect_index()
    try:
        rows = con.execute("SELECT * FROM redraw_history ORDER BY id DESC LIMIT ?",
                           (int(limit),)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["results"] = _results_of_run(d.get("run_id"), d.get("image_path"))
            out.append(d)
        return out
    finally:
        con.close()


def history_remove(hid):
    con = _connect_index()
    try:
        con.execute("DELETE FROM redraw_history WHERE id=?", (int(hid),))
        con.commit()
        return True
    finally:
        con.close()


def history_clear():
    con = _connect_index()
    try:
        n = con.execute("DELETE FROM redraw_history").rowcount
        con.commit()
        return n
    finally:
        con.close()


# ---------------- 提示词转换：英文 → 中文 → 目标模型 ----------------

def to_zh(qid):
    """把某项的英文原提示词翻成中文（供用户编辑），返回中文文本。"""
    item = None
    con = _connect_index()
    try:
        r = con.execute("SELECT * FROM redraw_queue WHERE id=?", (int(qid),)).fetchone()
        if r:
            item = _row(r)
    finally:
        con.close()
    if not item:
        return None, "队列项不存在"
    src = (item.get("source_prompt") or "").strip()
    if not src:
        return None, "这张图没有提取到提示词，无法翻译；请手动填写中文提示词"
    zh, prov, err = stx.translate_ex(src, direction="en2zh", use_cache=True)
    if err or not zh:
        return None, "翻译成中文失败：%s" % (err or "空响应")
    con = _connect_index()
    try:
        con.execute("UPDATE redraw_queue SET zh_prompt=?, updated_at=? WHERE id=?", (zh, now(), int(qid)))
        con.commit()
    finally:
        con.close()
    return {"zh": zh, "provider": prov}, ""


def to_target(qid, zh_text=None, target=None, provider=None):
    """把提示词转成目标模型的提示词（pg.convert），写回项的 new_prompt/new_negative。

    中文提示词（textarea 或库里已存的）优先；都没有时，回退用英文原提示词
    source_prompt 直接做 en2en（英文 → 目标模型格式），不翻译成中文。
    """
    con = _connect_index()
    try:
        r = con.execute("SELECT * FROM redraw_queue WHERE id=?", (int(qid),)).fetchone()
        if not r:
            return None, "队列项不存在"
        item = _row(r)
    finally:
        con.close()
    zh = (zh_text if zh_text is not None else item.get("zh_prompt") or "").strip()
    src_lang = "zh"
    if zh:
        text = zh
    else:
        # 中文框留空 → 直接用英文原提示词走 en2en
        text = (item.get("source_prompt") or "").strip()
        src_lang = "en"
        if not text:
            return None, "没有可转换的提示词：请先翻中文、手动填写中文，或确保这张图有原提示词"
    tgt = str(target or item.get("target") or "krea2").lower()
    if tgt not in pg.TARGETS:
        return None, "目标模型只能是 anima / krea2"
    res = pg.convert(text, target=tgt, use_llm=True, provider=provider, src_lang=src_lang)
    if not res.get("ok"):
        return None, res.get("error") or "转换失败"
    con = _connect_index()
    try:
        if src_lang == "en":
            # en2en：不动中文框（保持留空），只写目标模型结果
            con.execute("UPDATE redraw_queue SET target=?, new_prompt=?, new_negative=?, updated_at=? WHERE id=?",
                        (tgt, res.get("prompt") or "", res.get("negative") or "", now(), int(qid)))
        else:
            con.execute("UPDATE redraw_queue SET zh_prompt=?, target=?, new_prompt=?, new_negative=?, updated_at=? WHERE id=?",
                        (zh, tgt, res.get("prompt") or "", res.get("negative") or "", now(), int(qid)))
        con.commit()
    finally:
        con.close()
    return {
        "target": tgt, "prompt": res.get("prompt") or "", "negative": res.get("negative") or "",
        "fallback": res.get("fallback"), "warnings": res.get("warnings") or [],
        "provider": res.get("provider") or "", "model": res.get("model") or "",
        "src_lang": src_lang, "input_text": text,
    }, ""
