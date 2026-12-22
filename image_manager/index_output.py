# -*- coding: utf-8 -*-
"""扫描 ComfyUI output 下的图片，把 PNG 内嵌的 prompt/workflow 解析成索引。

输出：
  <output>/索引/index.sqlite   （画廊使用；保留手工字段）
  <output>/索引/index.csv      （方便 Excel 查看；UTF-8 BOM）
重复运行会保留已填写的 项目/角色/标签/评分/状态/备注（按路径或 sha256 匹配）。
"""

import argparse
import csv
import hashlib
import json
import re
import sqlite3
import struct
import sys
import time
import zlib
from datetime import datetime
from pathlib import Path

DEFAULT_OUTPUT = Path(r"D:\AI\ComfyUI\ComfyUI\output")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
STATUSES = ["raw", "selected", "rejected", "exported", "archive"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    name TEXT,
    folder TEXT,
    size INTEGER,
    mtime TEXT,
    width INTEGER,
    height INTEGER,
    sha256 TEXT,
    model TEXT,
    loras TEXT,
    lora_names TEXT,
    prompt TEXT,
    negative TEXT,
    seed TEXT,
    steps TEXT,
    cfg TEXT,
    sampler TEXT,
    scheduler TEXT,
    denoise TEXT,
    has_meta INTEGER DEFAULT 0,
    prompt_json TEXT,
    project TEXT DEFAULT '',
    character TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    rating INTEGER DEFAULT 0,
    status TEXT DEFAULT '',
    note TEXT DEFAULT '',
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_images_sha ON images(sha256);
CREATE INDEX IF NOT EXISTS idx_images_folder ON images(folder);
CREATE INDEX IF NOT EXISTS idx_images_model ON images(model);
"""

MANUAL_FIELDS = ["project", "character", "tags", "rating", "status", "note"]


def read_png(path: Path):
    """返回 (text_chunks, width, height)。只读 PNG 头与文本块，不整图解码。"""
    text = {}
    width = height = 0
    try:
        with open(path, "rb") as f:
            if f.read(8) != b"\x89PNG\r\n\x1a\n":
                return text, 0, 0
            while True:
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                ln, typ = struct.unpack(">I4s", hdr)
                data = f.read(ln)
                f.read(4)  # crc
                if typ == b"IHDR":
                    width, height = struct.unpack(">II", data[:8])
                elif typ == b"tEXt":
                    s = data.decode("utf-8", errors="replace")
                    if "\x00" in s:
                        k, v = s.split("\x00", 1)
                        text[k] = v
                elif typ == b"iTXt":
                    try:
                        key, rest = data.split(b"\x00", 1)
                        comp_flag = rest[0]
                        rest = rest[2:]
                        _lang, rest = rest.split(b"\x00", 1)
                        _trans, payload = rest.split(b"\x00", 1)
                        if comp_flag:
                            payload = zlib.decompress(payload)
                        text[key.decode("utf-8", errors="replace")] = payload.decode("utf-8", errors="replace")
                    except Exception:
                        pass
                elif typ == b"IEND":
                    break
    except Exception:
        pass
    return text, width, height


def _cls(node):
    return str(node.get("class_type", "")) if isinstance(node, dict) else ""


def _inputs(node):
    v = node.get("inputs", {}) if isinstance(node, dict) else {}
    return v if isinstance(v, dict) else {}


def _clean_name(v):
    if not isinstance(v, str):
        return ""
    v = v.replace("\\", "/").strip()
    if v.lower().endswith(".safetensors"):
        v = v[:-len(".safetensors")]
    return v


def _to_float(v):
    try:
        return round(float(v), 3)
    except Exception:
        return v


def _ref_id(v):
    if isinstance(v, list) and v and isinstance(v[0], (str, int)):
        if str(v[0]) in _ref_nodes:
            return str(v[0])
    return None


_ref_nodes = {}


def _resolve_text(nid, nodes, seen):
    if nid in seen:
        return []
    seen.add(nid)
    node = nodes.get(nid)
    if not isinstance(node, dict):
        return []
    c = _cls(node).lower()
    if "zeroout" in c or "conditioningzero" in c:
        return []  # 负向被清零，不是文本
    inp = _inputs(node)
    out = []
    # 文本类节点：CLIPTextEncode / StringConcatenate / 提示词插件等
    delimiter = inp.get("delimiter") if isinstance(inp.get("delimiter"), str) else ""
    strs = []
    for k, v in inp.items():
        if isinstance(v, str) and v.strip():
            kl = k.lower()
            if any(x in kl for x in ("text", "string", "prompt")):
                strs.append(v)
    if strs:
        if len(strs) > 1 or "concat" in c:
            out.append((delimiter or "").join(strs))
        else:
            out.append(strs[0])
    for k, v in inp.items():
        if isinstance(v, list) and v and isinstance(v[0], (str, int)) and str(v[0]) in nodes:
            if k in ("clip", "vae", "image", "mask", "latent_image", "samples", "noise", "sigmas",
                     "guider", "sampler", "width", "height", "seed", "noise_seed", "steps", "cfg",
                     "denoise", "start_at_step", "end_at_step", "return_with_leftover_noise", "add_noise"):
                continue
            out.extend(_resolve_text(str(v[0]), nodes, seen))
    return out


def parse_prompt(text):
    info = {
        "model": "", "loras": [], "prompt": "", "negative": "",
        "seed": "", "steps": "", "cfg": "", "sampler": "", "scheduler": "", "denoise": "",
    }
    if not text:
        return info
    try:
        pr = json.loads(text)
    except Exception:
        return info
    if not isinstance(pr, dict):
        return info
    nodes = {str(k): v for k, v in pr.items() if isinstance(v, dict)}
    global _ref_nodes
    _ref_nodes = nodes

    # 模型：ckpt_name / unet_name 出现在任意节点（含 Efficient Loader 等）；排除放大/CLIP/VAE 模型
    models = []
    for node in nodes.values():
        c = _cls(node).lower()
        inp = _inputs(node)
        if any(x in c for x in ("upscale", "clip", "vae", "sam", "controlnet", "lora")):
            continue
        for k in ("ckpt_name", "unet_name"):
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                models.append(_clean_name(v))
        if any(x in c for x in ("checkpoint", "unet", "diffusion")) and isinstance(inp.get("model_name"), str):
            models.append(_clean_name(inp["model_name"]))
    info["model"] = ", ".join(dict.fromkeys(models))

    # LoRA：标准 LoraLoader / rgthree stack / FantasticLoraLoaderMulti(lora_data) / Efficient Loader 等
    ls = {}

    def add_lora(name, weight=1):
        n = _clean_name(name) if isinstance(name, str) else ""
        if not n or n.lower() == "none":
            return
        ls[n] = _to_float(weight)

    for node in nodes.values():
        inp = _inputs(node)
        ld = inp.get("lora_data")
        if isinstance(ld, str):
            try:
                j = json.loads(ld)
                for item in j.get("loras", []) or []:
                    if isinstance(item, dict) and item.get("on", True) and item.get("name"):
                        add_lora(item["name"], item.get("strength", item.get("model", item.get("model_strength", 1))))
            except Exception:
                pass
        v = inp.get("lora_name") or inp.get("lora") or inp.get("lora_file")
        if isinstance(v, str) and v.strip():
            w = inp.get("strength_model", inp.get("model_strength", inp.get("lora_model_strength", inp.get("strength", 1))))
            add_lora(v, w)
        for k, val in inp.items():
            m = re.fullmatch(r"lora_(\d+)", str(k))
            if m and isinstance(val, str) and val.strip():
                idx = m.group(1)
                w = inp.get("strength_" + idx, inp.get("model_strength_" + idx, inp.get("lora_model_strength_" + idx, 1)))
                add_lora(val, w)
    info["loras"] = [{"name": k, "weight": v} for k, v in ls.items()]

    # 采样参数
    sampler_nodes = []
    for nid, node in nodes.items():
        c = _cls(node).lower()
        if c in ("ksampler", "ksampleradvanced", "samplercustom", "samplercustomadvanced") or "sampler" in c:
            sampler_nodes.append((nid, node))

    def resolve_scalar(v, depth=0):
        if depth > 8:
            return None
        if isinstance(v, list) and v and isinstance(v[0], (str, int)) and str(v[0]) in nodes:
            node = nodes[str(v[0])]
            inp = _inputs(node)
            for k in ("seed", "noise_seed", "value", "int", "number", "steps", "cfg", "denoise", "sampler_name", "scheduler"):
                if k in inp and not isinstance(inp[k], (list, dict)):
                    return inp[k]
            for _k, x in inp.items():
                if isinstance(x, (str, int, float, bool)):
                    return x
            for _k, x in inp.items():
                r = resolve_scalar(x, depth + 1)
                if r is not None:
                    return r
            return None
        if isinstance(v, (str, int, float, bool)):
            return v
        return None

    def first_input(nodes_list, keys):
        for _nid, node in nodes_list:
            inp = _inputs(node)
            for k in keys:
                v = inp.get(k)
                if v is None:
                    continue
                r = resolve_scalar(v)
                if r is not None:
                    return r
        return None

    seed = first_input(sampler_nodes, ["seed", "noise_seed"])
    steps = first_input(sampler_nodes, ["steps"])
    cfg = first_input(sampler_nodes, ["cfg", "guidance"])
    sampler = first_input(sampler_nodes, ["sampler_name", "sampler"])
    scheduler = first_input(sampler_nodes, ["scheduler"])
    denoise = first_input(sampler_nodes, ["denoise"])

    # 兜底：任何节点里找（优先解析链接节点里的真实值）
    if seed is None:
        for node in nodes.values():
            inp = _inputs(node)
            if "noise_seed" in inp:
                seed = resolve_scalar(inp["noise_seed"]); break
            if "seed" in inp:
                seed = resolve_scalar(inp["seed"]); break
    if steps is None:
        for node in nodes.values():
            inp = _inputs(node)
            if "steps" in inp:
                steps = resolve_scalar(inp["steps"]); break
    if cfg is None:
        for node in nodes.values():
            inp = _inputs(node)
            if "cfg" in inp:
                cfg = resolve_scalar(inp["cfg"]); break

    info["seed"] = "" if seed is None else str(seed)
    info["steps"] = "" if steps is None else str(steps)
    info["cfg"] = "" if cfg is None else str(cfg)
    info["sampler"] = "" if sampler is None else str(sampler)
    info["scheduler"] = "" if scheduler is None else str(scheduler)
    info["denoise"] = "" if denoise is None else str(denoise)

    # 正/负提示词：从采样器的 positive / negative 追溯；SamplerCustomAdvanced 走 guider
    pos, neg = [], []
    for _nid, node in sampler_nodes:
        inp = _inputs(node)
        for key, target in (("positive", pos), ("negative", neg)):
            v = inp.get(key)
            if isinstance(v, list) and v and isinstance(v[0], (str, int)) and str(v[0]) in nodes:
                target.extend(_resolve_text(str(v[0]), nodes, set()))
        if not pos and not neg and isinstance(inp.get("guider"), list) and inp["guider"]:
            gnode = nodes.get(str(inp["guider"][0]))
            if isinstance(gnode, dict):
                ginp = _inputs(gnode)
                for key, target in (("positive", pos), ("negative", neg)):
                    v = ginp.get(key)
                    if isinstance(v, list) and v and str(v[0]) in nodes:
                        target.extend(_resolve_text(str(v[0]), nodes, set()))
                if not pos and not neg and isinstance(ginp.get("conditioning"), list) and ginp["conditioning"]:
                    pos.extend(_resolve_text(str(ginp["conditioning"][0]), nodes, set()))

    # 再兜底：所有 CLIPTextEncode
    if not pos and not neg:
        enc = []
        for nid, node in nodes.items():
            c = _cls(node).lower()
            if "cliptextencode" in c or "textencode" in c:
                t = _inputs(node).get("text")
                if isinstance(t, str) and t.strip():
                    enc.append((nid, t))
        if enc:
            pos = [enc[0][1]]
            if len(enc) > 1:
                neg = [enc[1][1]]

    def dedupe_join(parts):
        seen, out = set(), []
        for p in parts:
            p = p.strip()
            if p and p not in seen:
                seen.add(p); out.append(p)
        return "\n".join(out)

    info["prompt"] = dedupe_join(pos)
    info["negative"] = dedupe_join(neg)
    return info


def default_status(folder):
    top = folder.split("/")[0] if folder else ""
    if top == "一年前" or top == "archive":
        return "archive"
    if top == "selected":
        return "selected"
    if top == "rejected":
        return "rejected"
    if top == "exports":
        return "exported"
    return "raw"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# 自动化任务出图时，组合标签（保留键名，如「角色=…；场景=…；画风=…」）存在
# studio.sqlite 的 run_jobs.note 里，末尾可能带「 · 16:9」比例后缀。重建索引时
# 按 sha256 把这些标签回填到图片库 tags 字段——用 sha 做键，归档移动文件也不丢。
STUDIO_DB = Path(__file__).resolve().parent.parent / "auto_director" / "studio.sqlite"


def note_to_tags(note):
    """把 run_jobs.note 的组合标签规范成图片库 tags 字符串（保留键名，去比例后缀）。"""
    s = (note or "").strip()
    if not s:
        return ""
    # 去掉「 · 16:9」这类比例后缀（参数生成时拼在 note 末尾）
    s = re.sub(r"\s*·\s*\d+\s*:\s*\d+\s*$", "", s).strip()
    # 组合标签形如「角色=…；场景=…」；没有「=」的（如导演桥改写说明）不当作标签
    if "=" not in s:
        return ""
    return s


def load_auto_tags():
    """从 studio.sqlite 读 sha256 -> 组合标签 的映射。读不到返回空字典。"""
    mapping = {}
    try:
        if not STUDIO_DB.exists():
            return mapping
        con = sqlite3.connect(str(STUDIO_DB), timeout=3)
        try:
            for sha, note in con.execute(
                "SELECT output_sha256, note FROM run_jobs "
                "WHERE status='success' AND output_sha256<>'' AND note<>''"
            ):
                tags = note_to_tags(note)
                if sha and tags:
                    mapping.setdefault(sha, tags)
        finally:
            con.close()
    except Exception:
        pass
    return mapping


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=str(DEFAULT_OUTPUT))
    ap.add_argument("--index-dir", default="")
    ap.add_argument("--no-hash", action="store_true")
    args = ap.parse_args()

    out_dir = Path(args.output).resolve()
    idx_dir = Path(args.index_dir).resolve() if args.index_dir else out_dir / "索引"
    idx_dir.mkdir(parents=True, exist_ok=True)
    (idx_dir / "thumbs").mkdir(exist_ok=True)
    db_path = idx_dir / "index.sqlite"
    csv_path = idx_dir / "index.csv"

    t0 = time.time()
    # 画廊服务日常以 WAL 模式写评分/标签；重建时必须设 busy_timeout，否则容易撞上
    # "database is locked"。分批提交避免把整库扫描攒成一个大事务长时间持锁。
    con = sqlite3.connect(str(db_path), timeout=10)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=10000")
    except Exception:
        pass
    con.executescript(SCHEMA)

    old_rows = [dict(r) for r in con.execute("SELECT * FROM images")]
    old_by_path = {r["path"]: r for r in old_rows}
    old_by_sha = {}
    for r in old_rows:
        if r.get("sha256"):
            old_by_sha.setdefault(r["sha256"], r)

    auto_tags = load_auto_tags()
    n_auto_tags = 0

    # 只扫描 output 下的真实图片；跳过 索引/（数据库、CSV、缩略图缓存都在里面）
    files = []
    for p in out_dir.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            continue
        if "索引" in p.relative_to(out_dir).parts:
            continue
        files.append(p)
    files.sort()
    seen_paths = set()
    n_meta = 0
    for i, p in enumerate(files, 1):
        rel = p.relative_to(out_dir).as_posix()
        seen_paths.add(rel)
        folder = "/".join(rel.split("/")[:-1]) or "(根目录)"
        folder = folder.replace("(根目录)", "")
        try:
            size = p.stat().st_size
            mtime = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except Exception:
            size, mtime = 0, ""
        sha = "" if args.no_hash else sha256_file(p)
        w, h = 0, 0
        info = {"model": "", "loras": [], "prompt": "", "negative": "", "seed": "", "steps": "", "cfg": "", "sampler": "", "scheduler": "", "denoise": ""}
        prompt_json = ""
        has_meta = 0
        if p.suffix.lower() == ".png":
            text, w, h = read_png(p)
            prompt_json = text.get("prompt", "")
            if prompt_json:
                has_meta = 1
                info = parse_prompt(prompt_json)
            elif "workflow" in text:
                has_meta = 1

        old = old_by_path.get(rel) or (old_by_sha.get(sha) if sha else None)
        if old:
            manual = {k: old.get(k) for k in MANUAL_FIELDS}
            if not manual.get("status"):
                manual["status"] = default_status(folder)
        else:
            manual = {k: (0 if k == "rating" else "") for k in MANUAL_FIELDS}
            manual["status"] = default_status(folder)

        # 自动化出图的组合标签回填：只在 tags 为空时按 sha 填入，绝不覆盖手工标签
        if not (manual.get("tags") or "").strip() and sha and sha in auto_tags:
            manual["tags"] = auto_tags[sha]
            n_auto_tags += 1

        loras_json = json.dumps(info["loras"], ensure_ascii=False)
        lora_names = "|" + "|".join(l["name"] for l in info["loras"]) + "|" if info["loras"] else ""
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        con.execute(
            """INSERT INTO images (path,name,folder,size,mtime,width,height,sha256,model,loras,lora_names,
                   prompt,negative,seed,steps,cfg,sampler,scheduler,denoise,has_meta,prompt_json,
                   project,character,tags,rating,status,note,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET
                   name=excluded.name, folder=excluded.folder, size=excluded.size, mtime=excluded.mtime,
                   width=excluded.width, height=excluded.height, sha256=excluded.sha256, model=excluded.model,
                   loras=excluded.loras, lora_names=excluded.lora_names, prompt=excluded.prompt,
                   negative=excluded.negative, seed=excluded.seed, steps=excluded.steps, cfg=excluded.cfg,
                   sampler=excluded.sampler, scheduler=excluded.scheduler, denoise=excluded.denoise,
                   has_meta=excluded.has_meta, prompt_json=excluded.prompt_json,
                   project=excluded.project, character=excluded.character, tags=excluded.tags,
                   rating=excluded.rating, status=excluded.status, note=excluded.note,
                   updated_at=excluded.updated_at
            """,
            (rel, p.name, folder, size, mtime, w, h, sha, info["model"], loras_json, lora_names,
             info["prompt"], info["negative"], info["seed"], info["steps"], info["cfg"],
             info["sampler"], info["scheduler"], info["denoise"], has_meta, prompt_json,
             manual.get("project", "") or "", manual.get("character", "") or "", manual.get("tags", "") or "",
             int(manual.get("rating", 0) or 0), manual.get("status", "") or default_status(folder),
             manual.get("note", "") or "", now),
        )
        if has_meta:
            n_meta += 1
        # 每 200 张提交一次：既给出进度，又不让大事务长时间持有写锁
        if i % 200 == 0:
            con.commit()
            print("indexed", i, "/", len(files), flush=True)

    # 删除已不存在的旧行
    if seen_paths:
        old_paths = [r["path"] for r in old_rows if r["path"] not in seen_paths]
        for pth in old_paths:
            con.execute("DELETE FROM images WHERE path = ?", (pth,))
    con.commit()

    # CSV
    cols = ["id", "path", "folder", "size", "mtime", "width", "height", "model", "lora_names",
            "project", "character", "tags", "rating", "status", "note", "seed", "steps", "cfg",
            "sampler", "scheduler", "has_meta", "sha256"]
    rows = con.execute("SELECT " + ",".join(cols) + " FROM images ORDER BY mtime DESC, id DESC").fetchall()
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] for c in cols])

    total = con.execute("SELECT COUNT(*) FROM images").fetchone()[0]
    con.close()
    print("DONE files=%d with_meta=%d db_rows=%d auto_tags=%d elapsed=%.1fs" % (len(files), n_meta, total, n_auto_tags, time.time() - t0))
    print("db:", db_path)
    print("csv:", csv_path)


if __name__ == "__main__":
    main()
