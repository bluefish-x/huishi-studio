# -*- coding: utf-8 -*-
"""绘世出图工作台 · 提示词翻译（中文显示 ↔ 英文执行）。

优先使用已配置的远程 API（DeepSeek / 豆包方舟 / 通用 OpenAI 兼容），失败或未配置时回退本机 Ollama。
配置保存在 auto_director/translate_config.json（API Key 只在本机；不会出现在界面返回值里）。
翻译结果缓存到 studio.sqlite 的 translations 表（按 服务商+模型 区分）。
"""

import hashlib
import json
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import studio_workflows as sw

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "translate_config.json"
OLLAMA_EXE = r"C:\Users\LHY\AppData\Local\Programs\Ollama\ollama.exe"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PROMPT_VER = "v5"

PROVIDERS = {
    "deepseek": {"label": "DeepSeek API", "base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
    "ark": {"label": "豆包 / 火山方舟 API", "base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": ""},
    "hunyuan": {"label": "腾讯混元（OpenAI 兼容）", "base_url": "https://api.hunyuan.cloud.tencent.com/v1", "model": "hunyuan-turbos-latest"},
    "openai": {"label": "通用 OpenAI 兼容", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    "ollama": {"label": "本机 Ollama", "base_url": "http://127.0.0.1:11434", "model": "qwen2.5:3b"},
}
DEFAULT_CONFIG = {
    "provider": "deepseek",
    "fallback_ollama": True,
    "deepseek": {"api_key": "", "base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
    "ark": {"api_key": "", "base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": ""},
    "hunyuan": {"api_key": "", "base_url": "https://api.hunyuan.cloud.tencent.com/v1", "model": "hunyuan-turbos-latest"},
    "openai": {"api_key": "", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    "ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen2.5:3b"},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS translations (
    key TEXT PRIMARY KEY,
    direction TEXT,
    src TEXT,
    dst TEXT,
    provider TEXT,
    created_at TEXT
);
"""


# ---------------- 配置 ----------------

def _merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        if CONFIG_PATH.exists():
            cfg = _merge(cfg, json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except Exception:
        pass
    # 环境变量可覆盖 DeepSeek key
    try:
        env_key = __import__("os").environ.get("DEEPSEEK_API_KEY", "").strip()
        if env_key and not cfg.get("deepseek", {}).get("api_key"):
            cfg.setdefault("deepseek", {})["api_key"] = env_key
    except Exception:
        pass
    return cfg


def _valid_base_url(u):
    u = str(u or "").strip()
    if not u:
        return False
    try:
        p = urllib.parse.urlsplit(u)
    except Exception:
        return False
    return p.scheme in ("http", "https") and bool(p.netloc)


def save_config(patch):
    cfg = load_config()
    for k, v in (patch or {}).items():
        if k == "fallback_ollama":
            # 收敛为真正的布尔，避免字符串 "false" 被当成 True
            if isinstance(v, str):
                cfg[k] = v.strip().lower() in ("1", "true", "yes", "on")
            else:
                cfg[k] = bool(v)
        elif k == "provider":
            cfg[k] = v
        elif k in tuple(PROVIDERS) and isinstance(v, dict):
            cur = cfg.get(k, {})
            for kk, vv in v.items():
                if kk == "api_key" and not str(vv or "").strip():
                    continue  # 留空 = 保持原有 Key
                if kk == "base_url" and not _valid_base_url(vv):
                    # base_url 决定 API Key 会发到哪台服务器，必须是合法的 http(s) 地址
                    raise ValueError("Base URL 无效（必须是 http:// 或 https:// 开头的完整地址）：%r" % (vv,))
                cur[kk] = vv
            cfg[k] = cur
    if cfg.get("provider") not in PROVIDERS:
        cfg["provider"] = "deepseek"
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def mask_key(k):
    """只回「是否已配置」，不回任何片段——避免前端接口泄露 Key 的前 3 后 4 位。"""
    return "已设置" if str(k or "").strip() else ""


def public_config():
    cfg = load_config()
    out = {"provider": cfg.get("provider", "deepseek"), "fallback_ollama": bool(cfg.get("fallback_ollama", True)),
           "providers": {k: v["label"] for k, v in PROVIDERS.items()}}
    for p in PROVIDERS:
        c = cfg.get(p, {})
        out[p] = {
            "base_url": c.get("base_url", ""), "model": c.get("model", ""),
            "has_key": bool(c.get("api_key")), "key_hint": mask_key(c.get("api_key", "")),
        }
    return out


# ---------------- 翻译提示词 ----------------

def _sys_prompt(direction, glossary=""):
    """翻译系统提示词。两个方向各司其职，都要求「只输出译文、不增不减、保留专名」。

    zh2en：中文 → 单行英文 tags（逗号分隔），供 Anima / Krea2 提示词拼接。
    en2zh：英文 → 简洁中文，仅供界面阅读与人工编辑，不用于出图。
    """
    if direction == "zh2en":
        s = (
            "You translate Chinese anime-illustration prompts into English. Rules:\n"
            "1. Output ONE line of comma-separated English tags only. No sentences, no numbering, "
            "no explanation, no labels, no markdown, no surrounding quotes.\n"
            "2. Translate every Chinese term into its standard English tag "
            "(e.g. 银发=silver hair, 雪夜=snowy night, 电影感=cinematic lighting). "
            "Leave NO Chinese characters in the output.\n"
            "3. Never add or remove content: no extra characters, artists, styles, objects or effects. "
            "Keep every weight/brace notation exactly as written, e.g. (word:1.2), [word].\n"
            "4. Keep anything already in Latin letters EXACTLY as-is — do not translate or "
            "respell names, artist tags or style terms (e.g. Quasarcake, AURORAL, Krea 2, zidiusArt, kieed, "
            "Genshin Impact)."
        )
        if glossary:
            s += "\n5. Names that must be kept exactly (do not translate): " + glossary + "."
        return s
    return (
        "You translate English anime-illustration prompts into concise, natural Chinese for UI display. Rules:\n"
        "1. Output ONLY the Chinese translation. No explanation, no labels, no markdown, no quotes.\n"
        "2. Keep proper names and artist/style tags in English as-is "
        "(e.g. Anastasia, Lumine, Quasarcake, AURORAL, Krea 2, Genshin Impact). "
        "Do not translate them and do not invent names that are not present.\n"
        "3. Preserve weight/brace notation exactly, e.g. (word:1.2), [word], and keep numbers unchanged.\n"
        "4. Never add or remove information; keep the original order and meaning."
    )


def _clean(s):
    s = (s or "").strip()
    s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
    s = re.sub(r"\s*```$", "", s).strip()
    s = re.sub(r"^(english|chinese|translation|output|中文|英文)\s*[:：]\s*", "", s, flags=re.I)
    s = s.replace("\r", " ").replace("\n", " ")
    s = re.sub(r"\s{2,}", " ", s).strip()
    if s.startswith('"') and s.endswith('"') and s.count('"') == 2:
        s = s[1:-1]
    return s.strip()


def _prep_src(text, direction, glossary):
    """zh2en：先把已知中文人名替换成英文名，翻译后再由模型保持。"""
    src = text
    if direction == "zh2en" and glossary:
        for part in glossary.split(";"):
            if "=" in part:
                z, e = part.split("=", 1)
                z, e = z.strip(), e.strip()
                if z and e:
                    src = src.replace(z, e)
    return src


# ---------------- 各服务商 ----------------

def _ollama_ready(base_url):
    try:
        with OPENER.open(base_url.rstrip("/") + "/api/tags", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def _ensure_ollama(base_url):
    if _ollama_ready(base_url):
        return True
    try:
        exe = Path(OLLAMA_EXE)
        if not exe.exists():
            return False
        subprocess.Popen([str(exe), "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return False
    for _ in range(30):
        if _ollama_ready(base_url):
            return True
        time.sleep(0.5)
    return False


def _translate_ollama(text, direction, glossary, cfg):
    oc = cfg.get("ollama", {})
    base = (oc.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
    model = oc.get("model") or "qwen2.5:3b"
    if not _ensure_ollama(base):
        return "", "Ollama 未就绪（%s）" % base
    src = _prep_src(text, direction, glossary)
    prompt = _sys_prompt(direction, glossary) + "\n\n" + src
    body = json.dumps({"model": model, "prompt": prompt, "stream": False,
                       "options": {"temperature": 0.1, "num_predict": 520}}).encode("utf-8")
    req = urllib.request.Request(base + "/api/generate", data=body, headers={"Content-Type": "application/json"})
    try:
        with OPENER.open(req, timeout=180) as r:
            d = json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception as e:
        return "", "Ollama 请求失败：%r" % (e,)
    out = _clean(d.get("response", ""))
    return out, ("" if out else "Ollama 返回为空")


def _chat_generic(provider, pc, system, user, temperature=0.4, max_tokens=1600, json_mode=False):
    """OpenAI 兼容的 /chat/completions 通用调用（DeepSeek / 豆包方舟 / 通用 OpenAI）。"""
    key = (pc.get("api_key") or "").strip()
    if not key:
        return "", "尚未填写 %s 的 API Key" % PROVIDERS.get(provider, {}).get("label", provider)
    base = (pc.get("base_url") or PROVIDERS.get(provider, {}).get("base_url", "")).rstrip("/")
    model = (pc.get("model") or PROVIDERS.get(provider, {}).get("model", "")).strip()
    if not base:
        return "", "缺少 Base URL"
    if not model:
        return "", "缺少模型名（如 deepseek-chat；方舟填推理接入点 ID）"
    url = base if base.endswith("/chat/completions") else (base + "/chat/completions")

    def call(use_json):
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": temperature,
            "stream": False,
            "max_tokens": max_tokens,
        }
        if use_json:
            payload["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
        with OPENER.open(req, timeout=120) as r:
            d = json.loads(r.read().decode("utf-8", errors="replace"))
        return d["choices"][0]["message"]["content"]

    try:
        try:
            raw = call(json_mode)
        except urllib.error.HTTPError as e:
            if json_mode and e.code == 400:
                raw = call(False)  # 有些兼容服务不支持 response_format
            else:
                raise
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            body = ""
        return "", "HTTP %s：%s" % (e.code, body or e.reason)
    except Exception as e:
        return "", "请求失败：%r" % (e,)
    return (raw or "").strip(), ("" if (raw or "").strip() else "返回为空")


def _chat_remote(text, direction, glossary, provider, pc):
    src = _prep_src(text, direction, glossary)
    return _chat_generic(provider, pc, _sys_prompt(direction, glossary), src, temperature=0.1, max_tokens=900, json_mode=False)


# ---------------- 缓存 / 对外接口 ----------------

def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _connect():
    con = sw.connect()
    sw.ensure_schema(con, "translate", SCHEMA, tables=("translations",))
    return con


def _key(provider, model, direction, text, glossary):
    raw = "|".join([PROMPT_VER, provider, model or "", direction, glossary or "", text])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _call_provider(provider, text, direction, glossary, cfg):
    if provider == "ollama":
        return _translate_ollama(text, direction, glossary, cfg)
    out, err = _chat_remote(text, direction, glossary, provider, cfg.get(provider, {}))
    return _clean(out), err


def chat_complete(system, user, temperature=0.5, max_tokens=2200, json_mode=True, allow_fallback=False,
                  provider=None):
    """通用对话补全（AI 补全课题用）。返回 (文本, 实际服务商, 错误)。

    provider 传入时本次调用强制用它（任务页的「用哪个模型生成」选择器），
    不传则用配置里的主服务商。默认不启用备用链，保证 JSON 质量。
    """
    cfg = load_config()
    primary = str(provider or cfg.get("provider", "deepseek") or "deepseek").lower()
    if primary not in PROVIDERS:
        return "", "", "未知服务商：%s" % primary
    chain = [primary]
    if allow_fallback and primary != "ollama" and cfg.get("fallback_ollama", True):
        chain.append("ollama")
    errors = []
    for prov in chain:
        pc = cfg.get(prov, {})
        if prov == "ollama":
            base = (pc.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
            model = pc.get("model") or "qwen2.5:3b"
            if not _ensure_ollama(base):
                errors.append("Ollama 未就绪")
                continue
            prompt = system + "\n\n" + user
            body = json.dumps({"model": model, "prompt": prompt, "stream": False,
                               "options": {"temperature": temperature, "num_predict": max_tokens}}).encode("utf-8")
            req = urllib.request.Request(base + "/api/generate", data=body, headers={"Content-Type": "application/json"})
            try:
                with OPENER.open(req, timeout=180) as r:
                    d = json.loads(r.read().decode("utf-8", errors="replace"))
                out = (d.get("response") or "").strip()
                if out:
                    return out, prov, ""
                errors.append("Ollama 返回为空")
            except Exception as e:
                errors.append("Ollama: %r" % (e,))
            continue
        out, err = _chat_generic(prov, pc, system, user, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode)
        if out:
            return out, prov, ""
        errors.append("%s: %s" % (PROVIDERS.get(prov, {}).get("label", prov), err))
    return "", "", "；".join(errors)


def translate_ex(text, direction="zh2en", glossary="", use_cache=True):
    """返回 (译文, 实际使用的服务商, 错误信息)。"""
    text = (text or "").strip()
    if not text:
        return "", "", ""
    if direction not in ("zh2en", "en2zh"):
        return "", "", "不支持的方向"
    cfg = load_config()
    primary = cfg.get("provider", "deepseek")
    chain = [primary]
    if primary != "ollama" and cfg.get("fallback_ollama", True):
        chain.append("ollama")
    errors = []
    for prov in chain:
        pc = cfg.get(prov, {})
        model = pc.get("model", "") or PROVIDERS.get(prov, {}).get("model", "")
        key = _key(prov, model, direction, text, glossary)
        if use_cache:
            # 只在查缓存时短暂持连接，绝不带着连接等 LLM（最长 180s）——那会堵住其他写操作
            con = _connect()
            try:
                r = con.execute("SELECT dst FROM translations WHERE key=?", (key,)).fetchone()
            finally:
                con.close()
            if r and r["dst"]:
                return r["dst"], prov, ""
        out, err = _call_provider(prov, text, direction, glossary, cfg)
        if out:
            try:
                con = _connect()
                try:
                    con.execute(
                        "INSERT OR REPLACE INTO translations (key,direction,src,dst,provider,created_at) VALUES (?,?,?,?,?,?)",
                        (key, direction, text[:4000], out[:8000], "%s:%s" % (prov, model), _now()))
                    con.commit()
                finally:
                    con.close()
            except Exception:
                pass
            return out, prov, ""
        errors.append("%s: %s" % (PROVIDERS.get(prov, {}).get("label", prov), err))
    return "", "", "；".join(errors)


def translate(text, direction="zh2en", glossary="", use_cache=True):
    out, _prov, _err = translate_ex(text, direction, glossary, use_cache)
    return out


def test_translation():
    """设置页“测试翻译”：中→英 + 英→中 各一句，返回结果与使用的服务商。"""
    t0 = time.time()
    zh = "安娜丝塔夏站在春日白花田里回眸，柔和晨光，花瓣随风飘落，Quasarcake画风，极光氛围"
    en, prov1, err1 = translate_ex(zh, "zh2en", use_cache=False)
    if not en:
        return {"ok": False, "provider": prov1, "error": err1, "elapsed": round(time.time() - t0, 1)}
    back, prov2, err2 = translate_ex(en, "en2zh", use_cache=False)
    return {"ok": True, "provider": prov1, "zh": zh, "en": en, "back": back,
            "back_provider": prov2, "back_error": err2, "elapsed": round(time.time() - t0, 1)}


def clear_cache():
    con = _connect()
    try:
        n = con.execute("SELECT COUNT(*) FROM translations").fetchone()[0]
        con.execute("DELETE FROM translations")
        con.commit()
        return n
    finally:
        con.close()


def glossary_from_assets(con, text=None, extra=None):
    """角色名 → 英文名（取自角色素材英文提示词的第一个词）；只保留在本段文字中出现的名字。"""
    parts = []
    try:
        for r in con.execute("SELECT name, prompt FROM assets WHERE kind='character' AND COALESCE(prompt,'')<>''"):
            nm = r["name"] or ""
            if text is not None and nm and nm not in text:
                continue
            first = (r["prompt"] or "").split(",")[0].strip()
            if re.match(r"^[A-Za-z][A-Za-z0-9 .'\-]{1,30}$", first):
                parts.append("%s=%s" % (nm, first))
    except Exception:
        pass
    if extra:
        parts.append(extra)
    return "; ".join(dict.fromkeys(parts))
