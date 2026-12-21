# -*- coding: utf-8 -*-
"""接入 ComfyUI 工作流：从最新 PNG（或指定 PNG）提取 API prompt，改提示词/种子/比例后提交并等出图。

用法示例：
  python comfy_runner.py --dry-run --prompt "Anastasia, 1girl, ..." --aspect 9:16 --seed 123
  python comfy_runner.py --prompt-file prompt.txt --aspect 4:3 --topic "春日花田"
  python comfy_runner.py --prompt "..." --lora "krea2_auroraNostalgia-AURORAL-1.1_rank64_svd.safetensors=0.6"
"""

import argparse
import copy
import json
import mimetypes
import random
import sys
import time
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
STUDY = HERE.parent
sys.path.insert(0, str(STUDY / "image_manager"))
import index_output as ix  # noqa: E402

OUTPUT = Path(r"D:\AI\ComfyUI\ComfyUI\output")
BASE = "http://127.0.0.1:8188"
RUNS = HERE / "runs.jsonl"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
ASPECTS = {
    "1:1": "1:1 (Square)", "2:3": "2:3 (Portrait Photo)", "3:2": "3:2 (Photo)",
    "3:4": "3:4 (Portrait Standard)", "4:3": "4:3 (Standard)",
    "9:16": "9:16 (Portrait Widescreen)", "16:9": "16:9 (Widescreen)", "21:9": "21:9 (Ultrawide)",
}


