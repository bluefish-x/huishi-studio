# -*- coding: utf-8 -*-
"""绘世出图工作台 · Phase 3：串行出图引擎 + 轮次控制 + 导演桥。

- 运行计划：课题 → N 轮 × 每轮 M 张；Seed 随机/固定/列表；比例/MP；LoRA 覆盖；输出节点
- 串行队列：提交 /prompt → 轮询 /history → 定位输出（容忍日期归档器移动）→ 记录
- 状态：running / paused / waiting_director / failed / stopped / completed / interrupted / stopping
- 暂停=当前图完成后不再提交；停止=未开始的不再提交（当前图默认等完成）；失败可重试/跳过
- 导演桥：bridge/round_N.json；等待下一轮提示词后继续
- 记录：runs / run_jobs 表 + runs.jsonl；输出图片进入日期目录（由现有归档器移动）
"""

import copy
import hashlib
import json
import random
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import comfy_runner as cr
import local_auth as la
import studio_topics as st
import studio_translate as stx
import studio_workflows as sw

HERE = Path(__file__).resolve().parent
OUTPUT = cr.OUTPUT
RUNS_JSONL = HERE / "runs.jsonl"
BRIDGE_DIR = HERE / "bridge"
COMFY_BASE = cr.BASE
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
ACTIVE = ("running", "paused", "waiting_director", "stopping")
JOB_TIMEOUT = 1200  # 单张上限 20 分钟
POLL = 1.5


class _Aborted(Exception):
    """用户请求停止/暂停导致当前这张图被主动放弃（不是失败，不该记成错误）。"""


def _split_aspects(value):
    """把「16:9,9:16」/「16:9 9:16」/「16:9；9:16」拆成比例列表，去重保序。

    允许的取值以 comfy_runner.ASPECTS 为准；不认识的直接丢掉（宁可少出图，
    也不要塞一个 ComfyUI 认不出的比例导致整批失败）。
    """
    if isinstance(value, (list, tuple)):
        raw = [str(x or "").strip() for x in value]
    else:
        raw = [x.strip() for x in re.split(r"[,，;；\s/]+", str(value or ""))]
    out = []
    for a in raw:
        if not a or a in out:
            continue
        if a not in cr.ASPECTS:
            _warn("忽略不认识的画幅比例：%s（可用：%s）" % (a, " / ".join(sorted(cr.ASPECTS))))
            continue
        out.append(a)
    return out

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER DEFAULT 0,
    topic_title TEXT DEFAULT '',
    workflow_id INTEGER DEFAULT 0,
    workflow_name TEXT DEFAULT '',
    mode TEXT DEFAULT 'auto',
    status TEXT DEFAULT 'queued',
    rounds INTEGER DEFAULT 1,
    per_round INTEGER DEFAULT 1,
    current_round INTEGER DEFAULT 0,
    plan_json TEXT DEFAULT '{}',
    error TEXT DEFAULT '',
    created_at TEXT,
    started_at TEXT,
    updated_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS run_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    job_index INTEGER DEFAULT 0,
    round_no INTEGER DEFAULT 1,
    slot INTEGER DEFAULT 1,
    prompt TEXT DEFAULT '',
    prompt_zh TEXT DEFAULT '',
    negative TEXT DEFAULT '',
    seed INTEGER DEFAULT 0,
    seed_mode TEXT DEFAULT 'random',
    seed_value TEXT DEFAULT '',
    aspect TEXT DEFAULT '',
    input_image TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    note TEXT DEFAULT '',
    scene TEXT DEFAULT '',
    action TEXT DEFAULT '',
    shot TEXT DEFAULT '',
    source TEXT DEFAULT '结构化',
    variant_id INTEGER DEFAULT 0,
    prompt_id TEXT DEFAULT '',
    error TEXT DEFAULT '',
    elapsed REAL DEFAULT 0,
    output_path TEXT DEFAULT '',
    output_name TEXT DEFAULT '',
    output_sha256 TEXT DEFAULT '',
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_run_jobs_run ON run_jobs(run_id);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
CREATE TABLE IF NOT EXISTS run_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT DEFAULT '',
    status TEXT DEFAULT 'running',
    error TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS run_batch_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    seq INTEGER DEFAULT 1,
    topic_id INTEGER DEFAULT 0,
    topic_title TEXT DEFAULT '',
    mode TEXT DEFAULT 'auto',
    per_round INTEGER DEFAULT 1,
    total_rounds INTEGER DEFAULT 1,
    status TEXT DEFAULT 'pending',
    run_id INTEGER DEFAULT 0,
    error TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_batch_items_batch ON run_batch_items(batch_id);
