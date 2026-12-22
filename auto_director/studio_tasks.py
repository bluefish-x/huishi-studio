# -*- coding: utf-8 -*-
"""绘世出图工作台 · 自动化任务（取代原来的课题 + 素材库）。

一个自动化任务就是一条完整流水线：
  标签组 + 工作流 + 组合方式 → AI 批量生成提示词（可带变体）→ 串行出图（每条 N 张）

与旧课题模型的区别：
- 不再有「素材库 → 课题 → 变体」三层嵌套，标签直接写在任务里；
- 提示词由 prompt_generator 统一生成，不再用 {character}/{scene} 占位符模板拼接；
- 变体 = 同一标签组合让 AI 写 N 个不同版本；每条提示词再换 seed 出 M 张。

旧的 topics / assets / variants 表原样保留，只是不再被界面使用。
"""

import json
import re
import time

import prompt_generator as pg
import studio_workflows as sw

TASK_STATUS = ["draft", "ready", "running", "done", "failed"]
TASK_STATUS_LABEL = {"draft": "待生成提示词", "ready": "提示词就绪", "running": "出图中",
                     "done": "已完成", "failed": "失败"}
COMBO_MODES = [("cartesian", "笛卡尔积（全部组合）"), ("random", "随机抽取"), ("zip", "按位配对")]
COMBO_MODE_LABEL = dict(COMBO_MODES)

# ---- 上限：防止「组合数 × 变体数 × 张数」失控 ----
MAX_COMBOS = pg.MAX_BATCH          # 64，prompt_generator 自身的笛卡尔积上限
MAX_VARIANTS = 20                  # 每个组合最多几个变体
MAX_IMAGES_PER_PROMPT = 50
MAX_PROMPTS = 300                  # 提示词总数（组合 × 变体）
MAX_IMAGES = 1500                  # 单个任务出图总数

SCHEMA = """
CREATE TABLE IF NOT EXISTS auto_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    workflow_id INTEGER DEFAULT 0,
    target TEXT DEFAULT 'anima',
    groups_text TEXT DEFAULT '',
    matrix_json TEXT DEFAULT '',
    fixed_tags TEXT DEFAULT '',
    combo_mode TEXT DEFAULT 'cartesian',
    n_combos INTEGER DEFAULT 8,
    variant_count INTEGER DEFAULT 1,
    cross_diverse INTEGER DEFAULT 1,
    images_per_prompt INTEGER DEFAULT 1,
    aspect TEXT DEFAULT '9:16',
    megapixels REAL DEFAULT 1.0,
    seed_mode TEXT DEFAULT 'random',
    seed_value TEXT DEFAULT '',
    lora_overrides TEXT DEFAULT '[]',
    negative TEXT DEFAULT '',
    note TEXT DEFAULT '',
    status TEXT DEFAULT 'draft',
    error TEXT DEFAULT '',
    combo_total INTEGER DEFAULT 0,
    prompt_total INTEGER DEFAULT 0,
    image_total INTEGER DEFAULT 0,
    last_run_id INTEGER DEFAULT 0,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS task_prompts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    idx INTEGER DEFAULT 0,
    combo_index INTEGER DEFAULT 0,
    variant_no INTEGER DEFAULT 1,
    combo_label TEXT DEFAULT '',
    prompt TEXT NOT NULL,
    negative TEXT DEFAULT '',
    source TEXT DEFAULT 'ai',
    fallback INTEGER DEFAULT 0,
    fallback_reason TEXT DEFAULT '',
    warnings TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_prompts_task ON task_prompts(task_id);
"""


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _migrate(con):
    """旧库升级：补 matrix_json / cross_diverse 列（已有则跳过）。"""
    have = {r[1] for r in con.execute("PRAGMA table_info(auto_tasks)")}
    if "matrix_json" not in have:
        con.execute("ALTER TABLE auto_tasks ADD COLUMN matrix_json TEXT DEFAULT ''")
    if "cross_diverse" not in have:
        con.execute("ALTER TABLE auto_tasks ADD COLUMN cross_diverse INTEGER DEFAULT 1")
    con.commit()


def connect():
    con = sw.connect()
    sw.ensure_schema(con, "tasks", SCHEMA, _migrate, tables=("auto_tasks", "task_prompts"))
    return con


