# -*- coding: utf-8 -*-
"""绘世出图工作台 · Phase 2：素材库、课题库、课题创造、变体组装。"""

import json
import re
import time
from pathlib import Path

import studio_workflows as sw
import studio_translate as stx

KINDS = [
    ("character", "角色"),
    ("scene", "场景"),
    ("action", "动作"),
    ("style", "风格"),
    ("shot", "镜头"),
    ("constraint", "约束"),
]
KIND_LABEL = dict(KINDS)
KIND_ICON = {"character": "🧝", "scene": "🌸", "action": "🔄", "style": "🎨", "shot": "📷", "constraint": "🚫"}
DEFAULT_TEMPLATE = "{character}, {scene}, {action}, {shot}, {style}, {constraint}, {extra}"
FILL_MODIFIERS = [
    ("soft morning light", "柔和的晨光"),
    ("golden hour sunlight", "黄金时刻的阳光"),
    ("gentle breeze, drifting petals", "微风，飘落的花瓣"),
    ("dappled sunlight and soft shadows", "斑驳的阳光与柔和阴影"),
    ("clear bright daylight", "清澈明亮的日光"),
    ("warm backlight and glowing haze", "温暖逆光与朦胧光晕"),
]
TOPIC_STATUS = ["active", "draft", "archived"]
STATUS_LABEL = {"active": "进行中", "draft": "草稿", "archived": "归档"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    prompt TEXT DEFAULT '',
    prompt_zh TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    favorite INTEGER DEFAULT 0,
    lora_json TEXT DEFAULT '[]',
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    brief TEXT DEFAULT '',
    workflow_id INTEGER DEFAULT 0,
    status TEXT DEFAULT 'active',
    favorite INTEGER DEFAULT 0,
    aspect TEXT DEFAULT '9:16',
    megapixels REAL DEFAULT 1.0,
    images_per_round INTEGER DEFAULT 2,
    total_rounds INTEGER DEFAULT 2,
    seed_mode TEXT DEFAULT 'random',
    seed_value TEXT DEFAULT '',
    auto_fill INTEGER DEFAULT 1,
    prompt_template TEXT DEFAULT '',
    extra_prompt TEXT DEFAULT '',
    extra_prompt_zh TEXT DEFAULT '',
    negative TEXT DEFAULT '',
    negative_zh TEXT DEFAULT '',
    lora_overrides TEXT DEFAULT '[]',
    tags TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS topic_assets (
    topic_id INTEGER NOT NULL,
    asset_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    sort INTEGER DEFAULT 0,
    PRIMARY KEY (topic_id, asset_id, role)
);
CREATE TABLE IF NOT EXISTS variants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER NOT NULL,
    round_no INTEGER DEFAULT 0,
    idx INTEGER DEFAULT 0,
    prompt TEXT NOT NULL,
    prompt_zh TEXT DEFAULT '',
    note TEXT DEFAULT '',
    favorite INTEGER DEFAULT 0,
    source TEXT DEFAULT '结构化',
    scene TEXT DEFAULT '',
    action TEXT DEFAULT '',
    shot TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_variants_topic ON variants(topic_id);
CREATE INDEX IF NOT EXISTS idx_assets_kind ON assets(kind);
CREATE INDEX IF NOT EXISTS idx_topic_assets_topic ON topic_assets(topic_id);
"""


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _migrate(con):
    """旧库升级：补充双语字段（已有则跳过）。"""
    adds = {
        "assets": [("prompt_zh", "TEXT DEFAULT ''")],
        "topics": [("extra_prompt_zh", "TEXT DEFAULT ''"), ("negative_zh", "TEXT DEFAULT ''")],
        "variants": [("prompt_zh", "TEXT DEFAULT ''")],
    }
    for table, cols in adds.items():
        have = {r[1] for r in con.execute("PRAGMA table_info(%s)" % table)}
        for name, ddl in cols:
            if name not in have:
                con.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, ddl))
    con.commit()


def connect():
    con = sw.connect()
    sw.ensure_schema(con, "topics", SCHEMA, _migrate,
                     tables=("topics", "assets", "topic_assets", "variants"))
    return con


def _parse_lora(text):
    """把 name=weight 行/逗号文本解析为 [{'name','weight'}]。"""
    out = []
    if isinstance(text, list):
        for x in text:
            if isinstance(x, dict) and x.get("name"):
                try:
                    w = float(x.get("weight", 1))
                except Exception:
                    w = 1.0
                out.append({"name": str(x["name"]).strip(), "weight": w})
            elif isinstance(x, str) and "=" in x:
                out += _parse_lora(x)
        return out
    for part in re.split(r"[\n,;]+", str(text or "")):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, w = part.rsplit("=", 1)
        name = name.strip()
        if not name:
            continue
        try:
            w = float(w.strip())
        except Exception:
            w = 1.0
        out.append({"name": name, "weight": w})
    return out


def _lora_text(lst):
    return "\n".join("%s=%s" % (x["name"], x["weight"]) for x in (lst or []))


# ---------------- 素材 ----------------

def _asset_row(con, r):
    d = dict(r)
    try:
        d["lora"] = json.loads(d.get("lora_json") or "[]")
    except Exception:
        d["lora"] = []
    d["lora_text"] = _lora_text(d["lora"])
    d["icon"] = KIND_ICON.get(d["kind"], "🧩")
    d["kind_label"] = KIND_LABEL.get(d["kind"], d["kind"])
    refs = con.execute(
        "SELECT DISTINCT t.id, t.title FROM topic_assets ta JOIN topics t ON t.id=ta.topic_id WHERE ta.asset_id=? ORDER BY t.id",
        (d["id"],),
    ).fetchall()
    d["usage"] = len(refs)
    d["topics"] = [{"id": x["id"], "title": x["title"]} for x in refs]
    d.pop("lora_json", None)
    return d


def list_assets(kind="", q="", favorite=False, con=None):
    own = con is None
    if own:
        con = connect()
    rows = con.execute("SELECT * FROM assets ORDER BY id DESC").fetchall()
    out = []
    for r in rows:
        d = _asset_row(con, r)
        if kind and d["kind"] != kind:
            continue
        if favorite and not d["favorite"]:
            continue
        if q:
            hay = " ".join([d.get("name", ""), d.get("prompt", ""), d.get("tags", ""), d.get("notes", "")]).lower()
            if q.lower() not in hay:
                continue
        out.append(d)
    order = {k: i for i, (k, _) in enumerate(KINDS)}
    out.sort(key=lambda x: (0 if x["favorite"] else 1, order.get(x["kind"], 9), -x["id"]))
    if own:
        con.close()
    return out


def get_asset(aid, con=None):
    own = con is None
    if own:
        con = connect()
    r = con.execute("SELECT * FROM assets WHERE id=?", (int(aid),)).fetchone()
    d = _asset_row(con, r) if r else None
    if own:
        con.close()
    return d


def save_asset(data, con=None):
    own = con is None
    if own:
        con = connect()
    kind = str(data.get("kind", "")).strip()
    name = str(data.get("name", "")).strip()
    if kind not in KIND_LABEL:
        if own:
            con.close()
        return None, "素材类型不合法"
    if not name:
        if own:
            con.close()
        return None, "名称不能为空"
    lora_text = data.get("lora", data.get("lora_text", ""))
    lora = _parse_lora(lora_text)
    en = str(data.get("prompt", "") or "").strip()
    zh = str(data.get("prompt_zh", "") or "").strip()
    if zh and not en:
        en = stx.translate(zh, "zh2en", stx.glossary_from_assets(con, text=zh))
        if not en:
            if own:
                con.close()
            return None, "英文翻译失败（Ollama 未就绪）；请手填英文提示词"
    if en and not zh:
        zh = stx.translate(en, "en2zh") or en
    vals = (kind, name[:80], en, zh, str(data.get("tags", "") or "").strip(),
            str(data.get("notes", "") or "").strip(), 1 if data.get("favorite") else 0,
            json.dumps(lora, ensure_ascii=False), now())
    aid = data.get("id")
    if aid:
        con.execute(
            """UPDATE assets SET kind=?, name=?, prompt=?, prompt_zh=?, tags=?, notes=?, favorite=?, lora_json=?, updated_at=? WHERE id=?""",
            vals + (int(aid),),
        )
    else:
        con.execute(
            """INSERT INTO assets (kind,name,prompt,prompt_zh,tags,notes,favorite,lora_json,updated_at,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            vals + (now(),),
        )
        aid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
    con.commit()
    out = get_asset(aid, con)
    if own:
        con.close()
    return out, ""


def delete_asset(aid, force=False, con=None):
    own = con is None
    if own:
        con = connect()
    a = get_asset(aid, con)
    if not a:
        if own:
            con.close()
        return False, "素材不存在", []
    if a["topics"] and not force:
        if own:
            con.close()
        return False, "该素材被 %d 个课题引用" % len(a["topics"]), a["topics"]
    con.execute("DELETE FROM topic_assets WHERE asset_id=?", (int(aid),))
    con.execute("DELETE FROM assets WHERE id=?", (int(aid),))
    con.commit()
    if own:
        con.close()
    return True, "", []


# ---------------- 提示词组装 ----------------

def _topic_assets(con, topic_id):
    rows = con.execute(
        """SELECT ta.role, ta.sort, a.* FROM topic_assets ta JOIN assets a ON a.id=ta.asset_id
           WHERE ta.topic_id=? ORDER BY ta.role, ta.sort, a.id""",
        (int(topic_id),),
    ).fetchall()
    by_role = {k: [] for k, _ in KINDS}
    for r in rows:
        d = dict(r)
        try:
            d["lora"] = json.loads(d.get("lora_json") or "[]")
        except Exception:
            d["lora"] = []
        by_role.setdefault(d["role"], []).append(d)
    return by_role


def _clean_prompt(s):
    s = re.sub(r"\s*,\s*(?=,|$)", "", s)
    s = re.sub(r"(,\s*){2,}", ", ", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip(" ,\n\t")


def _frag(a, lang):
    if not a:
        return ""
    if lang == "zh":
        return a.get("prompt_zh") or a.get("prompt") or ""
    return a.get("prompt") or a.get("prompt_zh") or ""


def _compose_both(topic, by_role, scene=None, action=None, shot=None):
    """同时组装中文（显示用）与英文（执行用）。"""
    def make(lang):
        comps = {
            "character": ", ".join(_frag(a, lang) for a in by_role.get("character", []) if _frag(a, lang)),
            "scene": _frag(scene, lang) if scene else "",
            "action": _frag(action, lang) if action else "",
            "shot": _frag(shot, lang) if shot else ", ".join(_frag(a, lang) for a in by_role.get("shot", []) if _frag(a, lang)),
            "style": ", ".join(_frag(a, lang) for a in by_role.get("style", []) if _frag(a, lang)),
            "constraint": ", ".join(_frag(a, lang) for a in by_role.get("constraint", []) if _frag(a, lang)),
            "extra": (topic.get("extra_prompt_zh" if lang == "zh" else "extra_prompt") or ""),
        }
        tpl = topic.get("prompt_template") or DEFAULT_TEMPLATE
        # 单次正则替换：逐个 str.replace 会把素材提示词里恰好含 "{style}" 之类的文本
        # 当成占位符二次替换掉。re.sub 扫一遍原文，替换结果不再参与匹配。
        s = re.sub(r"\{([a-z_]+)\}", lambda m: comps.get(m.group(1), m.group(0)), tpl)
        return _clean_prompt(s)
    return make("zh"), make("en")


def _compose(topic, by_role, scene=None, action=None, shot=None):
    return _compose_both(topic, by_role, scene, action, shot)[1]


def _build_variants(con, topic, limit=None, by_role=None):
    if by_role is None:
        by_role = _topic_assets(con, topic["id"])
    scenes = by_role.get("scene", []) or [None]
    actions = by_role.get("action", []) or [None]
    shots = by_role.get("shot", []) or [None]
    combos = [(s, a, h) for s in scenes for a in actions for h in shots]
    out = []
    for s, a, h in combos:
        zh, en = _compose_both(topic, by_role, s, a, h)
        if not en and not zh:
            continue  # 干净的空课题：不生成空变体
        out.append({
            "prompt": en, "prompt_zh": zh, "note": "",
            "scene": (s or {}).get("name", ""), "action": (a or {}).get("name", ""),
            "shot": (h or {}).get("name", ""), "source": "结构化",
        })
    need = max(1, int(topic.get("images_per_round") or 1)) * max(1, int(topic.get("total_rounds") or 1))
    if topic.get("auto_fill") and out and len(out) < need:
        base = list(out)
        i = 0
        while len(out) < need:
            b = base[i % len(base)]
            mod_en, mod_zh = FILL_MODIFIERS[i % len(FILL_MODIFIERS)]
            out.append({
                "prompt": _clean_prompt(b["prompt"] + ", " + mod_en),
                "prompt_zh": _clean_prompt((b.get("prompt_zh") or b["prompt"]) + "，" + mod_zh),
                "note": "自动补位：" + mod_zh,
                "scene": b["scene"], "action": b["action"], "shot": b["shot"], "source": "结构化",
            })
            i += 1
    if limit:
        out = out[:limit]
    return out


def _assets_by_ids(con, ids):
    out = []
    for aid in ids or []:
        try:
            r = con.execute("SELECT * FROM assets WHERE id=?", (int(aid),)).fetchone()
        except Exception:
            r = None
        if r:
            d = dict(r)
            try:
                d["lora"] = json.loads(d.get("lora_json") or "[]")
            except Exception:
                d["lora"] = []
            out.append(d)
    return out


def preview_topic(data, con=None):
    """不落库的实时预览：按当前表单里的素材/模板/设置组装变体，返回前几条与生效 LoRA。"""
    own = con is None
    if own:
        con = connect()
    assets = data.get("assets") or {}
    by_role = {}
    for k, _ in KINDS:
        ids = assets.get(k) or []
        if not isinstance(ids, list):
            ids = [ids]
        by_role[k] = _assets_by_ids(con, ids)
    topic = {
        "id": 0,
        "prompt_template": str(data.get("prompt_template", "") or "").strip() or DEFAULT_TEMPLATE,
        "extra_prompt": str(data.get("extra_prompt", "") or ""),
        "extra_prompt_zh": str(data.get("extra_prompt_zh", "") or ""),
        "images_per_round": int(data.get("images_per_round") or 0),
        "total_rounds": int(data.get("total_rounds") or 0),
        "auto_fill": bool(data.get("auto_fill", False)),
    }
    preview = _build_variants(con, topic, limit=8, by_role=by_role)
    eff = {}
    for a in by_role.get("style", []):
        for l in a.get("lora", []):
            eff[l["name"]] = l["weight"]
    for l in _parse_lora(data.get("lora_overrides", "")):
        eff[l["name"]] = l["weight"]
    if own:
        con.close()
    return {
        "preview_variants": preview,
        "preview_prompt": preview[0]["prompt"] if preview else "",
        "effective_loras": [{"name": k, "weight": v} for k, v in eff.items()],
        "plan_total": max(0, topic["images_per_round"]) * max(0, topic["total_rounds"]),
    }


def regenerate_variants(topic_id, con=None):
    own = con is None
    if own:
        con = connect()
    r = con.execute("SELECT * FROM topics WHERE id=?", (int(topic_id),)).fetchone()
    if not r:
        if own:
            con.close()
        return None, "课题不存在"
    topic = dict(r)
    con.execute("DELETE FROM variants WHERE topic_id=? AND source='结构化'", (int(topic_id),))
    vlist = _build_variants(con, topic)
    per = max(1, int(topic.get("images_per_round") or 1))
    for i, v in enumerate(vlist):
        con.execute(
            """INSERT INTO variants (topic_id,round_no,idx,prompt,prompt_zh,note,favorite,source,scene,action,shot,created_at,updated_at)
               VALUES (?,?,?,?,?,?,0,?,?,?,?,?,?)""",
            (int(topic_id), i // per + 1, i, v["prompt"], v.get("prompt_zh", ""), v["note"], v["source"], v["scene"], v["action"], v["shot"], now(), now()),
        )
    con.execute("UPDATE topics SET updated_at=? WHERE id=?", (now(), int(topic_id)))
    con.commit()
    out = get_topic(topic_id, con)
    if own:
        con.close()
    return out, ""


# ---------------- 课题 ----------------

def _topic_workflow(con, wid):
    if not wid:
        return {}
    r = con.execute("SELECT id,name,display_name,status,ready,mapping_json FROM workflows WHERE id=?", (int(wid),)).fetchone()
    if not r:
        return {}
    try:
        kind = json.loads(r["mapping_json"] or "{}").get("kind", "")
    except Exception:
        kind = ""
    return {"id": r["id"], "name": r["display_name"] or r["name"], "status": r["status"], "ready": bool(r["ready"]), "kind": kind}


def _topic_brief(con, r):
    d = dict(r)
    try:
        d["lora_overrides"] = json.loads(d.get("lora_overrides") or "[]")
    except Exception:
        d["lora_overrides"] = []
    d["lora_text"] = _lora_text(d["lora_overrides"])
    d["auto_fill"] = bool(d.get("auto_fill", 1))
    d["workflow"] = _topic_workflow(con, d.get("workflow_id"))
    d["status_label"] = STATUS_LABEL.get(d["status"], d["status"])
    assets = _topic_assets(con, d["id"])
    d["asset_groups"] = {}
    d["asset_names"] = {}
    for k, _ in KINDS:
        d["asset_groups"][k] = [
            {"id": a["id"], "name": a["name"], "prompt": a["prompt"], "lora": a["lora"]}
            for a in assets.get(k, [])
        ]
        d["asset_names"][k] = [a["name"] for a in assets.get(k, [])]
    # 有效 LoRA：风格素材预设 + 课题覆盖（同名覆盖）
    eff = {}
    for a in assets.get("style", []):
        for l in a.get("lora", []):
            eff[l["name"]] = l["weight"]
    for l in d["lora_overrides"]:
        eff[l["name"]] = l["weight"]
    d["effective_loras"] = [{"name": k, "weight": v} for k, v in eff.items()]
    vcount = con.execute("SELECT COUNT(*) FROM variants WHERE topic_id=?", (d["id"],)).fetchone()[0]
    d["variants_count"] = vcount
    d["plan_total"] = max(0, int(d.get("images_per_round") or 0)) * max(0, int(d.get("total_rounds") or 0))
    return d


def list_topics(q="", status="", favorite=False, con=None):
    own = con is None
    if own:
        con = connect()
    rows = con.execute("SELECT * FROM topics ORDER BY id DESC").fetchall()
    out = []
    for r in rows:
        d = _topic_brief(con, r)
        if status and d["status"] != status:
            continue
        if favorite and not d["favorite"]:
            continue
        if q:
            hay = " ".join([d.get("title", ""), d.get("brief", ""), d.get("tags", ""), d.get("notes", ""), d.get("extra_prompt", "")]).lower()
            if q.lower() not in hay:
                continue
        d.pop("asset_groups", None)
        d.pop("variants", None)
        out.append(d)
    # 收藏优先，其次按 id 倒序（新的在前）
    out.sort(key=lambda x: (0 if x["favorite"] else 1, -(int(x["id"]))), reverse=False)
    if own:
        con.close()
    return out


def get_topic(tid, con=None):
    own = con is None
    if own:
        con = connect()
    r = con.execute("SELECT * FROM topics WHERE id=?", (int(tid),)).fetchone()
    if not r:
        if own:
            con.close()
        return None
    d = _topic_brief(con, r)
    # 实时预览（按当前素材；不落库）
    preview = _build_variants(con, d, limit=8)
    d["preview_variants"] = preview
    d["preview_prompt"] = preview[0]["prompt"] if preview else ""
    vs = con.execute("SELECT * FROM variants WHERE topic_id=? ORDER BY round_no, idx, id", (int(tid),)).fetchall()
    d["variants"] = [dict(v) for v in vs]
    if own:
        con.close()
    return d


def save_topic(data, con=None, regen=False):
    own = con is None
    if own:
        con = connect()
    title = str(data.get("title", "")).strip()
    if not title:
        if own:
            con.close()
        return None, "课题名称不能为空"
    workflow_id = int(data.get("workflow_id") or 0)
    if workflow_id:
        wf = con.execute("SELECT id FROM workflows WHERE id=?", (workflow_id,)).fetchone()
        if not wf:
            if own:
                con.close()
            return None, "绑定的工作流不存在"
    try:
        img_per = max(0, min(50, int(data.get("images_per_round") or 0)))
        rounds = max(0, min(100, int(data.get("total_rounds") or 0)))
    except Exception:
        if own:
            con.close()
        return None, "每轮张数/总轮数必须是整数"
    aspect = str(data.get("aspect", "") or "").strip()
    if aspect and aspect not in sw.cr.ASPECTS:
        if own:
            con.close()
        return None, "不支持的比例：%s" % aspect
    seed_mode = data.get("seed_mode", "")
    if seed_mode not in ("random", "fixed", "list"):
        seed_mode = ""
    try:
        mp = float(data.get("megapixels") or 0)
    except Exception:
        mp = 0.0
    mp = max(0.0, min(16.0, mp))
    status = data.get("status", "active")
    if status not in TOPIC_STATUS:
        status = "active"
    lora = _parse_lora(data.get("lora_overrides", ""))
    tpl = str(data.get("prompt_template", "") or "").strip()
    # 补充提示词 / 负面：中文显示 ↔ 英文执行
    extra_en = str(data.get("extra_prompt", "") or "").strip()
    extra_zh = str(data.get("extra_prompt_zh", "") or "").strip()
    if extra_zh and not extra_en:
        extra_en = stx.translate(extra_zh, "zh2en", stx.glossary_from_assets(con, text=extra_zh))
        if not extra_en:
            if own:
                con.close()
            return None, "补充提示词翻译失败（请检查设置里的 DeepSeek/翻译服务）；请稍后重试或手填英文"
    if extra_en and not extra_zh:
        extra_zh = stx.translate(extra_en, "en2zh") or extra_en
    neg_en = str(data.get("negative", "") or "").strip()
    neg_zh = str(data.get("negative_zh", "") or "").strip()
    if neg_zh and not neg_en:
        neg_en = stx.translate(neg_zh, "zh2en", stx.glossary_from_assets(con, text=neg_zh))
        if not neg_en:
            if own:
                con.close()
            return None, "负面提示词翻译失败（请检查设置里的 DeepSeek/翻译服务）；请稍后重试或手填英文"
    if neg_en and not neg_zh:
        neg_zh = stx.translate(neg_en, "en2zh") or neg_en
    fields = {
        "title": title[:120], "brief": str(data.get("brief", "") or "").strip()[:2000],
        "workflow_id": workflow_id, "status": status, "favorite": 1 if data.get("favorite") else 0,
        "aspect": aspect, "megapixels": mp, "images_per_round": img_per, "total_rounds": rounds,
        "seed_mode": seed_mode, "seed_value": str(data.get("seed_value", "") or "").strip()[:40],
        "auto_fill": 1 if data.get("auto_fill", False) else 0,
        "prompt_template": tpl,
        "extra_prompt": extra_en[:12000], "extra_prompt_zh": extra_zh[:12000],
        "negative": neg_en[:2000], "negative_zh": neg_zh[:2000],
        "lora_overrides": json.dumps(lora, ensure_ascii=False),
        "tags": str(data.get("tags", "") or "").strip()[:300],
        "notes": str(data.get("notes", "") or "").strip()[:3000],
    }
    tid = data.get("id")
    is_new = not bool(tid)
    if tid:
        sets = ", ".join(k + "=?" for k in fields)
        con.execute("UPDATE topics SET " + sets + ", updated_at=? WHERE id=?", list(fields.values()) + [now(), int(tid)])
    else:
        cols = ",".join(fields.keys())
        qs = ",".join("?" for _ in fields)
        con.execute("INSERT INTO topics (" + cols + ",created_at,updated_at) VALUES (" + qs + ",?,?)",
                    list(fields.values()) + [now(), now()])
        tid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
    # 素材关联
    assets = data.get("assets") or {}
    con.execute("DELETE FROM topic_assets WHERE topic_id=?", (int(tid),))
    if isinstance(assets, dict):
        for role, ids in assets.items():
            if role not in KIND_LABEL:
                continue
            if not isinstance(ids, list):
                ids = [ids]
            for i, aid in enumerate(ids):
                try:
                    aid = int(aid)
                except Exception:
                    continue
                if con.execute("SELECT id FROM assets WHERE id=?", (aid,)).fetchone():
                    con.execute("INSERT OR IGNORE INTO topic_assets (topic_id,asset_id,role,sort) VALUES (?,?,?,?)",
                                (int(tid), aid, role, i))
    con.commit()
    if is_new or regen:
        out, err = regenerate_variants(tid, con)
        if own:
            con.close()
        return out, err
    out = get_topic(tid, con)
    if own:
        con.close()
    return out, ""


def set_topic_flags(topic_id, favorite=None, status=None, con=None):
    own = con is None
    if own:
        con = connect()
    sets, args = [], []
    if favorite is not None:
        sets.append("favorite=?"); args.append(1 if favorite else 0)
    if status is not None and status in TOPIC_STATUS:
        sets.append("status=?"); args.append(status)
    if sets:
        sets.append("updated_at=?"); args.append(now())
        args.append(int(topic_id))
        con.execute("UPDATE topics SET " + ", ".join(sets) + " WHERE id=?", args)
        con.commit()
    out = get_topic(topic_id, con)
    if own:
        con.close()
    return out


def duplicate_topic(topic_id, con=None):
    own = con is None
    if own:
        con = connect()
    r = con.execute("SELECT * FROM topics WHERE id=?", (int(topic_id),)).fetchone()
    if not r:
        if own:
            con.close()
        return None, "课题不存在"
    d = dict(r)
    d.pop("id", None)
    d["title"] = (d["title"] or "课题") + "（副本）"
    d["favorite"] = 0
    d["status"] = "draft"
    d["created_at"] = now(); d["updated_at"] = now()
    cols = ",".join(d.keys()); qs = ",".join("?" for _ in d)
    con.execute("INSERT INTO topics (" + cols + ") VALUES (" + qs + ")", list(d.values()))
    nid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
    for ta in con.execute("SELECT asset_id, role, sort FROM topic_assets WHERE topic_id=?", (int(topic_id),)).fetchall():
        con.execute("INSERT OR IGNORE INTO topic_assets (topic_id,asset_id,role,sort) VALUES (?,?,?,?)",
                    (nid, ta["asset_id"], ta["role"], ta["sort"]))
    for v in con.execute("SELECT * FROM variants WHERE topic_id=? ORDER BY round_no, idx, id", (int(topic_id),)).fetchall():
        con.execute(
            """INSERT INTO variants (topic_id,round_no,idx,prompt,prompt_zh,note,favorite,source,scene,action,shot,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (nid, v["round_no"], v["idx"], v["prompt"], v.get("prompt_zh", ""), v["note"], v["favorite"], v["source"], v["scene"], v["action"], v["shot"], now(), now()),
        )
    con.commit()
    out = get_topic(nid, con)
    if own:
        con.close()
    return out, ""


def delete_topic(topic_id, con=None):
    own = con is None
    if own:
        con = connect()
    con.execute("DELETE FROM variants WHERE topic_id=?", (int(topic_id),))
    con.execute("DELETE FROM topic_assets WHERE topic_id=?", (int(topic_id),))
    con.execute("DELETE FROM topics WHERE id=?", (int(topic_id),))
    con.commit()
    if own:
        con.close()
    return True, ""


def add_variants(topic_id, lines, source="导演", con=None):
    own = con is None
    if own:
        con = connect()
    r = con.execute("SELECT * FROM topics WHERE id=?", (int(topic_id),)).fetchone()
    if not r:
        if own:
            con.close()
        return None, "课题不存在"
    topic = dict(r)
    items = [x.strip() for x in str(lines or "").splitlines() if x.strip()]
    if not items:
        if own:
            con.close()
        return None, "没有可添加的提示词"
    cur = con.execute("SELECT COUNT(*), COALESCE(MAX(idx), -1), COALESCE(MAX(round_no), 0) FROM variants WHERE topic_id=?", (int(topic_id),)).fetchone()
    cnt, max_idx, max_round = cur[0], cur[1], cur[2]
    per = max(1, int(topic.get("images_per_round") or 1))
    for i, line in enumerate(items):
        idx = max_idx + 1 + i
        round_no = max_round + 1 + (i // per) if max_round else (cnt + i) // per + 1
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]", line))
        if has_cjk:
            zh = line
            en = stx.translate(zh, "zh2en", stx.glossary_from_assets(con, text=zh))
            if not en:
                if own:
                    con.close()
                return None, "第 %d 条翻译失败（Ollama 未就绪）；请手填英文或稍后重试" % (i + 1)
        else:
            en = line
            zh = stx.translate(en, "en2zh") or line
        con.execute(
            """INSERT INTO variants (topic_id,round_no,idx,prompt,prompt_zh,note,favorite,source,scene,action,shot,created_at,updated_at)
               VALUES (?,?,?,?,?,?,0,?,'','','',?,?)""",
            (int(topic_id), round_no, idx, en, zh, "导演/手动追加", source, now(), now()),
        )
    con.commit()
    out = get_topic(topic_id, con)
    if own:
        con.close()
    return out, ""


def delete_variant(vid, con=None):
    own = con is None
    if own:
        con = connect()
    con.execute("DELETE FROM variants WHERE id=?", (int(vid),))
    con.commit()
    if own:
        con.close()
    return True


def counts(con=None):
    own = con is None
    if own:
        con = connect()
    a = con.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    t = con.execute("SELECT COUNT(*) FROM topics").fetchone()[0]
    tf = con.execute("SELECT COUNT(*) FROM topics WHERE favorite=1").fetchone()[0]
    ta = con.execute("SELECT COUNT(*) FROM topics WHERE status='active'").fetchone()[0]
    recent = con.execute("SELECT * FROM topics ORDER BY id DESC LIMIT 5").fetchall()
    recent_out = []
    for r in recent:
        d = _topic_brief(con, r)
        d.pop("asset_groups", None)
        recent_out.append(d)
    if own:
        con.close()
    return {"assets": a, "topics": t, "favorite_topics": tf, "active_topics": ta, "recent_topics": recent_out}