def http_json(method, path, data=None, timeout=30):
    body = None
    headers = {"Accept": "application/json"}
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    with OPENER.open(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def latest_png_prompt():
    """找最新一张内嵌 prompt 的 PNG，返回 (path, prompt_dict)。"""
    files = sorted(OUTPUT.rglob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files:
        if "索引" in p.parts:
            continue
        try:
            text, _w, _h = ix.read_png(p)
            if "prompt" in text:
                return p, json.loads(text["prompt"])
        except Exception:
            continue
    raise RuntimeError("output 里没有找到带 prompt 的 PNG 模板")


def load_template(path):
    if path:
        p = Path(path)
        if p.suffix.lower() == ".json":
            j = json.loads(p.read_text(encoding="utf-8"))
            return p, j
        text, _w, _h = ix.read_png(p)
        if "prompt" not in text:
            raise RuntimeError("模板 PNG 里没有 prompt: %s" % p)
        return p, json.loads(text["prompt"])
    return latest_png_prompt()


def cls(node):
    return str(node.get("class_type", ""))


def inp(node):
    v = node.get("inputs", {})
    return v if isinstance(v, dict) else {}


def ref_id(v):
    if isinstance(v, list) and v and isinstance(v[0], (str, int)):
        return str(v[0])
    return None


def sampler_nodes(pr):
    out = []
    for nid, node in pr.items():
        c = cls(node).lower()
        if c in ("ksampler", "ksampleradvanced", "samplercustom", "samplercustomadvanced") or "sampler" in c:
            out.append((nid, node))
    return out


def direct_refs(pr, key):
    """采样器 positive/negative 链接；SamplerCustomAdvanced 走 guider。"""
    refs = []
    for _nid, node in sampler_nodes(pr):
        i = inp(node)
        v = i.get(key)
        if ref_id(v) and ref_id(v) in pr:
            refs.append(ref_id(v))
        if not refs and key == "positive":
            g = ref_id(i.get("guider"))
            if g and g in pr:
                gi = inp(pr[g])
                if ref_id(gi.get("positive")):
                    refs.append(ref_id(gi["positive"]))
                elif ref_id(gi.get("conditioning")):
                    refs.append(ref_id(gi["conditioning"]))
    return list(dict.fromkeys(refs))


def collect_text_chain(pr, nid, seen, res):
    if nid in seen or nid not in pr:
        return
    seen.add(nid)
    node = pr[nid]
    c = cls(node).lower()
    if "zeroout" in c or "conditioningzero" in c:
        return
    i = inp(node)
    if "stringconcatenate" in c or ("string" in c and "concat" in c):
        res["concat"].append(nid)
    if isinstance(i.get("text"), str) and i["text"].strip():
        res["text"].append(nid)
    for k, v in i.items():
        if k in ("clip", "model", "vae", "image", "mask", "latent_image", "samples", "noise", "sigmas",
                 "sampler", "width", "height", "seed", "noise_seed", "steps", "cfg", "denoise"):
            continue
        tid = ref_id(v)
        if tid:
            collect_text_chain(pr, tid, seen, res)


def apply_prompt(pr, prompt, style_prefix=None):
    """把提示词写入采样器 positive 链路：优先 StringConcatenate.string_b；否则 CLIPTextEncode.text。"""
    changed = []
    for p in direct_refs(pr, "positive"):
        res = {"concat": [], "text": []}
        collect_text_chain(pr, p, set(), res)
        if res["concat"]:
            nid = res["concat"][0]
            i = inp(pr[nid])
            if "string_b" in i:
                i["string_b"] = prompt
                if style_prefix is not None and "string_a" in i:
                    i["string_a"] = style_prefix
                changed.append({"node": nid, "field": "string_b", "length": len(prompt)})
            elif "string_a" in i:
                i["string_a"] = prompt
                changed.append({"node": nid, "field": "string_a", "length": len(prompt)})
            else:
                for k in list(i.keys()):
                    if k.startswith("string"):
                        i[k] = prompt
                        changed.append({"node": nid, "field": k, "length": len(prompt)})
                        break
            return changed
        elif res["text"]:
            nid = res["text"][0]
            inp(pr[nid])["text"] = prompt
            changed.append({"node": nid, "field": "text", "length": len(prompt)})
            return changed
    return changed


def apply_negative(pr, negative):
    if negative is None:
        return []
    for p in direct_refs(pr, "negative"):
        res = {"concat": [], "text": []}
        collect_text_chain(pr, p, set(), res)
        if res["concat"]:
            nid = res["concat"][0]
            i = inp(pr[nid])
            if "string_b" in i:
                i["string_b"] = negative
                return [{"node": nid, "field": "string_b"}]
        if res["text"]:
            nid = res["text"][0]
            inp(pr[nid])["text"] = negative
            return [{"node": nid, "field": "text"}]
    return []


def apply_seed(pr, seed):
    changed = []
    for nid, node in pr.items():
        i = inp(node)
        for k in ("seed", "noise_seed"):
            if k in i and isinstance(i[k], int) and not isinstance(i[k], bool):
                i[k] = seed
                changed.append({"node": nid, "field": k})
    return changed


def apply_resolution(pr, aspect, megapixels):
    changed = []
    for nid, node in pr.items():
        if cls(node) == "ResolutionSelector":
            i = inp(node)
            if aspect:
                i["aspect_ratio"] = ASPECTS.get(aspect, aspect)
                changed.append({"node": nid, "field": "aspect_ratio", "value": i["aspect_ratio"]})
            if megapixels:
                i["megapixels"] = float(megapixels)
                changed.append({"node": nid, "field": "megapixels", "value": i["megapixels"]})
    if changed:
        return changed
    # 没有 ResolutionSelector 时，直接改 EmptyLatentImage 的宽高
    if aspect and megapixels:
        label = ASPECTS.get(aspect, aspect)
        try:
            rw, rh = label.split(" ")[0].split(":")
            rw, rh = int(rw), int(rh)
        except Exception:
            return changed
        import math
        total = float(megapixels) * 1024 * 1024
        scale = math.sqrt(total / (rw * rh))
        w, h = round(rw * scale / 8) * 8, round(rh * scale / 8) * 8
        for nid, node in pr.items():
            if cls(node) == "EmptyLatentImage":
                i = inp(node)
                i["width"], i["height"] = w, h
                changed.append({"node": nid, "field": "width/height", "value": "%dx%d" % (w, h)})
                break
    return changed


def upload_image(path, subfolder=""):
    """把本地图片上传到 ComfyUI 的 input 目录，返回可直接填给 LoadImage 的名字。

    ComfyUI /upload/image 收 multipart/form-data：image(文件) + type=input + subfolder + overwrite。
    返回 {"name":..., "subfolder":..., "type":...}；LoadImage 的 image 值 = subfolder/name（无子目录则 name）。
    """
    p = Path(path)
    if not p.is_file():
        raise RuntimeError("上传失败：图片不存在 %s" % p)
    max_bytes = 200 * 1024 * 1024
    if p.stat().st_size > max_bytes:
        raise RuntimeError("图片太大（上限 200MB）：%s" % p)
    boundary = "----huishi%d" % uuid.uuid4().int
    ctype = mimetypes.guess_type(str(p))[0] or "image/png"
    # 字段名用固定名，文件名取 basename（ComfyUI 不接受路径分隔符）
    fname = p.name
    parts = []
    def field(name, value):
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                      % (boundary, name, value)).encode("utf-8"))
    field("type", "input")
    field("subfolder", str(subfolder or ""))
    field("overwrite", "true")
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"%s\"\r\n"
                  "Content-Type: %s\r\n\r\n" % (boundary, fname, ctype)).encode("utf-8"))
    parts.append(p.read_bytes())
    parts.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    body = b"".join(parts)
    req = urllib.request.Request(
        BASE + "/upload/image", data=body, method="POST",
        headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary,
                 "Accept": "application/json"})
    with OPENER.open(req, timeout=120) as r:
        raw = r.read().decode("utf-8", errors="replace")
    j = json.loads(raw) if raw.strip() else {}
    name = j.get("name") or fname
    sub = j.get("subfolder") or ""
    return {
        "name": name, "subfolder": sub,
        "value": ("%s/%s" % (sub, name)).replace("\\", "/") if sub else name,
    }