# ---------------- 标签矩阵 ----------------

MAX_MATRIX_ROWS = 20
MAX_MATRIX_COLS = 32


def clean_matrix(matrix):
    """把前端传来的矩阵收敛成规整的二维字符串数组。

    第一列是组名，之后每列是一个内容格；整行空白丢弃，行尾空白列裁掉。
    """
    if not isinstance(matrix, (list, tuple)):
        return []
    rows = []
    for row in matrix:
        if not isinstance(row, (list, tuple)):
            continue
        cells = [str(c or "").strip()[:120] for c in row[:MAX_MATRIX_COLS]]
        if not any(cells):
            continue
        rows.append(cells)
        if len(rows) >= MAX_MATRIX_ROWS:
            break
    width = 0
    for r in rows:
        while r and not r[-1]:
            r.pop()
        width = max(width, len(r))
    for r in rows:
        while len(r) < width:
            r.append("")
    return rows


def matrix_to_text(matrix):
    """矩阵 → 旧的 `组名: 选项1, 选项2` 文本（用于列表搜索 / 旧数据兼容）。"""
    lines = []
    for g in pg.matrix_to_groups(matrix):
        lines.append("%s: %s" % (g["name"], ", ".join(g["items"])))
    return "\n".join(lines)


def text_to_matrix(groups_text):
    """旧的文本标签组 → 矩阵（让老任务也能在矩阵界面里继续编辑）。"""
    rows = []
    for g in pg.parse_groups(groups_text):
        rows.append([g["name"]] + list(g["items"]))
    return clean_matrix(rows)


def _split_aspects(value):
    """画幅比例：支持单个，也支持「16:9,9:16」多比例（每条提示词按每个比例各出一套）。

    取值以 comfy_runner.ASPECTS 为准，不认识的丢掉——宁可少出图，也不要塞一个
    ComfyUI 认不出的比例导致整批失败。
    """
    if isinstance(value, (list, tuple)):
        raw = [str(x or "").strip() for x in value]
    else:
        raw = [x.strip() for x in re.split(r"[,，;；\s/]+", str(value or ""))]
    out = []
    for a in raw:
        if a and a not in out and a in sw.cr.ASPECTS:
            out.append(a)
    return out


def _matrix_of(f):
    """从已归一化的字段里取出矩阵（matrix 优先，其次 matrix_json）。"""
    m = f.get("matrix")
    if isinstance(m, (list, tuple)):
        return clean_matrix(m)
    raw = f.get("matrix_json")
    if raw:
        try:
            return clean_matrix(json.loads(raw))
        except Exception:
            return []
    return []


def _groups_of(f):
    """取任务的标签组：优先矩阵，没有矩阵就退回旧文本。"""
    m = _matrix_of(f)
    if m:
        return pg.matrix_to_groups(m)
    return pg.parse_groups(f.get("groups_text", ""))


# ---------------- 校验 / 预估 ----------------

def _int(v, default=0, lo=0, hi=10 ** 9):
    try:
        return max(lo, min(hi, int(v)))
    except Exception:
        return default


