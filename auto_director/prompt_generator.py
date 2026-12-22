# -*- coding: utf-8 -*-
"""绘世 · 提示词生成器（两段式：转换 + 批量组合）。

① 转换：选定模型（Anima / Krea2）+ 一段中文输入 → 忠实转换成对应模型的提示词。
② 批量：给若干标签组 → 笛卡尔积 / 随机抽取 / 按位配对 组合 → 每组扩写成一份完整提示词。

不绑定工作流：只生成提示词，不读工作流、不写节点、不跑图。
LLM：DeepSeek（复用 auto_director/translate_config.json）；失败/校验不过时模板兜底。

用法：
  python prompt_generator.py --mode convert --target anima --text "荧、火神、雷神在海边沙滩吃冰激凌，笑容"
  python prompt_generator.py --mode convert --target krea2 --text "荧、火神、雷神在海边沙滩吃冰激凌，笑容"
  python prompt_generator.py --mode batch --target anima --groups "角色: 荧, 火神, 雷神
场景: 沙滩, 海边
道具/表情: 冰激凌, 笑容" --combo cartesian
  python prompt_generator.py --mode batch --target krea2 --groups "..." --combo random --n 4
  python prompt_generator.py --serve --port 8767 --open
"""
import argparse
import itertools
import json
import random
import re
import secrets
import sys
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import local_auth as la  # noqa: E402
import studio_translate as stx  # noqa: E402

FRAGMENTS_PATH = HERE / "prompt_lab_fragments.json"
HTML_PATH = HERE / "prompt_lab.html"
PORT = 8767

MAX_BATCH = 64

TARGETS = {
    "anima": {
        "label": "Anima（标签格式）",
        "desc": "Anima/Danbooru 风格：英文 tags、逗号分隔；保留 @画师、角色括号、质量标签；多角色用 Ngirls/multiple girls。",
    },
    "krea2": {
        "label": "Krea2（自然语言格式）",
        "desc": "Krea2 自然语言：英文完整描述；不用 Anima 质量标签和 @ 标签；角色写 Lumine (Genshin Impact)，画风写 in the style of Quasarcake。",
    },
}

QUALITY_TAGS = ["masterpiece", "best quality", "very aesthetic", "ultra quality", "high quality",
                "8k", "4k", "ultra detailed", "highly detailed", "absurdres"]
ANIMA_QUALITY = ["masterpiece", "best quality", "very aesthetic", "ultra quality"]
CATEGORY_ORDER = ["character", "style", "outfit", "scene", "action", "prop", "pose", "mood"]
CATEGORY_ZH = {"character": "角色", "style": "画风", "outfit": "服装", "scene": "场景",
               "action": "动作", "prop": "道具", "pose": "姿态", "mood": "情绪/表情"}

GENERIC_NEGATIVE = {
    "anima": (
        "lowres, worst quality, low quality, bad anatomy, bad hands, extra fingers, missing fingers, "
        "fused fingers, too many fingers, extra limbs, extra arms, extra legs, bad feet, extra toes, "
        "missing toes, deformed feet, mutated hands, deformed limbs, disfigured, watermark, text, "
        "signature, jpeg artifacts, blurry"
    ),
    "krea2": (
        "bad anatomy, deformed body, distorted limbs, extra limbs, extra arms, extra legs, extra hands, "
        "extra feet, missing limbs, fused limbs, merged limbs, duplicated body parts, dislocated joints, "
        "bad proportions, bad hands, poorly drawn hands, mutated hands, extra fingers, missing fingers, "
        "fused fingers, too many fingers, long fingers, bad feet, poorly drawn feet, deformed feet, "
        "extra toes, missing toes, fused toes, twisted feet, bad knees, bad ankles, twisted legs, "
        "unnatural pose, warped perspective, low resolution, blurry, watermark, text, jpeg artifacts, "
        "ugly, deformed"
    ),
}

STOPWORDS = {
    "a", "an", "the", "of", "in", "on", "at", "with", "and", "to", "her", "his", "its", "is", "are",
    "while", "for", "by", "from", "that", "this", "as", "into", "over", "under", "or", "but", "she",
    "he", "it", "they", "their", "very", "some", "soft", "softly", "gentle", "gently",
}


# ---------------------------------------------------------------------------
# 1) 标签/素材解析 + 组合
# ---------------------------------------------------------------------------
def load_fragments():
    try:
        raw = json.loads(FRAGMENTS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)}


def split_tags(text):
    """按逗号/分号/换行切标签，但不切括号里的逗号（如 (lumine, genshin impact)）。"""
    if isinstance(text, (list, tuple)):
        text = ", ".join(str(x) for x in text)
    s = str(text or "")
    out, buf, depth = [], [], 0
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch in ",，;；\n\r" and depth == 0:
            part = "".join(buf).strip()
            if part:
                out.append(part)
            buf = []
        else:
            buf.append(ch)
    part = "".join(buf).strip()
    if part:
        out.append(part)
    return out


def tokenize(s):
    """小写内容词（去掉标点，@ 保留；中文按块保留）。用于锁定检查。"""
    s = str(s or "").lower().replace("_", " ")
    raw = re.findall(r"@?[a-z0-9]+(?:'[a-z]+)?|[\u4e00-\u9fff]+", s)
    return [t for t in raw if t not in STOPWORDS]


def _has_cjk(s):
    return bool(re.search(r"[\u4e00-\u9fff]", str(s or "")))


def _norm_alias(s):
    s = str(s or "").strip().lower()
    s = s.strip("()（）[]【】")
    s = s.replace("_", " ").replace("@", "")
    return re.sub(r"\s+", " ", s)


def _alias_map(frags):
    m = {}
    for fid, f in frags.items():
        for a in [fid, f.get("name", ""), f.get("trigger", "")] + list(f.get("aliases") or []):
            k = _norm_alias(a)
            if k and k not in m:
                m[k] = fid
    return m


def _raw_locks(raw_tags):
    """从原始标签里提取必须保留的名字：@画师、括号里的角色名。"""
    locks = []
    for tag in raw_tags:
        t = str(tag).strip()
        if t.startswith("@") and len(t) > 1:
            locks.append(t[1:])
        if t.startswith("(") and t.endswith(")"):
            inner = t[1:-1]
            for p in re.split(r"[,，]", inner):
                p = p.strip()
                if p:
                    locks.append(p)
    return locks


def _dedupe_join(parts):
    seen, out = set(), []
    for p in parts:
        p = str(p or "").strip().strip(",").strip()
        if not p:
            continue
        for x in re.split(r"\s*[,，]\s*", p):
            x = x.strip()
            k = x.lower()
            if x and k not in seen:
                seen.add(k)
                out.append(x)
    return ", ".join(out)