def apply_input_image(pr, image_value):
    """把 I2I 工作流里的 LoadImage 节点 image 字段设成上传后的名字（ComfyUI input 目录）。"""
    changed = []
    for nid, node in pr.items():
        if "loadimage" not in cls(node).lower():
            continue
        i = inp(node)
        if "image" in i:
            i["image"] = image_value
            changed.append({"node": nid, "field": "image", "value": image_value})
    return changed


def apply_denoise(pr, denoise):
    """把 I2I 采样器的 denoise 设成指定值（默认 0.5）。只改 0~1 之间的 denoise 字段。"""
    try:
        v = float(denoise)
    except Exception:
        v = 0.5
    v = max(0.0, min(1.0, v))
    changed = []
    for nid, node in pr.items():
        i = inp(node)
        if "denoise" in i and isinstance(i["denoise"], (int, float)) and not isinstance(i["denoise"], bool):
            i["denoise"] = v
            changed.append({"node": nid, "field": "denoise", "value": v})
    return changed


def apply_loras(pr, pairs):
    if not pairs:
        return []
    changed = []
    want = {}
    for p in pairs:
        if "=" in p:
            name, w = p.rsplit("=", 1)
            try:
                want[name.strip()] = float(w)
            except Exception:
                pass
    if not want:
        return changed
    for nid, node in pr.items():
        i = inp(node)
        ld = i.get("lora_data")
        if isinstance(ld, str):
            try:
                j = json.loads(ld)
                loras = j.get("loras", []) or []
                matched = set()
                for item in loras:
                    nm = str(item.get("name", "")).replace("\\", "/").split("/")[-1]
                    base = nm[:-12] if nm.lower().endswith(".safetensors") else nm
                    for wname, w in want.items():
                        wb = wname.replace("\\", "/").split("/")[-1]
                        wb = wb[:-12] if wb.lower().endswith(".safetensors") else wb
                        if nm == wname or base == wb:
                            item["model"] = w
                            item["clip"] = w
                            item["on"] = True
                            matched.add(wname)
                            changed.append({"node": nid, "name": nm, "weight": w, "added": False})
                # 模板里没有的 LoRA：追加进 FantasticLoraLoaderMulti 的 lora_data
                for wname, w in want.items():
                    if wname in matched:
                        continue
                    nm = wname.replace("\\", "/").split("/")[-1]
                    loras.append({"on": True, "name": nm, "model": w, "clip": w})
                    changed.append({"node": nid, "name": nm, "weight": w, "added": True})
                j["loras"] = loras
                i["lora_data"] = json.dumps(j, ensure_ascii=False)
            except Exception:
                pass
            continue
        for k, v in list(i.items()):
            if k.startswith("lora_") and isinstance(v, str):
                idx = k.split("_", 1)[1]
                for wname, w in want.items():
                    wb = wname.replace("\\", "/").split("/")[-1]
                    wb = wb[:-12] if wb.lower().endswith(".safetensors") else wb
                    if v.replace("\\", "/").split("/")[-1] == wname or v.replace("\\", "/").split("/")[-1].replace(".safetensors", "") == wb:
                        i["strength_" + idx] = w
                        changed.append({"node": nid, "name": v, "weight": w})
        if isinstance(i.get("lora_name"), str):
            for wname, w in want.items():
                wb = wname.replace("\\", "/").split("/")[-1]
                wb = wb[:-12] if wb.lower().endswith(".safetensors") else wb
                if i["lora_name"].replace("\\", "/").split("/")[-1] == wname or i["lora_name"].replace("\\", "/").split("/")[-1].replace(".safetensors", "") == wb:
                    i["strength_model"] = w
                    i["strength_clip"] = w
                    changed.append({"node": nid, "name": i["lora_name"], "weight": w})
    return changed