CREATE INDEX IF NOT EXISTS idx_batch_items_run ON run_batch_items(run_id);
"""


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def connect():
    con = sw.connect()
    sw.ensure_schema(con, "runner", SCHEMA, _migrate,
                     tables=("runs", "run_jobs", "run_batches", "run_batch_items"))
    return con


def _migrate(con):
    """旧库升级：run_jobs 补 negative / aspect 列。"""
    try:
        have = {r[1] for r in con.execute("PRAGMA table_info(run_jobs)")}
        if "negative" not in have:
            con.execute("ALTER TABLE run_jobs ADD COLUMN negative TEXT DEFAULT ''")
        # 每张图可以有独立比例：同一套提示词出 16:9 + 9:16 两张
        if "aspect" not in have:
            con.execute("ALTER TABLE run_jobs ADD COLUMN aspect TEXT DEFAULT ''")
        # 图生图重绘：这张图要读的输入图（图片库里的绝对路径）
        if "input_image" not in have:
            con.execute("ALTER TABLE run_jobs ADD COLUMN input_image TEXT DEFAULT ''")
        con.commit()
    except Exception as e:
        # 迁移失败会让「每条提示词独立负面」静默失效，出图结果不对却查不出原因
        _warn("run_jobs 迁移失败：%r" % (e,))


def _warn(msg):
    """把关键异常写到 stderr（应用把 stdout/stderr 重定向到日志文件）。"""
    try:
        import sys as _s
        _s.stderr.write("[studio_runner %s] %s\n" % (now(), msg))
        _s.stderr.flush()
    except Exception:
        pass


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


INDEX_DB = OUTPUT / "索引" / "index.sqlite"


def _index_lookup(name):
    """按文件名到图片索引里查真实路径（O(1) 级别的 SQL 查找）。

    归档器把图移进日期目录后，run_jobs 里存的相对路径会失效；这时查索引比
    OUTPUT.rglob(name) 全盘递归快几个数量级。索引不存在或没命中返回 None。
    """
    if not name:
        return None
    try:
        import sqlite3
        if not INDEX_DB.exists():
            return None
        con = sqlite3.connect(str(INDEX_DB), timeout=3)
        try:
            r = con.execute("SELECT path FROM images WHERE name=? ORDER BY mtime DESC, id DESC LIMIT 1",
                            (name,)).fetchone()
        finally:
            con.close()
        if not r or not r[0]:
            return None
        p = OUTPUT / r[0]
        return p if p.is_file() else None
    except Exception:
        return None


def _comfy_ok():
    try:
        with OPENER.open(COMFY_BASE + "/system_stats", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def _pick_seed(mode, value, idx, wf_seed=""):
    mode = mode or "random"
    if mode == "fixed":
        try:
            return int(str(value).strip() or str(wf_seed).strip())
        except Exception:
            return random.randint(0, 2 ** 50 - 1)
    if mode == "list":
        parts = [x for x in re.split(r"[,\s;，、]+", str(value or "").strip()) if x]
        ints = []
        for x in parts:
            try:
                ints.append(int(x))
            except Exception:
                pass
        if ints:
            return ints[idx % len(ints)]
        return random.randint(0, 2 ** 50 - 1)
    return random.randint(0, 2 ** 50 - 1)


def _extract_comfy_error(hist):
    stt = hist.get("status") or {}
    msgs = []
    for m in stt.get("messages") or []:
        try:
            if isinstance(m, (list, tuple)) and len(m) >= 2:
                kind, data = m[0], m[1]
                if kind == "execution_error" and isinstance(data, dict):
                    ex = data.get("exception_message") or data.get("exception_type") or ""
                    node = data.get("node_type") or data.get("node_id") or ""
                    if ex:
                        msgs.append(("%s: %s" % (node, ex)).strip(": ")[:500])
                elif kind == "execution_interrupted":
                    msgs.append("ComfyUI 执行被中断")
        except Exception:
            pass
    return "；".join(msgs) or json.dumps(stt, ensure_ascii=True)[:500]


class Runner:
    def __init__(self):
        self.lock = threading.RLock()
        self.thread = None
        self.thread_run = None
        BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
        self._recover()

    # ---------------- 基础查询 ----------------

    def _recover(self):
        """启动时：正在跑的 Run/Job 标为 interrupted；暂停/等待类保留。"""
        con = connect()
        try:
            rows = con.execute("SELECT * FROM runs WHERE status IN ('running','stopping','queued','paused')").fetchall()
            for r in rows:
                rid = r["id"]
                runj = con.execute("SELECT * FROM run_jobs WHERE run_id=? AND status='running'", (rid,)).fetchall()
                if runj:
                    con.execute("UPDATE run_jobs SET status='interrupted', error=?, finished_at=?, updated_at=? WHERE run_id=? AND status='running'",
                                ("应用重启，当前任务被中断；可重试", now(), now(), rid))
                if r["status"] in ("running", "stopping", "queued") or runj:
                    con.execute("UPDATE runs SET status='interrupted', error=?, updated_at=?, finished_at=? WHERE id=?",
                                ("应用重启，运行被中断；可重试失败/中断的任务", now(), now(), rid))
            # 批量：重启时正在跑的批次暂停，当前项标记 paused；可重试当前运行或跳过
            for b in con.execute("SELECT * FROM run_batches WHERE status='running'").fetchall():
                con.execute("UPDATE run_batches SET status='paused', error=?, updated_at=? WHERE id=?",
                            ("应用重启，批量运行暂停；可重试当前课题，或“跳过当前并继续”", now(), b["id"]))
                con.execute("UPDATE run_batch_items SET status='paused', updated_at=? WHERE batch_id=? AND status='running'",
                            (now(), b["id"]))
            con.commit()
        finally:
            con.close()

    def _run(self, con, run_id):
        r = con.execute("SELECT * FROM runs WHERE id=?", (int(run_id),)).fetchone()
        return dict(r) if r else None

    def _jobs(self, con, run_id):
        return [dict(x) for x in con.execute("SELECT * FROM run_jobs WHERE run_id=? ORDER BY job_index", (int(run_id),)).fetchall()]

    def _job(self, con, job_id):
        r = con.execute("SELECT * FROM run_jobs WHERE id=?", (int(job_id),)).fetchone()
        return dict(r) if r else None

    def active_run_id(self, con=None):
        own = con is None
        if own:
            con = connect()
        r = con.execute("SELECT id FROM runs WHERE status IN ('running','paused','waiting_director','stopping') ORDER BY id DESC LIMIT 1").fetchone()
        if own:
            con.close()
        return r["id"] if r else 0

    def _bridge_path(self, round_no):
        return BRIDGE_DIR / ("round_%d.json" % int(round_no))

    def _read_bridge(self, round_no):
        p = self._bridge_path(round_no)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _write_bridge(self, run, next_round, jobs):
        BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
        prompts = []
        for j in sorted([x for x in jobs if x["round_no"] == next_round], key=lambda x: x["slot"]):
            prompts.append({"slot": j["slot"], "prompt_en": j["prompt"], "prompt_zh": j["prompt_zh"], "note": j["note"]})
        data = {
            "run_id": run["id"], "topic": run["topic_title"], "round": int(next_round),
            "created_at": now(),
            "hint": "改写 prompt_en（英文，执行用）或 prompt_zh（中文阅读）后，在工作台点“读取导演桥”→“继续下一轮”；直接改本文件也会被读取。",
            "prompts": prompts,
        }
        p = self._bridge_path(next_round)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return p

    def _append_jsonl(self, rec):
        try:
            RUNS_JSONL.parent.mkdir(parents=True, exist_ok=True)
            with open(RUNS_JSONL, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as e:
            # 写失败会静默丢运行历史，排查问题时才发现记录不全
            _warn("runs.jsonl 写入失败：%r" % (e,))

    # ---------------- 对外：详情/列表 ----------------

    def detail(self, run_id, with_comfy=False):
        con = connect()
        try:
            run = self._run(con, run_id)
            if not run:
                return None
            jobs = self._jobs(con, run_id)
            try:
                plan = json.loads(run.get("plan_json") or "{}")
            except Exception:
                plan = {}
            counts = {}
            for j in jobs:
                counts[j["status"]] = counts.get(j["status"], 0) + 1
            bridge = None
            if run["status"] == "waiting_director":
                next_round = int(run.get("current_round") or 0) + 1
                b = self._read_bridge(next_round)
                bridge = {"round": next_round, "path": str(self._bridge_path(next_round)),
                          "rel": "bridge/round_%d.json" % next_round, "data": b}
            for j in jobs:
                j["image_url"] = ("/api/run-image/%d/%d" % (run["id"], j["id"])) if j["status"] == "success" and j["output_name"] else ""
            out = {"run": run, "jobs": jobs, "plan": plan, "counts": counts,
                   "total": len(jobs), "done": sum(1 for j in jobs if j["status"] in ("success", "failed", "skipped", "canceled", "interrupted")),
                   "bridge": bridge, "bridge_dir": str(BRIDGE_DIR), "runs_jsonl": str(RUNS_JSONL),
                   "active_run_id": self.active_run_id(con)}
            if with_comfy:
                out["comfy"] = _comfy_ok()
            return out
        finally:
            con.close()

    def list_runs(self, status="", limit=80):
        con = connect()
        try:
            if status:
                rows = con.execute("SELECT * FROM runs WHERE status=? ORDER BY id DESC LIMIT ?", (status, int(limit))).fetchall()
            else:
                rows = con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                jobs = con.execute("SELECT status, COUNT(*) AS n FROM run_jobs WHERE run_id=? GROUP BY status", (d["id"],)).fetchall()
                counts = {x["status"]: x["n"] for x in jobs}
                d["counts"] = counts
                d["total"] = sum(counts.values())
                d["done"] = sum(v for k, v in counts.items() if k in ("success", "failed", "skipped", "canceled", "interrupted"))
                try:
                    d["plan"] = json.loads(d.get("plan_json") or "{}")
                except Exception:
                    d["plan"] = {}
                d.pop("plan_json", None)
                out.append(d)
            return out
        finally:
            con.close()

    def image_path(self, run_id, job_id):
        """定位某个 job 的输出图。前端每看一张图都会调，所以优先走 O(1) 路径：
        先用库里存的相对路径，再退到图片索引按文件名查，最后才全盘扫描。"""
        con = connect()
        try:
            j = self._job(con, job_id)
        finally:
            con.close()
        if not j or j["run_id"] != int(run_id):
            return None
        name = j.get("output_name") or ""
        rel = j.get("output_path") or ""
        if rel:
            p = OUTPUT / rel
            if p.exists():
                return p
        if name:
            # 归档器移动过文件时 rel 会失效 → 先查图片索引（哈希/名称查找），比 rglob 快几个数量级
            p = _index_lookup(name)
            if p is not None:
                return p
            return cr.scan_output(name)
        return None

    # ---------------- 对外：开始 ----------------

    def start_task_run(self, task_id):
        """从「自动化任务」启动一次运行：每条提示词 × images_per_prompt 张，串行跑完。

        与 start_run（旧的课题模型）并存，互不影响；两者共用同一套 worker 与运行表。
        """
        if not _comfy_ok():
            return None, "ComfyUI（127.0.0.1:8188）未连接，无法开始运行"
        with self.lock:
            con = connect()
            try:
                act = self.active_run_id(con)
                if act:
                    return None, "已有运行 #%d 正在进行/暂停/等待；请先停止或完成它" % act
                ab = con.execute("SELECT id FROM run_batches WHERE status IN ('running','paused') "
                                 "ORDER BY id DESC LIMIT 1").fetchone()
                if ab:
                    return None, "批量运行 #%d 正在进行/暂停中；请先处理当前课题或停止整批" % ab["id"]
                t = con.execute("SELECT * FROM auto_tasks WHERE id=?", (int(task_id),)).fetchone()
                if not t:
                    return None, "任务不存在"
                t = dict(t)
                prompts = [dict(x) for x in con.execute(
                    "SELECT * FROM task_prompts WHERE task_id=? ORDER BY idx, id", (int(task_id),)).fetchall()]
                if not prompts:
                    return None, "任务还没有提示词；请先点「生成提示词」"
                wf = sw.get_workflow(int(t.get("workflow_id") or 0), con)
                if not wf:
                    return None, "任务没有绑定工作流"
                if not wf.get("ready"):
                    return None, "绑定的工作流尚未就绪（先在工作流库导入模板/映射）"
                mapping = wf.get("mapping") or {}
                kind = mapping.get("kind") or ("t2i" if mapping.get("prompt") else "other")
                if kind != "t2i" or mapping.get("upscale"):
                    return None, "目前只支持文生图工作流；图生图/超分请等重绘功能上线"
                if not mapping.get("prompt"):
                    return None, "工作流没有提示词映射，无法自动写入提示词"
                if not wf.get("template_png_path") or not Path(wf["template_png_path"]).exists():
                    return None, "工作流模板 PNG 不存在；请先重新导入模板"
                chosen = wf.get("output_nodes") or mapping.get("output_candidates") or []
                if not chosen:
                    return None, "工作流未选择输出节点"
                per = max(1, min(50, int(t.get("images_per_prompt") or 1)))
                # 多比例：aspect 字段可以是「16:9,9:16」这样的列表，每条提示词按每个比例各出 per 张。
                # 单个比例时行为与原来完全一致。
                aspects = [a for a in _split_aspects(t.get("aspect"))] or ["9:16"]
                try:
                    loras = ["%s=%s" % (x["name"], x["weight"])
                             for x in json.loads(t.get("lora_overrides") or "[]")]
                except Exception:
                    loras = []
                try:
                    wf_seed = str(wf.get("seed_value") or "")
                except Exception:
                    wf_seed = ""
                plan = {
                    "task_id": t["id"], "topic_id": 0, "topic_title": t["title"],
                    "workflow_id": wf["id"], "workflow_name": wf.get("display") or wf.get("name"),
                    "mode": "auto", "rounds": len(prompts), "per_round": per * len(aspects),
                    "total_jobs": len(prompts) * per * len(aspects),
                    "aspect": aspects[0], "aspects": aspects,
                    "megapixels": float(t.get("megapixels") or 1.0),
                    "seed_mode": t.get("seed_mode") or "random", "seed_value": t.get("seed_value") or "",
                    "loras": loras, "output_nodes": [str(x) for x in chosen],
                    "template": wf.get("template_png") or "", "prompt_target": mapping.get("prompt"),
                    "negative": t.get("negative") or "", "timeout": JOB_TIMEOUT,
                    "source": "task",
                }
                ts = now()
                con.execute(
                    """INSERT INTO runs (topic_id,topic_title,workflow_id,workflow_name,mode,status,rounds,per_round,current_round,plan_json,created_at,started_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (0, t["title"], wf["id"], wf.get("display") or wf.get("name"), "auto", "queued",
                     len(prompts), per, 0, json.dumps(plan, ensure_ascii=False), ts, ts, ts))
                run_id = con.execute("SELECT last_insert_rowid()").fetchone()[0]
                job_index = 0
                for pi, p in enumerate(prompts):
                    slot = 0
                    for asp in aspects:
                        for k in range(per):
                            slot += 1
                            seed = _pick_seed(t.get("seed_mode"), t.get("seed_value"), job_index, wf_seed)
                            note = p.get("combo_label") or ""
                            if len(aspects) > 1:
                                note = "%s · %s" % (note, asp) if note else asp
                            con.execute(
                                """INSERT INTO run_jobs (run_id,job_index,round_no,slot,prompt,prompt_zh,negative,seed,seed_mode,seed_value,aspect,status,note,scene,action,shot,source,variant_id,updated_at)
                                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                (run_id, job_index, pi + 1, slot, p.get("prompt") or "", "",
                                 p.get("negative") or "", seed, t.get("seed_mode") or "random",
                                 t.get("seed_value") or "", asp, "pending", note,
                                 "", "", "", p.get("source") or "AI", int(p.get("id") or 0), ts))
                            job_index += 1
                con.execute("UPDATE runs SET status='running', started_at=?, updated_at=? WHERE id=?", (ts, ts, run_id))
                con.execute("UPDATE auto_tasks SET status='running', error='', last_run_id=?, updated_at=? WHERE id=?",
                            (run_id, ts, int(task_id)))
                con.commit()
                rid = run_id
            finally:
                con.close()
        self._ensure_worker(rid)
        return self.detail(rid, with_comfy=True), ""

    def start_redraw_run(self, items, cfg=None):
        """从重绘队列启动一次 I2I 运行。

        items: [{image_path, prompt, negative, seed, aspect, redraw_queue_id}, ...]
               每项 = 一张输入图 × 一套已转换好的提示词。
        cfg:    {workflow_id, denoise, megapixels, per_image, seed_mode, seed_value}
               per_image = 每张输入图换 seed 出几张。
        """
        cfg = cfg or {}
        items = [dict(x) for x in (items or []) if x.get("image_path")]
        if not items:
            return None, "重绘队列里没有可执行的项"
        if not _comfy_ok():
            return None, "ComfyUI（127.0.0.1:8188）未连接，无法开始重绘"
        for it in items:
            p = Path(it["image_path"])
            if not p.is_file():
                return None, "输入图不存在：%s" % it["image_path"]
            # 拒绝 output 目录之外的输入图：避免把任意本地文件通过重绘上传给 ComfyUI
            if not la.path_allowed(p, [OUTPUT]):
                return None, "输入图不在 output 目录内，拒绝重绘：%s" % it["image_path"]
        with self.lock:
            con = connect()
            try:
                act = self.active_run_id(con)
                if act:
                    return None, "已有运行 #%d 在进行/暂停/等待；请先结束它" % act
                ab = con.execute("SELECT id FROM run_batches WHERE status IN ('running','paused') "
                                 "ORDER BY id DESC LIMIT 1").fetchone()
                if ab:
                    return None, "批量运行 #%d 进行中；请先处理" % ab["id"]
                wf = sw.get_workflow(int(cfg.get("workflow_id") or 0), con)
                if not wf:
                    return None, "重绘配置里没有选工作流，或工作流不存在"
                if not wf.get("ready"):
                    return None, "选中的工作流尚未就绪（先在工作流页导入模板并标为就绪）"
                mapping = wf.get("mapping") or {}
                imgs = mapping.get("image_inputs") or []
                if not imgs:
                    return None, "选中的工作流没有 LoadImage 输入图映射，不能用于图生图重绘"
                if not mapping.get("prompt"):
                    return None, "选中的工作流没有提示词映射，无法写入重绘提示词"
                if not wf.get("template_png_path") or not Path(wf["template_png_path"]).exists():
                    return None, "工作流模板 PNG 不存在；请重新导入"
                chosen = wf.get("output_nodes") or mapping.get("output_candidates") or []
                if not chosen:
                    return None, "工作流未选择输出节点"
                per = max(1, min(20, int(cfg.get("per_image") or 1)))
                seed_mode = cfg.get("seed_mode") or "random"
                seed_value = cfg.get("seed_value") or ""
                mp = float(cfg.get("megapixels") or 1.0)
                denoise = max(0.0, min(1.0, float(cfg.get("denoise") or 0.5)))
                try:
                    wf_seed = str(wf.get("seed_value") or "")
                except Exception:
                    wf_seed = ""
                plan = {
                    "task_id": 0, "topic_id": 0, "topic_title": "重绘队列",
                    "workflow_id": wf["id"], "workflow_name": wf.get("display_name") or wf.get("name"),
                    "mode": "auto", "rounds": len(items), "per_round": per,
                    "total_jobs": len(items) * per,
                    "aspect": "", "aspects": [],
                    "megapixels": mp, "seed_mode": seed_mode, "seed_value": seed_value,
                    "loras": [], "output_nodes": [str(x) for x in chosen],
                    "template": wf.get("template_png") or "", "prompt_target": mapping.get("prompt"),
                    "negative": "", "timeout": JOB_TIMEOUT,
                    "source": "redraw", "kind": "i2i", "denoise": denoise,
                }
                ts = now()
                con.execute(
                    """INSERT INTO runs (topic_id,topic_title,workflow_id,workflow_name,mode,status,rounds,per_round,current_round,plan_json,created_at,started_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (0, "重绘队列（%d 张）" % len(items), wf["id"], wf.get("display_name") or wf.get("name"),
                     "auto", "queued", len(items), per, 0, json.dumps(plan, ensure_ascii=False), ts, ts, ts))
                run_id = con.execute("SELECT last_insert_rowid()").fetchone()[0]
                job_index = 0
                for ii, it in enumerate(items):
                    for k in range(per):
                        seed = _pick_seed(seed_mode, seed_value, job_index, wf_seed)
                        note = Path(it["image_path"]).name
                        if per > 1:
                            note = "%s · 第%d张" % (note, k + 1)
                        con.execute(
                            """INSERT INTO run_jobs (run_id,job_index,round_no,slot,prompt,prompt_zh,negative,seed,seed_mode,seed_value,aspect,input_image,status,note,source,updated_at)
                               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (run_id, job_index, ii + 1, k + 1, it.get("prompt") or "", it.get("prompt_zh") or "",
                             it.get("negative") or "", seed, seed_mode, seed_value, it.get("aspect") or "",
                             it["image_path"], "pending", note, "redraw", ts))
                        job_index += 1
                con.execute("UPDATE runs SET status='running', started_at=?, updated_at=? WHERE id=?", (ts, ts, run_id))
                con.commit()
                rid = run_id
            finally:
                con.close()
        self._ensure_worker(rid)
        return self.detail(rid, with_comfy=True), ""

    def start_upscale_run(self, items, cfg=None):
        """从超分队列启动一次 4x 超分运行。

        items: [{image_path, upscale_queue_id}, ...]
        cfg:   {workflow_id}（须为 kind=upscale 的工作流）
        复用 runs/run_jobs 机制，只是 plan.kind='upscale'，_execute_job 会跳过
        提示词/seed/negative 注入，仅上传输入图写进 LoadImage。
        """
        cfg = cfg or {}
        items = [dict(x) for x in (items or []) if x.get("image_path")]
        if not items:
            return None, "超分队列里没有可执行的项"
        if not _comfy_ok():
            return None, "ComfyUI（127.0.0.1:8188）未连接，无法开始超分"
        for it in items:
            p = Path(it["image_path"])
            if not p.is_file():
                return None, "输入图不存在：%s" % it["image_path"]
            if not la.path_allowed(p, [OUTPUT]):
                return None, "输入图不在 output 目录内，拒绝超分：%s" % it["image_path"]
        with self.lock:
            con = connect()
            try:
                act = self.active_run_id(con)
                if act:
                    return None, "已有运行 #%d 在进行/暂停/等待；请先结束它" % act
                ab = con.execute("SELECT id FROM run_batches WHERE status IN ('running','paused') "
                                 "ORDER BY id DESC LIMIT 1").fetchone()
                if ab:
                    return None, "批量运行 #%d 进行中；请先处理" % ab["id"]
                wf = sw.get_workflow(int(cfg.get("workflow_id") or 0), con)
                if not wf:
                    return None, "超分配置里没有选工作流，或工作流不存在"
                if not wf.get("ready"):
                    return None, "超分工作流尚未就绪"
                mapping = wf.get("mapping") or {}
                if mapping.get("kind") != "upscale":
                    return None, "选中的工作流不是超分工作流（kind≠upscale）"
                imgs = mapping.get("image_inputs") or []
                if not imgs:
                    return None, "超分工作流没有 LoadImage 输入图映射"
                if not wf.get("template_png_path") or not Path(wf["template_png_path"]).exists():
                    return None, "超分工作流模板 PNG 不存在；请重新导入"
                chosen = wf.get("output_nodes") or mapping.get("output_candidates") or []
                if not chosen:
                    return None, "超分工作流未选择输出节点"
                plan = {
                    "task_id": 0, "topic_id": 0, "topic_title": "超分队列",
                    "workflow_id": wf["id"], "workflow_name": wf.get("display_name") or wf.get("name"),
                    "mode": "auto", "rounds": len(items), "per_round": 1,
                    "total_jobs": len(items), "aspect": "", "aspects": [],
                    "megapixels": 0, "seed_mode": "fixed", "seed_value": "0",
                    "loras": [], "output_nodes": [str(x) for x in chosen],
                    "template": wf.get("template_png") or "", "prompt_target": "",
                    "negative": "", "timeout": JOB_TIMEOUT,
                    "source": "upscale", "kind": "upscale",
                }
                ts = now()
                con.execute(
                    """INSERT INTO runs (topic_id,topic_title,workflow_id,workflow_name,mode,status,rounds,per_round,current_round,plan_json,created_at,started_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (0, "超分队列（%d 张）" % len(items), wf["id"], wf.get("display_name") or wf.get("name"),
                     "auto", "queued", len(items), 1, 0, json.dumps(plan, ensure_ascii=False), ts, ts, ts))
                run_id = con.execute("SELECT last_insert_rowid()").fetchone()[0]
                for ii, it in enumerate(items):
                    con.execute(
                        """INSERT INTO run_jobs (run_id,job_index,round_no,slot,prompt,prompt_zh,negative,seed,seed_mode,seed_value,aspect,input_image,status,note,source,updated_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (run_id, ii, ii + 1, 1, "", "", "", 0, "fixed", "0", "",
                         it["image_path"], "pending", Path(it["image_path"]).name, "upscale", ts))
                con.execute("UPDATE runs SET status='running', started_at=?, updated_at=? WHERE id=?", (ts, ts, run_id))
                con.commit()
                rid = run_id
            finally:
                con.close()
        self._ensure_worker(rid)
        return self.detail(rid, with_comfy=True), ""

    def start_run(self, topic_id, mode="auto", overrides=None, batch_item_id=0):
        overrides = overrides or {}
        mode = "director" if overrides.get("mode", mode) == "director" else "auto"
        if not _comfy_ok():
            return None, "ComfyUI（127.0.0.1:8188）未连接，无法开始运行"
        with self.lock:
            con = connect()
            try:
                act = self.active_run_id(con)
                if act:
                    return None, "已有运行 #%d 正在进行/暂停/等待；请先停止或完成它" % act
                if not batch_item_id:
                    ab = con.execute("SELECT id FROM run_batches WHERE status IN ('running','paused') ORDER BY id DESC LIMIT 1").fetchone()
                    if ab:
                        return None, "批量运行 #%d 正在进行/暂停中；请先处理当前课题或停止整批" % ab["id"]
                t = st.get_topic(int(topic_id), con)
                if not t:
                    return None, "课题不存在"
                wf = sw.get_workflow(int(t.get("workflow_id") or 0), con)
                if not wf:
                    return None, "课题没有绑定工作流"
                if not wf.get("ready"):
                    return None, "绑定的工作流尚未就绪（先在工作流库导入模板/映射）"
                mapping = wf.get("mapping") or {}
                kind = mapping.get("kind") or ("t2i" if mapping.get("prompt") else "other")
                if kind != "t2i" or mapping.get("upscale"):
                    return None, "P3 目前只支持文生图工作流（如 自动化示例一）；超分/图生图请用独立工作流"
                if not mapping.get("prompt"):
                    return None, "工作流没有提示词映射，无法自动写入提示词"
                if not wf.get("template_png_path") or not Path(wf["template_png_path"]).exists():
                    return None, "工作流模板 PNG 不存在；请先重新导入模板"
                chosen = wf.get("output_nodes") or mapping.get("output_candidates") or []
                if not chosen:
                    return None, "工作流未选择输出节点"
                try:
                    per = int(overrides["per_round"]) if overrides.get("per_round") not in (None, "") else int(t.get("images_per_round") or 0)
                    rounds = int(overrides["total_rounds"]) if overrides.get("total_rounds") not in (None, "") else int(t.get("total_rounds") or 0)
                except Exception:
                    return None, "每轮张数 / 总轮数必须是整数"
                if per < 1 or rounds < 1:
                    return None, "课题还没设置每轮张数 / 总轮数；请先在课题编辑器或 AI 补全里填写（或在批量队列里为本课题设置）"
                per = min(50, per); rounds = min(100, rounds)
                variants = t.get("variants") or []
                if not variants:
                    return None, "课题还没有变体；请先在课题编辑器保存并重新组装变体"
                total_jobs = rounds * per
                wf_seed = ""
                try:
                    wf_seed = str(wf.get("seed_value") or "")
                except Exception:
                    pass
                loras = ["%s=%s" % (x["name"], x["weight"]) for x in (t.get("effective_loras") or [])]
                plan = {
                    "topic_id": t["id"], "topic_title": t["title"], "workflow_id": wf["id"], "workflow_name": wf.get("display") or wf.get("name"),
                    "mode": mode, "rounds": rounds, "per_round": per, "total_jobs": total_jobs,
                    "aspect": t.get("aspect") or "9:16", "megapixels": float(t.get("megapixels") or 1.0),
                    "seed_mode": t.get("seed_mode") or "random", "seed_value": t.get("seed_value") or "",
                    "loras": loras, "output_nodes": [str(x) for x in chosen],
                    "template": wf.get("template_png") or "", "prompt_target": mapping.get("prompt"),
                    "negative": t.get("negative") or "", "timeout": JOB_TIMEOUT,
                }
                ts = now()
                con.execute(
                    """INSERT INTO runs (topic_id,topic_title,workflow_id,workflow_name,mode,status,rounds,per_round,current_round,plan_json,created_at,started_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (t["id"], t["title"], wf["id"], wf.get("display") or wf.get("name"), mode, "queued", rounds, per, 0,
                     json.dumps(plan, ensure_ascii=False), ts, ts, ts),
                )
                run_id = con.execute("SELECT last_insert_rowid()").fetchone()[0]
                vlist = sorted(variants, key=lambda v: (v.get("round_no") or 0, v.get("idx") if v.get("idx") is not None else 0, v.get("id") or 0))
                for i in range(total_jobs):
                    rnd = i // per + 1
                    slot = i % per + 1
                    # 变体多于计划张数时均匀取，避免只用到最前面几个（同一场景/动作）
                    v = vlist[(i * len(vlist)) // max(1, total_jobs)]
                    seed = _pick_seed(t.get("seed_mode"), t.get("seed_value"), i, wf_seed)
                    con.execute(
                        """INSERT INTO run_jobs (run_id,job_index,round_no,slot,prompt,prompt_zh,seed,seed_mode,seed_value,status,note,scene,action,shot,source,variant_id,updated_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (run_id, i, rnd, slot, v.get("prompt") or "", v.get("prompt_zh") or v.get("prompt") or "",
                         seed, t.get("seed_mode") or "random", t.get("seed_value") or "", "pending", v.get("note") or "",
                         v.get("scene") or "", v.get("action") or "", v.get("shot") or "", v.get("source") or "结构化",
                         int(v.get("id") or 0), ts),
                    )
                con.execute("UPDATE runs SET status='running', started_at=?, updated_at=? WHERE id=?", (ts, ts, run_id))
                if batch_item_id:
                    con.execute("UPDATE run_batch_items SET run_id=?, status='running', error='', updated_at=? WHERE id=?",
                                (run_id, ts, int(batch_item_id)))
                con.commit()
                rid = run_id
            finally:
                con.close()
        self._ensure_worker(rid)
        return self.detail(rid, with_comfy=True), ""

    # ---------------- 线程/worker ----------------

    def _ensure_worker(self, run_id):
        # 重试 / 跳过 / 继续都会重新拉起 worker，顺手把任务状态同步回 running
        self._sync_task(run_id)
        if self.thread and self.thread.is_alive():
            if self.thread_run == int(run_id):
                return
            if self.thread is threading.current_thread():
                # 当前 worker 正在收尾并启动下一批：另起线程，避免等待自己
                self.thread = None
            else:
                # 旧运行的 worker 正在收尾：等它结束，避免两个 worker 同时跑
                self.thread.join(timeout=5)
                if self.thread.is_alive():
                    return
        self.thread_run = int(run_id)
        self.thread = threading.Thread(target=self._worker, args=(int(run_id),), daemon=True, name="huishi-runner-%d" % run_id)
        self.thread.start()

    def _worker(self, run_id):
        try:
            self._worker_loop(run_id)
        except Exception as e:
            # 关键：worker 线程里任何未捕获异常都会让线程静默死掉，run 永远停在 running，
            # 「停止」「重试」都推不动，用户只能重启应用。这里把状态落成 failed 交还控制权。
            _warn("worker 崩溃 run#%s：%r" % (run_id, e))
            try:
                self._abort_run(run_id, "运行线程异常：%r" % (e,))
            except Exception as e2:
                _warn("worker 崩溃后收尾失败 run#%s：%r" % (run_id, e2))
            try:
                self._append_jsonl({"time": now(), "run_id": int(run_id), "status": "worker_crashed",
                                    "error": repr(e)[:1000]})
            except Exception as e2:
                _warn("worker 崩溃记录写入失败 run#%s：%r" % (run_id, e2))
        finally:
            try:
                self._sync_task(run_id)
            except Exception as e2:
                _warn("任务状态回写失败 run#%s：%r" % (run_id, e2))
            try:
                self._batch_refresh(run_id)
            except Exception as e2:
                _warn("批次状态刷新失败 run#%s：%r" % (run_id, e2))

    def _sync_task(self, run_id):
        """把运行状态回写到自动化任务（任务页的状态标签靠它）。失败不影响主流程。"""
        try:
            con = connect()
            try:
                r = con.execute("SELECT status, plan_json FROM runs WHERE id=?", (int(run_id),)).fetchone()
                if not r:
                    return
                try:
                    plan = json.loads(r["plan_json"] or "{}")
                except Exception:
                    plan = {}
                tid = plan.get("task_id")
                if not tid:
                    return
                stt = r["status"]
                if stt in ("running", "stopping", "paused", "waiting_director", "queued"):
                    new = "running"
                elif stt == "completed":
                    new = "done"
                else:
                    new = "failed"
                con.execute("UPDATE auto_tasks SET status=?, updated_at=? WHERE id=? AND status<>?",
                            (new, now(), int(tid), new))
                con.commit()
            finally:
                con.close()
        except Exception as e:
            # 任务页状态标签会一直停在旧值，用户以为任务还在跑
            _warn("任务状态回写失败 run#%s：%r" % (run_id, e))

    def _should_abort(self, run_id):
        """等待出图期间轮询：运行是否已被要求停止或暂停。"""
        try:
            con = connect()
            try:
                r = con.execute("SELECT status FROM runs WHERE id=?", (int(run_id),)).fetchone()
            finally:
                con.close()
            return (not r) or r["status"] in ("stopping", "stopped", "paused", "completed")
        except Exception:
            return False

    def _interrupt_comfy(self, prompt_id=""):
        """通知 ComfyUI 中断当前正在生成的任务。失败不影响本地状态收敛。"""
        try:
            cr.http_json("POST", "/interrupt", {}, timeout=10)
        except Exception as e:
            _warn("ComfyUI /interrupt 调用失败（%s）：%r" % (prompt_id, e))

    def _abort_run(self, run_id, err):
        """worker 异常退出时的兜底：把卡住的 run/job 收敛成明确终态，保留可重试性。

        故意不动 pending 任务：run 落成 failed 后，用户点「重试」或「跳过」当前失败任务时
        retry_job / skip_job 会把 run 重新置为 running 并另起 worker，剩余队列自动接着跑，
        不需要一张张手动恢复。
        """
        err = (err or "运行线程异常")[:1000]
        with self.lock:
            con = connect()
            try:
                ts = now()
                con.execute("UPDATE run_jobs SET status='failed', error=?, finished_at=?, updated_at=? "
                            "WHERE run_id=? AND status='running'",
                            (err, ts, ts, int(run_id)))
                con.execute("UPDATE runs SET status='failed', error=?, updated_at=?, finished_at=? "
                            "WHERE id=? AND status IN ('running','stopping','queued')",
                            (err, ts, ts, int(run_id)))
                con.commit()
            finally:
                con.close()

    def _worker_loop(self, run_id):
        while True:
            with self.lock:
                con = connect()
                try:
                    run = self._run(con, run_id)
                    if not run:
                        return
                    stt = run["status"]
                    if stt == "stopping":
                        self._cancel_pending(con, run_id)
                        self._set_finished(con, run_id, "stopped", run.get("error") or "")
                        con.commit()
                        return
                    if stt != "running":
                        return
                    jobs = self._jobs(con, run_id)
                    pend = [j for j in jobs if j["status"] == "pending"]
                    if not pend:
                        self._finalize(con, run_id)
                        con.commit()
                        return
                    job = pend[0]
                    ts = now()
                    con.execute("UPDATE run_jobs SET status='running', prompt_id='', error='', started_at=?, finished_at='', updated_at=? WHERE id=?",
                                (ts, ts, job["id"]))
                    con.execute("UPDATE runs SET current_round=?, updated_at=? WHERE id=?", (job["round_no"], ts, run_id))
                    con.commit()
                    jid = job["id"]
                finally:
                    con.close()
            # 执行当前 Job（不持锁）
            self._execute_job(run_id, jid)
            with self.lock:
                cont = self._after_job(run_id, jid)
            if not cont:
                return

    def _after_job(self, run_id, job_id):
        con = connect()
        try:
            run = self._run(con, run_id)
            job = self._job(con, job_id)
            if not run or not job:
                return False
            if job["status"] == "canceled":
                # 用户在出图途中叫停：整次运行收成 stopped，不再往下跑
                self._cancel_pending(con, run_id)
                self._set_finished(con, run_id, "stopped", job.get("error") or "")
                con.commit()
                return False
            if job["status"] == "failed":
                if run["status"] == "stopping":
                    self._cancel_pending(con, run_id)
                    self._set_finished(con, run_id, "stopped", job.get("error") or "")
                    con.commit()
                    return False
                con.execute("UPDATE runs SET status='failed', error=?, updated_at=?, finished_at=? WHERE id=?",
                            ((job.get("error") or "任务失败")[:800], now(), now(), run_id))
                con.commit()
                return False
            if job["status"] != "success":
                # 不应出现；保守结束
                con.execute("UPDATE runs SET status='failed', error=?, updated_at=?, finished_at=? WHERE id=?",
                            ("任务状态异常：%s" % job["status"], now(), now(), run_id))
                con.commit()
                return False
            if run["status"] == "stopping":
                self._cancel_pending(con, run_id)
                self._set_finished(con, run_id, "stopped", "")
                con.commit()
                return False
            jobs = self._jobs(con, run_id)
            pend = [j for j in jobs if j["status"] == "pending"]
            if not pend:
                self._finalize(con, run_id)
                con.commit()
                return False
            # 导演模式：当前轮结束且后面还有轮 → 等待导演提示词
            if run.get("mode") == "director":
                same_round = [j for j in pend if j["round_no"] == job["round_no"]]
                later = [j for j in pend if j["round_no"] > job["round_no"]]
                if not same_round and later:
                    nxt = min(j["round_no"] for j in later)
                    self._write_bridge(run, nxt, jobs)
                    con.execute("UPDATE runs SET status='waiting_director', current_round=?, updated_at=? WHERE id=?",
                                (job["round_no"], now(), run_id))
                    con.commit()
                    return False
            if run["status"] == "paused":
                con.commit()
                return False
            return run["status"] == "running"
        finally:
            con.close()

    def _cancel_pending(self, con, run_id):
        ts = now()
        con.execute("UPDATE run_jobs SET status='canceled', error=?, finished_at=?, updated_at=? WHERE run_id=? AND status='pending'",
                    ("已停止，未提交", ts, ts, int(run_id)))

    def _set_finished(self, con, run_id, status, error=""):
        ts = now()
        con.execute("UPDATE runs SET status=?, error=?, updated_at=?, finished_at=? WHERE id=?",
                    (status, (error or "")[:800], ts, ts, int(run_id)))

    def _finalize(self, con, run_id):
        jobs = self._jobs(con, run_id)
        failed = [j for j in jobs if j["status"] in ("failed", "interrupted")]
        canceled = [j for j in jobs if j["status"] == "canceled"]
        if failed:
            self._set_finished(con, run_id, "failed", failed[0].get("error") or "任务失败")
        elif canceled:
            self._set_finished(con, run_id, "stopped", "")
        else:
            self._set_finished(con, run_id, "completed", "")

    # ---------------- 执行单个 Job ----------------

    def _locate_output(self, images, timeout=60):
        """按 history 的 images 列表定位本地文件。

        先用 subfolder 拼精确路径（O(1)），命中失败才全盘 rglob——旧实现对每张图
        每 0.5 秒做一次全盘递归，output 里有几万张图时这里就是整个出图流程的瓶颈。
        """
        items = [(im.get("filename"), im.get("subfolder", "") or "")
                 for im in images if im.get("filename")]
        if not items:
            return []
        t0 = time.time()
        found = []
        scanned = set()
        for fn, sub in items:
            target = None
            while time.time() - t0 < timeout:
                cand = cr.exact_output_path(fn, sub)
                if cand is None and fn not in scanned:
                    # 精确路径没有 → 全盘扫一次；同一文件名只扫一次，不反复递归
                    scanned.add(fn)
                    cand = cr.scan_output(fn)
                if cand is not None and cr.wait_size_stable(cand, tries=10, interval=0.25):
                    target = cand
                    break
                time.sleep(0.5)
            if target:
                found.append(target)
        return found

    def _execute_job(self, run_id, job_id):
        con = connect()
        try:
            run = self._run(con, run_id)
            job = self._job(con, job_id)
            if not run or not job:
                return
            try:
                plan = json.loads(run.get("plan_json") or "{}")
            except Exception:
                plan = {}
            wf = sw.get_workflow(int(run["workflow_id"]), con)
        finally:
            con.close()
        if not wf:
            self._job_fail(run_id, job_id, "工作流不存在", 0, "")
            return
        t0 = time.time()
        pid = ""
        try:
            mapping = wf.get("mapping") or {}
            tpl = Path(wf.get("template_png_path") or "")
            if not tpl.exists():
                raise RuntimeError("模板 PNG 不存在：%s" % tpl)
            t, _w, _h = cr.ix.read_png(tpl)
            pr = copy.deepcopy(json.loads(t["prompt"]))
            # 纯超分（UpscaleModelLoader + ImageUpscaleWithModel）：只有 LoadImage 一个输入，
            # 没有提示词/seed/negative/分辨率节点。只上传图并写进 LoadImage，其余注入全跳过。
            # 注意必须在写 prompt/seed 之前分流，否则会因「映射失效」误判失败。
            if plan.get("kind") == "upscale":
                if not (job.get("input_image") or "").strip():
                    raise RuntimeError("超分任务缺少输入图")
                up = cr.upload_image(job["input_image"])
                if not cr.apply_input_image(pr, up["value"]):
                    raise RuntimeError("工作流里没有 LoadImage 节点，无法做超分")
            else:
                # I2I 重绘：先把这张 job 的输入图上传到 ComfyUI，再写进 LoadImage 节点。
                # 用 ComfyUI input 目录里的文件名（不是绝对路径），这正是 LoadImage 要的格式。
                if plan.get("kind") == "i2i" and (job.get("input_image") or "").strip():
                    up = cr.upload_image(job["input_image"])
                    if not cr.apply_input_image(pr, up["value"]):
                        raise RuntimeError("工作流里没有 LoadImage 节点，无法做图生图重绘")
                    cr.apply_denoise(pr, plan.get("denoise") or 0.5)
                changed = cr.apply_prompt(pr, job["prompt"])
                if not changed:
                    raise RuntimeError("未能写入提示词（提示词节点映射失效）")
                # 负面提示词：优先用每条任务自己的，其次用运行级的。
                # （原来这里从没调用过 apply_negative，plan 里的 negative 一直是摆设。）
                neg = (job.get("negative") or "").strip() or (plan.get("negative") or "").strip()
                if neg:
                    cr.apply_negative(pr, neg)
                seed_changed = cr.apply_seed(pr, int(job["seed"]))
                if not seed_changed:
                    raise RuntimeError("未能写入 Seed（Seed 节点映射失效）")
                # 比例：优先用这张图自己的（多比例出图），否则用运行级的
                cr.apply_resolution(pr, (job.get("aspect") or plan.get("aspect")) or None,
                                    plan.get("megapixels") or None)
                if plan.get("loras"):
                    cr.apply_loras(pr, plan["loras"])
            chosen = set(str(x) for x in (plan.get("output_nodes") or []))
            kept = []
            for nid, node in list(pr.items()):
                if "saveimage" not in cr.cls(node).lower():
                    continue
                r = cr.ref_id(cr.inp(node).get("images"))
                is_prev = bool(r and r in pr and "previewimage" in cr.cls(pr[r]).lower())
                if is_prev or (chosen and nid not in chosen):
                    pr.pop(nid, None)
                else:
                    kept.append(nid)
            if not kept:
                raise RuntimeError("没有可用的输出节点（SaveImage 全被移除）")
            prefix = "HUISHI_R%d_T%d_R%d_%d" % (int(run_id), int(run["topic_id"]), int(job["round_no"]), int(job["slot"]))
            for nid in kept:
                cr.inp(pr[nid])["filename_prefix"] = prefix

            # 提交
            try:
                resp = cr.http_json("POST", "/prompt", {"prompt": pr, "client_id": "huishi_studio"}, timeout=60)
            except urllib.error.HTTPError as e:
                try:
                    body = e.read().decode("utf-8", errors="replace")
                except Exception:
                    body = ""
                try:
                    j = json.loads(body)
                    err = json.dumps(j.get("node_errors") or j.get("error") or j, ensure_ascii=False)[:700]
                except Exception:
                    err = (body or str(e.reason))[:700]
                raise RuntimeError("ComfyUI 拒绝提交（HTTP %s）：%s" % (e.code, err))
            except Exception as e:
                raise RuntimeError("提交 ComfyUI 失败：%r" % (e,))
            pid = str(resp.get("prompt_id") or "")
            if not pid:
                raise RuntimeError("ComfyUI 未返回 prompt_id：%s" % json.dumps(resp, ensure_ascii=False)[:500])
            # 记下 prompt_id（便于查队列/排错）
            with self.lock:
                c2 = connect()
                try:
                    c2.execute("UPDATE run_jobs SET prompt_id=?, updated_at=? WHERE id=?", (pid, now(), job_id))
                    c2.commit()
                finally:
                    c2.close()

            # 等历史
            deadline = t0 + float(plan.get("timeout") or JOB_TIMEOUT)
            hist = None
            last_note = 0
            while time.time() < deadline:
                # 停止/暂停要能立刻生效：原来这个循环只等 ComfyUI 出图，用户点「停止」后
                # 最多要等一整张图（上限 20 分钟）才有反应，看起来就像停不下来。
                if self._should_abort(run_id):
                    self._interrupt_comfy(pid)
                    raise _Aborted("已请求停止，正在生成的这张图已中断")
                try:
                    h = cr.http_json("GET", "/history/" + pid, timeout=20)
                except Exception:
                    h = {}
                if pid in h:
                    hist = h[pid]
                    break
                if time.time() - last_note > 20:
                    last_note = time.time()
                time.sleep(POLL)
            if hist is None:
                raise RuntimeError("等待 ComfyUI 超时（%ds，prompt_id=%s）；任务可能仍在队列中，可稍后重试/跳过" % (int(plan.get("timeout") or JOB_TIMEOUT), pid))
            stt = hist.get("status") or {}
            if stt.get("status_str") == "error":
                raise RuntimeError("ComfyUI 执行错误：%s" % _extract_comfy_error(hist))
            images = []
            for out in (hist.get("outputs") or {}).values():
                for im in out.get("images", []) or []:
                    if im.get("type", "output") == "output":
                        images.append(im)
            if not images:
                raise RuntimeError("ComfyUI 完成但 outputs 里没有图片；%s" % json.dumps(hist.get("outputs") or {}, ensure_ascii=True)[:300])
            files = self._locate_output(images, timeout=60)
            if not files:
                raise RuntimeError("ComfyUI 完成但未找到输出文件（可能仍在归档/被移动）：%s" % ", ".join(str(im.get("filename")) for im in images))
            out = files[0]
            # 再等文件稳定
            last = -1
            for _ in range(12):
                try:
                    sz = out.stat().st_size
                except Exception:
                    break
                if sz == last and sz > 0:
                    break
                last = sz
                time.sleep(0.25)
            try:
                rel = str(out.relative_to(OUTPUT)).replace("\\", "/")
            except Exception:
                rel = str(out)
            try:
                sha = _sha256(out)
            except Exception:
                sha = ""
            elapsed = round(time.time() - t0, 1)
            with self.lock:
                c2 = connect()
                try:
                    c2.execute(
                        """UPDATE run_jobs SET status='success', error='', elapsed=?, output_path=?, output_name=?, output_sha256=?, finished_at=?, updated_at=? WHERE id=?""",
                        (elapsed, rel, out.name, sha, now(), now(), job_id))
                    c2.execute("UPDATE runs SET updated_at=? WHERE id=?", (now(), run_id))
                    c2.commit()
                finally:
                    c2.close()
            self._append_jsonl({
                "time": now(), "run_id": run_id, "job_id": job_id, "topic_id": run.get("topic_id"), "topic": run.get("topic_title"),
                "round": job["round_no"], "slot": job["slot"], "status": "success",
                "prompt": job["prompt"], "prompt_zh": job["prompt_zh"], "seed": job["seed"],
                "aspect": (job.get("aspect") or plan.get("aspect")), "megapixels": plan.get("megapixels"), "loras": plan.get("loras"),
                "prompt_id": pid, "elapsed": elapsed, "output": rel, "output_name": out.name, "sha256": sha,
                "outputs": [rel],
            })
        except _Aborted as e:
            # 用户主动停的：这张图记成 canceled（可重试），不是 failed
            elapsed = round(time.time() - t0, 1)
            self._job_cancel(run_id, job_id, str(e), elapsed, pid)
            return
        except Exception as e:
            elapsed = round(time.time() - t0, 1)
            self._job_fail(run_id, job_id, str(e) or repr(e), elapsed, pid, job=job, run=run, plan=plan)
            return

    def _job_cancel(self, run_id, job_id, note, elapsed, pid):
        """把被用户中断的这张图收敛成 canceled，保留可重试性。"""
        with self.lock:
            c2 = connect()
            try:
                c2.execute("UPDATE run_jobs SET status='canceled', error=?, elapsed=?, prompt_id=?, "
                           "finished_at=?, updated_at=? WHERE id=?",
                           ((note or "")[:500], elapsed, pid or "", now(), now(), job_id))
                c2.execute("UPDATE runs SET updated_at=? WHERE id=?", (now(), run_id))
                c2.commit()
            finally:
                c2.close()

    def _job_fail(self, run_id, job_id, err, elapsed, pid, job=None, run=None, plan=None):
        err = (err or "任务失败")[:1000]
        with self.lock:
            c2 = connect()
            try:
                if job is None or run is None:
                    job = self._job(c2, job_id)
                    run = self._run(c2, run_id)
                    try:
                        plan = json.loads(run.get("plan_json") or "{}") if run else {}
                    except Exception:
                        plan = {}
                c2.execute("UPDATE run_jobs SET status='failed', error=?, elapsed=?, prompt_id=?, finished_at=?, updated_at=? WHERE id=?",
                           (err, elapsed, pid or (job.get("prompt_id") if job else ""), now(), now(), job_id))
                c2.execute("UPDATE runs SET updated_at=? WHERE id=?", (now(), run_id))
                c2.commit()
            finally:
                c2.close()
        self._append_jsonl({
            "time": now(), "run_id": run_id, "job_id": job_id, "topic_id": run.get("topic_id") if run else 0,
            "topic": run.get("topic_title") if run else "", "round": job["round_no"] if job else 0, "slot": job["slot"] if job else 0,
            "status": "failed", "prompt": job["prompt"] if job else "", "prompt_zh": job["prompt_zh"] if job else "",
            "seed": job["seed"] if job else 0, "aspect": (plan or {}).get("aspect"), "megapixels": (plan or {}).get("megapixels"),
            "prompt_id": pid, "elapsed": elapsed, "error": err,
        })

    # ---------------- 批量运行（多课题队列） ----------------

    def _batch_detail_con(self, con, batch_id):
        b = con.execute("SELECT * FROM run_batches WHERE id=?", (int(batch_id),)).fetchone()
        if not b:
            return None
        batch = dict(b)
        items = [dict(x) for x in con.execute("SELECT * FROM run_batch_items WHERE batch_id=? ORDER BY seq, id", (int(batch_id),)).fetchall()]
        counts = {}
        current_run_id = 0
        for it in items:
            counts[it["status"]] = counts.get(it["status"], 0) + 1
            if it["run_id"]:
                r = con.execute("SELECT id,status,error FROM runs WHERE id=?", (it["run_id"],)).fetchone()
                if r:
                    it["run_status"] = r["status"]
                    it["run_error"] = r["error"]
                    current_run_id = it["run_id"]
        # 当前项：优先未完成/未跳过且已有 run 的最后一项
        for it in items:
            if it["run_id"] and it["status"] not in ("completed", "skipped"):
                current_run_id = it["run_id"]
        try:
            active_run = self.active_run_id(con)
        except Exception:
            active_run = 0
        return {
            "batch": batch, "items": items, "counts": counts, "total": len(items),
            "done": sum(v for k, v in counts.items() if k in ("completed", "failed", "interrupted", "stopped", "skipped", "paused")),
            "current_run_id": current_run_id, "active_run_id": active_run,
            "active": batch["status"] in ("running", "paused"),
        }

    def batch_detail(self, batch_id):
        con = connect()
        try:
            return self._batch_detail_con(con, batch_id)
        finally:
            con.close()

    def list_batches(self, limit=20):
        con = connect()
        try:
            rows = con.execute("SELECT * FROM run_batches ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            out = []
            for r in rows:
                d = self._batch_detail_con(con, r["id"])
                if d:
                    out.append({"batch": d["batch"], "counts": d["counts"], "total": d["total"],
                                "done": d["done"], "current_run_id": d["current_run_id"], "active": d["active"]})
            return out
        finally:
            con.close()

    def start_batch(self, items):
        if not isinstance(items, list) or not items:
            return None, "批量队列为空"
        if not _comfy_ok():
            return None, "ComfyUI（127.0.0.1:8188）未连接，无法开始批量运行"
        with self.lock:
            con = connect()
            try:
                if self.active_run_id(con):
                    return None, "已有运行正在进行；请先停止或等待完成"
                ab = con.execute("SELECT id FROM run_batches WHERE status IN ('running','paused') ORDER BY id DESC LIMIT 1").fetchone()
                if ab:
                    return None, "批量运行 #%d 正在进行/暂停中；请先处理或停止整批" % ab["id"]
                norm = []
                for i, it in enumerate(items):
                    if not isinstance(it, dict):
                        return None, "第 %d 项格式不正确" % (i + 1)
                    try:
                        tid = int(it.get("topic_id") or 0)
                        per = int(it.get("per_round") or 0)
                        rounds = int(it.get("total_rounds") or 0)
                    except Exception:
                        return None, "第 %d 项参数必须是整数" % (i + 1)
                    if per < 1 or per > 50 or rounds < 1 or rounds > 100:
                        return None, "第 %d 项：每轮张数需 1~50、总轮数需 1~100" % (i + 1)
                    mode = "director" if it.get("mode") == "director" else "auto"
                    t = st.get_topic(tid, con)
                    if not t:
                        return None, "第 %d 项：课题不存在" % (i + 1)
                    wf = sw.get_workflow(int(t.get("workflow_id") or 0), con)
                    if not wf:
                        return None, "第 %d 项「%s」：没有绑定工作流" % (i + 1, t["title"])
                    if not wf.get("ready"):
                        return None, "第 %d 项「%s」：绑定的工作流尚未就绪" % (i + 1, t["title"])
                    mapping = wf.get("mapping") or {}
                    kind = mapping.get("kind") or ("t2i" if mapping.get("prompt") else "other")
                    if kind != "t2i" or mapping.get("upscale"):
                        return None, "第 %d 项「%s」：只支持文生图工作流" % (i + 1, t["title"])
                    if not mapping.get("prompt") or not wf.get("template_png_path") or not Path(wf["template_png_path"]).exists():
                        return None, "第 %d 项「%s」：提示词映射或模板缺失" % (i + 1, t["title"])
                    if not (wf.get("output_nodes") or mapping.get("output_candidates")):
                        return None, "第 %d 项「%s」：未选择输出节点" % (i + 1, t["title"])
                    if not (t.get("variants") or []):
                        return None, "第 %d 项「%s」：还没有变体" % (i + 1, t["title"])
                    norm.append({"topic_id": tid, "topic_title": t["title"], "mode": mode,
                                 "per_round": per, "total_rounds": rounds})
                ts = now()
                con.execute("INSERT INTO run_batches (name,status,error,created_at,updated_at) VALUES (?,?,?,?,?)",
                            ("批量 %s" % ts, "running", "", ts, ts))
                bid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
                for seq, it in enumerate(norm, 1):
                    con.execute(
                        "INSERT INTO run_batch_items (batch_id,seq,topic_id,topic_title,mode,per_round,total_rounds,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (bid, seq, it["topic_id"], it["topic_title"], it["mode"], it["per_round"], it["total_rounds"], "pending", ts, ts))
                first = con.execute("SELECT id FROM run_batch_items WHERE batch_id=? ORDER BY seq LIMIT 1", (bid,)).fetchone()["id"]
                con.commit()
            finally:
                con.close()
            err = self._start_batch_item(bid, first)
            if err:
                c2 = connect()
                try:
                    c2.execute("UPDATE run_batches SET status='paused', error=?, updated_at=? WHERE id=?",
                               ("批次启动失败：" + err[:500], now(), bid))
                    c2.commit()
                finally:
                    c2.close()
            return self.batch_detail(bid), ""
        # end

    def _start_batch_item(self, batch_id, item_id):
        con = connect()
        try:
            r = con.execute("SELECT * FROM run_batch_items WHERE id=?", (int(item_id),)).fetchone()
            item = dict(r) if r else None
        finally:
            con.close()
        if not item:
            return "批次项不存在"
        run, err = self.start_run(item["topic_id"], mode=item["mode"],
                                  overrides={"per_round": item["per_round"], "total_rounds": item["total_rounds"]},
                                  batch_item_id=item["id"])
        if err:
            c2 = connect()
            try:
                c2.execute("UPDATE run_batch_items SET status='failed', error=?, updated_at=? WHERE id=?", (err[:500], now(), item["id"]))
                c2.execute("UPDATE run_batches SET status='paused', error=?, updated_at=? WHERE id=?",
                           ("第 %d 项启动失败：%s" % (item["seq"], err[:300]), now(), batch_id))
                c2.commit()
            finally:
                c2.close()
            return err
        return ""

    def _batch_refresh(self, run_id):
        next_item = None
        next_batch = 0
        with self.lock:
            con = connect()
            try:
                it = con.execute("SELECT * FROM run_batch_items WHERE run_id=? ORDER BY id DESC LIMIT 1", (int(run_id),)).fetchone()
                if not it:
                    return
                item = dict(it)
                if item["status"] == "skipped":
                    return
                b = con.execute("SELECT * FROM run_batches WHERE id=?", (item["batch_id"],)).fetchone()
                run = self._run(con, run_id)
                if not b or not run:
                    return
                batch = dict(b)
                stt = run["status"]
                ts = now()
                if stt == "completed":
                    con.execute("UPDATE run_batch_items SET status='completed', error='', updated_at=? WHERE id=?", (ts, item["id"]))
                    if batch["status"] in ("running", "paused"):
                        nxt = con.execute("SELECT * FROM run_batch_items WHERE batch_id=? AND status='pending' ORDER BY seq, id LIMIT 1",
                                          (batch["id"],)).fetchone()
                        if nxt:
                            con.execute("UPDATE run_batches SET status='running', error='', updated_at=? WHERE id=?", (ts, batch["id"]))
                            next_item = dict(nxt)
                            next_batch = batch["id"]
                        else:
                            con.execute("UPDATE run_batches SET status='completed', error='', updated_at=?, finished_at=? WHERE id=?",
                                        (ts, ts, batch["id"]))
                    con.commit()
                elif stt in ("failed", "interrupted"):
                    con.execute("UPDATE run_batch_items SET status=?, error=?, updated_at=? WHERE id=?",
                                (stt, (run.get("error") or "")[:800], ts, item["id"]))
                    if batch["status"] not in ("stopped", "completed"):
                        con.execute("UPDATE run_batches SET status='paused', error=?, updated_at=? WHERE id=?",
                                    (("当前课题失败：" + (run.get("error") or ""))[:600], ts, batch["id"]))
                    con.commit()
                elif stt == "stopped":
                    con.execute("UPDATE run_batch_items SET status='stopped', error=?, updated_at=? WHERE id=?",
                                ((run.get("error") or "")[:600], ts, item["id"]))
                    if batch["status"] not in ("stopped", "completed"):
                        con.execute("UPDATE run_batches SET status='paused', error=?, updated_at=? WHERE id=?",
                                    ("当前课题已停止；可重试、跳过当前并继续，或停止整批", ts, batch["id"]))
                    con.commit()
                elif stt in ("running", "paused", "waiting_director", "stopping"):
                    if item["status"] not in ("completed", "skipped"):
                        con.execute("UPDATE run_batch_items SET status='running', updated_at=? WHERE id=?", (ts, item["id"]))
                    if batch["status"] == "paused":
                        con.execute("UPDATE run_batches SET status='running', error='', updated_at=? WHERE id=?", (ts, batch["id"]))
                    con.commit()
            finally:
                con.close()
        if next_item:
            self._start_batch_item(next_batch, next_item["id"])

    def skip_batch(self, batch_id):
        with self.lock:
            con = connect()
            try:
                b = con.execute("SELECT * FROM run_batches WHERE id=?", (int(batch_id),)).fetchone()
                if not b:
                    return None, "批次不存在"
                if b["status"] in ("completed", "stopped"):
                    return None, "批次已结束，不能跳过"
                items = [dict(x) for x in con.execute("SELECT * FROM run_batch_items WHERE batch_id=? ORDER BY seq, id", (int(batch_id),)).fetchall()]
                cur = None
                for it in items:
                    if it["run_id"] and it["status"] not in ("completed", "skipped", "pending"):
                        cur = it
                run = None
                if cur:
                    run = self._run(con, cur["run_id"])
                if run and run["status"] in ("running", "stopping", "paused", "waiting_director"):
                    return None, "当前课题还在运行/等待；请先等它完成，或在运行面板停止后再跳过"
                cur_id = cur["id"] if cur else 0
                cur_rid = cur["run_id"] if cur else 0
                next_row = con.execute("SELECT * FROM run_batch_items WHERE batch_id=? AND status='pending' ORDER BY seq, id LIMIT 1", (int(batch_id),)).fetchone()
                next_id = next_row["id"] if next_row else 0
            finally:
                con.close()
            if cur_rid:
                # 把失败/中断/已停止的当前运行收尾（取消其未开始任务，不推进批次）
                try:
                    self.stop_run(cur_rid)
                except Exception:
                    pass
            con = connect()
            try:
                ts = now()
                if cur_id:
                    con.execute("UPDATE run_batch_items SET status='skipped', error=?, updated_at=? WHERE id=?",
                                ("手动跳过" if not run or run["status"] != "failed" else (run.get("error") or "手动跳过"), ts, cur_id))
                if next_id:
                    con.execute("UPDATE run_batches SET status='running', error='', updated_at=? WHERE id=?", (ts, int(batch_id)))
                    con.commit()
                else:
                    # 没有更多 pending：若当前项已成功/跳过，批次完成；否则若还有失败项则暂停
                    con.execute("UPDATE run_batches SET status='completed', error='', updated_at=?, finished_at=? WHERE id=?",
                                (ts, ts, int(batch_id)))
                    con.commit()
            finally:
                con.close()
        if next_id:
            err = self._start_batch_item(batch_id, next_id)
            if err:
                return self.batch_detail(batch_id), ""
        return self.batch_detail(batch_id), ""

    def stop_batch(self, batch_id):
        with self.lock:
            con = connect()
            try:
                b = con.execute("SELECT * FROM run_batches WHERE id=?", (int(batch_id),)).fetchone()
                if not b:
                    return None, "批次不存在"
                if b["status"] in ("completed", "stopped"):
                    return self._batch_detail_con(con, batch_id), ""
                ts = now()
                con.execute("UPDATE run_batches SET status='stopped', error='', updated_at=?, finished_at=? WHERE id=?", (ts, ts, int(batch_id)))
                con.execute("UPDATE run_batch_items SET status='skipped', error=?, updated_at=? WHERE batch_id=? AND status='pending'",
                            ("批量已停止，未开始", ts, int(batch_id)))
                cur = con.execute("SELECT * FROM run_batch_items WHERE batch_id=? AND run_id>0 AND status NOT IN ('completed','skipped') ORDER BY seq DESC, id DESC LIMIT 1",
                                  (int(batch_id),)).fetchone()
                cur_rid = cur["run_id"] if cur else 0
                con.commit()
            finally:
                con.close()
            if cur_rid:
                try:
                    self.stop_run(cur_rid)
                except Exception:
                    pass
            out = self.batch_detail(batch_id)
            return out, ""

    # ---------------- 控制 ----------------

    def pause_run(self, run_id):
        with self.lock:
            con = connect()
            try:
                run = self._run(con, run_id)
                if not run:
                    return None, "运行不存在"
                if run["status"] == "running":
                    con.execute("UPDATE runs SET status='paused', updated_at=? WHERE id=?", (now(), run_id))
                    con.commit()
                elif run["status"] not in ("paused",):
                    return None, "当前状态 %s 不能暂停" % run["status"]
            finally:
                con.close()
        return self.detail(run_id, with_comfy=True), ""

    def resume_run(self, run_id):
        with self.lock:
            con = connect()
            try:
                run = self._run(con, run_id)
                if not run:
                    return None, "运行不存在"
                if run["status"] != "paused":
                    return None, "当前状态 %s 不能继续；等待导演请用“继续下一轮”，失败请用重试/跳过" % run["status"]
                other = self.active_run_id(con)
                if other and other != int(run_id):
                    return None, "另有运行 #%d 正在进行，不能同时继续" % other
                con.execute("UPDATE runs SET status='running', error='', updated_at=?, finished_at='' WHERE id=?", (now(), run_id))
                con.commit()
                rid = int(run_id)
            finally:
                con.close()
        self._ensure_worker(rid)
        self._batch_refresh(rid)
        return self.detail(rid, with_comfy=True), ""

    def stop_run(self, run_id):
        with self.lock:
            con = connect()
            try:
                run = self._run(con, run_id)
                if not run:
                    return None, "运行不存在"
                if run["status"] in ("completed", "stopped", "failed", "interrupted"):
                    # 已经停下：取消还没跑的，保持/转 stopped
                    self._cancel_pending(con, run_id)
                    if run["status"] in ("failed", "interrupted"):
                        self._set_finished(con, run_id, "stopped", run.get("error") or "")
                    con.commit()
                    self._batch_refresh(int(run_id))
                    return self.detail(run_id, with_comfy=True), ""
                running_job = con.execute("SELECT id, prompt_id FROM run_jobs WHERE run_id=? AND status='running'", (int(run_id),)).fetchone()
                if running_job:
                    con.execute("UPDATE runs SET status='stopping', updated_at=? WHERE id=?", (now(), run_id))
                    con.commit()
                    # 立刻通知 ComfyUI 中断，别让用户干等一整张图
                    self._interrupt_comfy(running_job["prompt_id"] or "")
                else:
                    self._cancel_pending(con, run_id)
                    self._set_finished(con, run_id, "stopped", "")
                    con.commit()
            finally:
                con.close()
        self._sync_task(int(run_id))
        self._batch_refresh(int(run_id))
        return self.detail(run_id, with_comfy=True), ""

    def retry_job(self, run_id, job_id):
        if not _comfy_ok():
            return None, "ComfyUI（127.0.0.1:8188）未连接，无法重试"
        with self.lock:
            con = connect()
            try:
                run = self._run(con, run_id)
                job = self._job(con, job_id)
                if not run or not job or job["run_id"] != int(run_id):
                    return None, "运行或任务不存在"
                other = self.active_run_id(con)
                if other and other != int(run_id):
                    return None, "另有运行 #%d 正在进行，不能同时重试" % other
                if job["status"] not in ("failed", "interrupted", "canceled"):
                    return None, "只有失败/中断/取消的任务可以重试（当前 %s）" % job["status"]
                ts = now()
                con.execute("UPDATE run_jobs SET status='pending', error='', elapsed=0, prompt_id='', output_path='', output_name='', output_sha256='', started_at='', finished_at='', updated_at=? WHERE id=?",
                            (ts, int(job_id)))
                con.execute("UPDATE runs SET status='running', error='', finished_at='', current_round=?, updated_at=? WHERE id=?",
                            (job["round_no"], ts, int(run_id)))
                con.commit()
                rid = int(run_id)
            finally:
                con.close()
        self._ensure_worker(rid)
        self._batch_refresh(rid)
        return self.detail(rid, with_comfy=True), ""

    def skip_job(self, run_id, job_id):
        with self.lock:
            con = connect()
            try:
                run = self._run(con, run_id)
                job = self._job(con, job_id)
                if not run or not job or job["run_id"] != int(run_id):
                    return None, "运行或任务不存在"
                if job["status"] in ("success", "running", "skipped"):
                    return None, "当前任务状态 %s 不能跳过" % job["status"]
                ts = now()
                con.execute("UPDATE run_jobs SET status='skipped', error=?, finished_at=?, updated_at=? WHERE id=?",
                            ("手动跳过" if job["status"] != "failed" else (job.get("error") or "手动跳过"), ts, ts, int(job_id)))
                pend = con.execute("SELECT COUNT(*) FROM run_jobs WHERE run_id=? AND status='pending'", (int(run_id),)).fetchone()[0]
                if run["status"] in ("failed", "interrupted", "stopped"):
                    if pend:
                        con.execute("UPDATE runs SET status='running', error='', finished_at='', current_round=?, updated_at=? WHERE id=?",
                                    (job["round_no"], ts, int(run_id)))
                        rid = int(run_id)
                    else:
                        self._finalize(con, run_id)
                        rid = 0
                elif run["status"] == "waiting_director":
                    rid = 0
                else:
                    rid = 0
                con.commit()
            finally:
                con.close()
        if rid:
            self._ensure_worker(rid)
        self._batch_refresh(int(run_id))
        return self.detail(run_id, with_comfy=True), ""

    def continue_run(self, run_id, prompts=None, use_bridge=False):
        if not _comfy_ok():
            return None, "ComfyUI（127.0.0.1:8188）未连接，无法继续"
        with self.lock:
            con = connect()
            try:
                run = self._run(con, run_id)
                if not run:
                    return None, "运行不存在"
                if run["status"] != "waiting_director":
                    return None, "当前状态 %s 不是等待导演" % run["status"]
                other = self.active_run_id(con)
                if other and other != int(run_id):
                    return None, "另有运行 #%d 正在进行" % other
                jobs = self._jobs(con, run_id)
                next_round = int(run.get("current_round") or 0) + 1
                target = sorted([j for j in jobs if j["round_no"] == next_round], key=lambda x: x["slot"])
                if not target:
                    return None, "没有下一轮任务"
                updates = []
                note_src = ""
                if use_bridge:
                    data = self._read_bridge(next_round)
                    if not data:
                        return None, "导演桥文件不存在：bridge/round_%d.json" % next_round
                    if int(data.get("run_id") or 0) and int(data.get("run_id")) != int(run_id):
                        return None, "导演桥文件属于其他运行（run_id=%s）" % data.get("run_id")
                    entries = data.get("prompts") or []
                    by_slot = {}
                    for i, e in enumerate(entries):
                        if not isinstance(e, dict):
                            continue
                        by_slot[int(e.get("slot") or (i + 1))] = e
                    glossary = stx.glossary_from_assets(con)
                    for j in target:
                        e = by_slot.get(j["slot"])
                        if not e:
                            continue
                        en = str(e.get("prompt_en") or e.get("prompt") or "").strip()
                        zh = str(e.get("prompt_zh") or "").strip()
                        if not en and zh:
                            en = stx.translate(zh, "zh2en", stx.glossary_from_assets(con, text=zh))
                            if not en:
                                return None, "导演桥第 %d 条英文为空且翻译失败" % j["slot"]
                        if not en:
                            continue
                        if not zh:
                            zh = stx.translate(en, "en2zh") or en
                        updates.append((en, zh, str(e.get("note") or "导演桥改写"), j["id"]))
                    note_src = "导演桥"
                else:
                    lines = [str(x).strip() for x in (prompts or [])]
                    # 如果 director 直接编辑了导演桥文件，即使界面没改中文，也优先采用桥里的英文
                    bdata = self._read_bridge(next_round)
                    b_by_slot = {}
                    if bdata and (not bdata.get("run_id") or int(bdata.get("run_id")) == int(run_id)):
                        for i, e in enumerate(bdata.get("prompts") or []):
                            if isinstance(e, dict):
                                b_by_slot[int(e.get("slot") or (i + 1))] = e
                    # 先全部算好，再一次性写入，避免半更新
                    pending_updates = []
                    for idx, j in enumerate(target):
                        line = lines[idx] if idx < len(lines) else ""
                        same_line = (not line) or line == (j.get("prompt") or "") or line == (j.get("prompt_zh") or "")
                        if not same_line:
                            has_cjk = bool(re.search(r"[\u4e00-\u9fff]", line))
                            if has_cjk:
                                zh = line
                                en = stx.translate(zh, "zh2en", stx.glossary_from_assets(con, text=zh))
                                if not en:
                                    return None, "第 %d 条中文提示词翻译失败；请稍后重试或改写" % (j["slot"],)
                            else:
                                en = line
                                zh = stx.translate(en, "en2zh") or line
                            pending_updates.append((en, zh, "导演/手动改写", j["id"]))
                            continue
                        e = b_by_slot.get(j["slot"])
                        if e:
                            ben = str(e.get("prompt_en") or e.get("prompt") or "").strip()
                            if ben and ben != (j.get("prompt") or ""):
                                bzh = str(e.get("prompt_zh") or "").strip()
                                if not bzh or bzh == (j.get("prompt_zh") or ""):
                                    bzh = stx.translate(ben, "en2zh") or bzh or (j.get("prompt_zh") or "")
                                pending_updates.append((ben, bzh, str(e.get("note") or "导演桥改写"), j["id"]))
                    updates = pending_updates
                    note_src = "界面/导演桥"
                ts = now()
                for en, zh, note, jid in updates:
                    con.execute("UPDATE run_jobs SET prompt=?, prompt_zh=?, note=?, updated_at=? WHERE id=?", (en, zh, note, ts, jid))
                con.execute("UPDATE runs SET status='running', error='', updated_at=? WHERE id=?", (ts, run_id))
                con.commit()
                rid = int(run_id)
            finally:
                con.close()
        self._ensure_worker(rid)
        self._batch_refresh(rid)
        return self.detail(rid, with_comfy=True), ""
