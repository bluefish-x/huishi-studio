# -*- coding: utf-8 -*-
"""绘世出图工作台 · Phase 1：工作流库、模板导入、参数映射与 dry-run。"""

import copy
import hashlib
import json
import os
import random
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
STUDY = HERE.parent
sys.path.insert(0, str(STUDY / "image_manager"))
sys.path.insert(0, str(HERE))
import index_output as ix  # noqa: E402
import comfy_runner as cr  # noqa: E402

COMFY_WF = Path(r"D:\AI\ComfyUI\ComfyUI\user\default\workflows")
OUTPUT = Path(r"D:\AI\ComfyUI\ComfyUI\output")
DB = HERE / "studio.sqlite"
WF_DIR = HERE / "workflows"
STATUSES = ["common", "standby", "archive", "duplicate"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS workflows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    rel_path TEXT NOT NULL,
    name TEXT,
    folder TEXT,
    sha256 TEXT,
    node_count INTEGER DEFAULT 0,
    saved_at TEXT,
    status TEXT DEFAULT 'standby',
    duplicate_of TEXT DEFAULT '',
    display_name TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    template_png TEXT DEFAULT '',
    api_prompt_file TEXT DEFAULT '',
    mapping_json TEXT DEFAULT '',
    output_nodes TEXT DEFAULT '[]',
    ready INTEGER DEFAULT 0,
    seed_mode TEXT DEFAULT 'random',
    seed_value TEXT DEFAULT '',
    last_used TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_wf_sha ON workflows(sha256);
CREATE INDEX IF NOT EXISTS idx_wf_status ON workflows(status);
"""


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


_INIT_LOCK = threading.Lock()
_INIT_DONE = set()


def _open(path=None):
    """打开一个连接并设好 PRAGMA。WAL 让读写不互相阻塞（翻译/出图会并发读写）。"""
    con = sqlite3.connect(str(path or DB), timeout=15)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA busy_timeout=15000")
    except Exception:
        pass
    return con


def ensure_schema(con, key, schema, migrate=None, tables=()):
    """建表 + 迁移，进程内每个 key 只跑一次。

    旧实现每次 connect() 都 executescript(SCHEMA) 并跑一遍 PRAGMA 检查，而出图流程
    里每张图要开关 4~6 次连接，等于每张图都重跑十几次建表语句。schema 都是
    CREATE TABLE IF NOT EXISTS，重复执行没有副作用，但白占锁和时间。

    命中缓存后再核对 tables 里的表确实存在——库被删掉重建、换库路径时缓存自动失效。
    不用文件大小做指纹：WAL 模式下数据先写 -wal，主文件大小滞后，建表前后读到的
    值可能相同或来回跳，会造成无谓重跑或漏建。
    """
    full_key = (key, str(DB))

    def _ready():
        try:
            have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        except Exception:
            return False
        return all(t in have for t in tables) if tables else bool(have)

    if full_key in _INIT_DONE and _ready():
        return
    with _INIT_LOCK:
        if full_key in _INIT_DONE and _ready():
            return
        con.executescript(schema)
        if migrate:
            try:
                migrate(con)
            except Exception:
                pass
        con.commit()
        _INIT_DONE.add(full_key)


def connect():
    con = _open()
    ensure_schema(con, "workflows", SCHEMA, tables=("workflows",))
    return con


def _rel(p: Path):
    try:
        return p.resolve().relative_to(COMFY_WF.resolve()).as_posix()
    except Exception:
        return p.as_posix()


def _sha256(path: Path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def _read_nodes(path: Path):
    try:
        j = json.loads(path.read_text(encoding="utf-8"))
        return j, len(j.get("nodes", []) or [])
    except Exception:
        return None, 0


def scan_workflows(con=None, verbose=False):
    """扫描 ComfyUI 工作流目录，更新注册表；保留你已设置的状态/模板/备注。"""
    own = con is None
    if own:
        con = connect()
    files = sorted(COMFY_WF.rglob("*.json"))
    found = []
    for p in files:
        j, n = _read_nodes(p)
        if j is None:
            continue
        st = p.stat()
        found.append({
            "path": str(p), "rel_path": _rel(p), "name": p.stem,
            "folder": _rel(p.parent) if p.parent != COMFY_WF else "",
            "sha256": _sha256(p), "node_count": n,
            "saved_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            "mtime": st.st_mtime,
        })
    # 重复检测：按内容分组，选一个“主文件”
    by_sha = {}
    for r in found:
        by_sha.setdefault(r["sha256"], []).append(r)
    canonical = {}
    for sha, group in by_sha.items():
        def score(r):
            nm = r["name"]
            if "自动化示例一" in nm:
                return (0, -r["mtime"])
            if "自动化" in nm:
                return (1, -r["mtime"])
            if nm.startswith("示例"):
                return (3, -r["mtime"])
            return (2, -r["mtime"])
        best = sorted(group, key=score)[0]
        canonical[sha] = best["path"]
        for r in group:
            r["duplicate_of"] = "" if r["path"] == best["path"] else best["rel_path"]

    old_rows = [dict(r) for r in con.execute("SELECT * FROM workflows")]
    old_by_path = {r["path"]: r for r in old_rows}
    old_by_sha = {}
    for r in old_rows:
        old_by_sha.setdefault(r["sha256"], []).append(r)

    seen = set()
    for r in found:
        old = old_by_path.get(r["path"])
        if old is None:
            # 文件被改名/移动时，按内容继承模板与手工字段
            for cand in old_by_sha.get(r["sha256"], []):
                if cand["path"] not in seen:
                    old = cand
                    break
        same_content = bool(old and old.get("sha256") == r["sha256"])
        dup_of = r.get("duplicate_of", "")
        if dup_of:
            status = "duplicate"
        else:
            if old and old.get("status") in ("common", "standby", "archive"):
                status = old["status"]
            else:
                status = "common" if r["name"] == "自动化示例一" else "standby"
        template_png = old.get("template_png", "") if same_content and old else ""
        api_file = old.get("api_prompt_file", "") if same_content and old else ""
        mapping_json = old.get("mapping_json", "") if same_content and old else ""
        output_nodes = old.get("output_nodes", "[]") if same_content and old else "[]"
        ready = 0
        if template_png and mapping_json and output_nodes and output_nodes != "[]":
            ready = 1
        rec = {
            "path": r["path"], "rel_path": r["rel_path"], "name": r["name"], "folder": r["folder"],
            "sha256": r["sha256"], "node_count": r["node_count"], "saved_at": r["saved_at"],
            "status": status, "duplicate_of": dup_of,
            "display_name": (old.get("display_name", "") if old else ""),
            "tags": (old.get("tags", "") if old else ""),
            "notes": (old.get("notes", "") if old else ""),
            "template_png": template_png, "api_prompt_file": api_file,
            "mapping_json": mapping_json, "output_nodes": output_nodes, "ready": ready,
            "seed_mode": (old.get("seed_mode", "random") if old else "random"),
            "seed_value": (old.get("seed_value", "") if old else ""),
            "last_used": (old.get("last_used", "") if old else ""),
        }
        con.execute(
            """INSERT INTO workflows (path,rel_path,name,folder,sha256,node_count,saved_at,status,duplicate_of,
                   display_name,tags,notes,template_png,api_prompt_file,mapping_json,output_nodes,ready,
                   seed_mode,seed_value,last_used,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET
                   rel_path=excluded.rel_path, name=excluded.name, folder=excluded.folder, sha256=excluded.sha256,
                   node_count=excluded.node_count, saved_at=excluded.saved_at, status=excluded.status,
                   duplicate_of=excluded.duplicate_of, display_name=excluded.display_name, tags=excluded.tags,
                   notes=excluded.notes, template_png=excluded.template_png, api_prompt_file=excluded.api_prompt_file,
                   mapping_json=excluded.mapping_json, output_nodes=excluded.output_nodes, ready=excluded.ready,
                   seed_mode=excluded.seed_mode, seed_value=excluded.seed_value, last_used=excluded.last_used,
                   updated_at=excluded.updated_at""",
            (rec["path"], rec["rel_path"], rec["name"], rec["folder"], rec["sha256"], rec["node_count"],
             rec["saved_at"], rec["status"], rec["duplicate_of"], rec["display_name"], rec["tags"], rec["notes"],
             rec["template_png"], rec["api_prompt_file"], rec["mapping_json"], rec["output_nodes"], rec["ready"],
             rec["seed_mode"], rec["seed_value"], rec["last_used"],
             (old.get("created_at") if old else now()), now()),
        )
        seen.add(rec["path"])
    # 清理磁盘上已不存在的旧记录（保留其模板目录不删）
    for o in old_rows:
        if o["path"] not in seen:
            con.execute("DELETE FROM workflows WHERE path = ?", (o["path"],))
    con.commit()
    if verbose:
        print("scanned", len(found))
    if own:
        con.close()
    return len(found)


def _summary(row):
    d = dict(row)
    d["ready"] = bool(d.get("ready"))
    try:
        d["output_nodes"] = json.loads(d.get("output_nodes") or "[]")
    except Exception:
        d["output_nodes"] = []
    d["display"] = d.get("display_name") or d.get("name") or ""
    try:
        d["kind"] = json.loads(d.get("mapping_json") or "{}").get("kind", "")
    except Exception:
        d["kind"] = ""
    d.pop("mapping_json", None)
    return d


def list_workflows(con=None, q="", status="", ready_only=False, folder=""):
    own = con is None
    if own:
        con = connect()
    rows = [dict(r) for r in con.execute("SELECT * FROM workflows")]
    out = []
    for r in rows:
        s = _summary(r)
        if q:
            hay = " ".join([s.get("display", ""), s.get("name", ""), s.get("rel_path", ""), s.get("tags", ""), s.get("notes", "")]).lower()
            if q.lower() not in hay:
                continue
        if status and s.get("status") != status:
            continue
        if ready_only and not s.get("ready"):
            continue
        if folder and s.get("folder", "") != folder:
            continue
        out.append(s)
    order = {"common": 0, "standby": 1, "duplicate": 2, "archive": 3}
    out.sort(key=lambda x: (0 if x["ready"] else 1, order.get(x["status"], 9), -_mtime(x["saved_at"]), x["display"].lower()))
    if own:
        con.close()
    return out


def _mtime(saved_at):
    try:
        return datetime.strptime(saved_at, "%Y-%m-%d %H:%M").timestamp()
    except Exception:
        return 0


def get_workflow(wf_id, con=None):
    own = con is None
    if own:
        con = connect()
    row = con.execute("SELECT * FROM workflows WHERE id = ?", (int(wf_id),)).fetchone()
    if own:
        con.close()
    if not row:
        return None
    d = _summary(row)
    try:
        d["mapping"] = json.loads(row["mapping_json"] or "{}")
    except Exception:
        d["mapping"] = {}
    d["has_template"] = bool(row["template_png"] and (HERE / row["template_png"]).exists())
    d["template_png_path"] = str(HERE / row["template_png"]) if d["has_template"] else ""
    return d


def set_status(wf_id, status, con=None):
    if status not in ("common", "standby", "archive"):
        return False, "bad status"
    own = con is None
    if own:
        con = connect()
    row = con.execute("SELECT * FROM workflows WHERE id = ?", (int(wf_id),)).fetchone()
    if not row:
        if own:
            con.close()
        return False, "not found"
    if row["duplicate_of"]:
        if own:
            con.close()
        return False, "duplicate workflow: 请操作主工作流"
    con.execute("UPDATE workflows SET status = ?, updated_at = ? WHERE id = ?", (status, now(), int(wf_id)))
    con.commit()
    if own:
        con.close()
    return True, ""


def update_meta(wf_id, display_name=None, tags=None, notes=None, seed_mode=None, seed_value=None, con=None):
    own = con is None
    if own:
        con = connect()
    sets, args = [], []
    if display_name is not None:
        sets.append("display_name = ?"); args.append(str(display_name).strip()[:120])
    if tags is not None:
        sets.append("tags = ?"); args.append(str(tags).strip()[:300])
    if notes is not None:
        sets.append("notes = ?"); args.append(str(notes).strip()[:2000])
    if seed_mode in ("random", "fixed"):
        sets.append("seed_mode = ?"); args.append(seed_mode)
    if seed_value is not None:
        sets.append("seed_value = ?"); args.append(str(seed_value).strip()[:40])
    if not sets:
        if own:
            con.close()
        return True
    sets.append("updated_at = ?"); args.append(now())
    args.append(int(wf_id))
    con.execute("UPDATE workflows SET " + ", ".join(sets) + " WHERE id = ?", args)
    con.commit()
    if own:
        con.close()
    return True


# ---------------- 模板 / 映射 ----------------

def _chain_samplers(pr, nid, seen=None):
    """沿 images/samples 上游找采样器节点，用于给输出节点做说明。"""
    if seen is None:
        seen = set()
    if nid in seen or nid not in pr:
        return []
    seen.add(nid)
    node = pr[nid]
    out = []
    if "sampler" in cr.cls(node).lower():
        out.append(nid)
    for v in cr.inp(node).values():
        r = cr.ref_id(v)
        if r and r in pr:
            out += _chain_samplers(pr, r, seen)
    return out


def analyze_prompt(pr, source_path=""):
    """自动识别 API prompt 里可参数化的节点。"""
    mapping = {
        "source_path": source_path,
        "detected_at": now(),
        "prompt": None, "seed_nodes": [], "resolution": None,
        "lora_node": "", "loras": [], "save_nodes": [], "output_candidates": [],
        "samplers": [], "image_inputs": [], "upscale": None, "kind": "other",
    }
    # 提示词：采样器 positive 链路优先 StringConcatenate
    for p in cr.direct_refs(pr, "positive"):
        res = {"concat": [], "text": []}
        cr.collect_text_chain(pr, p, set(), res)
        if res["concat"]:
            nid = res["concat"][0]
            i = cr.inp(pr[nid])
            field = "string_b" if "string_b" in i else ("string_a" if "string_a" in i else "")
            if not field:
                for k in i:
                    if k.startswith("string"):
                        field = k
                        break
            if field:
                mapping["prompt"] = {
                    "node": nid, "field": field, "type": "StringConcatenate",
                    "style_prefix": i.get("string_a", "") if isinstance(i.get("string_a"), str) else "",
                }
                break
        elif res["text"]:
            nid = res["text"][0]
            mapping["prompt"] = {"node": nid, "field": "text", "type": cr.cls(pr[nid]), "style_prefix": ""}
            break

    # Seed
    for nid, node in pr.items():
        i = cr.inp(node)
        for k in ("seed", "noise_seed"):
            if k in i and isinstance(i[k], int) and not isinstance(i[k], bool):
                mapping["seed_nodes"].append({"node": nid, "field": k, "value": i[k]})
                break

    # 分辨率
    for nid, node in pr.items():
        if cr.cls(node) == "ResolutionSelector":
            i = cr.inp(node)
            mapping["resolution"] = {"node": nid, "aspect_ratio": i.get("aspect_ratio"), "megapixels": i.get("megapixels")}
            break
    if not mapping["resolution"]:
        for nid, node in pr.items():
            if cr.cls(node) == "EmptyLatentImage":
                i = cr.inp(node)
                mapping["resolution"] = {"node": nid, "width": i.get("width"), "height": i.get("height")}
                break

    # LoRA
    for nid, node in pr.items():
        ld = cr.inp(node).get("lora_data")
        if isinstance(ld, str):
            try:
                j = json.loads(ld)
                mapping["lora_node"] = nid
                mapping["loras"] = [
                    {"name": str(x.get("name", "")), "weight": x.get("model", x.get("strength", 1)), "on": bool(x.get("on", True))}
                    for x in (j.get("loras") or [])
                ]
                break
            except Exception:
                pass

    # 采样器信息
    for nid, node in cr.sampler_nodes(pr):
        i = cr.inp(node)
        mapping["samplers"].append({
            "node": nid, "class": cr.cls(node), "steps": i.get("steps"), "cfg": i.get("cfg"),
            "sampler_name": i.get("sampler_name"), "start": i.get("start_at_step"), "end": i.get("end_at_step"),
        })

    # 输入图片（LoadImage）：图生图 / 超分工作流
    for nid, node in pr.items():
        c = cr.cls(node)
        if c == "LoadImage" or c.lower() == "loadimage":
            i = cr.inp(node)
            mapping["image_inputs"].append({"node": nid, "class": c, "field": "image", "value": i.get("image", "")})

    # 超分节点（UltimateSDUpscale 等）
    for nid, node in pr.items():
        c = cr.cls(node)
        cl = c.lower()
        # 注意：2ST 的二采会用到 LatentUpscaleBy（潜空间放大），那是采样流程的一部分，
        # 不是“超分工作流”；只有 UltimateSDUpscale / 非潜空间 upscale 才算 upscale。
        if "ultimatesdupscale" in cl or ("upscale" in cl and "model" not in cl and "save" not in cl and "latent" not in cl):
            i = cr.inp(node)
            mapping["upscale"] = {
                "node": nid, "class": c, "upscale_by": i.get("upscale_by"), "denoise": i.get("denoise"),
                "steps": i.get("steps"), "cfg": i.get("cfg"), "sampler_name": i.get("sampler_name"),
                "scheduler": i.get("scheduler"), "tile_width": i.get("tile_width"), "tile_height": i.get("tile_height"),
            }
            break

    # 保存节点：区分正式输出与预览分支
    for nid, node in pr.items():
        if "saveimage" not in cr.cls(node).lower():
            continue
        i = cr.inp(node)
        r = cr.ref_id(i.get("images"))
        preview = bool(r and r in pr and "previewimage" in cr.cls(pr[r]).lower())
        ups = _chain_samplers(pr, r) if r else []
        mapping["save_nodes"].append({
            "node": nid, "prefix": i.get("filename_prefix", ""), "preview": preview, "upstream_samplers": ups,
        })
    finals = [s["node"] for s in mapping["save_nodes"] if not s["preview"]]
    if not finals:
        finals = [s["node"] for s in mapping["save_nodes"]]
    mapping["output_candidates"] = finals

    # 工作流类型：文生图 / 超分放大 / 图生图 / 其他
    if mapping.get("upscale"):
        mapping["kind"] = "upscale"
    elif mapping.get("prompt") and not mapping.get("image_inputs"):
        mapping["kind"] = "t2i"
    elif mapping.get("image_inputs"):
        mapping["kind"] = "i2i"
    elif mapping.get("prompt"):
        mapping["kind"] = "t2i"
    else:
        mapping["kind"] = "other"
    return mapping


def import_template(wf_id, png_path="", latest=False, output_nodes=None, con=None):
    """从一张由工作流生成的 PNG 导入 API 模板，自动识别映射并保存输出候选。"""
    own = con is None
    if own:
        con = connect()
    row = con.execute("SELECT * FROM workflows WHERE id = ?", (int(wf_id),)).fetchone()
    if not row:
        if own:
            con.close()
        return None, "workflow not found"
    if row["duplicate_of"]:
        if own:
            con.close()
        return None, "这是重复工作流，请对主工作流导入模板"
    # 选择 PNG
    if latest:
        p = None
        for cand in sorted(OUTPUT.rglob("*.png"), key=lambda x: x.stat().st_mtime, reverse=True):
            if "索引" in cand.parts:
                continue
            try:
                t, _w, _h = ix.read_png(cand)
                if "prompt" in t:
                    p = cand
                    break
            except Exception:
                continue
        if p is None:
            if own:
                con.close()
            return None, "没有找到带 prompt 的 PNG"
    else:
        p = Path(png_path)
        if not p.exists():
            if own:
                con.close()
            return None, "PNG 不存在"
    try:
        text, w, h = ix.read_png(p)
        pr = json.loads(text["prompt"])
    except Exception as e:
        if own:
            con.close()
        return None, "读取 PNG 内嵌 prompt 失败: %r" % (e,)
    mapping = analyze_prompt(pr, source_path=row["rel_path"])
    if not mapping.get("prompt") and not mapping.get("image_inputs") and not mapping.get("upscale"):
        if own:
            con.close()
        return None, "未能识别提示词 / 输入图片 / 超分节点（该 PNG 可能不是可自动化的生图或超分工作流）"
    # 与原工作流 UI 的节点类型做重合度检查，防止把别的模板套到这个工作流上
    try:
        ui = json.loads(Path(row["path"]).read_text(encoding="utf-8"))
        ui_types = {str(n.get("type", "")) for n in (ui.get("nodes") or [])}
        api_types = {cr.cls(n) for n in pr.values()}
        shared = ui_types & api_types
        mapping["match"] = {
            "ui_nodes": len(ui.get("nodes") or []), "api_nodes": len(api_types),
            "shared": len(shared), "ratio": round(len(shared) / max(1, len(api_types)), 2),
        }
    except Exception:
        mapping["match"] = {}
    candidates = mapping["output_candidates"]
    if output_nodes:
        chosen = [str(x) for x in output_nodes if str(x) in candidates]
    else:
        chosen = list(candidates)
    if not chosen:
        if own:
            con.close()
        return None, "没有可用的输出节点"

    # 保存文件
    slug = "wf_" + hashlib.sha256(row["rel_path"].encode("utf-8")).hexdigest()[:10]
    wdir = WF_DIR / slug
    wdir.mkdir(parents=True, exist_ok=True)
    tpl = wdir / "template.png"
    shutil.copyfile(p, tpl)
    (wdir / "api_prompt.json").write_text(json.dumps(pr, ensure_ascii=False, indent=1), encoding="utf-8")
    (wdir / "mapping.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        im = Image.open(p)
        im = im.convert("RGB")
        im.thumbnail((520, 520), Image.LANCZOS)
        im.save(wdir / "cover.jpg", "JPEG", quality=85)
    except Exception:
        pass
    mapping["template_png"] = "workflows/%s/template.png" % slug
    mapping["api_prompt"] = "workflows/%s/api_prompt.json" % slug
    mapping["cover"] = "workflows/%s/cover.jpg" % slug
    mapping["source_png"] = str(p)
    mapping["source_png_name"] = p.name
    mapping["template_size"] = [w, h]
    (wdir / "mapping.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")

    seed_val = ""
    if mapping["seed_nodes"]:
        seed_val = str(mapping["seed_nodes"][0]["value"])
    con.execute(
        """UPDATE workflows SET template_png=?, api_prompt_file=?, mapping_json=?, output_nodes=?, ready=1,
               seed_value=?, updated_at=? WHERE id=?""",
        ("workflows/%s/template.png" % slug, "workflows/%s/api_prompt.json" % slug,
         json.dumps(mapping, ensure_ascii=False), json.dumps(chosen), seed_val, now(), int(wf_id)),
    )
    con.commit()
    if own:
        con.close()
    return get_workflow(wf_id), ""


def set_outputs(wf_id, outputs, con=None):
    own = con is None
    if own:
        con = connect()
    row = con.execute("SELECT * FROM workflows WHERE id = ?", (int(wf_id),)).fetchone()
    if not row or not row["mapping_json"]:
        if own:
            con.close()
        return None, "尚未导入模板"
    mapping = json.loads(row["mapping_json"])
    candidates = mapping.get("output_candidates", [])
    chosen = [str(x) for x in outputs if str(x) in candidates]
    if not chosen:
        if own:
            con.close()
        return None, "至少选择一个输出节点"
    con.execute("UPDATE workflows SET output_nodes=?, ready=1, updated_at=? WHERE id=?",
                (json.dumps(chosen), now(), int(wf_id)))
    con.commit()
    if own:
        con.close()
    return get_workflow(wf_id), ""


def _apply_outputs(pr, mapping, selected):
    """只保留选中的正式 SaveImage；预览分支始终移除。"""
    selected = set(str(x) for x in selected)
    removed = []
    for nid, node in list(pr.items()):
        if "saveimage" not in cr.cls(node).lower():
            continue
        r = cr.ref_id(cr.inp(node).get("images"))
        is_prev = bool(r and r in pr and "previewimage" in cr.cls(pr[r]).lower())
        if is_prev or nid not in selected:
            removed.append(nid)
            pr.pop(nid, None)
    return removed


def dry_run(wf_id, prompt="", seed="random", aspect="", megapixels=0, loras=None, prefix="DRYRUN",
            input_image=None, con=None):
    own = con is None
    if own:
        con = connect()
    row = con.execute("SELECT * FROM workflows WHERE id = ?", (int(wf_id),)).fetchone()
    if not row or not row["mapping_json"]:
        if own:
            con.close()
        return None, "尚未导入模板"
    mapping = json.loads(row["mapping_json"])
    chosen = json.loads(row["output_nodes"] or "[]")
    tpl = HERE / (row["template_png"] or "")
    if not tpl.exists():
        if own:
            con.close()
        return None, "模板 PNG 不存在，请重新导入"
    t, _w, _h = ix.read_png(tpl)
    pr = copy.deepcopy(json.loads(t["prompt"]))
    summary = {
        "template": row["template_png"], "output_nodes": chosen,
        "template_nodes": len(pr), "dry_run": True,
    }
    summary["kind"] = mapping.get("kind", "")
    if prompt:
        if mapping.get("prompt"):
            summary["prompt_changed"] = cr.apply_prompt(pr, prompt, None)
            summary["prompt_len"] = len(prompt)
        else:
            summary["prompt_ignored"] = True  # 超分/图生图工作流没有提示词节点
    if input_image:
        for im in mapping.get("image_inputs") or []:
            nid = im.get("node")
            if nid in pr:
                cr.inp(pr[nid])["image"] = input_image
                summary.setdefault("input_image_changed", []).append({"node": nid, "image": input_image})
    # seed
    if seed == "random" or seed is None or seed == "":
        if row["seed_mode"] == "fixed" and row["seed_value"]:
            try:
                seed_val = int(row["seed_value"])
            except Exception:
                seed_val = random.randint(0, 2 ** 50 - 1)
        else:
            seed_val = random.randint(0, 2 ** 50 - 1)
        summary["seed_mode"] = "random"
    else:
        seed_val = int(seed)
        summary["seed_mode"] = "fixed"
    summary["seed"] = seed_val
    summary["seed_changed"] = cr.apply_seed(pr, seed_val)
    if aspect or megapixels:
        summary["resolution_changed"] = cr.apply_resolution(pr, aspect or None, megapixels or None)
    if loras:
        summary["lora_changed"] = cr.apply_loras(pr, loras)
    removed_preview = _apply_outputs(pr, mapping, chosen)
    # 给保留的输出设置前缀
    kept = []
    for nid, node in pr.items():
        if "saveimage" in cr.cls(node).lower():
            cr.inp(node)["filename_prefix"] = prefix
            kept.append(nid)
    summary["save_nodes_removed"] = removed_preview
    summary["save_nodes_kept"] = kept
    summary["nodes_after"] = len(pr)
    summary["prompt_target"] = mapping.get("prompt")
    if own:
        con.close()
    return summary, ""


def workflow_folders(con=None):
    own = con is None
    if own:
        con = connect()
    rows = con.execute("SELECT DISTINCT folder FROM workflows ORDER BY folder").fetchall()
    if own:
        con.close()
    return [r[0] for r in rows if r[0]]


def overview(con=None):
    own = con is None
    if own:
        con = connect()
    rows = [dict(r) for r in con.execute("SELECT * FROM workflows")]
    if own:
        con.close()
    cnt = {s: 0 for s in STATUSES}
    ready = 0
    pending = 0
    for r in rows:
        cnt[r["status"]] = cnt.get(r["status"], 0) + 1
        if r["ready"]:
            ready += 1
        elif r["status"] not in ("archive", "duplicate"):
            pending += 1
    return {
        "total": len(rows), "statuses": cnt, "ready": ready,
        "pending": pending,
        "common": [_summary(r) for r in rows if r["status"] == "common"],
    }