def apply_save_prefix(pr, prefix):
    """删掉“预览用的 SaveImage 分支”，并给正式 SaveImage 设统一前缀。"""
    removed, changed = [], []
    for nid, node in list(pr.items()):
        if "saveimage" not in cls(node).lower():
            continue
        i = inp(node)
        r = ref_id(i.get("images"))
        if r and r in pr and "previewimage" in cls(pr[r]).lower():
            removed.append(nid)
            pr.pop(nid, None)
    for nid, node in pr.items():
        if "saveimage" in cls(node).lower():
            inp(node)["filename_prefix"] = prefix
            changed.append(nid)
    return removed, changed


def _is_index_path(p):
    return "索引" in p.parts


def exact_output_path(filename, subfolder=""):
    """按 ComfyUI history 给的 subfolder 拼精确路径；命中返回 Path，否则 None。

    这是 O(1) 的快路径。旧实现每次都 OUTPUT.rglob(filename) 全盘递归，
    output 里有几万张图时每次要扫几秒，而出图流程里每张图都要定位一次。
    """
    if not filename:
        return None
    sub = (subfolder or "").strip().strip("/\\")
    cand = (OUTPUT / sub / filename) if sub else (OUTPUT / filename)
    try:
        if cand.is_file() and not _is_index_path(cand):
            return cand
    except Exception:
        pass
    return None


def scan_output(filename):
    """慢路径：全盘递归找同名文件，取 mtime 最新的一个。只在精确路径失败时用。"""
    if not filename:
        return None
    try:
        hits = [p for p in OUTPUT.rglob(filename) if not _is_index_path(p) and p.is_file()]
    except Exception:
        return None
    if not hits:
        return None
    try:
        return sorted(hits, key=lambda x: x.stat().st_mtime, reverse=True)[0]
    except Exception:
        return hits[0]


def locate_output(filename, subfolder="", allow_scan=True):
    """定位一张输出图：先精确路径，失败再（可选）全盘扫描。"""
    p = exact_output_path(filename, subfolder)
    if p is not None:
        return p
    return scan_output(filename) if allow_scan else None


def wait_size_stable(path, tries=20, interval=0.3):
    """等文件大小稳定（归档器可能正在移动它）。稳定返回 True。"""
    last = -1
    for _ in range(tries):
        try:
            sz = path.stat().st_size
        except Exception:
            return False
        if sz == last and sz > 0:
            return True
        last = sz
        time.sleep(interval)
    return False