def _as_bool(v, default=True):
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _normalize(data):
    """把前端传来的表单收敛成合法字段。"""
    d = dict(data or {})
    # matrix 优先；已归一化过的数据只有 matrix_json，也要能读回来（否则含逗号的格子会被
    # groups_text 往返拆散）
    matrix = clean_matrix(d.get("matrix")) or _matrix_of(d)
    groups_text = str(d.get("groups_text", "") or "").strip()[:20000]
    if matrix:
        groups_text = matrix_to_text(matrix)
    out = {
        "title": str(d.get("title", "") or "").strip()[:120],
        "workflow_id": _int(d.get("workflow_id"), 0, 0),
        "target": str(d.get("target", "anima") or "anima").lower(),
        "groups_text": groups_text,
        "matrix_json": json.dumps(matrix, ensure_ascii=False) if matrix else "",
        "fixed_tags": str(d.get("fixed_tags", "") or "").strip()[:2000],
        "combo_mode": str(d.get("combo_mode", "cartesian") or "cartesian").lower(),
        "n_combos": _int(d.get("n_combos"), 8, 1, MAX_COMBOS),
        "variant_count": _int(d.get("variant_count"), 1, 1, MAX_VARIANTS),
        "cross_diverse": 1 if _as_bool(d.get("cross_diverse"), True) else 0,
        "images_per_prompt": _int(d.get("images_per_prompt"), 1, 1, MAX_IMAGES_PER_PROMPT),
        "aspect": ",".join(_split_aspects(d.get("aspect"))),
        "megapixels": 0.0,
        "seed_mode": str(d.get("seed_mode", "random") or "random").lower(),
        "seed_value": str(d.get("seed_value", "") or "").strip()[:200],
        "lora_overrides": json.dumps(_parse_lora(d.get("lora_overrides", "")), ensure_ascii=False),
        "negative": str(d.get("negative", "") or "").strip()[:2000],
        "note": str(d.get("note", "") or "").strip()[:2000],
    }
    try:
        out["megapixels"] = max(0.0, min(16.0, float(d.get("megapixels") or 0)))
    except Exception:
        out["megapixels"] = 0.0
    if out["target"] not in pg.TARGETS:
        out["target"] = "anima"
    if out["combo_mode"] not in COMBO_MODE_LABEL:
        out["combo_mode"] = "cartesian"
    if out["seed_mode"] not in ("random", "fixed", "list"):
        out["seed_mode"] = "random"
    return out


def _parse_lora(text):
    """`name=weight` 每行一个，或直接给 JSON 数组。"""
    s = str(text or "").strip()
    if not s:
        return []
    if s.startswith("["):
        try:
            arr = json.loads(s)
            if isinstance(arr, list):
                return [{"name": str(x.get("name", "")), "weight": float(x.get("weight", 1))}
                        for x in arr if isinstance(x, dict) and x.get("name")]
        except Exception:
            pass
    out = []
    for ln in s.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        if "=" in ln:
            name, w = ln.rsplit("=", 1)
        else:
            name, w = ln, "1"
        name = name.strip()
        if not name:
            continue
        try:
            weight = float(w.strip())
        except Exception:
            weight = 1.0
        out.append({"name": name, "weight": weight})
    return out


def estimate(data):
    """不调 LLM，只算清楚这个任务会产出多少组合 / 提示词 / 图片，以及是否超限。

    组合数用 prompt_generator 的真实解析结果（含片段库解析与去重），
    不用「各组长度相乘」估算——因为解析后重复的组合会被合并掉。
    """
    f = _normalize(data)
    groups = _groups_of(f)
    if not groups:
        return {"ok": False, "error": "请先填写标签组"}
    combos, info, err = pg.combine_groups(groups, f["fixed_tags"], f["combo_mode"], f["n_combos"])
    if err:
        return {"ok": False, "error": err, "raw_total": info.get("total") or 0}
    unique = len(combos)
    prompt_total = unique * f["variant_count"]
    aspects = _split_aspects(f.get("aspect")) or ["9:16"]
    image_total = prompt_total * f["images_per_prompt"] * len(aspects)
    warnings = list(info.get("warnings") or [])
    if info.get("duplicates_removed"):
        warnings.append("解析后有 %d 个组合与其它组合重复（标签不在片段库里会被忽略），已合并" %
                        info["duplicates_removed"])
    over = []
    if prompt_total > MAX_PROMPTS:
        over.append("提示词 %d 条超过上限 %d" % (prompt_total, MAX_PROMPTS))
    if image_total > MAX_IMAGES:
        over.append("出图 %d 张超过上限 %d" % (image_total, MAX_IMAGES))
    return {
        "ok": True,
        "raw_total": info.get("raw_total") or 0,
        "unique": unique,
        "duplicates_removed": info.get("duplicates_removed") or 0,
        "variant_count": f["variant_count"],
        "prompt_total": prompt_total,
        "images_per_prompt": f["images_per_prompt"],
        "aspects": aspects,
        "aspect_count": len(aspects),
        "image_total": image_total,
        "group_count": info.get("group_count") or 0,
        "groups": info.get("groups") or [],
        "limits": {"max_combos": MAX_COMBOS, "max_variants": MAX_VARIANTS,
                   "max_prompts": MAX_PROMPTS, "max_images": MAX_IMAGES},
        "warnings": warnings,
        "over": over,
        "labels": [c["label"] for c in combos[:60]],
    }