def _combine_bases(raw_tags, resolved, count_tags):
    """先组合：Anima 基础标签串 + Krea2 结构化素材。"""
    by_cat = {}
    for r in resolved:
        by_cat.setdefault(r["category"], []).append(r)
    anima_parts = list(ANIMA_QUALITY) + list(count_tags)
    for cat in CATEGORY_ORDER:
        for r in by_cat.get(cat, []):
            if r["fragment"]:
                anima_parts.append(r["fragment"])
    anima_parts += raw_tags
    base_anima = _dedupe_join(anima_parts)

    chars = by_cat.get("character", [])
    krea_lines = []
    if chars:
        krea_lines.append("角色（%d 位）: " % len(chars) + "；".join(
            "%s → %s" % (r["name"], r["fragment"]) for r in chars))
    for cat in CATEGORY_ORDER:
        if cat in ("character", "style"):
            continue
        for r in by_cat.get(cat, []):
            krea_lines.append("%s: %s" % (CATEGORY_ZH.get(cat, cat), r["fragment"]))
    for r in by_cat.get("style", []):
        krea_lines.append("画风: %s" % r["fragment"])
    if raw_tags:
        krea_lines.append("其他标签: " + ", ".join(raw_tags))
    base_krea2 = "；".join(krea_lines) if krea_lines else ""
    return base_anima, base_krea2


def resolve_tags(tags_text="", ids=None):
    """把中文/英文标签、素材 ID 解析成 raw，并生成 base_anima / base_krea2。"""
    frags = load_fragments()
    amap = _alias_map(frags)
    all_ids = []
    if isinstance(ids, str):
        all_ids = [x.strip() for x in re.split(r"[,，\s]+", ids) if x.strip()]
    elif isinstance(ids, (list, tuple)):
        all_ids = [str(x).strip() for x in ids if str(x).strip()]
    raw_tags = split_tags(tags_text)

    resolved, raw = [], []
    seen_ids = set()
    for token in list(raw_tags) + all_ids:
        key = str(token).strip()
        if not key:
            continue
        fid = None
        if key.lower() in frags:
            fid = next(k for k in frags if k.lower() == key.lower())
        elif _norm_alias(key) in amap:
            fid = amap[_norm_alias(key)]
        if fid:
            if fid in seen_ids:
                continue
            seen_ids.add(fid)
            f = frags[fid]
            resolved.append({
                "id": fid, "category": f.get("category", ""), "name": f.get("name", fid),
                "aliases": list(f.get("aliases") or []),
                "fragment": f.get("fragment", ""), "trigger": f.get("trigger", ""),
                "lora": f.get("lora", ""), "checkpoint": f.get("checkpoint", ""),
                "negative": f.get("negative", ""), "lock": list(f.get("lock") or []),
            })
        else:
            raw.append(key)

    resolved.sort(key=lambda r: CATEGORY_ORDER.index(r["category"]) if r["category"] in CATEGORY_ORDER else 99)
    char_count = sum(1 for r in resolved if r["category"] == "character")
    if char_count == 1:
        count_tags = ["1girl", "solo"]
    elif char_count == 2:
        count_tags = ["2girls", "multiple girls"]
    elif char_count >= 3:
        count_tags = ["%dgirls" % char_count, "multiple girls"]
    else:
        count_tags = []

    triggers, loras, checkpoints, style_negs, locks = [], [], [], [], []
    for r in resolved:
        if r["trigger"] and r["trigger"] not in triggers:
            triggers.append(r["trigger"])
        if r["lora"] and r["lora"] not in loras:
            loras.append(r["lora"])
        if r["checkpoint"] and r["checkpoint"] not in checkpoints:
            checkpoints.append(r["checkpoint"])
        if r["negative"] and r["negative"] not in style_negs:
            style_negs.append(r["negative"])
        for l in r["lock"]:
            if l not in locks:
                locks.append(l)
    for l in _raw_locks(raw):
        if l not in locks:
            locks.append(l)

    # 必须保留的 token 组；未识别中文不要求原词出现（交给 LLM 翻译）
    req_anima = [tokenize(t) for t in raw if tokenize(t) and not _has_cjk(t)]
    for t in count_tags:
        req_anima.append(tokenize(t))
    for r in resolved:
        if r["trigger"]:
            req_anima.append(tokenize(r["trigger"]))
        for l in r["lock"]:
            req_anima.append(tokenize(l))
    req_krea2 = []
    for r in resolved:
        for l in r["lock"]:
            req_krea2.append(tokenize(l))
    for l in _raw_locks(raw):
        req_krea2.append(tokenize(l))

    base_anima, base_krea2 = _combine_bases(raw, resolved, count_tags)
    raw_dict = {
        "raw_tags": raw,
        "fragments": resolved,
        "characters": [r["name"] for r in resolved if r["category"] == "character"],
        "character_count": char_count,
        "count_tags": count_tags,
        "triggers": triggers,
        "loras": loras,
        "checkpoints": checkpoints,
        "style_negatives": style_negs,
        "locks": locks,
        "required_anima": [g for g in req_anima if g],
        "required_krea2": [g for g in req_krea2 if g],
        "base_anima": base_anima,
        "base_krea2": base_krea2,
    }
    return raw_dict


def detect_ids_in_text(text):
    """在中文长句里找已知别名（荧/火神/雷神/沙滩/海边/冰激凌/笑容…），让转换也能锁定角色与片段。"""
    frags = load_fragments()
    s = str(text or "")
    low = s.lower()
    hits = []
    for fid, f in frags.items():
        names = [f.get("name", ""), f.get("trigger", "")] + list(f.get("aliases") or [])
        for a in names:
            a = str(a or "").strip()
            if not a:
                continue
            if len(a) == 1 and not _has_cjk(a):
                continue
            if a.startswith("@"):
                ok = (a in s) or (a[1:].lower() in low)
            else:
                ok = (a in s) or (a.lower() in low)
            if ok:
                hits.append(fid)
                break
    return hits


def public_raw(raw):
    return {
        "raw_tags": raw["raw_tags"],
        "fragments": raw["fragments"],
        "characters": raw["characters"],
        "character_count": raw["character_count"],
        "count_tags": raw["count_tags"],
        "triggers": raw["triggers"],
        "loras": raw["loras"],
        "checkpoints": raw["checkpoints"],
        "style_negatives": raw["style_negatives"],
        "locks": raw["locks"],
        "base_anima": raw["base_anima"],
        "base_krea2": raw["base_krea2"],
    }


