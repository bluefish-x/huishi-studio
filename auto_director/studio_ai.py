# -*- coding: utf-8 -*-
"""绘世出图工作台 · AI 补全课题（DeepSeek）。

输入：用户写的课题名 / 简介（想法）+ 当前已选素材 + 素材库；
输出：补全后的课题表单、选中的素材、新建的缺失素材（自动入库）。
只做“补全”，不自动保存课题；新素材会入库（tag=AI补全）。
"""

import json
import re

import studio_topics as st
import studio_translate as stx
import studio_workflows as sw

KINDS = ["character", "scene", "action", "style", "shot", "constraint"]
KIND_LABEL = {"character": "角色", "scene": "场景", "action": "动作", "style": "风格", "shot": "镜头", "constraint": "约束"}

SYSTEM = """你是“绘世出图工作台”的课题策划助手。用户给出一个想法（课题名/简介）；你要补全一个可直接出图的课题，并且**尽可能给出更多新可能、新素材、新标签**。只输出严格 JSON（不要 markdown、不要解释、不要注释）。

素材类型：character=角色、scene=场景、action=动作、style=风格、shot=镜头、constraint=约束。
核心规则：
1) **不要自动选用素材库里用户没选中的旧素材**。旧素材只有用户自己勾选了才会用；用户已选的素材必须保留并放进 assets。其余需要的素材全部在 new_assets 里新建；可以自由命名、自由发挥、自由创造新标签。
2) new_assets 每条：kind、name（简洁中文，可新造）、prompt_zh（中文画面描述）、prompt（自包含的英文提示词，适合 Krea 2 动漫插画，英文逗号分隔：角色写清外观/发型/服装；场景写清环境/光线；动作写清姿态/表情；风格写画风/光线氛围；镜头写景别/构图；约束写“画面中不要出现什么”）、tags、lora。
3) 新素材总数 ≤ 12；为了更多可能：场景 2~3 个、动作 2~3 个（可产生 4~9 条变体）；风格 1 个；角色：用户没选就新建 1 个，用户已选可不再新建；镜头 0~2 个；约束 0~1 个。思路可以大胆、有画面感、有差异，不要只给一个安全答案。**new_assets 的名称要起新的，不要与现有素材同名**（同名会被视为旧素材而忽略；要有新标签就起新名字；只有用户已选的旧素材才复用旧名）。
4) 风格素材的 lora 字段只能从“可用 LoRA 预设”里选（格式 name=weight，每行一个；不合适或想纯新画风就留空字符串）；不要编造 LoRA。
5) prompt_template 只能写占位符：{character} {scene} {action} {shot} {style} {constraint} {extra}，默认 "{character}, {scene}, {action}, {shot}, {style}, {constraint}, {extra}"。具体氛围/光线/构图放 extra_prompt_zh / extra_prompt（英文），负向放 negative_zh / negative（英文）；不要把具体内容写进模板。
6) title 简洁中文；brief 1~2 句说明画面与用途；tags 自由生成 6~12 个中文标签（可以新造，不受旧标签限制）。
7) aspect 默认 "9:16"（手机壁纸）；megapixels 1.0；images_per_round 2；total_rounds 2；seed_mode "random"；auto_fill true。
8) assets 每个类型是素材 name 数组：**只能填“用户已选素材的 name”或“new_assets 里新建素材的 name”**；character 必选 1 个；scene 1~3 个；action 1~3 个；style 1 个；constraint/shot 可空。不要把未选中的旧素材放进 assets。
9) 尊重用户已写的课题名/简介意图，不要改变主题；简介可以润色。
10) ai_note 用一句中文说明你的补全思路（新建了什么、带来哪些新可能）。

输出 JSON：
{
 "title": "...", "brief": "...", "tags": "...",
 "aspect": "9:16", "megapixels": 1.0, "images_per_round": 2, "total_rounds": 2,
 "seed_mode": "random", "auto_fill": true,
 "prompt_template": "{character}, {scene}, {action}, {shot}, {style}, {constraint}, {extra}",
 "extra_prompt_zh": "...", "extra_prompt": "...", "negative_zh": "...", "negative": "...",
 "assets": {"character": ["..."], "scene": ["..."], "action": ["..."], "style": ["..."], "shot": [], "constraint": ["..."]},
 "new_assets": [{"kind": "scene", "name": "...", "prompt_zh": "...", "prompt": "...", "tags": "", "lora": ""}],
 "ai_note": "..."
}"""