def find_files(images, timeout=25):
    """按 history 的 images 列表定位本地文件。

    精确路径优先；只有精确路径不存在时才做一次全盘扫描（且整批只扫一次），
    避免「每张图 × 每 0.5 秒」的全盘递归。
    """
    found = []
    t0 = time.time()
    scanned = False
    for im in images:
        fn = im.get("filename")
        if not fn:
            continue
        sub = im.get("subfolder", "") or ""
        target = None
        while time.time() - t0 < timeout:
            target = exact_output_path(fn, sub)
            if target is not None:
                break
            if not scanned:
                # 精确路径没有 → 全盘扫一次；扫过就不再重复扫
                scanned = True
                target = scan_output(fn)
                if target is not None:
                    break
            time.sleep(0.5)
        if target:
            wait_size_stable(target)
            found.append(target)
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--template", default="", help="模板 PNG（默认取最新带 prompt 的图）")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--prompt-file", default="")
    ap.add_argument("--style-prefix", default=None, help="StringConcatenate.string_a（不传则保留模板）")
    ap.add_argument("--negative", default=None)
    ap.add_argument("--seed", default="random")
    ap.add_argument("--aspect", default="", help="1:1 / 2:3 / 3:4 / 4:3 / 9:16 / 16:9 / 21:9")
    ap.add_argument("--megapixels", type=float, default=0)
    ap.add_argument("--lora", action="append", default=[], help="name=weight，可重复")
    ap.add_argument("--prefix", default="")
    ap.add_argument("--topic", default="")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    prompt = args.prompt
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8").strip()
    if not prompt and not args.dry_run:
        print("ERROR: need --prompt or --prompt-file")
        return 2

    tpl_path, pr = load_template(args.template)
    pr = copy.deepcopy(pr)
    summary = {"template": str(tpl_path), "template_nodes": len(pr)}

    if prompt:
        summary["prompt_changed"] = apply_prompt(pr, prompt, args.style_prefix)
        summary["prompt_len"] = len(prompt)
    if args.negative is not None:
        summary["negative_changed"] = apply_negative(pr, args.negative)

    # seed
    if str(args.seed).lower() == "random":
        seed = random.randint(0, 2 ** 50 - 1)
    else:
        seed = int(args.seed)
    summary["seed"] = seed
    summary["seed_changed"] = apply_seed(pr, seed)

    if args.aspect or args.megapixels:
        summary["resolution_changed"] = apply_resolution(pr, args.aspect or None, args.megapixels or None)
    if args.lora:
        summary["lora_changed"] = apply_loras(pr, args.lora)

    prefix = args.prefix or ("AUTO_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    removed, save_nodes = apply_save_prefix(pr, prefix)
    summary.update({"prefix": prefix, "preview_save_removed": removed, "save_nodes": save_nodes})

    if args.dry_run:
        summary["dry_run"] = True
        print(json.dumps(summary, ensure_ascii=True, indent=2))
        return 0

    print(json.dumps(summary, ensure_ascii=True, indent=2))
    t0 = time.time()
    try:
        resp = http_json("POST", "/prompt", {"prompt": pr, "client_id": "auto_director"}, timeout=60)
    except Exception as e:
        print("SUBMIT FAILED:", repr(e))
        return 1
    pid = resp.get("prompt_id")
    if not pid:
        print("PROMPT ERROR:", json.dumps(resp, ensure_ascii=True)[:1000])
        return 1
    print("submitted prompt_id=%s" % pid)

    hist = None
    last = 0
    while time.time() - t0 < args.timeout:
        try:
            h = http_json("GET", "/history/" + pid, timeout=20)
        except Exception:
            h = {}
        if pid in h:
            hist = h[pid]
            break
        now = time.time()
        if now - last >= 5:
            print("waiting %.0fs..." % (now - t0))
            last = now
        time.sleep(1.0)
    if hist is None:
        print("TIMEOUT after %ss (prompt_id=%s)" % (args.timeout, pid))
        return 1
    status = hist.get("status", {}) or {}
    if status.get("status_str") == "error":
        print("COMFY ERROR:", json.dumps(status, ensure_ascii=True)[:1500])
        return 1
    images = []
    for out in (hist.get("outputs") or {}).values():
        for im in out.get("images", []) or []:
            if im.get("type", "output") == "output":
                images.append(im)
    files = find_files(images)
    elapsed = time.time() - t0
    rec = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "topic": args.topic,
        "template": str(tpl_path),
        "prompt": prompt,
        "seed": seed,
        "aspect": args.aspect,
        "megapixels": args.megapixels,
        "prefix": prefix,
        "prompt_id": pid,
        "elapsed": round(elapsed, 1),
        "outputs": [str(p.relative_to(OUTPUT)) if p.is_relative_to(OUTPUT) else str(p) for p in files],
    }
    with open(RUNS, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print("DONE in %.1fs" % elapsed)
    for p in files:
        print("OUTPUT:", p)
    print("RESULT: " + json.dumps(rec, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