def _raw_for_prompt(raw, raw_text=""):
    lines = []
    if raw_text:
        lines.append("【用户输入（中文/原文）】" + raw_text)
    lines.append("【解析后的原始标签】" + (", ".join(raw["raw_tags"]) if raw["raw_tags"] else "（均已解析为片段）"))
    if raw["characters"]:
        lines.append("【角色（%d 位）】" % raw["character_count"] + "、".join(raw["characters"])
                     + "；Anima 计数标签：" + ", ".join(raw["count_tags"]))
    if raw["fragments"]:
        lines.append("【素材片段（已解析）】")
        for r in raw["fragments"]:
            lines.append("- %s（%s）：%s" % (r["name"], CATEGORY_ZH.get(r["category"], r["category"]), r["fragment"]))
        if raw["base_anima"]:
            lines.append("【组合后的 Anima 基础标签】" + raw["base_anima"])
        if raw["base_krea2"]:
            lines.append("【组合素材（Krea2）】\n" + raw["base_krea2"])
    if raw["triggers"]:
        lines.append("【触发词】" + ", ".join(raw["triggers"]))
    if raw["loras"]:
        lines.append("【LoRA（不得修改/编造）】" + ", ".join(raw["loras"]))
    if raw["checkpoints"]:
        lines.append("【checkpoint（不得修改）】" + ", ".join(raw["checkpoints"]))
    if raw["locks"]:
        lines.append("【锁定项（必须保留）】" + ", ".join(raw["locks"]))
    if raw["style_negatives"]:
        lines.append("【画风专属负面】" + "；".join(raw["style_negatives"]))
    unknown_cn = [t for t in raw["raw_tags"] if _has_cjk(t)]
    if unknown_cn:
        lines.append("【未识别的中文（请翻译成准确英文后融入）】" + "、".join(unknown_cn))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 2) 通用 LLM / JSON / 清洗 / 负面