def _extract_json(text):
    s = (text or "").strip()
    s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
    s = re.sub(r"\s*```$", "", s).strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    i = s.find("{")
    j = s.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(s[i:j + 1])
        except Exception:
            pass
    return None


def _allowed_loras(con):
    """可用 LoRA 预设：来自风格素材 + 现成文件名（只允许真实存在的）。"""
    presets = {}
    for a in st.list_assets(kind="style", con=con):
        for l in a.get("lora") or []:
            presets[l["name"]] = l["weight"]
    return presets


def _clean_lora(text, allowed):
    """只保留允许列表里的 LoRA 预设。"""
    out = []
    for part in re.split(r"[\n,;]+", str(text or "")):
        part = part.strip()
        if "=" not in part:
            continue
        name, w = part.rsplit("=", 1)
        name = name.strip()
        if name not in allowed:
            # 允许 basename 匹配
            hit = next((x for x in allowed if x.split("/")[-1] == name.split("/")[-1]), None)
            if not hit:
                continue
            name = hit
        try:
            w = float(w.strip())
        except Exception:
            w = allowed.get(name, 1.0)
        out.append("%s=%s" % (name, w))
    return "\n".join(out)


def _first_sentence(s, n=90):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s[:n]


def complete_topic(payload):
    con = st.connect()
    try:
        cur = payload.get("current") or {}
        title_in = str(payload.get("title") or cur.get("title") or "").strip()
        brief_in = str(payload.get("brief") or cur.get("brief") or "").strip()
        if not title_in and not brief_in:
            return None, "先写课题名或简介（想法），再点 AI 补全"
        # 现有素材库摘要
        assets = {k: st.list_assets(kind=k, con=con) for k in KINDS}
        lib_lines = []
        for k in KINDS:
            if not assets[k]:
                lib_lines.append("[%s] （空）" % KIND_LABEL[k])
                continue
            # 只给名称做参考：避免 AI 被旧提示词锚定，鼓励自由生成新素材
            items = [a["name"] for a in assets[k][:60]]
            lib_lines.append("[%s] " % KIND_LABEL[k] + "、".join(items))
        allowed = _allowed_loras(con)
        allowed_text = "；".join("%s=%s" % (k, v) for k, v in allowed.items()) or "（无）"
        # 当前已选素材（必须保留）
        sel_ids = cur.get("assets") or {}
        sel_names = {}
        for k in KINDS:
            ids = sel_ids.get(k) or []
            names = []
            for aid in ids:
                try:
                    aid = int(aid)
                except Exception:
                    continue
                for a in assets[k]:
                    if a["id"] == aid:
                        names.append(a["name"])
                        break
            sel_names[k] = names
        # 就绪的文生图工作流
        wf_id = 0
        try:
            con2 = sw.connect()
            try:
                rows = con2.execute("SELECT id,name,display_name,status,ready,mapping_json FROM workflows WHERE ready=1").fetchall()
            finally:
                con2.close()
            for r in rows:
                try:
                    mj = json.loads(r["mapping_json"] or "{}")
                except Exception:
                    mj = {}
                kind = mj.get("kind") or ("t2i" if mj.get("prompt") else "other")
                if kind == "t2i" and not mj.get("upscale"):
                    wf_id = int(r["id"])
                    break
        except Exception:
            pass
        user = "【用户想法】\n课题名：%s\n简介/想法：%s\n\n【用户已选素材（必须保留并放进 assets）】\n%s\n\n【可用 LoRA 预设】\n%s\n\n【现有素材库（仅名称参考；未选中的旧素材不要自动选用；同名会复用现有）】\n%s\n\n请只输出 JSON：保留用户已选素材；其余素材自由新建到 new_assets（场景/动作多给几个，带来更多变体与可能）；不要自动选用未选中的旧素材。"
        user = user % (
            title_in or "（未填）", brief_in or "（未填）",
            "；".join("%s=%s" % (KIND_LABEL[k], "、".join(sel_names[k]) or "（无）") for k in KINDS),
            allowed_text, "\n".join(lib_lines),
        )
        text, prov, err = stx.chat_complete(SYSTEM, user, temperature=0.6, max_tokens=2400, json_mode=True, allow_fallback=False)
        if not text:
            return None, "AI 调用失败：%s" % (err or "未知错误")
        data = _extract_json(text)
        if not isinstance(data, dict):
            # 重试一次：要求纯 JSON
            text2, prov2, err2 = stx.chat_complete(SYSTEM + "\n\n注意：上一次输出不是合法 JSON。这次只输出一个 JSON 对象，不要任何多余文字。", user, temperature=0.2, max_tokens=2400, json_mode=True, allow_fallback=False)
            data = _extract_json(text2)
            prov = prov2 or prov
        if not isinstance(data, dict):
            return None, "AI 返回的 JSON 无法解析；请重试或换一种说法"
        warnings = []
        created = []
        # 1) 新建缺失素材（名称去重）
        existing_by_kind = {k: {a["name"]: a for a in assets[k]} for k in KINDS}

        def ensure_asset(kind, name, spec=None):
            name = str(name or "").strip()
            if not name:
                return None
            if name in existing_by_kind.get(kind, {}):
                # 用户已选的旧素材可以沿用；否则同名新素材视为旧素材，不自动采用
                if name in sel_names.get(kind, []):
                    return existing_by_kind[kind][name]
                warnings.append("AI 新建的「%s」与现有素材同名，已忽略（要用旧素材请手动勾选，或让 AI 换新名字）" % name)
                return None
            if kind not in KINDS:
                return None
            sp = spec or {}
            zh = str(sp.get("prompt_zh") or sp.get("prompt") or "").strip()
            en = str(sp.get("prompt") or "").strip()
            if not zh and not en:
                warnings.append("新素材 %s 没有提示词，已跳过" % name)
                return None
            if not en:
                en = stx.translate(zh, "zh2en", stx.glossary_from_assets(con, text=zh))
            if not zh:
                zh = stx.translate(en, "en2zh") or en
            if not en:
                warnings.append("新素材 %s 英文翻译失败，已跳过" % name)
                return None
            lora = _clean_lora(sp.get("lora", ""), allowed) if kind == "style" else ""
            item, err2 = st.save_asset({"kind": kind, "name": name[:80], "prompt_zh": zh, "prompt": en,
                                        "tags": (str(sp.get("tags") or "").strip() + (", AI补全" if str(sp.get("tags") or "").strip() else "AI补全")).strip(", "),
                                        "notes": "AI 补全课题时创建", "favorite": 0, "lora": lora}, con=con)
            if item:
                existing_by_kind[kind][name] = item
                created.append({"id": item["id"], "kind": kind, "name": name})
                return item
            warnings.append("新素材 %s 保存失败：%s" % (name, err2))
            return None

        new_map = {}
        for sp in (data.get("new_assets") or [])[:12]:
            if not isinstance(sp, dict):
                continue
            kind = str(sp.get("kind") or "").strip()
            name = str(sp.get("name") or "").strip()
            if kind in KINDS and name:
                new_map[(kind, name)] = sp
        # 先处理 AI 在 assets 里引用、但没有在 new_assets 里声明的新名字 → 也尝试建（只有名字就跳过并 warning）
        ai_assets = data.get("assets") or {}
        for kind in KINDS:
            for name in ai_assets.get(kind) or []:
                name = str(name or "").strip()
                if name and kind in KINDS and name not in existing_by_kind[kind] and (kind, name) not in new_map:
                    warnings.append("AI 引用了未声明的新素材「%s」，已忽略" % name)
        # 创建 new_assets（同名旧素材未手动选中则忽略）
        new_ok = set()
        for (kind, name), sp in list(new_map.items()):
            a = ensure_asset(kind, name, sp)
            if a:
                new_ok.add((kind, name))
        # 2) 解析选中素材：只保留“用户已选” + “AI 新建成的新素材”；未选中的旧素材不自动采用
        new_names = set(new_ok)
        chosen = {}
        for kind in KINDS:
            ids = []
            # 用户已选（必须保留）
            for name in sel_names.get(kind, []):
                a = existing_by_kind[kind].get(name)
                if a and a["id"] not in ids:
                    ids.append(a["id"])
            # AI 在 assets 里列出的名字：只接受 new_assets 里声明的
            ai_list = [str(x or "").strip() for x in (ai_assets.get(kind) or [])]
            for name in ai_list:
                if (kind, name) not in new_names:
                    if name and name not in sel_names.get(kind, []) and (kind, name) not in new_map:
                        warnings.append("AI 引用了未选中的旧素材「%s」，已忽略（要用旧素材请手动勾选）" % name)
                    continue
                a = existing_by_kind[kind].get(name)
                if a and a["id"] not in ids:
                    ids.append(a["id"])
            chosen[kind] = ids
        # AI 新建的场景/动作/风格/镜头/约束：全部纳入选择（更多组合），用户可再手动取消
        for kind in KINDS:
            if kind == "character":
                continue
            for (k, name) in new_names:
                if k != kind:
                    continue
                a = existing_by_kind[kind].get(name)
                if a and a["id"] not in chosen[kind]:
                    chosen[kind].append(a["id"])
        # 兜底：AI 新建了角色但没放进 assets → 自动选第一个新建角色；都没有则提示
        if not chosen["character"]:
            cand = [existing_by_kind["character"][n] for (k, n) in new_names if k == "character" and n in existing_by_kind["character"]]
            if cand:
                chosen["character"] = [cand[0]["id"]]
                warnings.append("AI 新建了角色但没放进 assets，已自动选「%s」" % cand[0]["name"])
            else:
                warnings.append("AI 没给角色；请手动勾选或新建角色")
        # 3) 合并字段（用户已填的保留，空项由 AI 补全）
        def cur_val(key, default=""):
            v = cur.get(key, None)
            if v is None or v == "":
                return default
            return v

        title = title_in or str(data.get("title") or "").strip() or "未命名课题"
        brief = brief_in or str(data.get("brief") or "").strip()
        tags = str(cur.get("tags") or "").strip() or str(data.get("tags") or "").strip()
        aspect = str(cur.get("aspect") or "").strip() or str(data.get("aspect") or "9:16").strip()
        if aspect not in sw.cr.ASPECTS:
            aspect = "9:16"
        try:
            mp = float(cur.get("megapixels") or data.get("megapixels") or 1.0)
        except Exception:
            mp = 1.0
        try:
            per = int(cur.get("images_per_round") or data.get("images_per_round") or 2)
        except Exception:
            per = 2
        try:
            rounds = int(cur.get("total_rounds") or data.get("total_rounds") or 2)
        except Exception:
            rounds = 2
        per = max(1, min(50, per)); rounds = max(1, min(100, rounds))
        seed_mode = str(cur.get("seed_mode") or "").strip() or str(data.get("seed_mode") or "random").strip()
        if seed_mode not in ("random", "fixed", "list"):
            seed_mode = "random"
        seed_value = str(cur.get("seed_value") or data.get("seed_value") or "").strip()
        # auto_fill：用户明确勾选则保留；否则用 AI 的（默认 true）
        cur_auto = cur.get("auto_fill")
        auto_fill = True if cur_auto else bool(data.get("auto_fill", True))
        tpl = str(cur.get("prompt_template") or "").strip() or str(data.get("prompt_template") or "").strip() or st.DEFAULT_TEMPLATE
        # 补充/负面：用户有中文或英文则保留用户；否则用 AI
        def pair(zh_key, en_key, ai_zh, ai_en):
            cz = str(cur.get(zh_key) or "").strip()
            ce = str(cur.get(en_key) or "").strip()
            if cz or ce:
                return cz, ce
            az = str(data.get(ai_zh) or "").strip()
            ae = str(data.get(ai_en) or "").strip()
            if az and not ae:
                ae = stx.translate(az, "zh2en", stx.glossary_from_assets(con, text=az))
            if ae and not az:
                az = stx.translate(ae, "en2zh") or ae
            return az, ae
        extra_zh, extra_en = pair("extra_prompt_zh", "extra_prompt", "extra_prompt_zh", "extra_prompt")
        neg_zh, neg_en = pair("negative_zh", "negative", "negative_zh", "negative")
        notes = str(cur.get("notes") or "").strip()
        if not notes and data.get("ai_note"):
            notes = "AI 补全：" + str(data.get("ai_note")).strip()[:500]
        workflow_id = int(cur.get("workflow_id") or 0) or int(wf_id or 0)
        topic = {
            "id": int(cur.get("id") or 0), "title": title, "brief": brief,
            "status": str(cur.get("status") or "active"), "favorite": bool(cur.get("favorite")),
            "tags": tags, "workflow_id": workflow_id, "aspect": aspect, "megapixels": mp,
            "images_per_round": per, "total_rounds": rounds, "seed_mode": seed_mode,
            "seed_value": seed_value, "auto_fill": auto_fill, "prompt_template": tpl,
            "extra_prompt_zh": extra_zh, "extra_prompt": extra_en,
            "negative_zh": neg_zh, "negative": neg_en,
            "lora_text": str(cur.get("lora_text") or cur.get("lora_overrides") or ""),
            "notes": notes,
        }
        return {"topic": topic, "assets": chosen, "created_assets": created,
                "ai_note": str(data.get("ai_note") or ""), "warnings": warnings,
                "provider": prov, "raw_ai": data}, ""
    except Exception as e:
        return None, "AI 补全异常：%r" % (e,)
    finally:
        con.close()