# ---------------- CRUD ----------------

def _brief(r):
    d = dict(r)
    d["status_label"] = TASK_STATUS_LABEL.get(d.get("status"), d.get("status"))
    d["combo_mode_label"] = COMBO_MODE_LABEL.get(d.get("combo_mode"), d.get("combo_mode"))
    try:
        d["loras"] = json.loads(d.get("lora_overrides") or "[]")
    except Exception:
        d["loras"] = []
    # 矩阵：老任务没有 matrix_json，就从旧文本转一份，前端照样能用矩阵编辑
    d["matrix"] = _matrix_of(d) or text_to_matrix(d.get("groups_text", ""))
    return d


def list_tasks(q="", status="", con=None):
    own = con is None
    if own:
        con = connect()
    try:
        where, args = [], []
        if q:
            like = "%" + q + "%"
            where.append("(title LIKE ? OR groups_text LIKE ? OR note LIKE ?)")
            args += [like, like, like]
        if status:
            where.append("status = ?")
            args.append(status)
        sql = "SELECT * FROM auto_tasks"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC"
        return [_brief(r) for r in con.execute(sql, args).fetchall()]
    finally:
        if own:
            con.close()


def get_task(tid, con=None, with_prompts=True):
    own = con is None
    if own:
        con = connect()
    try:
        r = con.execute("SELECT * FROM auto_tasks WHERE id=?", (int(tid),)).fetchone()
        if not r:
            return None
        d = _brief(r)
        if with_prompts:
            d["prompts"] = [dict(x) for x in con.execute(
                "SELECT * FROM task_prompts WHERE task_id=? ORDER BY idx, id", (int(tid),)).fetchall()]
        d["prompt_count"] = con.execute("SELECT COUNT(*) FROM task_prompts WHERE task_id=?",
                                        (int(tid),)).fetchone()[0]
        if d.get("workflow_id"):
            try:
                d["workflow"] = sw.get_workflow(int(d["workflow_id"]), con)
            except Exception:
                d["workflow"] = None
        return d
    finally:
        if own:
            con.close()


def save_task(data, con=None):
    own = con is None
    if own:
        con = connect()
    try:
        f = _normalize(data)
        if not f["title"]:
            return None, "任务名称不能为空"
        if not f["groups_text"]:
            return None, "请先填写标签组"
        est = estimate(f)
        if not est.get("ok"):
            return None, est.get("error") or "标签组无法解析"
        if est["over"]:
            return None, "；".join(est["over"]) + "。请减少标签、变体数或每条张数"
        if f["workflow_id"]:
            wf = sw.get_workflow(f["workflow_id"], con)
            if not wf:
                return None, "绑定的工作流不存在"
        ts = now()
        tid = data.get("id")
        fields = dict(f)
        fields.update({
            "combo_total": est["unique"], "prompt_total": est["prompt_total"],
            "image_total": est["image_total"], "updated_at": ts,
        })
        if tid:
            old = con.execute("SELECT * FROM auto_tasks WHERE id=?", (int(tid),)).fetchone()
            if not old:
                return None, "任务不存在"
            # 标签 / 目标模型 / 组合方式 / 变体数变了，旧的提示词就对不上了：清掉并回到待生成
            stale_keys = ("groups_text", "matrix_json", "fixed_tags", "target", "combo_mode",
                          "n_combos", "variant_count", "cross_diverse")
            if any(str(old[k] or "") != str(fields[k] or "") for k in stale_keys):
                con.execute("DELETE FROM task_prompts WHERE task_id=?", (int(tid),))
                fields["status"] = "draft"
                fields["error"] = ""
            con.execute("UPDATE auto_tasks SET " + ", ".join(k + "=?" for k in fields) + " WHERE id=?",
                        list(fields.values()) + [int(tid)])
        else:
            fields["created_at"] = ts
            fields["status"] = "draft"
            cols = ", ".join(fields.keys())
            qs = ", ".join("?" for _ in fields)
            con.execute("INSERT INTO auto_tasks (%s) VALUES (%s)" % (cols, qs), list(fields.values()))
            tid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
        con.commit()
        return get_task(tid, con), ""
    finally:
        if own:
            con.close()