# ---------------------------------------------------------------------------
def extract_json(text):
    s = str(text or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except Exception:
        pass
    i, j = s.find("{"), s.rfind("}")
    if i != -1 and j > i:
        try:
            return json.loads(s[i:j + 1])
        except Exception:
            return None
    return None


def clean_prompt(text, target):
    s = str(text or "").strip()
    s = re.sub(r"^```.*?```$", "", s, flags=re.S).strip()
    if target == "anima":
        s = re.sub(r"\s*\n+\s*", ", ", s)
        s = re.sub(r"\s*,\s*", ", ", s).strip(" ,")
        return s
    s = re.sub(r"@([A-Za-z0-9_]+)", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    for qt in QUALITY_TAGS:
        s = re.sub(r"(^|[,;]\s*|\s)" + re.escape(qt) + r"\s*(?=[,;.]|$)", r"\1", s, flags=re.I)
    s = re.sub(r"^[,;.\s]+", "", s)
    s = re.sub(r"\s*,\s*,+", ", ", s)
    s = re.sub(r"\s*\.\s*\.+", ".", s)
    return s.strip(" ,;")


def merge_negative(target, raw, llm_negative=""):
    seen, out = set(), []
    for s in [GENERIC_NEGATIVE[target]] + list(raw.get("style_negatives") or []) + [str(llm_negative or "")]:
        for p in re.split(r"[,，;；\n]+", s):
            p = p.strip()
            if p and p.lower() not in seen:
                seen.add(p.lower())
                out.append(p)
    return ", ".join(out)


def _chat_json(system, user, max_tokens=2200, provider=None):
    text, prov, err = stx.chat_complete(
        system, user, temperature=0.4, max_tokens=max_tokens, json_mode=True, allow_fallback=False,
        provider=provider,
    )
    if err or not text:
        return None, prov, err or "空响应"
    data = extract_json(text)
    if data is None:
        return None, prov, "返回内容不是合法 JSON"
    return data, prov, ""


def _meta(provider=None):
    provider_name, model = "", ""
    try:
        cfg = stx.load_config()
        provider_name = str(provider or cfg.get("provider", "") or "")
        pc = cfg.get(provider_name) or {}
        model = pc.get("model", "") or (stx.PROVIDERS.get(provider_name) or {}).get("model", "")
    except Exception:
        pass
    return provider_name, model


def _fallback_prompt(raw, target, raw_text=""):
    """LLM 不可用时的兜底：不翻译；只把组合好的素材拼出来。"""
    if target == "anima":
        return raw["base_anima"] or raw_text
    if raw["base_krea2"]:
        # 把结构化素材压成一段可用的自然语言
        parts = []
        if raw["characters"]:
            parts.append(" and ".join(raw["characters"]) + " from Genshin Impact")
        for r in raw["fragments"]:
            if r["category"] == "character":
                continue
            f = r["fragment"]
            if f.startswith("@"):
                f = "in the style of " + f[1:].split(",", 1)[0]
            parts.append(f)
        parts += raw["raw_tags"]
        return ", ".join(p for p in parts if p).strip()
    return raw_text


def _required_groups(raw, target):
    required = raw["required_anima"] if target == "anima" else raw["required_krea2"]
    groups = []
    for g in required:
        g = tuple(g)
        if g and g not in groups:
            groups.append(g)
    return groups


def _repair_missing(prompt, raw, target):
    """LLM 只是漏写了锁定标签时，把缺的补回末尾，不必整条作废。

    以前只要少一个锁定项（如 @quasarcake）就把模型输出整条丢掉、改用模板兜底，
    而模板不翻译 —— 用户看到的就是「不管点哪个按钮都留中文」。
    """
    toks = set(tokenize(prompt))
    add = [" ".join(g) for g in _required_groups(raw, target) if not set(g).issubset(toks)]
    if not add:
        return prompt, []
    return (prompt + ", " + ", ".join(add)).strip(" ,"), add


def _translate_cjk(prompt, provider=None):
    """把提示词里残留的中文片段逐段翻成英文（模板兜底时用）。

    兜底模板只拼片段库内容，库外标签是中文原样保留。逐段翻译既便宜又能命中缓存，
    比整条丢给 LLM 重写更稳。返回 (新提示词, 错误信息)。
    """
    if not _has_cjk(prompt):
        return prompt, ""
    parts = [p.strip() for p in str(prompt or "").split(",")]
    out, errs = [], []
    for p in parts:
        if not p or not _has_cjk(p):
            out.append(p)
            continue
        try:
            zh, _prov, err = stx.translate_ex(p, "zh2en", use_cache=True)
        except Exception as e:
            zh, err = "", repr(e)
        if zh and not _has_cjk(zh):
            out.append(zh.strip().strip(","))
        else:
            out.append(p)
            if err:
                errs.append(str(err))
    return ", ".join(x for x in out if x).strip(" ,"), "；".join(errs[:3])


def _validate_single(data, raw, target, raw_text="", allow_cjk=False):
    """返回 (errors, prompt, negative_extra, metrics)。"""
    errors = []
    if not isinstance(data, dict):
        return ["输出不是 JSON 对象"], "", "", {}
    prompt = clean_prompt(data.get("prompt", ""), target)
    if not prompt:
        errors.append("prompt 为空")
    if target == "anima":
        if len(prompt) < 12:
            errors.append("Anima 提示词过短")
    else:
        if len(prompt) < 40:
            errors.append("Krea2 提示词过短")
        low = prompt.lower()
        bad_q = [q for q in ("masterpiece", "best quality", "very aesthetic", "ultra quality") if q in low]
        if bad_q:
            errors.append("Krea2 用了 Anima 质量词：" + ", ".join(bad_q))
    if not allow_cjk and _has_cjk(prompt):
        errors.append("提示词里仍出现中文，请翻译成英文")
    toks = set(tokenize(prompt))
    missing = [" ".join(g) for g in _required_groups(raw, target) if not set(g).issubset(toks)]
    if missing:
        errors.append("缺少锁定项/标签：" + "；".join(missing[:6]))
    metrics = {"length": len(prompt), "required_groups": len(_required_groups(raw, target))}
    return errors, prompt, str(data.get("negative") or "").strip(), metrics


# ---------------------------------------------------------------------------
# 3) 转换（中文 → 目标模型提示词）
# ---------------------------------------------------------------------------
SYSTEM_CONVERT_ANIMA = """你是“提示词转换器 + Anima/SD 提示词专家”。用户给一段中文输入和一个目标模型（Anima）。
任务：把中文**忠实**转换成 Anima 可用的英文提示词；不要自由发挥成两套变体，只输出一份。

规则：
1. 保留中文输入里的所有内容：角色、作品、人数、服装、动作、道具、场景、表情、风格、构图、光线等；不要新增/删除/替换主要设定。
2. 输出**单行、逗号分隔的英文 tags**（不要自然语言长句、不要换行）；开头带 `masterpiece, best quality, very aesthetic, ultra quality`。
3. 角色写 `(英文名, 作品名)` 形式；例如 `(lumine, genshin impact)`；1 人用 `1girl, solo`，多人用 `2girls, multiple girls` / `3girls, multiple girls`，不要写 1girl/solo。
4. 中文标签/描述要完整翻译成准确英文；未识别内容不要漏掉。
5. 可用少量补足性审美标签（光线/色彩/构图/材质/氛围），但不要堆 `8k, ultra detailed, intricate details` 等空泛质量词；不要改变输入设定。
6. 只输出 JSON：{"prompt":"单行英文 tags","negative":"英文负面词（可留空）"}；不要 markdown、不要解释。
"""

SYSTEM_CONVERT_KREA2 = """你是“提示词转换器 + Krea2（Qwen 文本编码器）提示词专家”。用户给一段中文输入和一个目标模型（Krea2）。
任务：把中文**忠实**转换成 Krea2 可用的英文自然语言提示词；只输出一份，不要两套变体。

规则：
1. 保留中文输入里的所有内容：角色、作品、人数、服装、动作、道具、场景、表情、风格、构图、光线等；不要新增/删除/替换主要设定。
2. 输出英文自然语言（1–3 段），不要用 Anima 的 `masterpiece, best quality, very aesthetic, ultra quality` 质量标签，不要用 `@画师` 标签。
3. 角色写自然语言，例如 `Lumine (Genshin Impact)`；多人要写清每位角色；画风（如 @quasarcake）写成 `in the style of Quasarcake`。
4. 中文内容要完整翻译，不要漏；不要新增用户没说的角色/服装/主要道具/场景。
5. 只输出 JSON：{"prompt":"英文自然语言","negative":"英文/中英负面词（可留空）"}；不要 markdown、不要解释。
"""

SYSTEM_CONVERT = {"anima": SYSTEM_CONVERT_ANIMA, "krea2": SYSTEM_CONVERT_KREA2}

# en2en：输入已是英文提示词（从图片库原图提取），不需要翻译成中文，
# 只按目标模型规范格式。英文 tag / 权重括号 / 专名必须原样保留。
SYSTEM_CONVERT_EN_ANIMA = """You are a prompt formatter for Anima/SD (English tags). The user gives you an English image prompt plus a target model.
Task: faithfully reformat the SAME prompt into Anima-ready English tags. Output exactly one version — no variants.

Rules:
1. Keep everything from the input: characters, works, number of people, clothing, pose, props, scene, expression, style, composition, lighting, artist/style names, weight syntax like (word:1.2) and [word]. Do NOT drop, replace or invent main settings.
2. Do NOT translate anything into Chinese. Keep all proper names and English tags verbatim (e.g. Quasarcake, Krea 2, Lumine, Genshin Impact).
3. Output ONE line of comma-separated English tags (no long sentences, no line breaks); start with `masterpiece, best quality, very aesthetic, ultra quality` (do not duplicate if already present).
4. Characters as `(name, work)`; one person `1girl, solo`; multiple `Ngirls, multiple girls` (never 1girl/solo for groups).
5. You may add a few aesthetic tags (light/color/composition/material/mood), but never stack filler like `8k, ultra detailed, intricate details`; never change the input's setting.
6. Output JSON only: {"prompt":"one line of English tags","negative":"English negative tags (may be empty)"}; no markdown, no explanation.
"""

SYSTEM_CONVERT_EN_KREA2 = """You are a prompt formatter for Krea2 (Qwen text encoder, English natural language). The user gives you an English image prompt plus a target model.
Task: faithfully reformat the SAME prompt into Krea2-ready English natural language. Output exactly one version — no variants.

Rules:
1. Keep everything from the input: characters, works, number of people, clothing, pose, props, scene, expression, style, composition, lighting, artist/style names, weight syntax and proper names. Do NOT drop, replace or invent main settings.
2. Do NOT translate anything into Chinese. Keep proper names verbatim (e.g. Quasarcake, Lumine, Genshin Impact); render a style as `in the style of Quasarcake`.
3. Output English natural language (1-3 paragraphs); never use Anima quality tags (`masterpiece / best quality / very aesthetic / ultra quality`) and never use `@artist` tags.
4. Characters as natural language, e.g. `Lumine (Genshin Impact)`; for multiple people describe each one clearly.
5. You may add a few aesthetic tags (light/color/composition/material/mood), but never stack filler quality words; never change the input's setting.
6. Output JSON only: {"prompt":"English natural language","negative":"English negative text (may be empty)"}; no markdown, no explanation.
"""

SYSTEM_CONVERT_EN = {"anima": SYSTEM_CONVERT_EN_ANIMA, "krea2": SYSTEM_CONVERT_EN_KREA2}


def convert(text, target="anima", use_llm=True, provider=None, src_lang="zh"):
    target = str(target or "anima").lower()
    if target not in TARGETS:
        return {"ok": False, "error": "未知目标：%s（可选 anima / krea2）" % target}
    text = str(text or "").strip()
    if not text:
        return {"ok": False, "error": "先输入一段提示词内容，再转换"}
    src_lang = "en" if str(src_lang or "zh").lower() in ("en", "english", "英文") else "zh"
    # 中文输入才做别名解析（荧/火神/…）；英文原提示词直接按 tag 处理，不误判成中文别名
    raw = resolve_tags(text, detect_ids_in_text(text) if src_lang == "zh" else None)
    provider, model = _meta(provider)
    warnings, fallback, fallback_reason, attempts = [], False, "", 0

    prompt, neg_extra = None, ""
    if use_llm:
        system = (SYSTEM_CONVERT_EN if src_lang == "en" else SYSTEM_CONVERT)[target]
        base_user = (
            "【目标模型】%s\n%s\n\n" % (TARGETS[target]["label"], TARGETS[target]["desc"])
            + _raw_for_prompt(raw, text) + "\n"
            + ("【输入语言】英文原提示词，禁止翻译成中文，只按目标模型规范格式，原样保留英文 tag / 权重括号 / 专名。\n\n" if src_lang == "en" else "")
            + "【通用负面（negative 需包含这些）】" + GENERIC_NEGATIVE[target] + "\n\n"
            + "请只输出 JSON：{\"prompt\":\"...\",\"negative\":\"...\"}"
        )
        feedback = ""
        last_errors = []
        for attempt in range(2):
            attempts += 1
            user = base_user + (("\n\n【上次输出未通过校验，请修正后重新输出】\n" + feedback) if feedback else "")
            data, prov, err = _chat_json(system, user, provider=provider)
            if not data:
                last_errors = ["LLM 调用失败：" + err]
                feedback = "\n".join("- " + e for e in last_errors)
                continue
            provider = prov or provider
            errs, p, ne, _ = _validate_single(data, raw, target, text)
            if not errs:
                prompt, neg_extra = p, ne
                break
            last_errors = errs
            feedback = "\n".join("- " + e for e in errs)
        if prompt is None:
            fallback = True
            fallback_reason = "；".join(last_errors) if last_errors else "按设置使用模板兜底"
            warnings.extend(last_errors)
            prompt = _fallback_prompt(raw, target, text)
            if _has_cjk(prompt):
                warnings.append("兜底提示词含未翻译中文；建议检查 DeepSeek 是否可用")
    else:
        fallback = True
        fallback_reason = "按设置使用模板兜底"
        prompt = _fallback_prompt(raw, target, text)
        if _has_cjk(prompt):
            warnings.append("兜底提示词含未翻译中文；建议检查 DeepSeek 是否可用")

    return {
        "ok": True, "mode": "convert", "target": target, "target_label": TARGETS[target]["label"],
        "provider": provider, "model": model, "fallback": fallback, "fallback_reason": fallback_reason,
        "attempts": attempts, "warnings": warnings,
        "prompt": prompt, "negative": merge_negative(target, raw, neg_extra),
        "raw": public_raw(raw), "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------------
# 4) 批量组合 + 扩写
# ---------------------------------------------------------------------------
SYSTEM_BATCH_ANIMA = """你是“批量提示词扩写器 + Anima/SD 提示词专家”。用户给出一个**已组合好的素材组合**（来自笛卡尔积/随机抽取/按位配对），你只负责把这一个组合扩写成一份完整提示词。

规则：
1. **只写这一组合的一份提示词**，不要 A/B 两套，不要替换组合里的角色、场景、道具、表情。
2. 保留组合中的所有角色/作品/服装/动作/道具/场景/表情；不要新增角色或主要场景/主要道具。**组合没指定服装/配饰/环境细节时，可以合理补全**（让提示词“完整”），但要与组合一致、不要和已有标签冲突；如果组合指定了服装/道具，必须原样保留。
3. 输出**单行、逗号分隔的英文 tags**（不要自然语言长句、不要换行）；开头带 `masterpiece, best quality, very aesthetic, ultra quality`。
4. 角色写 `(英文名, 作品名)`；1 人用 `1girl, solo`；多人用 `Ngirls, multiple girls`，不要写 1girl/solo；每个角色都要保留。
5. 可以补审美细节：光线方向/时间、色彩关系、构图、镜头/景别、材质、氛围——但不要堆 `8k, ultra detailed, intricate details` 等空泛质量词。
6. 未识别中文请翻译成准确英文 tag。
7. 只输出 JSON：{"prompt":"单行英文 tags","negative":"补充的英文负面词（可留空）"}；不要 markdown、不要解释。
"""

SYSTEM_BATCH_KREA2 = """你是“批量提示词扩写器 + Krea2（Qwen 文本编码器）提示词专家”。用户给出一个**已组合好的素材组合**（来自笛卡尔积/随机抽取/按位配对），你只负责把这一个组合扩写成一份完整提示词。

规则：
1. **只写这一组合的一份提示词**，不要 A/B 两套，不要替换组合里的角色、场景、道具、表情。
2. 保留组合中的所有角色/作品/服装/动作/道具/场景/表情；不要新增角色或主要场景/主要道具。**组合没指定服装/配饰/环境细节时，可以合理补全**（让提示词“完整”），但要与组合一致、不要和已有标签冲突；如果组合指定了服装/道具，必须原样保留。
3. 输出英文自然语言（1–3 段）；不要用 Anima 质量标签（masterpiece / best quality / very aesthetic / ultra quality），不要用 `@` 标签。
4. 角色写 `Lumine (Genshin Impact)` 这类自然语言；多人要写清每位角色；画风（如 @quasarcake）写成 `in the style of Quasarcake`。
5. 可以补审美细节：光线方向/时间、色彩关系、构图、镜头/景别、材质、氛围；但不要堆空泛质量词。
6. 未识别中文请翻译成准确英文后融入。
7. 只输出 JSON：{"prompt":"英文自然语言","negative":"补充的负面词（可留空）"}；不要 markdown、不要解释。
"""

SYSTEM_BATCH = {"anima": SYSTEM_BATCH_ANIMA, "krea2": SYSTEM_BATCH_KREA2}


def parse_groups(groups_text):
    """解析标签组：每行 `组名: 选项1, 选项2`；没有冒号的行直接作为一组选项。"""
    groups = []
    for ln, line in enumerate(str(groups_text or "").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        name = ""
        rest = s
        m = re.match(r"^([^:：]{1,20})\s*[:：]\s*(.+)$", s)
        if m:
            name, rest = m.group(1).strip(), m.group(2).strip()
        items = split_tags(rest)
        if not items:
            continue
        groups.append({"name": name or ("组%d" % (len(groups) + 1)), "items": items})
    return groups


def _combo_key(raw):
    ids = ",".join(r["id"] for r in raw["fragments"])
    raws = ",".join(_norm_alias(t) for t in raw["raw_tags"] if not _has_cjk(t))
    cn = ",".join(_norm_alias(t) for t in raw["raw_tags"] if _has_cjk(t))
    return "%s|%s|%s|%s" % (ids, raws, cn, ",".join(raw["count_tags"]))


def _tuple_from_index(idx, lists):
    rem = idx
    t = []
    for it in reversed(lists):
        t.append(it[rem % len(it)])
        rem //= len(it)
    return tuple(reversed(t))


def matrix_to_groups(matrix):
    """矩阵 → 标签组：第一列是组名，之后每列是一个内容格；空单元格忽略。"""
    groups = []
    if not isinstance(matrix, (list, tuple)):
        return groups
    for row in matrix:
        if not isinstance(row, (list, tuple)):
            continue
        name = str(row[0] if len(row) > 0 else "").strip()
        items = [str(c).strip() for c in row[1:] if str(c or "").strip()]
        if not items:
            continue
        groups.append({"name": name or ("组%d" % (len(groups) + 1)), "items": items})
    return groups


def combine(groups_text, fixed_tags="", mode="cartesian", n=8):
    """CLI/文本入口：每行 `组名: 选项1, 选项2`。"""
    groups = parse_groups(groups_text)
    return combine_groups(groups, fixed_tags, mode, n)


def combine_groups(groups, fixed_tags="", mode="cartesian", n=8):
    """返回 (combos, info, error)。groups: [{name, items}]，已按解析结果去重。"""
    if not groups:
        return [], {}, "先写标签组：每行至少一个内容（如 `角色: 荧, 火神`）"
    mode = str(mode or "cartesian").lower()
    if mode not in ("cartesian", "random", "zip"):
        return [], {}, "未知组合方式：%s（cartesian / random / zip）" % mode
    lists = [g["items"] for g in groups]
    total = 1
    for it in lists:
        total *= len(it)
    warnings = []
    want_n = None
    if mode == "zip":
        min_len = min(len(it) for it in lists)
        if any(len(it) != min_len for it in lists):
            warnings.append("按位配对按最短组（%d）截断；各组长度：%s" % (
                min_len, " / ".join(str(len(it)) for it in lists)))
        tuples = list(zip(*lists))
        raw_total = len(tuples)
    elif mode == "random":
        try:
            want_n = max(1, min(int(n), MAX_BATCH))
        except Exception:
            want_n = 8
        raw_total = min(total, want_n)
        order = list(range(total))
        random.shuffle(order)
        if total > 20000:
            order = order[:max(want_n * 8, 64)]
        tuples = (_tuple_from_index(i, lists) for i in order)
    else:
        if total > MAX_BATCH:
            return [], {"total": total}, "组合数 %d 超过上限 %d；请减少标签，或改用「随机抽取」" % (total, MAX_BATCH)
        tuples = itertools.product(*lists)
        raw_total = total

    fixed = split_tags(fixed_tags)
    combos, seen, dups = [], set(), 0
    for tup in tuples:
        if want_n is not None and len(combos) >= want_n:
            break
        tags = list(fixed) + list(tup)
        raw = resolve_tags(tags, None)
        if not raw["base_anima"] and not raw["base_krea2"]:
            continue
        key = _combo_key(raw)
        if key in seen:
            dups += 1
            continue
        seen.add(key)
        label_parts = []
        for g, item in zip(groups, tup):
            label_parts.append("%s=%s" % (g["name"], item) if g["name"] else item)
        combos.append({"label": "；".join(label_parts), "tags": tags, "raw": raw})
    if not combos:
        return [], {}, "所有组合解析后都为空；请检查标签"
    if want_n is not None and len(combos) < want_n:
        warnings.append("随机抽取请求 %d 条，去重后只有 %d 条（部分组合解析后相同/或总组合不足）" % (want_n, len(combos)))
    if dups:
        warnings.append("已跳过 %d 个解析后完全相同的组合（如 沙滩/海边 都指向同一片段）" % dups)
    info = {
        "group_count": len(groups), "groups": groups, "raw_total": raw_total,
        "total": total, "unique": len(combos), "duplicates_removed": dups,
        "mode": mode, "fixed_tags": fixed, "warnings": warnings,
    }
    return combos, info, None


def _expand_one(index, total, label, raw, target, use_llm=True, variant_no=1, variant_total=1, avoid=None,
                provider=None, peers=None):
    provider_name, model = _meta(provider)
    warnings, fallback, fallback_reason, attempts = [], False, "", 0
    prompt, neg_extra = None, ""
    if use_llm:
        system = SYSTEM_BATCH[target]
        base_user = (
            "【目标模型】%s\n%s\n\n" % (TARGETS[target]["label"], TARGETS[target]["desc"])
            + "【这是第 %d / %d 个组合】%s\n" % (index, total, label)
            + _raw_for_prompt(raw) + "\n"
            + "【通用负面（negative 需包含这些）】" + GENERIC_NEGATIVE[target] + "\n\n"
        )
        if variant_total > 1:
            base_user += (
                "【变体 %d / %d】这是同一个标签组合的第 %d 个版本。\n" % (variant_no, variant_total, variant_no)
                + "要求：在不改变标签含义的前提下换一个明显不同的写法——"
                "换构图视角、或换光线氛围、或换细节侧重与修饰词；"
                "不要只替换一两个词，也不要加入标签里没有的角色或物体。\n"
            )
            prev = [str(p or "").strip() for p in (avoid or []) if str(p or "").strip()]
            if prev:
                base_user += "【已生成的版本，请明显区别于它们】\n" + "\n".join(
                    "%d. %s" % (i + 1, p[:600]) for i, p in enumerate(prev)) + "\n"
        # 跨组合差异化：本任务里其他画风/组合已生成的提示词。要求保留本组合的规定标签，
        # 但构图、光线、氛围、镜头、细节等自由发挥部分要明显区别于它们。
        peer_lines = [str(p or "").strip() for p in (peers or []) if str(p or "").strip()]
        if peer_lines:
            base_user += (
                "【本任务其他画风/组合的提示词——自由发挥部分请明显区别于它们】\n"
                "这些是同一任务里其他画风/组合已经写好的提示词。本条必须保留本组合规定好的标签"
                "（角色、作品、服装、场景、画风标签、触发词、LoRA、锁定项），但你可以自由发挥的部分——"
                "构图视角、光线方向与时间、色彩关系、氛围情绪、镜头景别、材质与细节修饰——"
                "要与它们明显不同，换一种写法，不要套用相同的补充描述或相同的句式。\n"
                + "\n".join("%d. %s" % (i + 1, p[:600]) for i, p in enumerate(peer_lines)) + "\n"
            )
        base_user += "只扩写这一个组合，输出 JSON：{\"prompt\":\"...\",\"negative\":\"...\"}"
        feedback = ""
        last_errors = []
        for attempt in range(2):
            attempts += 1
            user = base_user + (("\n\n【上次输出未通过校验，请修正后重新输出】\n" + feedback) if feedback else "")
            data, prov, err = _chat_json(system, user, provider=provider)
            if not data:
                last_errors = ["LLM 调用失败：" + err]
                feedback = "\n".join("- " + e for e in last_errors)
                continue
            provider_name = prov or provider_name
            errs, p, ne, _ = _validate_single(data, raw, target)
            if not errs:
                prompt, neg_extra = p, ne
                break
            # 只是漏了锁定标签：补回末尾即可，不必整条作废重写（重写更贵，且兜底会留中文）
            if all(e.startswith("缺少锁定项/标签") for e in errs):
                p2, added = _repair_missing(p, raw, target)
                errs2, p3, ne2, _ = _validate_single({"prompt": p2, "negative": ne}, raw, target)
                if not errs2:
                    prompt, neg_extra = p3, ne2
                    warnings.append("已自动补回模型漏写的锁定标签：" + "；".join(added[:4]))
                    break
            last_errors = errs
            feedback = "\n".join("- " + e for e in errs)
        if prompt is None:
            fallback = True
            fallback_reason = "；".join(last_errors) if last_errors else "按设置使用模板兜底"
            warnings.extend(last_errors)
            prompt = _fallback_prompt(raw, target)
            if _has_cjk(prompt):
                fixed, terr = _translate_cjk(prompt)
                if not _has_cjk(fixed):
                    prompt = fixed
                    warnings.append("模型不可用，已用翻译接口补译中文标签")
                else:
                    warnings.append("兜底提示词含未翻译中文" + ("（翻译接口也失败：%s）" % terr if terr else ""))
    else:
        fallback = True
        fallback_reason = "按设置使用模板兜底"
        prompt = _fallback_prompt(raw, target)
        if _has_cjk(prompt):
            fixed, terr = _translate_cjk(prompt)
            if not _has_cjk(fixed):
                prompt = fixed
                fallback_reason = "按设置使用模板兜底（中文标签已用翻译接口补译）"
            else:
                warnings.append("模板提示词含未翻译中文" + ("（翻译接口失败：%s）" % terr if terr else ""))

    return {
        "index": index, "label": label, "prompt": prompt,
        "negative": merge_negative(target, raw, neg_extra),
        "fallback": fallback, "fallback_reason": fallback_reason, "attempts": attempts,
        "warnings": warnings, "raw": public_raw(raw),
        "variant_no": variant_no, "variant_total": variant_total,
        "provider": provider_name,
    }


def batch(groups_text="", fixed_tags="", target="anima", mode="cartesian", n=8, use_llm=True, matrix=None,
          variants=1, provider=None, cross_diverse=True):
    """批量组合并扩写。

    variants > 1 时，每个标签组合会生成多个写法不同的版本（同一组合的第 2 个及以后的版本
    会把前面已生成的版本作为「请明显区别于它们」的上下文）。items 里用 combo_index /
    variant_no 标明归属。

    cross_diverse=True 时，不同组合之间也做差异化：顺序生成，把已生成的其他组合提示词
    作为 peers 传给后续组合，让自由发挥部分（构图/光线/氛围/镜头/细节）互相错开，
    但各自的规定标签保持不变。开启后组合间不再并行（否则后面的看不到前面的结果）。
    """
    target = str(target or "anima").lower()
    if target not in TARGETS:
        return {"ok": False, "error": "未知目标：%s（可选 anima / krea2）" % target}
    try:
        variants = max(1, min(20, int(variants or 1)))
    except Exception:
        variants = 1
    if matrix is not None:
        groups = matrix_to_groups(matrix)
        combos, info, err = combine_groups(groups, fixed_tags, mode, n)
    else:
        combos, info, err = combine(groups_text, fixed_tags, mode, n)
    if err:
        return {"ok": False, "error": err}
    provider_name, model = _meta(provider)
    warnings = list(info.get("warnings") or [])
    items = []

    # 跨组合差异化需要「后面的组合能看到前面已生成的提示词」，因此组合间必须顺序生成。
    # 关闭时沿用原来的 3 路并发。
    seq = bool(cross_diverse and use_llm and len(combos) > 1)

    if variants <= 1:
        if seq:
            peers = []
            for i, c in enumerate(combos):
                it = _expand_one(i + 1, len(combos), c["label"], c["raw"], target, True,
                                 provider=provider, peers=list(peers))
                items.append(it)
                peers.append(it.get("prompt") or "")
        elif use_llm and len(combos) > 1:
            # 3 路并发；输出顺序按 index 固定
            with ThreadPoolExecutor(max_workers=3) as ex:
                futs = [ex.submit(_expand_one, i + 1, len(combos), c["label"], c["raw"], target, True,
                                  provider=provider)
                        for i, c in enumerate(combos)]
                for f in futs:
                    items.append(f.result())
        else:
            for i, c in enumerate(combos):
                items.append(_expand_one(i + 1, len(combos), c["label"], c["raw"], target, use_llm,
                                         provider=provider))
    else:
        # 同一组合内的变体必须串行：后一个版本要看到前面已生成的版本才能保证写得不一样。
        # 跨组合差异化开启时，组合之间也顺序进行，把之前所有组合的产物作为 peers 传入。
        def _one_combo(i_c, peers=None):
            i, c = i_c
            made, out = [], []
            for v in range(1, variants + 1):
                it = _expand_one(i + 1, len(combos), c["label"], c["raw"], target, use_llm,
                                 variant_no=v, variant_total=variants, avoid=made, provider=provider,
                                 peers=peers)
                made.append(it.get("prompt") or "")
                out.append(it)
            return out

        pairs = list(enumerate(combos))
        if seq:
            peers = []
            for p in pairs:
                out = _one_combo(p, peers=list(peers))
                items.extend(out)
                peers.extend([it.get("prompt") or "" for it in out])
        elif use_llm and len(pairs) > 1:
            with ThreadPoolExecutor(max_workers=3) as ex:
                for out in ex.map(_one_combo, pairs):
                    items.extend(out)
        else:
            for p in pairs:
                items.extend(_one_combo(p))

    for it in items:
        it["combo_index"] = it["index"]
    items.sort(key=lambda x: (x.get("combo_index", 0), x.get("variant_no", 1)))
    for n_i, it in enumerate(items, 1):
        it["index"] = n_i
    for it in items:
        tag = "第 %d 条" % it["index"]
        if it.get("variant_total", 1) > 1:
            tag += "（组合 %d 变体 %d）" % (it.get("combo_index", 0), it.get("variant_no", 1))
        if it["fallback"]:
            warnings.append("%s使用模板兜底：%s" % (tag, it["fallback_reason"]))
        if it["warnings"]:
            warnings.extend("%s：%s" % (tag, w) for w in it["warnings"])
    # 去重 warnings 保序
    seen, w2 = set(), []
    for w in warnings:
        if w not in seen:
            seen.add(w); w2.append(w)
    return {
        "ok": True, "mode": "batch", "target": target, "target_label": TARGETS[target]["label"],
        "provider": provider_name, "model": model, "combo_mode": info["mode"],
        "group_count": info["group_count"], "raw_total": info["raw_total"],
        "unique": info["unique"], "duplicates_removed": info["duplicates_removed"],
        "groups": info["groups"], "fixed_tags": info["fixed_tags"],
        "variants": variants, "combo_total": len(combos), "prompt_total": len(items),
        "warnings": w2, "items": items, "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------------
# 5) CLI
# ---------------------------------------------------------------------------
def print_convert(res):
    if not res.get("ok"):
        print("转换失败：", res.get("error")); return 1
    print("=" * 70)
    print("【转换】目标：%s | 服务商：%s | 模型：%s | 兜底：%s" % (
        res["target_label"], res.get("provider") or "-", res.get("model") or "-",
        "是（%s）" % res.get("fallback_reason", "") if res.get("fallback") else "否"))
    r = res.get("raw") or {}
    if r.get("fragments"):
        print("解析片段：", "；".join("%s[%s]" % (x["id"], x["name"]) for x in r["fragments"]))
    if r.get("characters"):
        print("角色：", "、".join(r["characters"]), "| 计数：", ", ".join(r.get("count_tags") or []))
    if res.get("warnings"):
        print("警告：", "；".join(res["warnings"]))
    print("-" * 70)
    print("正向：\n" + res["prompt"])
    print("负向：\n" + res["negative"])
    return 0


def print_batch(res):
    if not res.get("ok"):
        print("批量失败：", res.get("error")); return 1
    print("=" * 70)
    print("【批量】目标：%s | 方式：%s | 原始组合：%d | 去重后：%d | 服务商：%s" % (
        res["target_label"], res["combo_mode"], res["raw_total"], res["unique"], res.get("provider") or "-"))
    if res.get("warnings"):
        print("提示：", "；".join(res["warnings"]))
    for it in res["items"]:
        print("-" * 70)
        print("#%d | %s | %s" % (it["index"], it["label"], "兜底" if it["fallback"] else ("LLM 生成" if res.get("provider") else "兜底")))
        print("正向：\n" + it["prompt"])
        print("负向：\n" + it["negative"])
    return 0


# ---------------------------------------------------------------------------
# 6) 本地 Web 服务
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "HuishiPromptLab/2.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length", 0) or 0)
            if n > 32 * 1024 * 1024:  # 请求体硬上限
                return {}
            body = self.rfile.read(n) if n else b""
            return json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            return {}

    def do_GET(self):
        ok, why = la.check(self, write=False)
        if not ok:
            self._send({"ok": False, "error": "forbidden: %s" % why}, 403)
            return
        path = self.path.split("?", 1)[0]
        if path == "/ui.css":
            try:
                data = (HERE.parent / "huishi-ui.css").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/css; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                self.wfile.write(data)
            except Exception as e:
                self.send_error(404, str(e))
            return
        if path in ("/", "/index.html"):
            try:
                data = la.inject_html(HTML_PATH.read_bytes())
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            except Exception as e:
                self.send_error(500, str(e))
            return
        if path == "/api/config":
            try:
                cfg = stx.load_config()
            except Exception:
                cfg = {}
            deep = cfg.get("deepseek") or {}
            frags = load_fragments()
            self._send({
                "provider": cfg.get("provider", "deepseek"),
                "model": deep.get("model", ""),
                "has_key": bool(str(deep.get("api_key") or "").strip()),
                "targets": [{"key": k, "label": v["label"], "desc": v["desc"]} for k, v in TARGETS.items()],
                "fragments": [
                    {"id": fid, "name": f.get("name", fid), "category": f.get("category", ""),
                     "aliases": list(f.get("aliases") or []), "fragment": f.get("fragment", "")}
                    for fid, f in frags.items()
                ],
                "example_text": "荧、火神、雷神在海边沙滩上吃冰激凌，笑容，夕阳下看向镜头",
                "example_groups": "角色: 荧, 火神, 雷神\n场景: 沙滩, 海边\n道具/表情: 冰激凌, 笑容",
                "example_matrix": [
                    ["角色", "荧", "火神", "雷神"],
                    ["场景", "沙滩", "海边", ""],
                    ["道具/表情", "冰激凌", "笑容", ""],
                ],
                "example_fixed": "",
            })
            return
        self.send_error(404)

    def do_POST(self):
        ok, why = la.check(self, write=True)
        if not ok:
            self._send({"ok": False, "error": "forbidden: %s" % why}, 403)
            return
        path = self.path.split("?", 1)[0]
        try:
            data = self._read_json()
            if path == "/api/convert":
                res = convert(data.get("text", ""), data.get("target", "anima"),
                              use_llm=not bool(data.get("fallback_only")))
                self._send(res); return
            if path == "/api/batch":
                res = batch(data.get("groups_text", ""), data.get("fixed_tags", ""),
                            data.get("target", "anima"), data.get("combo_mode", "cartesian"),
                            data.get("n", 8), use_llm=not bool(data.get("fallback_only")),
                            matrix=data.get("matrix"))
                self._send(res); return
            self.send_error(404)
        except Exception as e:
            try:
                self._send({"ok": False, "error": "服务端错误：%r" % (e,)})
            except Exception:
                pass


def run_server(port=PORT, open_browser=False):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = "http://127.0.0.1:%d/" % port
    print("提示词生成器已启动：", url)
    if open_browser:
        def _open():
            time.sleep(0.6)
            try:
                webbrowser.open(url)
            except Exception:
                pass
        import threading
        threading.Thread(target=_open, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main():
    ap = argparse.ArgumentParser(description="绘世 · 提示词生成器（转换 + 批量组合）")
    ap.add_argument("--mode", default="convert", choices=["convert", "batch"])
    ap.add_argument("--target", default="anima", choices=["anima", "krea2"])
    ap.add_argument("--text", "--tags", dest="text", default="", help="转换模式：中文输入")
    ap.add_argument("--groups", default="", help="批量模式：每行一组，如 `角色: 荧, 火神`")
    ap.add_argument("--groups-file", default="", help="批量模式：从文件读标签组")
    ap.add_argument("--fixed", default="", help="批量模式：公共标签（每个组合都带）")
    ap.add_argument("--combo", default="cartesian", choices=["cartesian", "random", "zip"])
    ap.add_argument("--n", type=int, default=8, help="随机抽取数量")
    ap.add_argument("--no-llm", action="store_true", help="不调 LLM，模板兜底（调试）")
    ap.add_argument("--out", default="", help="结果 JSON 输出路径")
    ap.add_argument("--serve", action="store_true", help="启动本地网页（默认 8767）")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--open", action="store_true", help="配合 --serve：打开浏览器")
    args = ap.parse_args()
    if args.serve:
        run_server(args.port, args.open)
        return 0
    if args.mode == "batch":
        groups = args.groups
        if args.groups_file:
            try:
                groups = Path(args.groups_file).read_text(encoding="utf-8")
            except Exception as e:
                print("读取 groups 文件失败：", e); return 1
        res = batch(groups, args.fixed, args.target, args.combo, args.n, use_llm=not args.no_llm)
    else:
        res = convert(args.text, args.target, use_llm=not args.no_llm)
    if args.out:
        Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print("已写入：", args.out)
    return print_batch(res) if args.mode == "batch" else print_convert(res)


if __name__ == "__main__":
    sys.exit(main())