def delete_task(tid, con=None):
    own = con is None
    if own:
        con = connect()
    try:
        con.execute("DELETE FROM task_prompts WHERE task_id=?", (int(tid),))
        con.execute("DELETE FROM auto_tasks WHERE id=?", (int(tid),))
        con.commit()
        return True
    finally:
        if own:
            con.close()


def duplicate_task(tid, con=None):
    """复制任务：配置与提示词整份带走，原任务一动不动。

    新任务用新标题、清掉运行记录；状态/统计保留，这样只改比例或工作流就能
    直接出图。一旦改了矩阵等 stale_keys，save_task 会照常清空旧提示词重建。
    """
    own = con is None
    if own:
        con = connect()
    try:
        src = con.execute("SELECT * FROM auto_tasks WHERE id=?", (int(tid),)).fetchone()
        if not src:
            return None, "任务不存在"
        fields = dict(src)
        fields.pop("id", None)
        fields["title"] = (str(src["title"] or "")[:117] + " 副本")[:120]
        fields["last_run_id"] = 0
        ts = now()
        fields["created_at"] = ts
        fields["updated_at"] = ts
        cols = ", ".join(fields.keys())
        qs = ", ".join("?" for _ in fields)
        con.execute("INSERT INTO auto_tasks (%s) VALUES (%s)" % (cols, qs), list(fields.values()))
        new_id = con.execute("SELECT last_insert_rowid()").fetchone()[0]

        prompts = con.execute(
            "SELECT * FROM task_prompts WHERE task_id=? ORDER BY idx, id", (int(tid),)).fetchall()
        if prompts:
            cols_p = ["task_id", "idx", "combo_index", "variant_no", "combo_label", "prompt",
                      "negative", "source", "fallback", "fallback_reason", "warnings",
                      "created_at", "updated_at"]
            con.executemany(
                "INSERT INTO task_prompts (%s) VALUES (%s)" % (", ".join(cols_p),
                                                              ", ".join("?" for _ in cols_p)),
                [(new_id, p["idx"], p["combo_index"], p["variant_no"], p["combo_label"],
                  p["prompt"], p["negative"], p["source"], p["fallback"], p["fallback_reason"],
                  p["warnings"], ts, ts) for p in prompts])
        con.commit()
        return get_task(new_id, con), ""
    finally:
        if own:
            con.close()


def set_status(tid, status, error="", con=None):
    own = con is None
    if own:
        con = connect()
    try:
        if status not in TASK_STATUS:
            return None, "未知状态"
        con.execute("UPDATE auto_tasks SET status=?, error=?, updated_at=? WHERE id=?",
                    (status, (error or "")[:800], now(), int(tid)))
        con.commit()
        return get_task(tid, con), ""
    finally:
        if own:
            con.close()


# ---------------- 提示词生成 ----------------

def generate_prompts(tid, use_llm=True, con=None, provider=None):
    """调 prompt_generator 批量生成提示词（含变体），整体替换该任务已有的提示词。"""
    own = con is None
    if own:
        con = connect()
    try:
        t = con.execute("SELECT * FROM auto_tasks WHERE id=?", (int(tid),)).fetchone()
        if not t:
            return None, "任务不存在"
        est = estimate(dict(t))
        if not est.get("ok"):
            return None, est.get("error") or "标签组无法解析"
        if est["over"]:
            return None, "；".join(est["over"])
        con.execute("UPDATE auto_tasks SET status='draft', error='', updated_at=? WHERE id=?", (now(), int(tid)))
        con.commit()
        res = pg.batch(fixed_tags=t["fixed_tags"], target=t["target"],
                       mode=t["combo_mode"], n=int(t["n_combos"] or 8), use_llm=bool(use_llm),
                       matrix=_matrix_of(dict(t)) or None,
                       variants=int(t["variant_count"] or 1), provider=provider,
                       cross_diverse=bool(_as_bool(t["cross_diverse"], True) if "cross_diverse" in t.keys() else True))
        if not res.get("ok"):
            con.execute("UPDATE auto_tasks SET status='failed', error=?, updated_at=? WHERE id=?",
                        ((res.get("error") or "生成失败")[:800], now(), int(tid)))
            con.commit()
            return None, res.get("error") or "生成失败"
        ts = now()
        con.execute("DELETE FROM task_prompts WHERE task_id=?", (int(tid),))
        for it in res.get("items") or []:
            con.execute(
                """INSERT INTO task_prompts (task_id,idx,combo_index,variant_no,combo_label,prompt,negative,
                                             source,fallback,fallback_reason,warnings,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (int(tid), int(it.get("index") or 0), int(it.get("combo_index") or 0),
                 int(it.get("variant_no") or 1), str(it.get("label") or "")[:300],
                 str(it.get("prompt") or ""), str(it.get("negative") or ""),
                 "兜底" if it.get("fallback") else "AI", 1 if it.get("fallback") else 0,
                 str(it.get("fallback_reason") or "")[:500],
                 json.dumps(it.get("warnings") or [], ensure_ascii=False), ts, ts))
        n = len(res.get("items") or [])
        con.execute("UPDATE auto_tasks SET status=?, prompt_total=?, combo_total=?, error='', updated_at=? WHERE id=?",
                    ("ready", n, res.get("combo_total") or 0, ts, int(tid)))
        con.commit()
        d = get_task(tid, con)
        d["gen_warnings"] = res.get("warnings") or []
        d["gen_provider"] = res.get("provider") or ""
        d["gen_model"] = res.get("model") or ""
        return d, ""
    finally:
        if own:
            con.close()


def update_prompt(pid, prompt=None, negative=None, con=None):
    own = con is None
    if own:
        con = connect()
    try:
        r = con.execute("SELECT * FROM task_prompts WHERE id=?", (int(pid),)).fetchone()
        if not r:
            return None, "提示词不存在"
        p = r["prompt"] if prompt is None else str(prompt or "").strip()
        n = r["negative"] if negative is None else str(negative or "").strip()
        if not p:
            return None, "提示词不能为空"
        con.execute("UPDATE task_prompts SET prompt=?, negative=?, source='手动', fallback=0, updated_at=? WHERE id=?",
                    (p, n, now(), int(pid)))
        con.commit()
        return dict(con.execute("SELECT * FROM task_prompts WHERE id=?", (int(pid),)).fetchone()), ""
    finally:
        if own:
            con.close()


def delete_prompt(pid, con=None):
    own = con is None
    if own:
        con = connect()
    try:
        r = con.execute("SELECT task_id FROM task_prompts WHERE id=?", (int(pid),)).fetchone()
        if not r:
            return False, "提示词不存在"
        con.execute("DELETE FROM task_prompts WHERE id=?", (int(pid),))
        tid = int(r["task_id"])
        n = con.execute("SELECT COUNT(*) FROM task_prompts WHERE task_id=?", (tid,)).fetchone()[0]
        con.execute("UPDATE auto_tasks SET prompt_total=?, status=?, updated_at=? WHERE id=?",
                    (n, "ready" if n else "draft", now(), tid))
        con.commit()
        return True, ""
    finally:
        if own:
            con.close()


def add_prompt(tid, prompt, negative="", combo_label="手动添加", con=None):
    """手动补一条提示词（AI 生成的结果不理想时用）。"""
    own = con is None
    if own:
        con = connect()
    try:
        p = str(prompt or "").strip()
        if not p:
            return None, "提示词不能为空"
        nxt = con.execute("SELECT COALESCE(MAX(idx),0)+1 FROM task_prompts WHERE task_id=?",
                          (int(tid),)).fetchone()[0]
        ts = now()
        con.execute(
            """INSERT INTO task_prompts (task_id,idx,combo_index,variant_no,combo_label,prompt,negative,
                                         source,fallback,fallback_reason,warnings,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (int(tid), nxt, 0, 1, str(combo_label or "")[:300], p, str(negative or "").strip(),
             "手动", 0, "", "[]", ts, ts))
        n = con.execute("SELECT COUNT(*) FROM task_prompts WHERE task_id=?", (int(tid),)).fetchone()[0]
        con.execute("UPDATE auto_tasks SET prompt_total=?, status=?, updated_at=? WHERE id=?",
                    (n, "ready", ts, int(tid)))
        con.commit()
        return dict(con.execute("SELECT * FROM task_prompts WHERE task_id=? ORDER BY id DESC LIMIT 1",
                                (int(tid),)).fetchone()), ""
    finally:
        if own:
            con.close()
